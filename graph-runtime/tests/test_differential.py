"""Differential check: the engine must log exactly what the engine of the last release logs.

The base engine is engine_v0_2_1.py, an unchanged copy of the engine released with v1.13.1; set BJM_DIFF_BASE to
compare with the engine at another tag or commit instead, read from git. Each seed builds a random graph
of tasks and approvals, a handler whose outcome depends only on the node, and a random session of
runs, approvals, rejections, edits and retries with budgets, worker limits and cost estimates. Both
engines replay the same session; their event logs, final states and raised errors must match once
approval tokens and timestamps are masked. With one worker the dispatch order is fixed, so the logs
must be identical event for event. With BJM_DIFF_BASE set, the tests are skipped where git or that commit is
missing and where it has this very engine, since comparing it with itself would show nothing.
"""

from concurrent.futures import Future
from contextlib import contextmanager
import hashlib
import importlib.util
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from proptools import RUNTIME_DIR, for_all, random_dag

REPEAT_WORK = re.compile(r"^(editing would repeat completed external work: ).*(; start a new run)$")
BASE = os.environ.get("BJM_DIFF_BASE")
RELEASED = "d547703cbb147a7d7c1123cb618588941ecb8cf403cdc741b107df1f2199f342"  # of engine.py at the tag v1.13.1


