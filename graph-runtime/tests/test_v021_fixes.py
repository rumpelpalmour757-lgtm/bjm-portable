"""Tests for the v0.2.1 fixes: spend accounting, interrupts, Codex isolation, runner calls, cross-model checks."""

from contextlib import closing
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


RUNTIME_DIR = Path(__file__).resolve().parents[1]
if str(RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(RUNTIME_DIR))

import claude_review  # noqa: E402
import engine as bjm_engine  # noqa: E402
import reviewers  # noqa: E402
import workflow as bjm_workflow  # noqa: E402


WORKFLOW_PY = RUNTIME_DIR / "workflow.py"
CROSS_MODEL_EXAMPLE = RUNTIME_DIR / "examples" / "cross_model_review.json"
CANDIDATE = "第一章：巡查员将钥匙留在前台值班柜。"

MOCK_CODEX = """
import json, os, pathlib, sys
args = sys.argv[1:]
log = os.environ.get("BJM_TEST_CODEX_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"cwd": os.getcwd(), "listing": sorted(os.listdir("."))}) + "\\n")
sys.stdin.buffer.read()
out = args[args.index("--output-last-message") + 1]
pathlib.Path(out).write_text(json.dumps({"findings": []}), encoding="utf-8")
"""

MOCK_CLAUDE = """
import json, sys
mode = sys.argv[1]
candidate = json.loads(sys.stdin.buffer.read().decode("utf-8"))["candidate"]
quote = candidate[:6] if mode == "ok" else "NOT_IN_DRAFT"
payload = {
    "type": "result", "subtype": "success", "is_error": False, "session_id": "s-1",
    "structured_output": {"findings": [{"quote": quote, "issue": "i", "suggestion": "s"}]},
    "modelUsage": {} if mode == "no-models" else {"claude-sonnet-4-6": {"inputTokens": 1}},
    "total_cost_usd": 0.3,
}
if mode == "no-models":
    payload["structured_output"] = {"findings": []}
sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
sys.exit(1 if mode == "exit" else 0)
"""


class Billed(RuntimeError):
    """A call that failed after the provider charged for it."""

    def __init__(self, cost):
        super().__init__("billed and failed")
        self.cost_usd = cost


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)

    def engine(self, run_id, nodes, name="graph.db"):
        engine = bjm_engine.Engine(self.workspace / name)
        engine.init(run_id, {"version": "t", "nodes": nodes})
        return engine

    def script(self, name, text):
        path = self.workspace / name
        path.write_text(text.lstrip(), encoding="utf-8")
        return path

    @staticmethod
    def events(engine, run_id, name):
        return [event for event in engine.events(run_id) if event["event"] == name]


