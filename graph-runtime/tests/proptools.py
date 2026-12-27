"""Standard-library property testing helpers shared by the Graph Runtime test files.

Each property runs over many seeded random cases. A failing case is reported with its seed,
and rerunning with BJM_PROPERTY_SEED=<seed> replays only that case. BJM_PROPERTY_SCALE
multiplies every case count (for example 10 for a long local search for counterexamples).
"""

from contextlib import closing
import os
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import unittest

RUNTIME_DIR = Path(__file__).resolve().parents[1]
if str(RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(RUNTIME_DIR))

import engine as bjm_engine  # noqa: E402

SCALE = float(os.environ.get("BJM_PROPERTY_SCALE", "1"))
ONLY_SEED = os.environ.get("BJM_PROPERTY_SEED")
TERMINAL = ("SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED")
STATUSES = ("PENDING", "RUNNING", "SUCCEEDED", "FAILED", "UNCERTAIN", "REJECTED", "AWAITING_APPROVAL")


def for_all(test, cases, body):
    """Run body(rng) for each seed; every failure names its seed through subTest."""
    seeds = [int(ONLY_SEED)] if ONLY_SEED is not None else range(max(1, int(cases * SCALE)))
    for seed in seeds:
        with test.subTest(seed=seed):
            body(random.Random(seed))


def random_dag(rng, low=1, high=6, kinds=("task",)):
    """A random acyclic graph whose nodes are listed in a shuffled order."""
    count = rng.randint(low, high)
    names = [f"n{index}" for index in range(count)]
    nodes = []
    for index, name in enumerate(names):
        deps = [other for other in names[:index] if rng.random() < 0.4]
        nodes.append({"id": name, "kind": rng.choice(kinds), "deps": deps,
                      "inputs": {"value": rng.randint(0, 3)}, "retry_safe": True})
    rng.shuffle(nodes)
    return {"version": f"v{rng.randint(0, 9)}", "nodes": nodes}


def downstream(graph, start):
    """Every node that depends, directly or not, on start, and start itself."""
    children = {node["id"]: [] for node in graph["nodes"]}
    for node in graph["nodes"]:
        for dep in node["deps"]:
            children[dep].append(node["id"])
    found, stack = {start}, [start]
    while stack:
        for child in children[stack.pop()]:
            if child not in found:
                found.add(child)
                stack.append(child)
    return found


class Workspace:
    """A temporary database directory that removes itself.

    Every run left in it must satisfy check_state_invariants at the end, unless the test failed anyway or set a
    status by hand."""

    def __enter__(self):
        self._directory = tempfile.TemporaryDirectory()
        self.path = Path(self._directory.name) / "workflow.db"
        self.by_hand = False
        return self

    def __exit__(self, error, *rest):
        try:
            if error is None and not self.by_hand:
                for run_id in self.runs():
                    check_state_invariants(unittest.TestCase(), self.engine(), run_id)
        finally:
            self._directory.cleanup()

    def runs(self):
        """The runs in the database; none when the test made no database or left a file that is not one."""
        if not self.path.is_file():
            return []
        with closing(sqlite3.connect(self.path)) as db:
            try:
                return [row[0] for row in db.execute("SELECT id FROM runs")]
            except sqlite3.Error:
                return []

    def engine(self, **kwargs):
        return bjm_engine.Engine(self.path, **kwargs)

    def set_status(self, run_id, node_id, status):
        self.by_hand = True
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE nodes SET status = ? WHERE run_id = ? AND id = ?", (status, run_id, node_id))


def recorded_cost(engine, run_id):
    with engine._connect() as db:
        return bjm_engine._shown_cost(engine._recorded_cost(db, run_id))


def check_state_invariants(test, engine, run_id):
    """Invariants that hold after every public operation returns."""
    state = engine.status(run_id)
    for name, node in state["nodes"].items():
        test.assertIn(node["status"], STATUSES, name)
        # A token exists exactly while a decision is awaited.
        test.assertEqual(node["token"] is not None, node["status"] == "AWAITING_APPROVAL", name)
        if node["token"] is not None:
            test.assertTrue(node["token"].startswith("bjm_"), name)
        # Only a succeeded node carries an output.
        if node["status"] != "SUCCEEDED":
            test.assertIsNone(node["output"], name)
        test.assertGreaterEqual(node["attempt"], 0, name)
        test.assertGreaterEqual(node["revision"], 1, name)
    events = engine.events(run_id)
    ids = [event["id"] for event in events]
    test.assertEqual(ids, sorted(set(ids)))
    return state, events
