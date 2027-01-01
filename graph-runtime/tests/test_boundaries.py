"""What reaches the graph runtime from outside: graph files, command-line JSON, and the reports of two CLIs.

Fixed bugs are written as properties of a whole class of inputs. Tests named after a counterexample
(tools/VERIFICATION.md, 7 to 10) hold the smallest case that was found before the fix.
"""

from contextlib import closing
import io
import json
import math
import sqlite3
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from proptools import Workspace, bjm_engine, for_all, random_dag, recorded_cost

import claude_review
import reviewers
import workflow

CANDIDATE = "The draft says 42 twice."
FINDING = {"quote": "42", "issue": "repeated", "suggestion": "say it once"}
REVIEW_ERRORS = (reviewers.ReviewReportError, reviewers.ReviewProcessError)
DEEP = "[" * 200_000


def envelope(**changes):
    return {"type": "result", "subtype": "success", "is_error": False, "session_id": "s",
            "structured_output": {"findings": [FINDING]}, **changes}


def odd_value(rng, depth=2):
    """Any JSON value, integers too large for a float included."""
    kind = rng.randint(0, 8 if depth else 5)
    if kind == 0:
        return rng.choice((None, True, False))
    if kind == 1:
        return rng.choice((0, -1, 7, 10 ** 300, -10 ** 300, 10 ** 309, -10 ** 400))
    if kind == 2:
        return rng.choice((0.5, -0.0, 1e308, math.nan, math.inf, -math.inf))
    if kind <= 5:
        return rng.choice(("", " ", "success", "result", "42", "\u4e2d\u6587", "\x00"))
    if kind == 6:
        return [odd_value(rng, depth - 1) for _ in range(rng.randint(0, 3))]
    return {rng.choice(("findings", "quote", "issue", "suggestion", "x")): odd_value(rng, depth - 1)
            for _ in range(rng.randint(0, 4))}


def respelled(name, rng):
    """The same words in another convention: dependsOn, DEPENDS-ON, depends on."""
    words = name.split("_")
    style = rng.randint(0, 4)
    if style == 0:
        return words[0] + "".join(word.title() for word in words[1:])
    if style == 1:
        return "".join(word.title() for word in words)
    return {2: "-", 3: " ", 4: "_"}[style].join(words).upper() if rng.random() < 0.5 else "-".join(words)


def command_line(path, *argv):
    """Run the CLI in this process; return its exit status and what it wrote to stderr."""
    err = io.StringIO()
    with mock.patch.object(sys, "argv", ["workflow.py", "--db", str(path), "--run-id", "r", *argv]), \
            mock.patch.object(workflow, "utf8_stdio"), redirect_stdout(io.StringIO()), redirect_stderr(err):
        try:
            workflow.main()
            return 0, err.getvalue()
        except SystemExit as stop:
            return stop.code, err.getvalue()