class SpendAccountingTests(WorkspaceCase):
    def test_edit_does_not_forget_what_a_review_already_cost(self):
        engine = self.engine("r", [
            {"id": "draft", "deps": [], "inputs": {"text": "a"}, "retry_safe": True},
            {"id": "review-1", "deps": ["draft"], "inputs": {"paid": True}, "retry_safe": True},
            {"id": "review-2", "deps": ["draft"], "inputs": {"paid": True}, "retry_safe": True},
        ])
        paid = []

        def handler(node, deps):
            if node["inputs"].get("paid"):
                paid.append(node["id"])
                return {"ok": True, "cost_usd": 1.0}
            return {"text": node["inputs"]["text"]}

        engine.run("r", handler, workers=1, max_cost_usd=1.0)
        self.assertEqual(len(paid), 1)
        engine.edit("r", "draft", {"text": "b"})
        after = engine.run("r", handler, workers=1, max_cost_usd=1.0)
        self.assertEqual(len(paid), 1)
        self.assertEqual({node["status"] for node in after["nodes"].values()}, {"PENDING"})
        reached = self.events(engine, "r", "BUDGET_REACHED")
        self.assertEqual([event["details"]["cost_usd"] for event in reached], [1.0, 1.0])

        engine.run("r", handler, workers=1, max_cost_usd=2.0)
        self.assertEqual(len(paid), 2)
        self.assertEqual(self.events(engine, "r", "BUDGET_REACHED")[-1]["details"]["cost_usd"], 2.0)

    def test_failed_paid_attempts_count_toward_a_small_budget(self):
        engine = self.engine("r", [{"id": "review", "deps": [], "inputs": {}, "retry_safe": True}])
        attempts = []

        def handler(node, deps):
            attempts.append(node["id"])
            raise Billed(0.5)

        for _ in range(4):
            status = engine.run("r", handler, workers=1, max_cost_usd=0.01)
            if status["nodes"]["review"]["status"] == "FAILED":
                engine.retry("r", "review")
        self.assertEqual(len(attempts), 1)
        failed = self.events(engine, "r", "FAILED")
        self.assertEqual(failed[0]["details"]["cost_usd"], 0.5)
        self.assertEqual(failed[0]["details"]["cost_source"], "reported")
        reached = self.events(engine, "r", "BUDGET_REACHED")
        self.assertEqual(len(reached), 3)
        self.assertEqual(reached[0]["details"], {"cost_usd": 0.5, "max_cost_usd": 0.01})

    def test_estimate_is_charged_for_attempts_that_report_no_cost(self):
        engine = self.engine("r", [
            {"id": "silent", "deps": [], "inputs": {"operation": "silent-op"}, "retry_safe": True},
            {"id": "next", "deps": ["silent"], "inputs": {"operation": "silent-op"}, "retry_safe": True},
        ])
        calls = []

        def handler(node, deps):
            calls.append(node["id"])
            if len(calls) == 1:
                raise TimeoutError("no report")
            return {"ok": True}

        engine.run("r", handler, workers=1, max_cost_usd=0.5, cost_estimates={"silent-op": 0.2})
        engine.retry("r", "silent")
        engine.run("r", handler, workers=1, max_cost_usd=0.5, cost_estimates={"silent-op": 0.2})
        # Two attempts of "silent" are charged 0.2 each; "next" runs once and reaches the cap.
        self.assertEqual(calls, ["silent", "silent", "next"])
        details = [event["details"] for event in engine.events("r") if "cost_usd" in event["details"]
                   and event["event"] != "BUDGET_REACHED"]
        self.assertEqual([item["cost_source"] for item in details], ["estimate"] * 3)
        engine.edit("r", "silent", {"operation": "silent-op", "note": "again"})
        engine.run("r", handler, workers=1, max_cost_usd=0.5, cost_estimates={"silent-op": 0.2})
        self.assertEqual(len(calls), 3)
        self.assertAlmostEqual(self.events(engine, "r", "BUDGET_REACHED")[-1]["details"]["cost_usd"], 0.6)

    def test_input_rejected_is_not_charged_an_estimate(self):
        engine = self.engine("r", [{"id": "n", "deps": [], "inputs": {"operation": "op"}}])

        def handler(node, deps):
            raise bjm_engine.InputRejected("fix the input")

        engine.run("r", handler, workers=1, max_cost_usd=1.0, cost_estimates={"op": 0.4})
        self.assertNotIn("cost_usd", self.events(engine, "r", "REJECTED")[0]["details"])

    def test_interrupted_attempt_is_charged_the_estimate_on_recovery(self):
        engine = self.engine("r", [
            {"id": "paid", "deps": [], "inputs": {"operation": "op"}, "retry_safe": True, "retry_on_interrupt": False},
            {"id": "other", "deps": [], "inputs": {"operation": "op"}, "retry_safe": True},
        ])
        with closing(sqlite3.connect(engine.db_path)) as db, db:
            db.execute("UPDATE nodes SET status = 'RUNNING', attempt = 1 WHERE id = 'paid'")
        calls = []
        status = engine.run("r", lambda node, deps: calls.append(node["id"]) or {"ok": True}, workers=1,
                            max_cost_usd=0.3, cost_estimates={"op": 0.3})
        self.assertEqual(status["nodes"]["paid"]["status"], "UNCERTAIN")
        self.assertEqual(calls, [])
        self.assertEqual(self.events(engine, "r", "UNCERTAIN")[0]["details"]["cost_source"], "estimate")
        self.assertEqual(len(self.events(engine, "r", "BUDGET_REACHED")), 1)

    def test_cost_stored_only_in_an_older_database_output_still_counts(self):
        engine = self.engine("r", [
            {"id": "one", "deps": [], "inputs": {}},
            {"id": "two", "deps": ["one"], "inputs": {}},
        ])
        with closing(sqlite3.connect(engine.db_path)) as db, db:
            db.execute("UPDATE nodes SET status = 'SUCCEEDED', attempt = 1, output = ? WHERE id = 'one'",
                       (json.dumps({"cost_usd": 0.7}),))
            db.execute("INSERT INTO events(run_id,node_id,event,details,at) VALUES ('r','one','SUCCEEDED',?,?)",
                       (json.dumps({"attempt": 1}), "2026-12-01T00:00:00+00:00"))
        status = engine.run("r", lambda node, deps: {"ok": True}, workers=1, max_cost_usd=0.5)
        self.assertEqual(status["nodes"]["two"]["status"], "PENDING")
        self.assertEqual(self.events(engine, "r", "BUDGET_REACHED")[0]["details"]["cost_usd"], 0.7)

    def test_editing_an_older_database_keeps_the_cost_held_only_in_the_output(self):
        engine = self.engine("r", [
            {"id": "one", "deps": [], "inputs": {"text": "a"}, "retry_safe": True},
            {"id": "two", "deps": ["one"], "inputs": {}, "retry_safe": True},
        ])
        with closing(sqlite3.connect(engine.db_path)) as db, db:
            db.execute("UPDATE nodes SET status = 'SUCCEEDED', attempt = 1, output = ? WHERE id = 'one'",
                       (json.dumps({"cost_usd": 0.6}),))
            db.execute("INSERT INTO events(run_id,node_id,event,details,at) VALUES ('r','one','SUCCEEDED',?,?)",
                       (json.dumps({"attempt": 1}), "2026-12-01T00:00:00+00:00"))
        engine.edit("r", "one", {"text": "b"})
        invalidated = self.events(engine, "r", "INVALIDATED")
        self.assertEqual([event["details"].get("cost_usd") for event in invalidated], [0.6, None])
        calls = []
        status = engine.run("r", lambda node, deps: calls.append(node["id"]), workers=1, max_cost_usd=0.5)
        self.assertEqual(calls, [])
        self.assertEqual(status["nodes"]["one"]["status"], "PENDING")
        self.assertEqual(self.events(engine, "r", "BUDGET_REACHED")[0]["details"]["cost_usd"], 0.6)

    def test_invalid_cost_estimates_are_refused(self):
        engine = self.engine("r", [{"id": "n", "deps": [], "inputs": {}}])
        for bad in ({"op": 0}, {"op": "1"}, {"op": float("nan")}, [("op", 1.0)], {1: 1.0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                engine.run("r", lambda node, deps: {}, cost_estimates=bad)
        self.assertEqual(engine.status("r")["nodes"]["n"]["status"], "PENDING")

    def test_claude_adapter_reports_the_cost_of_a_refused_report(self):
        mock = self.script("mock_claude.py", MOCK_CLAUDE)
        node = {"id": "c", "kind": "task", "deps": ["d"],
                "inputs": {"operation": "claude-review", "model": "sonnet", "focus": "f"}}
        for mode, error in (("ungrounded", claude_review.ClaudeReportError), ("exit", claude_review.ClaudeProcessError)):
            with self.subTest(mode=mode):
                with self.assertRaises(error) as caught:
                    claude_review.review([sys.executable, str(mock), mode], node, {"d": {"text": CANDIDATE}})
                self.assertEqual(caught.exception.cost_usd, 0.3)

    def test_codex_nodes_need_an_estimate_before_a_budget_can_apply(self):
        mock = self.script("mock_codex.py", MOCK_CODEX)
        engine = bjm_engine.Engine(self.workspace / "codex.db")
        review = {"operation": "codex-review", "focus": "f"}
        graph = {"version": "t", "nodes": [
            {"id": "draft", "deps": [], "inputs": {"text": CANDIDATE}},
            {"id": "codex-1", "deps": ["draft"], "inputs": review, "retry_safe": True},
            {"id": "codex-2", "deps": ["draft"], "inputs": review, "retry_safe": True},
            {"id": "codex-3", "deps": ["draft"], "inputs": review, "retry_safe": True},
        ]}
        engine.init("r", graph, check=lambda nodes: bjm_workflow.check_review_nodes(nodes, "fix"))
        parser = bjm_workflow.parser_for_cli()
        base = ["--db", str(engine.db_path), "--run-id", "r", "run", "--codex", "--workers", "1"]
        command = [sys.executable, str(mock)]

        with self.assertRaisesRegex(ValueError, "cannot limit Codex review nodes"):
            bjm_workflow.run_tasks(engine, parser.parse_args([*base, "--max-cost-usd", "0.000001"]),
                                   codex_command=command)
        self.assertEqual(self.events(engine, "r", "STARTED"), [])

        bjm_workflow.run_tasks(
            engine, parser.parse_args([*base, "--max-cost-usd", "0.5", "--call-cost-estimate-usd", "0.25"]),
            codex_command=command)
        states = sorted(node["status"] for name, node in engine.status("r")["nodes"].items() if name != "draft")
        self.assertEqual(states, ["PENDING", "SUCCEEDED", "SUCCEEDED"])
        self.assertEqual(self.events(engine, "r", "BUDGET_REACHED")[0]["details"]["cost_usd"], 0.5)

    def test_cost_estimate_flag_is_checked_before_the_database_is_opened(self):
        db_path = self.workspace / "empty.db"
        db_path.touch()
        for cli_args, needle in (
            (("--call-cost-estimate-usd", "0.1"), "--call-cost-estimate-usd requires --max-cost-usd"),
            (("--max-cost-usd", "1", "--call-cost-estimate-usd", "0"), "--call-cost-estimate-usd must be a positive"),
            (("--max-cost-usd", "1", "--call-cost-estimate-usd", "inf"), "--call-cost-estimate-usd must be a positive"),
        ):
            with self.subTest(args=cli_args):
                result = subprocess.run(
                    [sys.executable, "-B", str(WORKFLOW_PY), "--db", str(db_path), "--run-id", "r", "run", *cli_args],
                    cwd=self.workspace, capture_output=True, text=True, encoding="utf-8", timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertIn(needle, result.stderr)
                self.assertEqual(db_path.read_bytes(), b"")


class InterruptTests(WorkspaceCase):
    def interrupt_once(self, started):
        real_wait = bjm_engine.wait
        calls = []

        def wait_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                self.assertTrue(started.wait(5))
                raise KeyboardInterrupt()
            if len(calls) == 2:
                # A wait that times out with nothing finished yet, as when a handler outlives the interrupt.
                return set(), set(args[0])
            return real_wait(*args, **kwargs)

        return patch.object(bjm_engine, "wait", side_effect=wait_once)

    def test_work_that_finishes_after_an_interrupt_is_kept(self):
        engine = self.engine("r", [
            {"id": "external", "deps": [], "inputs": {}},
            {"id": "repeatable", "deps": [], "inputs": {}, "retry_safe": True},
            {"id": "later", "deps": ["external"], "inputs": {}},
        ])
        started = threading.Event()
        calls = []

        def ignores_cancel(node, deps):
            calls.append(node["id"])
            started.set()
            time.sleep(0.4)
            return {"done": node["id"]}

        with self.interrupt_once(started), self.assertRaises(KeyboardInterrupt):
            engine.run("r", ignores_cancel, workers=2)
        nodes = engine.status("r")["nodes"]
        self.assertEqual(nodes["external"]["status"], "SUCCEEDED")
        self.assertEqual(nodes["external"]["output"], {"done": "external"})
        self.assertEqual(nodes["repeatable"]["status"], "SUCCEEDED")
        self.assertEqual(nodes["later"]["status"], "PENDING")
        names = [event["event"] for event in engine.events("r")]
        self.assertEqual(names[-1], "RUN_INTERRUPTED")
        self.assertEqual(names.count("SUCCEEDED"), 2)

        engine.run("r", ignores_cancel, workers=2)
        self.assertEqual(sorted(calls), ["external", "later", "repeatable"])

    def test_cancelled_call_with_retry_on_interrupt_false_is_uncertain(self):
        nodes = [
            {"id": "draft", "deps": [], "inputs": {"text": "a"}, "retry_safe": True},
            {"id": "paid", "deps": ["draft"], "inputs": {}, "retry_safe": True, "retry_on_interrupt": False},
            {"id": "plain", "deps": ["draft"], "inputs": {}, "retry_safe": True},
        ]
        started = threading.Event()

        def handler(node, deps, cancel_event=None):
            if node["id"] == "draft":
                return {"text": "a"}
            started.set()
            cancel_event.wait(10)
            raise reviewers.ReviewCancelled("cancelled")

        for label in ("interrupt", "timeout"):
            with self.subTest(label=label):
                started.clear()
                engine = self.engine("r", nodes, name=f"{label}.db")
                if label == "interrupt":
                    with self.interrupt_draft_then(started), self.assertRaises(KeyboardInterrupt):
                        engine.run("r", handler, workers=2)
                else:
                    engine.run("r", handler, workers=2, timeout_seconds=0.4)
                status = engine.status("r")["nodes"]
                self.assertEqual(status["paid"]["status"], "UNCERTAIN")
                self.assertEqual(status["paid"]["error"], "ReviewCancelled")
                self.assertEqual(status["plain"]["status"], "FAILED")
                with self.assertRaisesRegex(ValueError, "uncertain external work"):
                    engine.edit("r", "draft", {"text": "b"})
                engine.retry("r", "paid")
                self.assertEqual(engine.status("r")["nodes"]["paid"]["status"], "PENDING")

    def interrupt_draft_then(self, started):
        """Raise KeyboardInterrupt in the scheduler once a review handler is waiting."""
        real_wait = bjm_engine.wait
        fired = []

        def wait_until_started(*args, **kwargs):
            if not fired and started.is_set():
                fired.append(1)
                raise KeyboardInterrupt()
            return real_wait(*args, **kwargs)

        return patch.object(bjm_engine, "wait", side_effect=wait_until_started)

    def test_interrupt_while_a_task_is_being_dispatched_leaves_no_running_node(self):
        engine = self.engine("r", [
            {"id": "external", "deps": [], "inputs": {}},
            {"id": "repeatable", "deps": [], "inputs": {}, "retry_safe": True},
        ])
        calls = []

        def handler(node, deps):
            calls.append(node["id"])
            return {"done": node["id"]}

        # Each run is cut off after STARTED is committed and before the handler reaches the pool.
        for expected in ({"external": "UNCERTAIN", "repeatable": "PENDING"},
                         {"external": "UNCERTAIN", "repeatable": "PENDING"}):
            with patch.object(bjm_engine.ThreadPoolExecutor, "submit", side_effect=KeyboardInterrupt), \
                    self.assertRaises(KeyboardInterrupt):
                engine.run("r", handler, workers=1)
            nodes = engine.status("r")["nodes"]
            self.assertEqual({name: node["status"] for name, node in nodes.items()}, expected)
        self.assertEqual(nodes["external"]["error"], "coordinator interrupted")
        self.assertEqual(calls, [])
        names = [event["event"] for event in engine.events("r")]
        self.assertEqual(names[-1], "RUN_INTERRUPTED")
        self.assertEqual(names.count("UNCERTAIN"), 1)
        self.assertEqual(names.count("RECOVERED"), 1)

    def test_interrupt_while_a_result_is_being_stored_keeps_the_result(self):
        engine = self.engine("r", [
            {"id": "a", "deps": [], "inputs": {}},
            {"id": "b", "deps": [], "inputs": {}},
        ])
        real_record = bjm_engine.Engine._record_future_outcome
        cut = []

        def record_cut_once(self, db, run_id, future, node_id, *args):
            if not cut:
                cut.append(node_id)
                # Half-write the record, as an interrupt between the update and the commit would.
                self._update(db, run_id, node_id, status="FAILED", error="half written")
                raise KeyboardInterrupt()
            return real_record(self, db, run_id, future, node_id, *args)

        with patch.object(bjm_engine.Engine, "_record_future_outcome", record_cut_once), \
                self.assertRaises(KeyboardInterrupt):
            engine.run("r", lambda node, deps: {"done": node["id"]}, workers=2)
        nodes = engine.status("r")["nodes"]
        self.assertEqual({name: node["status"] for name, node in nodes.items()}, {"a": "SUCCEEDED", "b": "SUCCEEDED"})
        self.assertEqual(nodes[cut[0]]["output"], {"done": cut[0]})
        names = [event["event"] for event in engine.events("r")]
        self.assertEqual(names.count("SUCCEEDED"), 2)
        self.assertEqual(names[-1], "RUN_INTERRUPTED")

    def test_second_interrupt_stops_waiting_for_a_handler_that_does_not_return(self):
        engine = self.engine("r", [
            {"id": "slow", "deps": [], "inputs": {}},
            {"id": "quick", "deps": [], "inputs": {}},
        ])
        started = threading.Event()
        quick_done = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def handler(node, deps):
            if node["id"] == "quick":
                quick_done.set()
                return {"done": "quick"}
            started.set()
            release.wait(10)
            return {"done": "slow"}

        real_wait = bjm_engine.wait
        calls = []

        def wait_interrupted_twice(*args, **kwargs):
            calls.append(1)
            if len(calls) <= 2:
                self.assertTrue(started.wait(5) and quick_done.wait(5))
                time.sleep(0.1)  # let the quick handler's future finish
                raise KeyboardInterrupt()
            if len(calls) == 4:
                release.set()  # the waiting is over; let the pool shut down
            return real_wait(*args, **kwargs)

        begun = time.monotonic()
        with patch.object(bjm_engine, "wait", side_effect=wait_interrupted_twice), \
                self.assertRaises(KeyboardInterrupt):
            engine.run("r", handler, workers=2)
        self.assertLess(time.monotonic() - begun, 5)
        nodes = engine.status("r")["nodes"]
        self.assertEqual(nodes["quick"]["status"], "SUCCEEDED")
        self.assertEqual(nodes["slow"]["status"], "RUNNING")
        last = engine.events("r")[-1]
        self.assertEqual(last["event"], "RUN_INTERRUPTED")
        self.assertEqual(last["details"], {"still_running": ["slow"]})
        # The next run treats the abandoned attempt as lost with the coordinator.
        self.assertEqual(engine.run("r", handler)["nodes"]["slow"]["status"], "UNCERTAIN")

    def test_a_failure_without_cancellation_still_follows_retry_safe(self):
        engine = self.engine("r", [
            {"id": "paid", "deps": [], "inputs": {}, "retry_safe": True, "retry_on_interrupt": False}])

        def handler(node, deps):
            raise RuntimeError("provider said no")

        self.assertEqual(engine.run("r", handler)["nodes"]["paid"]["status"], "FAILED")

    @unittest.skipUnless(os.name == "posix", "sends POSIX signals to the command-line process")
    def test_cli_keeps_finished_demo_work_on_sigint_and_sigterm(self):
        graph = self.workspace / "graph.json"
        graph.write_text(json.dumps({"version": "t", "nodes": [
            # Longer than the 5 seconds v1.13.0 waited before it gave up on running handlers.
            {"id": "a", "deps": [], "inputs": {"text": "a", "delay_seconds": 6}},
            {"id": "b", "deps": [], "inputs": {"text": "b", "delay_seconds": 6}, "retry_safe": True},
        ]}), encoding="utf-8")
        for number in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=number):
                db_path = self.workspace / f"sig{int(number)}.db"
                base = [sys.executable, "-B", str(WORKFLOW_PY), "--db", str(db_path), "--run-id", "r"]
                subprocess.run([*base, "init", str(graph)], check=True, capture_output=True, timeout=10)
                # A shell starts background jobs with SIGINT ignored, and the child would inherit that.
                process = subprocess.Popen([*base, "run", "--workers", "2"], stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE,
                                           preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        with closing(sqlite3.connect(db_path)) as db:
                            running = db.execute("SELECT COUNT(*) FROM nodes WHERE status = 'RUNNING'").fetchone()[0]
                        if running == 2:
                            break
                        time.sleep(0.05)
                    # RUNNING is committed just before the handler is handed to the pool. Let both
                    # 6-second handlers get going, so the signal lands while they run and not in that
                    # dispatch window (which has its own test and settles a retry-safe node as PENDING).
                    time.sleep(1)
                    process.send_signal(number)
                    _, stderr = process.communicate(timeout=30)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()
                self.assertEqual(process.returncode, 130, stderr)
                engine = bjm_engine.Engine(db_path, initialize=False)
                self.assertEqual({node["status"] for node in engine.status("r")["nodes"].values()}, {"SUCCEEDED"})
                self.assertEqual(engine.events("r")[-1]["event"], "RUN_INTERRUPTED")


class CrossModelExampleTests(WorkspaceCase):
    def test_example_review_nodes_are_not_resent_after_a_killed_coordinator(self):
        graph = json.loads(CROSS_MODEL_EXAMPLE.read_text(encoding="utf-8"))
        reviews = [node for node in graph["nodes"] if node["inputs"].get("operation", "").endswith("-review")]
        self.assertEqual(len(reviews), 2)
        for node in reviews:
            self.assertIs(node["retry_on_interrupt"], False)

        log = self.workspace / "calls.log"
        mock = self.script("mock_cli.py", f"""
import pathlib, sys
with open({str(log)!r}, "a") as handle:
    handle.write("called\\n")
sys.exit(1)
""")
        engine = bjm_engine.Engine(self.workspace / "cross.db")
        engine.init("r", graph, check=lambda nodes: bjm_workflow.check_review_nodes(nodes, "fix"))
        with closing(sqlite3.connect(engine.db_path)) as db, db:
            db.execute("UPDATE nodes SET status = 'SUCCEEDED', attempt = 1, output = ? WHERE id = 'draft-a'",
                       (json.dumps({"text": CANDIDATE}),))
            db.execute("UPDATE nodes SET status = 'RUNNING', attempt = 1 WHERE id LIKE '%-review-a'")
        args = bjm_workflow.parser_for_cli().parse_args(
            ["--db", str(engine.db_path), "--run-id", "r", "run", "--claude", "--codex"])
        command = [sys.executable, str(mock)]
        bjm_workflow.run_tasks(engine, args, claude_command=command, codex_command=command)
        nodes = engine.status("r")["nodes"]
        self.assertEqual(nodes["claude-review-a"]["status"], "UNCERTAIN")
        self.assertEqual(nodes["codex-review-a"]["status"], "UNCERTAIN")
        self.assertEqual(nodes["codex-review-a"]["attempt"], 1)
        self.assertFalse(log.exists())


class CodexIsolationTests(WorkspaceCase):
    def test_codex_starts_in_a_temporary_directory_that_holds_only_the_schema(self):
        mock = self.script("mock_codex.py", MOCK_CODEX)
        project = self.workspace / "project"
        project.mkdir()
        (project / ".env").write_text("SECRET=abc\n", encoding="utf-8")
        log = self.workspace / "codex.log"
        node = {"id": "c", "kind": "task", "deps": ["d"], "inputs": {"operation": "codex-review", "focus": "f"}}
        previous = os.getcwd()
        os.chdir(project)
        try:
            with patch.dict(os.environ, {"BJM_TEST_CODEX_LOG": str(log)}):
                reviewers.codex_review([sys.executable, str(mock)], node, {"d": {"text": CANDIDATE}})
        finally:
            os.chdir(previous)
        seen = json.loads(log.read_text(encoding="utf-8"))
        self.assertNotEqual(Path(seen["cwd"]).resolve(), project.resolve())
        self.assertTrue(Path(seen["cwd"]).name.startswith("bjm-codex-"))
        self.assertEqual(seen["listing"], ["schema.json"])
        self.assertFalse(Path(seen["cwd"]).exists())


class RunnerCallTests(WorkspaceCase):
    def test_runner_signatures_with_and_without_cancel_event(self):
        event = threading.Event()

        def two(node, deps):
            return ("two", node, deps)

        def two_cancel(node, deps, cancel_event=None):
            return ("two_cancel", node, deps, cancel_event)

        def two_keyword(node, deps, *, cancel_event=None):
            return ("two_keyword", node, deps, cancel_event)

        def two_kwargs(node, deps, **kwargs):
            return ("two_kwargs", node, deps, kwargs["cancel_event"])

        def three(exe, node, deps):
            return ("three", exe, node, deps)

        def three_cancel(exe, node, deps, cancel_event=None):
            return ("three_cancel", exe, node, deps, cancel_event)

        def three_keyword(exe, node, deps, *, cancel_event=None):
            return ("three_keyword", exe, node, deps, cancel_event)

        call = bjm_workflow._invoke_reviewer
        self.assertEqual(call(two, "exe", "n", "d", event), ("two", "n", "d"))
        for runner in (two_cancel, two_keyword, two_kwargs):
            self.assertEqual(call(runner, "exe", "n", "d", event), (runner.__name__, "n", "d", event))
        self.assertEqual(call(three, "exe", "n", "d", event), ("three", "exe", "n", "d"))
        for runner in (three_cancel, three_keyword):
            self.assertEqual(call(runner, "exe", "n", "d", event), (runner.__name__, "exe", "n", "d", event))

    def test_two_argument_runner_with_cancel_event_runs_through_the_workflow(self):
        operation = "test-two-argument-review"
        seen = []

        def runner(node, deps, cancel_event=None):
            seen.append(cancel_event)
            return {"checked": deps["draft"]["text"]}

        try:
            reviewers.register_reviewer(operation, lambda node: None, runner)
            engine = bjm_engine.Engine(self.workspace / "custom.db")
            engine.init("r", {"version": "t", "nodes": [
                {"id": "draft", "deps": [], "inputs": {"text": "Hello"}},
                {"id": "custom", "deps": ["draft"], "inputs": {"operation": operation}},
            ]})
            args = bjm_workflow.parser_for_cli().parse_args(["--db", str(engine.db_path), "--run-id", "r", "run"])
            bjm_workflow.run_tasks(engine, args)
        finally:
            reviewers._REGISTRY.pop(operation, None)
        node = engine.status("r")["nodes"]["custom"]
        self.assertEqual((node["status"], node["output"]), ("SUCCEEDED", {"checked": "Hello"}))
        self.assertIsInstance(seen[0], threading.Event)

    def test_text_that_cannot_be_encoded_starts_no_process(self):
        with patch.object(reviewers.subprocess, "Popen") as popen:
            with self.assertRaises(UnicodeEncodeError):
                reviewers.run_subprocess_cancellable([sys.executable, "-c", "pass"], input_text="bad \ud800 text")
        popen.assert_not_called()


class CrossModelDeclarationTests(WorkspaceCase):
    @staticmethod
    def codex(**inputs):
        return {"id": "c", "kind": "task", "deps": ["d"],
                "inputs": {"operation": "codex-review", "focus": "f", **inputs}}

    @staticmethod
    def claude(**inputs):
        return {"id": "c", "kind": "task", "deps": ["d"],
                "inputs": {"operation": "claude-review", "focus": "f", **inputs}}

    def test_same_family_or_unstated_reviewer_model_is_refused(self):
        for node in (
            self.codex(model="gpt-5.4", cross_model_against="gpt-5"),
            self.codex(model="GPT-5.4", cross_model_against="openai/gpt-5-mini"),
            self.codex(model="sonnet", cross_model_against="claude-opus-4-6"),
            self.codex(model="anthropic/claude-sonnet-4-6", cross_model_against="haiku"),
            self.codex(cross_model_against="sonnet"),
            self.codex(model="gpt-5.4", cross_model_against=" "),
            self.codex(model="gpt-5.4", cross_model_against=7),
        ):
            with self.subTest(inputs=node["inputs"]):
                self.assertIn("cross_model_against", reviewers.codex_node_problem(node))
        for node in (
            self.claude(model="sonnet", cross_model_against="claude-opus-4-6"),
            self.claude(model="opus[1m]", cross_model_against="fable"),
        ):
            with self.subTest(inputs=node["inputs"]):
                self.assertIn("same model family", claude_review.node_problem(node))

    def test_different_names_and_undeclared_nodes_are_accepted(self):
        self.assertIsNone(reviewers.codex_node_problem(self.codex(model="gpt-5.4", cross_model_against="sonnet")))
        self.assertIsNone(reviewers.codex_node_problem(self.codex(model="sonnet")))
        self.assertIsNone(reviewers.codex_node_problem(self.codex()))
        self.assertIsNone(claude_review.node_problem(self.claude(model="sonnet", cross_model_against="gpt-5.4")))
        self.assertIsNone(claude_review.node_problem(self.claude(model="sonnet")))

    def test_dotted_ids_are_compared_by_their_first_letters(self):
        # Documented limit: a shared region or provider prefix is read as the family, so the pair is
        # refused although the models differ. Writing the author's bare model name gets past it.
        prefixed = self.codex(model="us.amazon.nova-pro", cross_model_against="us.meta.llama3-70b")
        self.assertIn("same model family", reviewers.codex_node_problem(prefixed))
        bare = self.codex(model="us.amazon.nova-pro", cross_model_against="llama3-70b")
        self.assertIsNone(reviewers.codex_node_problem(bare))

    def test_init_refuses_a_same_family_declaration(self):
        engine = bjm_engine.Engine(self.workspace / "x.db")
        graph = {"version": "t", "nodes": [
            {"id": "d", "deps": [], "inputs": {"text": "a"}},
            self.codex(model="gpt-5.4", cross_model_against="gpt-5"),
        ]}
        with self.assertRaisesRegex(ValueError, "same model family"):
            engine.init("r", graph, check=lambda nodes: bjm_workflow.check_review_nodes(nodes, "correct the graph"))

    def test_shipped_example_declares_and_passes_the_check(self):
        graph = json.loads(CROSS_MODEL_EXAMPLE.read_text(encoding="utf-8"))
        nodes = {node["id"]: node for node in graph["nodes"]}
        self.assertEqual(nodes["codex-review-a"]["inputs"]["cross_model_against"], "sonnet")
        bjm_workflow.check_review_nodes(bjm_engine._validated_graph(graph)["nodes"], "fix")

    def test_reports_record_adapter_requested_model_and_what_is_known_of_the_actual_one(self):
        codex_mock = self.script("mock_codex.py", MOCK_CODEX)
        claude_mock = self.script("mock_claude.py", MOCK_CLAUDE)
        deps = {"d": {"text": CANDIDATE}}

        report = reviewers.codex_review([sys.executable, str(codex_mock)],
                                        self.codex(model="gpt-5.4", cross_model_against="sonnet"), deps)
        self.assertEqual(report["reviewer_adapter"], "codex-review")
        self.assertEqual(report["model_requested"], "gpt-5.4")
        self.assertEqual((report["models_reported"], report["model_actual"]), ([], "unknown"))
        self.assertEqual(report["cross_model_against"], "sonnet")
        unstated = reviewers.codex_review([sys.executable, str(codex_mock)], self.codex(), deps)
        self.assertIsNone(unstated["model_requested"])
        self.assertEqual(unstated["model_actual"], "unknown")
        self.assertNotIn("cross_model_against", unstated)

        report = claude_review.review([sys.executable, str(claude_mock), "ok"],
                                      self.claude(model="sonnet", cross_model_against="gpt-5.4"), deps)
        self.assertEqual(report["reviewer_adapter"], "claude-review")
        self.assertEqual(report["model_requested"], "sonnet")
        self.assertEqual((report["models_reported"], report["model_actual"]),
                         (["claude-sonnet-4-6"], "reported-by-cli"))
        self.assertEqual(report["cross_model_against"], "gpt-5.4")
        report = claude_review.review([sys.executable, str(claude_mock), "no-models"], self.claude(model="sonnet"), deps)
        self.assertEqual((report["models_reported"], report["model_actual"]), ([], "unknown"))


if __name__ == "__main__":
    unittest.main()
