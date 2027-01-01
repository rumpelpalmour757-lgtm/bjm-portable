"""Property tests: each bug fixed in an earlier release, checked over a whole class of inputs.

Every test names the release whose fix it guards and the input class it ranges over. They use
seeded random cases from proptools (standard library only); a failure prints its seed.
"""

from fractions import Fraction
import inspect
import json
import math
import string
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from proptools import (RUNTIME_DIR, TERMINAL, Workspace, bjm_engine, check_state_invariants, for_all,
                       random_dag, recorded_cost)

import claude_review  # noqa: E402
import reviewers  # noqa: E402
import workflow as bjm_workflow  # noqa: E402


TEXTS = ("first draft", "second draft", "third draft")


def echo(spec, inputs):
    return {"text": spec["inputs"].get("text", spec["id"])}


def random_text(rng, alphabet, low=0, high=12):
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(low, high)))


MIXED = string.ascii_letters + string.digits + " .,!?;:-—，。！？「」…​　\t" + "稿件第一章人物对话"


class TokenProperties(unittest.TestCase):
    """v1.5.1 / v1.8.1: about 1 token in 64 began with '-' and was read as a command-line option."""

    def test_every_token_parses_as_the_approve_argument(self):
        parser = bjm_workflow.parser_for_cli()
        seen = set()
        for _ in range(int(4000)):
            token = bjm_engine._approval_token()
            self.assertTrue(token.startswith("bjm_"))
            self.assertTrue(set(token) <= set(string.ascii_letters + string.digits + "-_"))
            self.assertNotIn(token, seen)
            seen.add(token)
            # Without the "--" separator, exactly as the first README version wrote it.
            args = parser.parse_args(["--db", "x.db", "--run-id", "r", "approve", "gate", token])
            self.assertEqual(args.token, token)


class ApprovalProperties(unittest.TestCase):
    """v1.9.1: rejection was keyed on the fingerprint, so restoring rejected content re-asked."""

    def test_content_once_rejected_is_never_sent_for_review_again(self):
        def body(rng):
            graph = {"version": "v", "nodes": [
                {"id": "draft", "inputs": {"text": TEXTS[0]}, "retry_safe": True},
                {"id": "gate", "kind": "approval", "deps": ["draft"]},
            ]}
            rejected = set()
            current = TEXTS[0]
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", graph)
                steps = [rng.choice(("run", "run", "edit", "pad", "reject", "reject", "approve"))
                         for _ in range(rng.randint(3, 16))]
                for action in steps + ["run"]:  # end on a run, so restored content always reaches the gate
                    state = eng.status("r")["nodes"]["gate"]
                    if action == "run":
                        eng.run("r", echo, rng.randint(1, 3))
                    elif action in ("edit", "pad"):
                        current = rng.choice(TEXTS)
                        inputs = {"text": current}
                        if action == "pad":
                            # An input the handler ignores: same content, new revision.
                            inputs["unused"] = rng.randint(0, 5)
                        try:
                            eng.edit("r", "draft", inputs)
                        except ValueError:
                            pass  # the gate may already be approved downstream of nothing else
                    elif action == "reject" and state["status"] == "AWAITING_APPROVAL":
                        eng.reject("r", "gate", state["token"])
                        rejected.add(current)
                    elif action == "approve" and state["status"] == "AWAITING_APPROVAL":
                        if current in rejected:
                            with self.assertRaises(ValueError):
                                eng.approve("r", "gate", state["token"])
                        else:
                            eng.approve("r", "gate", state["token"])
                    gate = eng.status("r")["nodes"]["gate"]
                    draft = eng.status("r")["nodes"]["draft"]
                    if draft["status"] == "SUCCEEDED" and draft["output"]["text"] in rejected:
                        self.assertNotEqual(gate["status"], "AWAITING_APPROVAL")
                        self.assertNotEqual(gate["status"], "SUCCEEDED")
                    check_state_invariants(self, eng, "r")

        for_all(self, 150, body)

    def test_refusals_name_the_state_and_only_a_bad_token_is_called_stale(self):
        expected = {
            "PENDING": "is not awaiting a decision",
            "SUCCEEDED": "is already approved",
            "REJECTED": "was rejected",
            "AWAITING_APPROVAL": "stale or invalid approval token",
        }

        def body(rng):
            wrong = random_text(rng, string.printable + "令牌-", 0, 40)
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [
                    {"id": "draft", "inputs": {"text": "x"}},
                    {"id": "gate", "kind": "approval", "deps": ["draft"]},
                ]})
                target = rng.choice(list(expected))
                if target != "PENDING":
                    eng.run("r", echo)
                    token = eng.status("r")["nodes"]["gate"]["token"]
                    if target == "SUCCEEDED":
                        eng.approve("r", "gate", token)
                    elif target == "REJECTED":
                        eng.reject("r", "gate", token)
                    else:
                        wrong = wrong if wrong != token else wrong + "x"
                decide = rng.choice((eng.approve, eng.reject))
                with self.assertRaises(ValueError) as caught:
                    decide("r", "gate", wrong)
                self.assertIn(expected[target], str(caught.exception))
                with self.assertRaises(ValueError) as caught:
                    decide("r", "draft", wrong)
                self.assertIn("is not an approval node", str(caught.exception))

        for_all(self, 80, body)