class GraphFileProperties(unittest.TestCase):
    def assert_refused(self, graph, key):
        with self.assertRaisesRegex(ValueError, "unknown key", msg=repr(key)):
            bjm_engine._validated_graph(graph)

    def test_a_respelled_dependency_or_approval_key_is_refused_on_any_node(self):
        """After v1.14.0 (cc96fee, 1784a3d): a key written another way silently dropped the order or the approval."""
        names = ("depends_on", "blocked_by", "waits_for", "wait_for", "needs", "requires", "dependencies",
                 "retry_safe", "retry_on_interrupt")

        def body(rng):
            graph = random_dag(rng, 2, 6)
            node = rng.choice(graph["nodes"])
            name = rng.choice(names)
            key = respelled(name, rng)
            if key in bjm_engine.NODE_KEYS:
                key = key.upper()
            node[key] = []
            self.assert_refused(graph, key)
            del node[key]
            node.update({rng.choice(("title", "note", "owner", "x-id", "description", "type")): "draft"})
            bjm_engine._validated_graph(graph)
        for_all(self, 300, body)

    def test_any_one_letter_dropped_or_doubled_is_refused(self):
        for key, value in (("deps", []), ("kind", "approval"), ("retry_safe", True), ("retry_on_interrupt", True)):
            for at in range(len(key)):
                for typo in (key[:at] + key[at + 1:], key[:at] + key[at] + key[at:]):
                    with self.subTest(typo=typo):
                        self.assert_refused({"version": "1", "nodes": [{"id": "a", typo: value}]}, typo)

    def test_counterexample_8_two_letters_swapped_drop_an_approval(self):
        """{"id": "send", "dpes": ["gate"]} was accepted, and send ran without waiting for gate."""
        self.assert_refused({"version": "1", "nodes": [{"id": "gate", "kind": "approval"},
                                                       {"id": "send", "dpes": ["gate"]}]}, "dpes")

    def test_counterexample_8_two_letters_swapped_turn_an_approval_into_a_task(self):
        self.assert_refused({"version": "1", "nodes": [{"id": "gate", "kidn": "approval"}]}, "kidn")

    def test_swapping_any_two_neighbouring_letters_is_refused(self):
        for key, value in (("deps", []), ("kind", "approval"), ("retry_safe", True), ("retry_on_interrupt", True)):
            for at in range(len(key) - 1):
                typo = key[:at] + key[at + 1] + key[at] + key[at + 2:]
                if typo != key:
                    with self.subTest(typo=typo):
                        self.assert_refused({"version": "1", "nodes": [{"id": "a", typo: value}]}, typo)

    def test_common_misspellings_of_borrowed_names_are_refused(self):
        for key in ("dependancies", "dependecies", "depedencies", "dependancy", "depnds_on", "prerequisite", "blocked_on"):
            with self.subTest(key=key):
                self.assert_refused({"version": "1", "nodes": [{"id": "a", key: []}]}, key)
        for key in ("type", "tpye", "node_type", "nodeType"):
            with self.subTest(key=key):
                self.assert_refused({"version": "1", "nodes": [{"id": "a", key: "approval"}]}, key)
                bjm_engine._validated_graph({"version": "1", "nodes": [{"id": "a", key: "draft"}]})

    def test_ordinary_notes_on_a_node_are_left_alone(self):
        notes = ("title", "note", "description", "desc", "required", "requirement", "needed", "dependents", "dependent",
                 "blocked", "waiting", "tags", "tips", "steps", "kinds_of_text", "priority", "prerelease", "owner",
                 "retries", "input_notes", "depth", "department", "independent", "types")
        graph = bjm_engine._validated_graph({"version": "1", "nodes": [{"id": "a", **dict.fromkeys(notes, "x")}]})
        self.assertEqual(graph["nodes"], [{"id": "a", "kind": "task", "deps": [], "inputs": {}, "retry_safe": False}])

    def test_a_repeated_key_is_refused_wherever_json_comes_in(self):
        """At any depth of a graph file, and in the JSON that edit and resolve take."""
        with Workspace() as workspace:
            workspace.engine().init("r", {"version": "1", "nodes": [{"id": "a"}]})
            before = workspace.engine().status("r")
            for text in ('{"x": 1, "x": 1}', '{"x": [{"y": 1, "y": 2}]}'):
                for command in ("edit", "resolve"):
                    code, error = command_line(workspace.path, command, "a", text)
                    self.assertEqual(code, 2)
                    self.assertIn("duplicate JSON key", error)
                self.assertIsNone(self.started_from('{"version": "1", "nodes": [{"id": "a", "inputs": %s}]}' % text))
            self.assertEqual(workspace.engine().status("r"), before)

    def started_from(self, text):
        """What a run starts from this graph file, or None when init refuses it."""
        with Workspace() as workspace:
            file = workspace.path.with_name("graph.json")
            file.write_text(text, encoding="utf-8")
            code, _ = command_line(workspace.path, "init", str(file))
            if code:
                return None
            started = []
            workspace.engine().run("r", lambda node, _inputs: started.append(node["id"]))
            return started

    def test_the_same_graph_without_the_repeated_key_waits_for_the_approval(self):
        self.assertEqual(self.started_from('{"version": "1", "nodes": [{"id": "gate", "kind": "approval"}, '
                                           '{"id": "send", "deps": ["gate"]}]}'), [])

    def test_counterexample_9_a_repeated_key_drops_an_approval(self):
        """Python keeps the last of two equal keys, so send started although its first deps named the approval."""
        self.assertFalse(self.started_from('{"version": "1", "nodes": [{"id": "gate", "kind": "approval"}, '
                                           '{"id": "send", "deps": ["gate"], "deps": []}]}'))

    def test_a_byte_order_mark_changes_nothing(self):
        """After v1.14.0 (04eacaa): Windows PowerShell 5.1 starts a UTF-8 file with a byte order mark."""
        def body(rng):
            graph = random_dag(rng, kinds=("task", "approval"))
            with Workspace() as workspace:
                states = []
                for name, encoding in (("plain", "utf-8"), ("marked", "utf-8-sig")):
                    file = workspace.path.with_name(name + ".json")
                    file.write_text(json.dumps(graph, ensure_ascii=False), encoding=encoding)
                    db = workspace.path.with_name(name + ".db")
                    self.assertEqual(command_line(db, "init", str(file)), (0, ""))
                    states.append(bjm_engine.Engine(db).status("r"))
                self.assertEqual(*states)
        for_all(self, 15, body)

    def test_a_graph_nested_too_deeply_is_an_ordinary_error(self):
        with Workspace() as workspace:
            file = workspace.path.with_name("graph.json")
            file.write_text(DEEP, encoding="utf-8")
            code, error = command_line(workspace.path, "init", str(file))
            self.assertEqual(code, 2)
            self.assertTrue(error.startswith("workflow: "), error[:200])

    def test_counterexample_10_deep_json_on_the_command_line_is_a_traceback(self):
        """edit and resolve parse their JSON before main() catches anything, so this ended in a RecursionError."""
        with Workspace() as workspace:
            workspace.engine().init("r", {"version": "1", "nodes": [{"id": "a"}]})
            self.assertEqual(command_line(workspace.path, "edit", "a", DEEP)[0], 2)


