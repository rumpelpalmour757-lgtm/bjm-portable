import importlib.util
import json
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch


ENGINE = Path(__file__).resolve().parents[1] / "engine.py"
SPEC = importlib.util.spec_from_file_location("bjm_graph_engine", ENGINE)
engine = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(engine)


def peak_in_flight(events, nodes):
    """Most of the given nodes recorded as running at once, counted from STARTED to their outcome."""
    running, peak = set(), 0
    for event in events:
        if event["node_id"] not in nodes:
            continue
        if event["event"] == "STARTED":
            running.add(event["node_id"])
        elif event["event"] in ("SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED"):
            running.discard(event["node_id"])
        peak = max(peak, len(running))
    return peak


class SchedulingTests(unittest.TestCase):
    def test_capped_reviews_leave_a_worker_available_for_independent_tasks(self):
        reviews = ("review-a", "review-b", "review-c")
        graph = {"version": "mixed", "nodes": [
            *({"id": node, "inputs": {"operation": "claude-review"}} for node in reviews),
            {"id": "local", "inputs": {"operation": "draft"}},
        ]}
        local_inspected = Event()

        with tempfile.TemporaryDirectory() as directory:
            runner = engine.Engine(Path(directory) / "workflow.db")
            runner.init("mixed", graph)

            def handle(spec, inputs):
                if spec["id"] == "review-a":
                    return {"saw_local_task": local_inspected.wait(30)}
                if spec["id"] == "local":
                    try:
                        snapshot = runner.status("mixed")["nodes"]
                        return {name: {field: snapshot[name][field]
                                       for field in ("status", "attempt", "fingerprint")}
                                for name in reviews}
                    finally:
                        local_inspected.set()
                return {"reviewed": spec["id"]}

            result = runner.run("mixed", handle, workers=3, worker_limits={"claude-review": 1})
            nodes = result["nodes"]
            self.assertTrue(nodes["review-a"]["output"]["saw_local_task"])
            snapshot = nodes["local"]["output"]
            self.assertEqual(snapshot["review-a"]["status"], "RUNNING")
            for queued in reviews[1:]:
                self.assertEqual(snapshot[queued], {"status": "PENDING", "attempt": 0, "fingerprint": None})
            self.assertTrue(all(node["status"] == "SUCCEEDED" for node in nodes.values()))
            self.assertTrue(all(node["attempt"] == 1 for node in nodes.values()))

            events = [(event["node_id"], event["event"]) for event in runner.events("mixed")]
            self.assertLess(events.index(("local", "STARTED")), events.index(("review-a", "SUCCEEDED")))
            for previous, next_review in zip(reviews, reviews[1:]):
                self.assertLess(events.index((previous, "SUCCEEDED")), events.index((next_review, "STARTED")))

    def test_a_capped_task_that_does_not_succeed_frees_its_slot(self):
        outcomes = {"review-a": "FAILED", "review-b": "UNCERTAIN", "review-c": "REJECTED", "review-d": "SUCCEEDED"}
        graph = {"version": "failing", "nodes": [
            {"id": node, "inputs": {"operation": "claude-review"}, "retry_safe": node != "review-b"}
            for node in outcomes
        ]}

        def handle(spec, inputs):
            if spec["id"] in ("review-a", "review-b"):
                raise TimeoutError("simulated timeout")
            if spec["id"] == "review-c":
                raise engine.InputRejected("simulated rejection")
            return {"reviewed": spec["id"]}

        with tempfile.TemporaryDirectory() as directory:
            runner = engine.Engine(Path(directory) / "workflow.db")
            runner.init("failing", graph)
            nodes = runner.run("failing", handle, workers=2, worker_limits={"claude-review": 1})["nodes"]
            for node, status in outcomes.items():
                with self.subTest(node=node):
                    self.assertEqual(nodes[node]["status"], status)
                    self.assertEqual(nodes[node]["attempt"], 1)
            self.assertEqual(peak_in_flight(runner.events("failing"), outcomes), 1)

    def test_the_worker_pool_and_the_operation_limit_both_hold(self):
        reviews = ("review-a", "review-b", "review-c")
        local = ("local-a", "local-b", "local-c")
        graph = {"version": "both", "nodes": [
            *({"id": node, "inputs": {"operation": "claude-review"}} for node in reviews),
            *({"id": node, "inputs": {"operation": "draft"}} for node in local),
        ]}

        with tempfile.TemporaryDirectory() as directory:
            runner = engine.Engine(Path(directory) / "workflow.db")
            runner.init("both", graph)
            nodes = runner.run("both", lambda spec, inputs: spec["id"], workers=2,
                               worker_limits={"claude-review": 1})["nodes"]
            self.assertTrue(all(node["status"] == "SUCCEEDED" and node["attempt"] == 1 for node in nodes.values()))
            events = runner.events("both")
            self.assertEqual(peak_in_flight(events, reviews + local), 2)
            self.assertEqual(peak_in_flight(events, reviews), 1)

    def recorded(self, runner, node, status):
        """Wait until another connection sees the node in this state; a crash now would leave it so."""
        deadline = time.monotonic() + 10
        while runner.status("r")["nodes"][node]["status"] != status:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.005)
        return True

    def test_a_result_is_saved_while_other_tasks_still_run(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = engine.Engine(Path(directory) / "workflow.db")
            runner.init("r", {"version": "v", "nodes": [{"id": "quick"}, {"id": "failed"}, {"id": "slow"}]})

            def handle(spec, inputs):
                if spec["id"] == "failed":
                    raise OSError("simulated failure")
                if spec["id"] == "quick":
                    return {}
                return {"quick": self.recorded(runner, "quick", "SUCCEEDED"),
                        "failed": self.recorded(runner, "failed", "UNCERTAIN")}

            nodes = runner.run("r", handle, workers=3)["nodes"]
            self.assertEqual(nodes["slow"]["output"], {"quick": True, "failed": True})

    def test_no_new_pass_starts_after_a_cancel_from_outside(self):
        cancel = Event()
        with tempfile.TemporaryDirectory() as directory:
            runner = engine.Engine(Path(directory) / "workflow.db")
            runner.init("r", {"version": "v", "nodes": [
                {"id": "first"}, {"id": "slow"}, {"id": "later"}, {"id": "gate", "kind": "approval", "deps": ["first"]}]})

            def handle(spec, inputs):
                if spec["id"] == "first":
                    cancel.set()
                    return {}
                # The scheduler has a free worker, a waiting task and an approval, and looks for work again.
                return {"first": self.recorded(runner, "first", "SUCCEEDED")}

            nodes = runner.run("r", handle, workers=2, cancel_event=cancel)["nodes"]
            self.assertEqual(nodes["slow"]["output"], {"first": True})
            self.assertEqual({node: (nodes[node]["status"], nodes[node]["attempt"]) for node in ("later", "gate")},
                             {"later": ("PENDING", 0), "gate": ("PENDING", 0)})

    def test_an_approval_is_saved_before_the_next_one_is_prepared(self):
        gates = [f"gate-{index}" for index in range(4)]
        prepare, seen = engine.Engine._approval_content, {}
        with tempfile.TemporaryDirectory() as directory:
            runner = engine.Engine(Path(directory) / "workflow.db")
            runner.init("r", {"version": "v", "nodes": [{"id": gate, "kind": "approval"} for gate in gates]})

            def content(spec, nodes):
                saved = runner.status("r")["nodes"]
                seen[spec["id"]] = [gate for gate in gates if saved[gate]["status"] == "AWAITING_APPROVAL"]
                return prepare(spec, nodes)

            with patch.object(engine.Engine, "_approval_content", staticmethod(content)):
                runner.run("r", lambda spec, inputs: None)
        self.assertEqual(seen, {gate: gates[:index] for index, gate in enumerate(gates)})

    def test_handlers_that_share_dependencies_get_their_own_copies(self):
        """Dependencies are hashed and decoded once for neighbouring tasks; no task may notice."""
        outputs = {"flat": {"text": "\u6587\u5b57", "number": 1, "none": None}, "nested": {"text": "t", "list": [1, {"k": []}]},
                   "plain": "text", "list": [1, 2], "null": None, "empty": {}}
        groups = (["flat", "nested"], ["nested", "flat"], list(outputs), ["plain"], ["null", "empty"])
        readers = {f"r{index}-{copy}": deps for index, deps in enumerate(groups) for copy in range(3)}
        graph = {"version": "1", "nodes": [*({"id": name} for name in outputs),
                                           *({"id": name, "deps": deps} for name, deps in readers.items())]}

        def handle(node, inputs):
            if node["id"] in outputs:
                return outputs[node["id"]]
            seen = json.dumps(inputs)
            for value in inputs.values():
                if isinstance(value, dict):
                    for item in value.values():
                        if isinstance(item, list):
                            item.append("spoilt")
                    value["spoilt"] = True
                elif isinstance(value, list):
                    value.append("spoilt")
            inputs.clear()
            return seen

        for workers in (1, 4):
            with self.subTest(workers=workers), tempfile.TemporaryDirectory() as directory:
                runner = engine.Engine(Path(directory) / "workflow.db")
                runner.init("r", graph)
                nodes = runner.run("r", handle, workers=workers)["nodes"]
                for name, deps in readers.items():
                    self.assertEqual(json.loads(nodes[name]["output"]), {dep: outputs[dep] for dep in deps})

    def test_invalid_worker_limits_stop_before_the_database_changes(self):
        graph = {"version": "invalid", "nodes": [{"id": "review", "inputs": {"operation": "claude-review"}}]}
        calls = []

        with tempfile.TemporaryDirectory() as directory:
            runner = engine.Engine(Path(directory) / "workflow.db")
            runner.init("invalid", graph)
            status, events = runner.status("invalid"), runner.events("invalid")
            for limits in ({"claude-review": 0}, {"claude-review": -1}, {"claude-review": True},
                           {"claude-review": 1.0}, {1: 1}, "claude-review", 1, [("claude-review", 1)]):
                with self.subTest(limits=limits):
                    with self.assertRaisesRegex(ValueError, "positive integers"):
                        runner.run("invalid", lambda spec, inputs: calls.append(spec["id"]), worker_limits=limits)
            self.assertEqual(calls, [])
            self.assertEqual(runner.status("invalid"), status)
            self.assertEqual(runner.events("invalid"), events)

    def test_fingerprints_only_dispatched_tasks_and_unblocked_approvals(self):
        branches = [f"branch-{index}" for index in range(16)]
        graph = {"version": "wide", "nodes": [
            {"id": "source"},
            *({"id": node, "deps": ["source"]} for node in branches),
            {"id": "approval", "kind": "approval", "deps": ["source"]},
        ]}

        def handle(spec, inputs):
            if spec["id"] == "source":
                return "x" * (256 * 1024)
            return len(inputs["source"])

        with tempfile.TemporaryDirectory() as directory:
            runner = engine.Engine(Path(directory) / "workflow.db")
            runner.init("wide", graph)
            with patch.object(runner, "_fingerprint", wraps=runner._fingerprint) as fingerprint:
                nodes = runner.run("wide", handle, workers=1)["nodes"]
            self.assertEqual(fingerprint.call_count, 18)
            for branch in branches:
                self.assertEqual(nodes[branch]["status"], "SUCCEEDED")
                self.assertEqual(nodes[branch]["output"], 256 * 1024)
            self.assertEqual(nodes["approval"]["status"], "AWAITING_APPROVAL")
            events = [(entry["node_id"], entry["event"]) for entry in runner.events("wide")]
            approval = events.index(("approval", "AWAITING_APPROVAL"))
            self.assertLess(events.index((branches[0], "STARTED")), approval)
            self.assertLess(approval, events.index((branches[0], "SUCCEEDED")))