class BudgetProperties(unittest.TestCase):
    """v1.13.1: failed attempts, edited-away results and unreported calls escaped the budget."""

    def test_every_attempt_is_charged_once_and_the_total_never_falls(self):
        def body(rng):
            names = [f"t{index}" for index in range(rng.randint(1, 4))]
            graph = {"version": "v", "nodes": [
                {"id": name, "inputs": {"operation": "paid", "n": 0}, "retry_safe": True} for name in names]}
            estimate = rng.choice((None, 0.05, 0.3))
            expected = [0.0]
            entry_totals = []

            def handler(spec, inputs):
                entry_totals.append(expected[0])
                outcome = rng.choice(("ok", "ok-unreported", "fail", "fail-unreported", "rejected"))
                cost = rng.choice((0, 0.1, 0.25, 0.5))
                if outcome == "ok":
                    expected[0] += cost
                    return {"cost_usd": cost}
                if outcome == "ok-unreported":
                    expected[0] += estimate or 0.0
                    return {"done": True}
                if outcome == "fail":
                    expected[0] += cost
                    error = RuntimeError("billed failure")
                    error.cost_usd = cost
                    raise error
                if outcome == "fail-unreported":
                    expected[0] += estimate or 0.0
                    raise RuntimeError("unbilled failure")
                raise bjm_engine.InputRejected("no external effect")

            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", graph)
                previous = 0.0
                for _ in range(rng.randint(2, 10)):
                    action = rng.choice(("run", "run", "edit", "retry"))
                    name = rng.choice(names)
                    if action == "run":
                        limit = rng.choice((None, 0.2, 0.6, 2.0))
                        entry_totals.clear()
                        eng.run("r", handler, 1, max_cost_usd=limit,
                                cost_estimates=None if estimate is None else {"paid": estimate})
                        if limit is not None:
                            # A task starts only while the charged total is below the limit.
                            for total in entry_totals:
                                self.assertLess(total, limit + 1e-9)
                    elif action == "edit":
                        eng.edit("r", name, {"operation": "paid", "n": rng.randint(1, 1000)})
                    else:
                        try:
                            eng.retry("r", name)
                        except ValueError:
                            pass
                    total = recorded_cost(eng, "r")
                    self.assertTrue(math.isclose(total, expected[0], abs_tol=1e-9), (total, expected[0]))
                    self.assertGreaterEqual(total + 1e-12, previous)
                    previous = total
                    check_state_invariants(self, eng, "r")

        for_all(self, 80, body)

    def test_a_budget_worth_n_calls_starts_n_calls(self):
        """v1.14.0 and before: costs were added as floats, so three calls at 0.7 came to less than 2.1 and a
        fourth paid call started."""
        def start_calls(cents, calls, stop_after, reported):
            price, limit = cents / 100, cents * calls / 100
            started = []

            def handler(spec, inputs):
                started.append(spec["id"])
                return {"cost_usd": price} if reported else {"done": True}

            options = {"max_cost_usd": limit, "cost_estimates": None if reported else {"paid": price}}
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [
                    {"id": f"t{index:02}", "inputs": {"operation": "paid"}} for index in range(calls + 3)]})
                if stop_after:
                    # The total read back from the events at the next run must be as exact as the running one.
                    eng.run("r", handler, 1, max_cost_usd=cents * stop_after / 100,
                            cost_estimates=options["cost_estimates"])
                eng.run("r", handler, 1, **options)
                eng.run("r", handler, 1, **options)
                self.assertEqual(len(started), calls, (price, limit, stop_after, reported))
                reached = [event["details"] for event in eng.events("r") if event["event"] == "BUDGET_REACHED"]
                self.assertEqual(reached[-1], {"cost_usd": limit, "max_cost_usd": limit})

        for cents, calls in ((70, 3), (10, 10), (10, 8)):
            with self.subTest(cents=cents, calls=calls):
                start_calls(cents, calls, 0, False)

        def body(rng):
            calls = rng.randint(1, 12)
            start_calls(rng.randint(1, 500), calls, rng.randint(0, calls - 1), rng.random() < 0.5)

        for_all(self, 80, body)

    def test_costs_too_large_to_add_up_count_as_the_largest_float(self):
        """v1.14.0: two reported costs that fit a float one by one but not together ended every later run, and with a
        budget already this one."""
        largest = sys.float_info.max

        def body(rng):
            names = [f"t{index}" for index in range(rng.randint(2, 5))]
            cost = {name: rng.choice((largest, 1.7e308, 1e308, 0.5)) for name in names}
            fails = {name: rng.random() < 0.5 for name in names}

            def handler(spec, inputs):
                if fails[spec["id"]]:
                    error = RuntimeError("billed failure")
                    error.cost_usd = cost[spec["id"]]
                    raise error
                return {"cost_usd": cost[spec["id"]]}

            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [{"id": name, "retry_safe": True} for name in names]})
                limit = rng.choice((None, 1, 1e308))
                for _ in range(2):
                    try:
                        nodes = eng.run("r", handler, rng.randint(1, 4), max_cost_usd=limit)["nodes"]
                    except (OverflowError, ValueError) as error:
                        self.fail(f"the run ended with {error!r}")
                charged = sum(Fraction(cost[name]) for name in names if nodes[name]["attempt"])
                self.assertEqual(recorded_cost(eng, "r"), float(min(charged, Fraction(largest))))
                if limit is None:
                    self.assertTrue(all(node["attempt"] for node in nodes.values()))
                elif charged < limit:
                    self.assertTrue(all(node["attempt"] for node in nodes.values()), "stopped below the budget")

        for_all(self, 120, body)