class ReportProperties(unittest.TestCase):
    """A call may have been paid for. Whatever its CLI prints, the adapter must name the trouble as its own error,
    which carries the cost, and never fall over with a Python error."""

    def claude(self, result):
        try:
            _session, findings, _models, metrics = claude_review._parse_report_with_metrics(json.dumps(result), CANDIDATE)
        except REVIEW_ERRORS:
            return None
        for finding in findings:
            self.assertTrue(reviewers.grounded(finding["quote"], CANDIDATE))
        for value in metrics.values():
            self.assertTrue(math.isfinite(value) and value >= 0, metrics)
        return metrics

    def test_any_change_to_a_claude_result_is_read_or_refused(self):
        def body(rng):
            result = envelope()
            for key in rng.sample([*result, "total_cost_usd", "duration_ms", "modelUsage", "permission_denials"], 2):
                result[key] = odd_value(rng)
            self.claude(result)
            claude_review._envelope_cost(json.dumps(result))
        for_all(self, 2000, body)
        self.assertEqual(self.claude(envelope(total_cost_usd=0.5, duration_ms=12)), {"cost_usd": 0.5, "duration_ms": 12})

    def test_any_bytes_from_claude_are_refused_as_a_report(self):
        for stdout in (b"", b"\xff\xfe", DEEP.encode(), b"[]", b"null", b"{}", b"{" * 9, b"1" * 5000):
            with self.subTest(stdout=stdout[:12]), self.assertRaises(REVIEW_ERRORS):
                claude_review._parse_report_with_metrics(stdout, CANDIDATE)

    def test_counterexample_7_an_integer_cost_too_large_for_a_float_loses_the_report(self):
        """A good report with total_cost_usd = 10**309 ended in OverflowError instead of being kept."""
        self.assertEqual(self.claude(envelope(total_cost_usd=10 ** 309)), {})

    def test_counterexample_7_an_integer_duration_too_large_for_a_float_loses_the_report(self):
        self.assertIsNotNone(self.claude(envelope(duration_ms=10 ** 309)))

    def test_counterexample_7_the_same_integer_hides_why_a_call_failed(self):
        self.assertIsNone(claude_review._envelope_cost(json.dumps({"total_cost_usd": 10 ** 309})))

    def test_any_codex_message_is_read_or_refused(self):
        def body(rng):
            text = json.dumps(rng.choice((odd_value(rng), {"findings": odd_value(rng)}, {"findings": [odd_value(rng)]},
                                          {"findings": [{**FINDING, rng.choice((*FINDING, "x")): odd_value(rng)}]})))
            if rng.random() < 0.3:
                text = text[:rng.randint(0, len(text))]
            try:
                findings = reviewers._parse_codex_report(text, CANDIDATE)
            except reviewers.CodexReportError:
                return
            for finding in findings:
                self.assertTrue(reviewers.grounded(finding["quote"], CANDIDATE))
        for_all(self, 2000, body)
        self.assertEqual(reviewers._parse_codex_report(json.dumps({"findings": [FINDING]}), CANDIDATE), [FINDING])

    def test_counterexample_10_a_deep_codex_message_is_a_python_error(self):
        """The Claude adapter refuses the same text as a report error; the Codex adapter raised RecursionError."""
        with self.assertRaises(reviewers.CodexReportError):
            reviewers._parse_codex_report(DEEP, CANDIDATE)