def _load_base_engine():
    """The engine to compare with and None, or None and the reason why there is nothing to compare with."""
    if not BASE:
        import engine_v0_2_1
        return engine_v0_2_1, None
    try:
        source = subprocess.run(
            ["git", "-C", str(RUNTIME_DIR), "show", f"{BASE}:graph-runtime/engine.py"],
            check=True, capture_output=True, text=True, encoding="utf-8",
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None, f"no engine at {BASE!r} here (git, the tag or the commit is missing)"
    if source == (RUNTIME_DIR / "engine.py").read_text(encoding="utf-8"):
        return None, f"the engine at {BASE!r} is the one under test"
    with tempfile.TemporaryDirectory(prefix="bjm-base-engine-") as directory:
        path = Path(directory) / "engine_base.py"
        path.write_text(source, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("bjm_engine_base", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, None


import engine as new_engine  # noqa: E402

base_engine, no_base = _load_base_engine()


def _mask(value):
    if isinstance(value, dict):
        return {key: _mask(item) for key, item in value.items() if key not in ("at", "updated_at", "created_at")}
    if isinstance(value, list):
        return [_mask(item) for item in value]
    if isinstance(value, str) and value.startswith("bjm_"):
        return "<token>"
    return value


def _session(rng):
    graph = random_dag(rng, 1, 9, kinds=("task", "task", "approval"))
    outcome = {}
    for node in graph["nodes"]:
        node["retry_safe"] = rng.random() < 0.7
        if node["kind"] == "task":
            node["inputs"]["operation"] = rng.choice(("a", "b", "c"))
            outcome[node["id"]] = rng.choice(("ok", "ok", "ok", "cost", "fail", "reject"))
    run_options = {
        "workers": 1,
        "worker_limits": rng.choice((None, {"a": 1})),
        "max_cost_usd": rng.choice((None, None, 0.5, 2.0)),
        "cost_estimates": rng.choice((None, {"b": 0.3})),
    }
    steps = []
    for _ in range(rng.randint(0, 12)):
        steps.append((rng.choice(("approve", "reject", "edit", "retry", "run")),
                      rng.choice(graph["nodes"])["id"], rng.randint(0, 3)))
    approvals = [node for node in graph["nodes"] if node["kind"] == "approval"]
    if approvals and rng.random() < 0.4:
        # Reject, change the approval's inputs and change them back: the same content comes round again.
        node = rng.choice(approvals)
        steps += [("run", None, 0), ("reject", node["id"], 0), ("edit", node["id"], node["inputs"]["value"] + 1),
                  ("edit", node["id"], node["inputs"]["value"])]
    steps.append(("run", None, 0))
    return graph, outcome, run_options, steps


def _replay(module, path, graph, outcome, run_options, steps):
    def handler(spec, inputs):
        result = outcome[spec["id"]]
        flip = spec["inputs"].get("value", 0) % 2 == 1
        if result == "fail" and not flip:
            raise RuntimeError("handler failed")
        if result == "reject" and not flip:
            raise module.InputRejected("change value")
        output = {"node": spec["id"], "inputs": sorted(inputs)}
        if result == "cost":
            output["cost_usd"] = 0.4
        return output

    engine = module.Engine(path)
    log = [("init", _mask(engine.init("r", graph)))]
    log.append(("run", _mask(engine.run("r", handler, **run_options))))
    for action, node_id, value in steps:
        try:
            if action == "run":
                result = engine.run("r", handler, **run_options)
            elif action in ("approve", "reject"):
                token = engine.status("r")["nodes"][node_id]["token"] or "bjm_none"
                result = getattr(engine, action)("r", node_id, token)
            elif action == "edit":
                inputs = dict(next(node for node in graph["nodes"] if node["id"] == node_id)["inputs"], value=value)
                result = engine.edit("r", node_id, inputs)
            else:
                result = engine.retry("r", node_id)
            log.append((action, _mask(result)))
        except ValueError as exc:
            # The base engine named the first offending node in set order, which changes from one
            # process to the next; only that the edit was refused, and why, is compared.
            log.append((action, "ValueError", REPEAT_WORK.sub(r"\1<node>\2", str(exc))))
    events = [(event["node_id"], event["event"], _mask(event["details"])) for event in engine.events("r")]
    return log, events


@contextmanager
def _database():
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory) / "workflow.db"


class _DirectPool:
    """Runs each handler as it is handed over, so both engines find its outcome waiting at the same point."""

    def __init__(self, max_workers):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def submit(self, handler, *args, **kwargs):
        future = Future()
        try:
            future.set_result(handler(*args, **kwargs))
        except Exception as error:
            future.set_exception(error)
        return future


@contextmanager
def _slow_approvals(module, delays):
    """A clock for the engine that moves only while an approval is being prepared, by the given time."""
    class Clock:
        now = 0.0

        def monotonic(self):
            return self.now

    clock, prepare = Clock(), module.Engine._approval_content

    def content(spec, nodes):
        clock.now += delays[spec["id"]]
        return prepare(spec, nodes)

    with patch.object(module, "time", clock), patch.object(module, "ThreadPoolExecutor", _DirectPool), \
            patch.object(module, "wait", lambda futures, **options: ([next(iter(futures))], None)), \
            patch.object(module.Engine, "_approval_content", staticmethod(content)):
        yield


@unittest.skipIf(base_engine is None, no_base)
class DifferentialProperties(unittest.TestCase):
    def test_same_events_and_states_as_base_engine(self):
        if not BASE:
            copy = Path(base_engine.__file__).read_text(encoding="utf-8").encode("utf-8")
            self.assertEqual(hashlib.sha256(copy).hexdigest(), RELEASED, "the old engine must stay as it was released")

        def body(rng):
            session = _session(rng)
            with _database() as old_path, _database() as new_path:
                old = _replay(base_engine, old_path, *session)
                new = _replay(new_engine, new_path, *session)
            self.assertEqual(new[1], old[1], "event logs differ")
            self.assertEqual(new[0], old[0], "states or errors differ")

        for_all(self, 300, body)

    def test_same_final_states_with_parallel_workers(self):
        # With several workers completions race, so only what does not depend on timing is compared.
        def body(rng):
            graph, outcome, _, _ = _session(rng)
            options = {"workers": rng.randint(2, 6), "worker_limits": rng.choice((None, {"a": 1, "b": 2}))}
            states = []
            for module in (base_engine, new_engine):
                with _database() as path:
                    log, events = _replay(module, path, graph, outcome, options, [("run", None, 0)])
                    states.append((log[-1], sorted(events, key=repr)))
            self.assertEqual(states[1], states[0])

        for_all(self, 150, body)

    def test_a_call_that_failed_before_the_deadline_is_stored_as_failed(self):
        """Found in review before v1.14.0: with every worker busy, the engine looked at the deadline before each
        approval, so a slow "gate-a" cancelled the run, "gate-b" was not asked for, and "paid", which had failed
        long before, became UNCERTAIN as if the deadline had cut it off."""
        graph = {"version": "v", "nodes": [
            {"id": "paid", "retry_safe": True, "retry_on_interrupt": False}, {"id": "later"},
            {"id": "gate-a", "kind": "approval"}, {"id": "gate-b", "kind": "approval"}]}

        def handler(spec, inputs):
            raise RuntimeError("the provider said no")

        for module in (base_engine, new_engine):
            with self.subTest(engine=module.__name__), _database() as path, \
                    _slow_approvals(module, {"gate-a": 2, "gate-b": 0}):
                engine = module.Engine(path)
                engine.init("r", graph)
                nodes = engine.run("r", handler, workers=1, timeout_seconds=1)["nodes"]
                self.assertEqual({name: node["status"] for name, node in nodes.items()},
                                 {"paid": "FAILED", "later": "PENDING",
                                  "gate-a": "AWAITING_APPROVAL", "gate-b": "AWAITING_APPROVAL"})

    def test_same_events_when_the_deadline_passes_while_an_approval_is_prepared(self):
        """The engine looks at the deadline where the base engine did. A look too many cancels the run early: an
        approval is not asked for, and a call that had failed by then is stored as interrupted, not as failed."""
        def body(rng):
            graph, outcome, options, steps = _session(rng)
            options.update(workers=rng.randint(1, 3), timeout_seconds=rng.choice((0.3, 1, 3)))
            delays = {node["id"]: rng.choice((0, 0.5, 2)) for node in graph["nodes"]}
            for node in graph["nodes"]:
                # Few dependencies, so that several tasks and approvals wait at the same time.
                node["deps"] = [dep for dep in node["deps"] if rng.random() < 0.2]
                if node["retry_safe"] and node["kind"] == "task" and rng.random() < 0.5:
                    node["retry_on_interrupt"] = False
            logs = []
            for module in (base_engine, new_engine):
                with _database() as path, _slow_approvals(module, delays):
                    logs.append(_replay(module, path, graph, outcome, options, steps))
            self.assertEqual(logs[1][1], logs[0][1], "event logs differ")
            self.assertEqual(logs[1][0], logs[0][0], "states or errors differ")

        for_all(self, 300, body)


if __name__ == "__main__":
    unittest.main()