class InterruptProperties(unittest.TestCase):
    """v1.13.1: a cancelled paid call with retry_on_interrupt false became FAILED, not UNCERTAIN."""

    def test_cancelled_attempts_follow_retry_safe_and_retry_on_interrupt(self):
        def body(rng):
            retry_safe = rng.random() < 0.6
            node = {"id": "call", "inputs": {"operation": "paid"}, "retry_safe": retry_safe}
            choice = rng.choice((None, True, False))
            if choice is not None:
                node["retry_on_interrupt"] = choice
            rejected = rng.random() < 0.25
            message = random_text(rng, MIXED, 1, 20)
            estimate = rng.choice((None, 0.4))

            def handler(spec, inputs, cancel_event=None):
                cancel_event.set()
                if rejected:
                    raise bjm_engine.InputRejected(message)
                raise RuntimeError("cancelled")

            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [node]})
                eng.run("r", handler, cancel_event=threading.Event(),
                        cost_estimates=None if estimate is None else {"paid": estimate})
                result = eng.status("r")["nodes"]["call"]
                if rejected:
                    want = "REJECTED"
                elif retry_safe and choice is not False:
                    want = "FAILED"
                else:
                    want = "UNCERTAIN"
                self.assertEqual(result["status"], want)
                outcome = [e for e in eng.events("r") if e["event"] == want][-1]
                if rejected:
                    # v1.8.1: the reason is kept, and no estimate is charged for a promise of no effect.
                    self.assertEqual(result["error"], f"InputRejected: {message}")
                    self.assertNotIn("cost_usd", outcome["details"])
                elif estimate is not None:
                    self.assertEqual(outcome["details"]["cost_usd"], estimate)

        for_all(self, 150, body)

    def test_an_interrupt_during_dispatch_touches_only_the_task_being_handed_over(self):
        """Found in review before v1.14.0: the linear-time scheduler marked every task picked in a pass as
        started before it handed over the first, so one Ctrl-C, or a pool that could not start a thread, left
        as many UNCERTAIN nodes as there are workers although their handlers never ran."""
        def body(rng):
            graph = random_dag(rng, 1, 8, kinds=("task", "task", "approval"))
            specs = {node["id"]: node for node in graph["nodes"]}
            for node in graph["nodes"]:
                node["retry_safe"] = node["kind"] == "task" and rng.random() < 0.5
            cut_at, workers = rng.randint(1, 6), rng.randint(1, 6)
            error = rng.choice((KeyboardInterrupt, RuntimeError))
            launched, ran = [], []

            class InterruptedPool(bjm_engine.ThreadPoolExecutor):
                def submit(self, fn, spec, inputs, **kwargs):
                    launched.append(spec["id"])
                    if len(launched) == cut_at:
                        raise error("cut off")
                    return super().submit(fn, spec, inputs, **kwargs)

            def handler(spec, inputs):
                ran.append(spec["id"])
                return {"ok": True}

            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", graph)
                with patch.object(bjm_engine, "ThreadPoolExecutor", InterruptedPool):
                    try:
                        eng.run("r", handler, workers=workers)
                    except error:
                        pass
                    else:
                        self.assertLess(len(launched), cut_at)
                        return
                state, _ = check_state_invariants(self, eng, "r")
                for name, node in state["nodes"].items():
                    if name in launched and error is RuntimeError:
                        # Not settled on the way out: the next run recovers what was started.
                        self.assertIn((node["status"], node["attempt"]), (("RUNNING", 1), ("SUCCEEDED", 1)))
                        continue
                    if name == launched[-1]:
                        want = ("PENDING" if specs[name]["retry_safe"] else "UNCERTAIN", 1)
                    elif name in ran:
                        want = ("SUCCEEDED", 1)
                    elif specs[name]["kind"] == "approval" and node["status"] == "AWAITING_APPROVAL":
                        continue
                    else:
                        want = ("PENDING", 0)
                    self.assertEqual((node["status"], node["attempt"]), want, name)

        for_all(self, 200, body)