class NumberProperties(unittest.TestCase):
    def test_a_timeout_is_accepted_exactly_within_its_range(self):
        """After v1.14.0 (04eacaa): an integer of some hundred digits ended in OverflowError."""
        def body(rng):
            value = rng.choice((0, -0.0, 1e-300, 3600, 3600.0, math.nextafter(3600, 4000), 3601, math.nan, math.inf,
                                -math.inf, True, False, "5", [5], {}, rng.uniform(-10, 4000), rng.randint(-10, 4000),
                                rng.choice((1, -1)) * 10 ** rng.randint(300, 4000)))
            valid = type(value) in (int, float) and 0 < value <= 3600
            try:
                self.assertEqual(reviewers.validate_timeout(value), value)
                self.assertTrue(valid, repr(value)[:40])
            except ValueError:
                self.assertFalse(valid, repr(value)[:40])
        for_all(self, 600, body)

    def test_an_edit_keeps_what_a_database_without_logged_costs_has_spent(self):
        """v1.13.1 (cc03e2a): before attempt costs were logged only the output held them, and edit clears it."""
        def body(rng):
            graph = random_dag(rng)
            costs = {node["id"]: rng.choice((0.1, 0.7, 3, None)) for node in graph["nodes"]}
            with Workspace() as workspace:
                engine = workspace.engine()
                engine.init("r", graph)
                engine.run("r", lambda node, _inputs: {} if costs[node["id"]] is None else {"cost_usd": costs[node["id"]]})
                with closing(sqlite3.connect(workspace.path)) as db, db:
                    db.execute("UPDATE events SET details = json_remove(details, '$.cost_usd', '$.cost_source')")
                spent = recorded_cost(engine, "r")
                self.assertAlmostEqual(spent, sum(cost or 0 for cost in costs.values()))
                for _ in range(2):
                    engine.edit("r", rng.choice(graph["nodes"])["id"], {"value": rng.random()})
                    self.assertEqual(recorded_cost(engine, "r"), spent)
        for_all(self, 25, body)


if __name__ == "__main__":
    unittest.main()