class RetryProperties(unittest.TestCase):
    """v1.8.1: retry refused retry-safe nodes left UNCERTAIN by an interruption."""

    def test_retry_accepts_exactly_failed_or_uncertain_retry_safe_nodes(self):
        statuses = ("PENDING", "RUNNING", "SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED")

        def body(rng):
            status, retry_safe = rng.choice(statuses), rng.random() < 0.5
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [{"id": "a", "retry_safe": retry_safe}]})
                ws.set_status("r", "a", status)
                if status in ("FAILED", "UNCERTAIN") and retry_safe:
                    self.assertEqual(eng.retry("r", "a")["nodes"]["a"]["status"], "PENDING")
                else:
                    with self.assertRaises(ValueError):
                        eng.retry("r", "a")
                    self.assertEqual(eng.status("r")["nodes"]["a"]["status"], status)

        for_all(self, 60, body)


class EventPagingProperties(unittest.TestCase):
    """v1.12.1: cursors past 2^63-1 raised OverflowError instead of a usage error."""

    def test_pages_of_any_size_reassemble_the_log_of_one_run(self):
        def body(rng):
            with Workspace() as ws:
                eng = ws.engine()
                for run_id in ("a", "b"):
                    eng.init(run_id, random_dag(rng, 1, 5))
                for _ in range(rng.randint(1, 4)):
                    eng.run(rng.choice("ab"), echo, rng.randint(1, 3))
                run_id = rng.choice("ab")
                full = eng.events(run_id)
                limit, cursor, pages = rng.randint(1, 6), 0, []
                while True:
                    page = eng.events(run_id, after=cursor, limit=limit)
                    self.assertLessEqual(len(page), limit)
                    if not page:
                        break
                    pages.extend(page)
                    cursor = page[-1]["id"]
                self.assertEqual(pages, full)
                start = rng.choice([0] + [event["id"] for event in full])
                self.assertEqual(eng.events(run_id, after=start), [e for e in full if e["id"] > start])

        for_all(self, 40, body)

    def test_out_of_range_cursors_are_value_errors(self):
        bad = (-1, -(2 ** 70), 2 ** 63, 2 ** 64 + 5, True, False, 1.0, "3", None)

        def body(rng):
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [{"id": "a"}]})
                value = rng.choice(bad)
                if value is not None:
                    with self.assertRaises(ValueError):
                        eng.events("r", after=value)
                    with self.assertRaises(ValueError):
                        eng.events("r", after=0, limit=value if value != 2 ** 63 else 0)
                with self.assertRaises(ValueError):
                    eng.events("r", limit=rng.randint(1, 10))

        for_all(self, 30, body)


class InitOnlyProperties(unittest.TestCase):
    """v1.12.1: commands other than init wrote a schema and a lock file into an empty file."""

    def test_uninitialized_files_stay_byte_for_byte_unchanged(self):
        import sqlite3
        from contextlib import closing

        def body(rng):
            with Workspace() as ws:
                kind = rng.choice(("empty", "foreign"))
                if kind == "empty":
                    ws.path.write_bytes(b"")
                else:
                    with closing(sqlite3.connect(ws.path)) as db, db:
                        db.execute(f"CREATE TABLE t{rng.randint(0, 99)} (x)")
                before = ws.path.read_bytes()
                with self.assertRaises(ValueError):
                    ws.engine(initialize=False)
                self.assertEqual(ws.path.read_bytes(), before)
                self.assertFalse(ws.path.with_name(ws.path.name + ".lock").exists())

        for_all(self, 20, body)


class WorkerLimitProperties(unittest.TestCase):
    """v1.10 / v1.10.1: per-operation caps, and caps given as a non-mapping, broke silently."""

    def test_concurrency_never_exceeds_the_pool_or_any_operation_cap(self):
        operations = ("a", "b", "c", None)

        def body(rng):
            count = rng.randint(2, 9)
            nodes = []
            for index in range(count):
                inputs = {"index": index}
                operation = rng.choice(operations)
                if operation is not None:
                    inputs["operation"] = operation
                nodes.append({"id": f"t{index}", "inputs": inputs})
            workers = rng.randint(1, 4)
            limits = {name: rng.randint(1, 3) for name in ("a", "b", "c") if rng.random() < 0.6}
            lock, running, peaks = threading.Lock(), {}, {}

            def handler(spec, inputs):
                operation = spec["inputs"].get("operation")
                with lock:
                    for key in ("*", operation):
                        running[key] = running.get(key, 0) + 1
                        peaks[key] = max(peaks.get(key, 0), running[key])
                time.sleep(0.003)
                with lock:
                    for key in ("*", operation):
                        running[key] -= 1
                return {"ok": True}

            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": nodes})
                state = eng.run("r", handler, workers, worker_limits=limits)
                self.assertTrue(all(n["status"] == "SUCCEEDED" for n in state["nodes"].values()))
                self.assertLessEqual(peaks["*"], workers)
                for name, cap in limits.items():
                    self.assertLessEqual(peaks.get(name, 0), cap)
                # The same bound read from the event log, which records what the scheduler decided and
                # so does not depend on how long handlers happen to overlap.
                operation_of = {node["id"]: node["inputs"].get("operation") for node in nodes}
                in_flight = {}
                for event in eng.events("r"):
                    key = operation_of.get(event["node_id"])
                    if event["event"] == "STARTED":
                        in_flight["*"] = in_flight.get("*", 0) + 1
                        in_flight[key] = in_flight.get(key, 0) + 1
                        self.assertLessEqual(in_flight["*"], workers)
                        if key in limits:
                            self.assertLessEqual(in_flight[key], limits[key])
                    elif event["event"] in ("SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED"):
                        in_flight["*"] -= 1
                        in_flight[key] -= 1

        for_all(self, 80, body)

    def test_malformed_limits_are_refused_before_anything_runs(self):
        malformed = ([("a", 1)], "a", 3, [], (), "", 0, False,
                     {"a": 0}, {"a": -2}, {"a": True}, {"a": 1.5}, {"a": "2"}, {1: 1})

        def body(rng):
            started = []
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [{"id": "a", "inputs": {"operation": "a"}}]})
                with self.assertRaises(ValueError):
                    eng.run("r", lambda spec, inputs: started.append(1), 2, worker_limits=rng.choice(malformed))
                self.assertEqual(started, [])
                self.assertEqual(eng.status("r")["nodes"]["a"]["status"], "PENDING")

        for_all(self, 30, body)


class OutputEncodingProperties(unittest.TestCase):
    """v1.6 (recorded in v1.8.1): outputs that are not valid UTF-8 must never be saved as SUCCEEDED."""

    def test_only_storable_outputs_succeed(self):
        def body(rng):
            text = random_text(rng, MIXED + chr(0xD800) + chr(0xDFFF) + "\U0001F600", 0, 10)
            storable = not any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [{"id": "a", "retry_safe": rng.random() < 0.5}]})
                node = eng.run("r", lambda spec, inputs: {"text": text})["nodes"]["a"]
                if storable:
                    self.assertEqual(node["status"], "SUCCEEDED")
                    self.assertEqual(node["output"], {"text": text})
                else:
                    self.assertIn(node["status"], ("FAILED", "UNCERTAIN"))
                    self.assertIsNone(node["output"])

        for_all(self, 120, body)


class HandlerOutcomeProperties(unittest.TestCase):
    """v1.14.0: sys.exit() in a handler, an InputRejected message that is not valid UTF-8, a cost too large for a
    float, an error whose cost_usd cannot be read and a handler that took fields out of its node each ended the
    whole run and left every started node RUNNING; a handler that raised KeyboardInterrupt itself made the run
    spin for ever."""

    def test_whatever_a_handler_does_settles_its_own_node_and_the_run_goes_on(self):
        class Unreadable(bjm_engine.InputRejected):
            def __str__(self):
                raise RuntimeError("no text")

        class Unpriced(OSError):
            @property
            def cost_usd(self):
                return {}["usage"]

        # What a handler may do to the node and to the results it is given: they are its own copies.
        changes = (
            lambda node, results: None,
            lambda node, results: node.clear(),
            lambda node, results: node.pop("inputs"),
            lambda node, results: node["inputs"].pop("operation", None),
            lambda node, results: (node.update(retry_safe=not node["retry_safe"]),
                                   [result.clear() for result in results.values()], results.clear()),
        )

        def charged(error, cost):
            error.cost_usd = cost
            return error

        def body(rng):
            graph = random_dag(rng, 1, 7)
            message = random_text(rng, MIXED) + rng.choice(("", "\udcff.txt", "\ud800", "\x00"))
            huge = rng.choice((1, -1)) * 10 ** rng.randint(309, 4000)
            # What a handler can end with: the value it returns or the error it raises, and what is stored for it.
            endings = (
                ({"ok": True}, None),
                ({"cost_usd": huge}, None),
                (SystemExit(rng.choice((None, 0, 3, "stop"))), "SystemExit"),
                (KeyboardInterrupt(), "KeyboardInterrupt"),
                (GeneratorExit(), "GeneratorExit"),
                (charged(OSError("x"), huge), "OSError"),
                (Unpriced("x"), "Unpriced"),
                (bjm_engine.InputRejected(message),
                 "InputRejected: " + "".join(f"\\u{ord(c):04x}" if "\ud800" <= c <= "\udfff" else c for c in message)),
                (Unreadable(), "InputRejected"),
            )
            ending, change = {}, {}
            for node in graph["nodes"]:
                node["retry_safe"] = rng.random() < 0.5
                node["inputs"]["operation"] = "paid"
                ending[node["id"]] = rng.choice(endings + endings[:1] * 6)
                change[node["id"]] = rng.choice(changes)

            def handler(spec, inputs):
                value, _ = ending[spec["id"]]
                # What another node did to the results it was given does not show here.
                self.assertEqual(inputs, {dep: ending[dep][0] for dep in spec["deps"]})
                change[spec["id"]](spec, inputs)
                if isinstance(value, BaseException):
                    raise value
                return dict(value)

            def settle(*args):
                raise AssertionError("an error of the handler was taken for an interrupt of the run")

            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", graph)
                eng._settle_interrupted = settle
                for _ in range(2):  # the second run finds nothing left to start
                    try:
                        state = eng.run("r", handler, workers=rng.randint(1, 4), max_cost_usd=1,
                                        cost_estimates={"paid": 0.01}, worker_limits={"paid": rng.randint(1, 3)})
                    except BaseException as error:
                        self.fail(f"the run ended with {error!r}")
                specs = {node["id"]: node for node in graph["nodes"]}
                calls = 0
                for name, node in state["nodes"].items():
                    _, error = ending[name]
                    if any(state["nodes"][dep]["status"] != "SUCCEEDED" for dep in specs[name]["deps"]):
                        want = ("PENDING", 0, None)
                    elif error is None:
                        want = ("SUCCEEDED", 1, None)
                    elif error.startswith("InputRejected"):
                        want = ("REJECTED", 1, error)
                    else:
                        want = ("FAILED" if specs[name]["retry_safe"] else "UNCERTAIN", 1, error)
                    self.assertEqual((node["status"], node["attempt"], node["error"]), want, name)
                    calls += want[0] not in ("PENDING", "REJECTED")
                # None of these costs can be read, so every call that may have cost something counts as estimated.
                self.assertAlmostEqual(recorded_cost(eng, "r"), 0.01 * calls)
                # A node that is to be changed can be changed, and then runs.
                for name, node in state["nodes"].items():
                    if node["status"] in ("FAILED", "REJECTED"):
                        ending[name] = endings[0]
                        eng.edit("r", name, {"value": "changed"})
                        self.assertEqual(eng.run("r", handler)["nodes"][name]["status"], "SUCCEEDED")
                        break

        for_all(self, 200, body)


class NonStringOperationProperties(unittest.TestCase):
    """Counterexample found while writing these tests: an unhashable inputs.operation (a list or an
    object) crashed run() after the handler had started, leaving the node RUNNING for good, and made
    the init command print a Python traceback."""

    def test_any_json_operation_leaves_no_node_running(self):
        def body(rng):
            operation = rng.choice(([], ["x"], {}, {"k": 1}, 3, 2.5, True, None, "draft", "claude-review"))
            node = {"id": "a", "inputs": {"operation": operation, "text": "hi"}, "retry_safe": True}
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", {"version": "v", "nodes": [node]})
                estimates = rng.choice((None, {"paid": 0.1}))
                limits = rng.choice((None, {"paid": 1}))
                state = eng.run("r", echo, worker_limits=limits, cost_estimates=estimates)
                self.assertIn(state["nodes"]["a"]["status"], TERMINAL)
                # The command line's declaration check must answer with a usage error at most.
                try:
                    bjm_workflow.check_review_nodes([dict(node, kind="task", deps=[])], "fix it")
                except ValueError:
                    pass

        for_all(self, 60, body)

    def test_the_command_line_rejects_the_node_and_goes_on_after_an_edit(self):
        """init and run end normally, the node is REJECTED, and once its inputs are edited the run finishes."""
        for operation in (["x"], {"k": 1}):
            with self.subTest(operation=operation), Workspace() as ws:
                graph = ws.path.with_name("graph.json")
                graph.write_text(json.dumps({"version": "v", "nodes": [
                    {"id": "a", "inputs": {"operation": operation, "text": "hi"}}, {"id": "b", "deps": ["a"], "inputs": {"text": "hi"}}]}),
                    encoding="utf-8")

                def command(*arguments):
                    result = subprocess.run([sys.executable, "-B", str(RUNTIME_DIR / "workflow.py"), "--db", str(ws.path),
                                             "--run-id", "r", *arguments], capture_output=True, encoding="utf-8", timeout=60)
                    self.assertEqual((result.returncode, result.stderr), (0, ""), arguments)
                    return [node["status"] for node in json.loads(result.stdout)["nodes"].values()]

                self.assertEqual(command("init", str(graph)), ["PENDING", "PENDING"])
                self.assertEqual(command("run"), ["REJECTED", "PENDING"])
                command("edit", "a", json.dumps({"operation": "draft", "text": "hi"}))
                self.assertEqual(command("run"), ["SUCCEEDED", "SUCCEEDED"])


class TimeoutDispatchProperties(unittest.TestCase):
    """Found in review of the linear-time scheduler, before it was released: tasks picked in one pass were
    handed to the pool only after the pass ended, so a deadline that passed during the pass (for example while
    a slow approval was being prepared) still launched them after RUN_TIMEOUT had cancelled the run."""

    def run_recording_launches(self, eng, graph, approval_delay, timeout):
        launched_after_cancel, launched = [], []
        real_content = bjm_engine.Engine._approval_content

        def slow_content(spec, nodes):
            time.sleep(approval_delay)
            return real_content(spec, nodes)

        class RecordingPool(bjm_engine.ThreadPoolExecutor):
            def submit(self, fn, spec, inputs, **kwargs):
                cancel = kwargs.get("cancel_event")
                launched.append(spec["id"])
                if cancel is not None and cancel.is_set():
                    launched_after_cancel.append(spec["id"])
                return super().submit(fn, spec, inputs, **kwargs)

        def handler(spec, inputs, cancel_event=None):
            return {"ok": True}

        with patch.object(bjm_engine.Engine, "_approval_content", staticmethod(slow_content)), \
                patch.object(bjm_engine, "ThreadPoolExecutor", RecordingPool):
            eng.run("r", handler, workers=4, timeout_seconds=timeout)
        return launched, launched_after_cancel

    def test_task_approval_task_with_a_slow_approval(self):
        graph = {"version": "v", "nodes": [
            {"id": "first", "retry_safe": True},
            {"id": "gate", "kind": "approval"},
            {"id": "second", "retry_safe": True},
        ]}
        with Workspace() as ws:
            eng = ws.engine()
            eng.init("r", graph)
            # Half a second is ample for the first launch even on a stalled machine; the approval takes twice that.
            launched, late = self.run_recording_launches(eng, graph, 1.0, 0.5)
            self.assertEqual(late, [])
            self.assertEqual(launched, ["first"])
            state, events = check_state_invariants(self, eng, "r")
            self.assertEqual(state["nodes"]["second"]["status"], "PENDING")
            self.assertEqual(state["nodes"]["second"]["attempt"], 0)
            self.assertNotIn("second", [e["node_id"] for e in events if e["event"] == "STARTED"])

    def test_no_handler_is_launched_once_the_run_has_timed_out(self):
        def body(rng):
            graph = random_dag(rng, 2, 8, kinds=("task", "task", "approval"))
            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", graph)
                launched, late = self.run_recording_launches(
                    eng, graph, rng.choice((0, 0.005, 0.02)), rng.choice((0.001, 0.01, 0.03)))
                self.assertEqual(late, [])
                state, events = check_state_invariants(self, eng, "r")
                started = [e["node_id"] for e in events if e["event"] == "STARTED"]
                # Every STARTED mark belongs to a handler that was launched, and none follows RUN_TIMEOUT.
                self.assertEqual(sorted(started), sorted(launched))
                names = [e["event"] for e in events]
                if "RUN_TIMEOUT" in names:
                    self.assertNotIn("STARTED", names[names.index("RUN_TIMEOUT"):])
                self.assertNotIn("RUNNING", [n["status"] for n in state["nodes"].values()])
                # A node picked and then put back runs normally on the next run.
                state = eng.run("r", echo, 2)
                for name, node in state["nodes"].items():
                    self.assertIn(node["status"], TERMINAL + ("AWAITING_APPROVAL", "PENDING"), name)
                check_state_invariants(self, eng, "r")

        for_all(self, 60, body)


    def test_no_task_starts_late_wherever_the_deadline_falls(self):
        """A clock that moves only while the engine works on a node: the deadline also falls between picking a
        task and starting it, which real time hits only by chance. The task then stays PENDING, untouched."""
        def body(rng):
            graph = random_dag(rng, 2, 8, kinds=("task", "task", "approval"))
            for node in graph["nodes"]:
                node["inputs"]["operation"] = rng.choice(("a", "b"))
            timeout, late, launched = rng.uniform(0.5, 8), [], []

            class Clock:
                now = 0.0

                def monotonic(self):
                    return self.now

            clock = Clock()
            real_fingerprint = bjm_engine.Engine._fingerprint

            def slow_fingerprint(*args):
                clock.now += rng.choice((0, 0, 0.5, 2))
                return real_fingerprint(*args)

            class RecordingPool(bjm_engine.ThreadPoolExecutor):
                def submit(self, fn, spec, inputs, **kwargs):
                    launched.append(spec["id"])
                    if clock.now >= timeout:
                        late.append(spec["id"])
                    return super().submit(fn, spec, inputs, **kwargs)

            with Workspace() as ws:
                eng = ws.engine()
                eng.init("r", graph)
                with patch.object(bjm_engine, "time", clock), \
                        patch.object(bjm_engine.Engine, "_fingerprint", staticmethod(slow_fingerprint)), \
                        patch.object(bjm_engine, "ThreadPoolExecutor", RecordingPool):
                    eng.run("r", echo, workers=rng.randint(1, 4), worker_limits=rng.choice((None, {"a": 1})),
                            timeout_seconds=timeout)
                self.assertEqual(late, [])
                state, events = check_state_invariants(self, eng, "r")
                names = [event["event"] for event in events]
                self.assertEqual([event["node_id"] for event in events if event["event"] == "STARTED"], launched)
                if "RUN_TIMEOUT" in names:
                    self.assertNotIn("STARTED", names[names.index("RUN_TIMEOUT"):])
                for name, node in state["nodes"].items():
                    if name not in launched and node["status"] == "PENDING":
                        self.assertEqual(node["attempt"], 0, name)

        for_all(self, 200, body)


class ReviewerCallProperties(unittest.TestCase):
    """v1.13.1: a two-argument runner that also took cancel_event was called with three arguments."""

    def test_every_supported_runner_signature_receives_the_right_arguments(self):
        cancel_styles = ("none", "default", "keyword-only", "var-keyword")

        def body(rng):
            takes_executable = rng.random() < 0.5
            style = rng.choice(cancel_styles)
            names = rng.sample(["node", "spec", "n", "payload", "deps", "inputs", "d", "exe", "program"], 3)
            params = ([names[2]] if takes_executable else []) + names[:2]
            if style == "default":
                params.append("cancel_event=None")
            elif style == "keyword-only":
                params.extend(["*", "cancel_event=None"])
            elif style == "var-keyword":
                params.append("**options")
            source = f"def runner({', '.join(params)}):\n    return locals()\n"
            namespace = {}
            exec(source, namespace)
            runner = namespace["runner"]
            node, deps, event, executable = {"id": "x"}, {"d": {}}, threading.Event(), object()
            seen = bjm_workflow._invoke_reviewer(runner, executable, node, deps, event)
            values = list(seen.values())
            if takes_executable:
                self.assertIs(seen[names[2]], executable)
            self.assertIs(seen[names[0]], node)
            self.assertIs(seen[names[1]], deps)
            if style in ("default", "keyword-only"):
                self.assertIs(seen["cancel_event"], event)
            elif style == "var-keyword":
                self.assertIs(seen["options"]["cancel_event"], event)
            self.assertEqual(len(values), len(inspect.signature(runner).parameters))

        for_all(self, 200, body)


class SubprocessEncodingProperties(unittest.TestCase):
    """v1.13.1: text that could not be encoded was encoded after the child started, which then hung."""

    def test_unencodable_input_never_starts_a_process(self):
        def body(rng):
            text = random_text(rng, MIXED, 0, 6) + chr(rng.choice((0xD800, 0xDBFF, 0xDC00, 0xDFFF))) + random_text(rng, MIXED)
            with patch.object(reviewers.subprocess, "Popen") as popen:
                with self.assertRaises(UnicodeEncodeError):
                    reviewers.run_subprocess_cancellable(["reviewer"], input_text=text, timeout=1)
                popen.assert_not_called()

        for_all(self, 100, body)


class GroundingProperties(unittest.TestCase):
    """v1.8.1: punctuation-only quotations passed the grounding check."""

    def test_a_quote_is_grounded_iff_it_is_a_substring_with_a_letter_or_digit(self):
        import unicodedata

        def body(rng):
            candidate = random_text(rng, MIXED, 1, 40)
            if rng.random() < 0.7:
                start = rng.randint(0, len(candidate))
                quote = candidate[start:start + rng.randint(0, 8)]
            else:
                quote = random_text(rng, MIXED, 0, 6)
            has_text = any(unicodedata.category(ch)[0] in "LN" for ch in quote)
            expected = bool(quote) and quote in candidate and has_text
            self.assertEqual(reviewers.grounded(quote, candidate), expected)
            finding = {"quote": quote, "issue": "issue", "suggestion": "fix"}
            if expected:
                self.assertEqual(reviewers.validate_findings([finding], candidate), [finding])
            else:
                with self.assertRaises(reviewers.ReviewReportError):
                    reviewers.validate_findings([finding], candidate)
            # The Claude adapter applies the same rule to its structured output.
            envelope = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                                   "session_id": "s", "structured_output": {"findings": [finding]}})
            if expected and quote.strip():
                self.assertEqual(claude_review._parse_report_with_metrics(envelope, candidate)[1], [finding])
            else:
                with self.assertRaises(claude_review.ClaudeReportError):
                    claude_review._parse_report_with_metrics(envelope, candidate)

        for_all(self, 600, body)


class CrossModelProperties(unittest.TestCase):
    """v1.13.1: two review nodes in one graph were called cross-model without any check."""

    CLAUDE = ("sonnet", "opus", "haiku", "fable", "claude-sonnet-4-5", "claude-opus-5-5[1m]",
              "us.anthropic.claude-sonnet", "Claude-Haiku")

    def test_two_claude_names_are_always_the_same_family(self):
        def body(rng):
            author = rng.choice(self.CLAUDE)
            reviewer = rng.choice(self.CLAUDE)
            if rng.random() < 0.5:
                reviewer = reviewer.upper()
            problem = reviewers.cross_model_problem({"cross_model_against": author}, reviewer)
            self.assertIsNotNone(problem)

        for_all(self, 200, body)

    def test_the_check_refuses_exactly_matching_name_stems(self):
        pool = self.CLAUDE + ("gpt-5.4", "gpt-4o", "o3-mini", "gemini-2.5-pro", "openai/gpt-5", "llama-4")

        def body(rng):
            author, reviewer = rng.choice(pool), rng.choice(pool)
            same = reviewers._model_name_stem(author) == reviewers._model_name_stem(reviewer)
            problem = reviewers.cross_model_problem({"cross_model_against": author}, reviewer)
            self.assertEqual(problem is not None, same)
            # With no reviewer model to compare, a declaration is always refused.
            self.assertIsNotNone(reviewers.cross_model_problem({"cross_model_against": author}, None))

        for_all(self, 300, body)


if __name__ == "__main__":
    unittest.main()
