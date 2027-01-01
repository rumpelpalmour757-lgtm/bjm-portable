"""Random sessions of every public operation, checked against a model of the state machine.

The other property files look at one operation at a time. Here run, edit, retry, resolve, approve and reject are
mixed at random, over two runs in one database, and the process may die at any database statement.
Standard library only; BJM_PROPERTY_SEED and BJM_PROPERTY_SCALE work as in proptools.
"""

from collections import Counter
from contextlib import closing
import sqlite3
import threading
import unittest
from unittest import mock

from proptools import Workspace, bjm_engine, check_state_invariants, for_all, random_dag

REAL_CONNECT = sqlite3.connect
# For every event about a node: the statuses it may come from, and the status it leaves.
TRANSITIONS = {
    "STARTED": ({"PENDING"}, "RUNNING"),
    "SUCCEEDED": ({"RUNNING"}, "SUCCEEDED"),
    "FAILED": ({"RUNNING"}, "FAILED"),
    "UNCERTAIN": ({"RUNNING"}, "UNCERTAIN"),
    "REJECTED": ({"RUNNING"}, "REJECTED"),
    "RECOVERED": ({"RUNNING"}, "PENDING"),
    "RETRY_REQUESTED": ({"FAILED", "UNCERTAIN"}, "PENDING"),
    "RESOLVED": ({"UNCERTAIN"}, "SUCCEEDED"),
    "AWAITING_APPROVAL": ({"PENDING"}, "AWAITING_APPROVAL"),
    "REJECTION_KEPT": ({"PENDING"}, "REJECTED"),
    "APPROVED": ({"AWAITING_APPROVAL"}, "SUCCEEDED"),
    "APPROVAL_REJECTED": ({"AWAITING_APPROVAL"}, "REJECTED"),
    "INVALIDATED": ({"PENDING", "SUCCEEDED", "FAILED", "REJECTED", "AWAITING_APPROVAL"}, "PENDING"),
}


class Died(BaseException):
    """Stands for the process dying: nothing in the engine catches it, and open transactions are lost."""


class Fuse:
    """Kills the coordinator at its n-th database statement or commit, or never when n is None."""

    def __init__(self):
        self.left = None

    def burn(self):
        if self.left is not None:
            self.left -= 1
            if self.left < 0:
                raise Died

    def connect(self, path):
        fuse = self

        class Connection(sqlite3.Connection):
            def execute(self, *args):
                fuse.burn()
                return super().execute(*args)

            def commit(self):
                fuse.burn()
                return super().commit()

        db = REAL_CONNECT(path, factory=Connection)
        # Durability against power loss is not what these tests are about, and syncing is most of their time.
        sqlite3.Connection.execute(db, "PRAGMA synchronous = OFF")
        return db


def contents(path):
    with closing(REAL_CONNECT(path)) as db:
        return [db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in ("runs", "nodes", "events")]


def replay(test, graph, events):
    """Status, attempt and revision of every node, from the event log alone."""
    nodes = {node["id"]: ["PENDING", 0, 1] for node in graph["nodes"]}
    for event in events:
        if event["node_id"] is None:
            continue
        node, details = nodes[event["node_id"]], event["details"]
        sources, target = TRANSITIONS[event["event"]]
        test.assertIn(node[0], sources, event)
        if event["event"] == "STARTED":
            test.assertEqual(details["attempt"], node[1] + 1, event)
            node[1] = details["attempt"]
        elif event["event"] == "INVALIDATED":
            test.assertEqual(details["revision"], node[2] + 1, event)
            node[2] = details["revision"]
        elif "attempt" in details:
            test.assertEqual(details["attempt"], node[1], event)
        node[0] = target
    return nodes


class Session:
    """One database with two runs, and a count of the calls that may have had an external effect."""

    def __init__(self, test, rng, workspace, fuse):
        self.test, self.rng, self.workspace, self.fuse = test, rng, workspace, fuse
        self.graphs, self.edits, self.calls, self.lock = {}, {}, Counter(), threading.Lock()
        for run_id in ("r1", "r2"):
            graph = random_dag(rng, 2, 5, kinds=("task", "task", "approval"))
            for node in graph["nodes"]:
                node["retry_safe"] = rng.random() < 0.6
                node["inputs"] = {"value": rng.randint(0, 1)}  # two values only, so edits often change one back
                if node["kind"] == "task" and rng.random() < 0.3:
                    node["retry_on_interrupt"] = rng.random() < 0.5
            self.graphs[run_id] = graph
            workspace.engine().init(run_id, graph)

    def handler(self, run_id):
        outcomes = {node["id"]: self.rng.choice(("ok", "ok", "ok", "fail", "refuse")) for node in self.graphs[run_id]["nodes"]}

        def handle(node, _inputs):
            outcome = outcomes[node["id"]]
            if outcome == "refuse":
                raise bjm_engine.InputRejected("no effect")
            with self.lock:
                self.calls[run_id, node["id"]] += 1
            if outcome == "fail":
                raise OSError("unknown effect")
            return {"made": node["inputs"]}
        return handle

    def operation(self, run_id):
        """A random operation on a random node, by name and as a call; the state does not allow all of them."""
        rng, engine = self.rng, self.workspace.engine()
        state = engine.status(run_id)["nodes"]
        name = rng.choice(list(state))
        rejected = [node for node in state if state[node]["error"] == "ApprovalRejected"]
        if rejected and rng.random() < 0.3:
            # Rare by chance: the reviewer's no, a change, the change undone, and the same content asked about again.
            name = rng.choice(rejected)
            inputs = next(node["inputs"] for node in self.graphs[run_id]["nodes"] if node["id"] == name)
            original = self.edits.get((run_id, name), inputs)
            self.workspace.engine().edit(run_id, name, {"value": "changed"})
            self.workspace.engine().edit(run_id, name, original)
            handler = self.handler(run_id)
            return "run", lambda: engine.run(run_id, handler, 2)
        choice = rng.choice(("run", "run", "run", "edit", "edit", "retry", "retry", "resolve", "resolve", "decide", "decide"))
        if choice == "run":
            handler, workers = self.handler(run_id), rng.randint(1, 3)
            return choice, lambda: engine.run(run_id, handler, workers)
        if choice == "edit":
            rejected = [node for node in state if state[node]["status"] == "REJECTED"]
            name = rng.choice(rejected) if rejected and rng.random() < 0.5 else name
            inputs = {"value": rng.randint(0, 1)}

            def edit():
                engine.edit(run_id, name, inputs)
                self.edits[run_id, name] = inputs
            return choice, edit
        if choice in ("retry", "resolve"):
            stopped = [node for node in state if state[node]["status"] in ("FAILED", "UNCERTAIN")]
            name = rng.choice(stopped) if stopped and rng.random() < 0.8 else name
        if choice == "retry":
            return choice, lambda: engine.retry(run_id, name)
        if choice == "resolve":
            return choice, lambda: engine.resolve(run_id, name, {"checked": True})
        waiting = [node for node in state if state[node]["token"]]
        name = rng.choice(waiting) if waiting else name
        token = state[name]["token"] if rng.random() < 0.8 else "bjm_wrong"
        decide = rng.choice((engine.approve, engine.reject))
        return choice, lambda: decide(run_id, name, token)

    def check(self, run_id, *, settled):
        """What must hold between two operations; settled is False right after the process died."""
        test, engine = self.test, self.workspace.engine()
        state, events = check_state_invariants(test, engine, run_id)
        graph, nodes = self.graphs[run_id], state["nodes"]
        test.assertEqual(replay(test, graph, events),
                         {name: [node["status"], node["attempt"], node["revision"]] for name, node in nodes.items()})
        for spec in graph["nodes"]:
            node = nodes[spec["id"]]
            if node["status"] != "PENDING":
                # Nothing gets past a dependency, and no later operation takes the ground from under it.
                test.assertEqual({nodes[dep]["status"] for dep in spec["deps"]} - {"SUCCEEDED"}, set(), spec["id"])
            if settled:
                test.assertNotEqual(node["status"], "RUNNING", spec["id"])
            if spec["kind"] == "task" and not spec["retry_safe"]:
                test.assertLessEqual(self.calls[run_id, spec["id"]], 1, f"{spec['id']} repeated external work")


class StateMachineProperties(unittest.TestCase):
    def session(self, body, cases):
        def one(rng):
            fuse = Fuse()
            with Workspace() as workspace, mock.patch.object(bjm_engine.sqlite3, "connect", fuse.connect):
                body(rng, Session(self, rng, workspace, fuse))
        for_all(self, cases, one)

    def test_the_log_alone_explains_every_state_and_a_refusal_changes_nothing(self):
        """I22, I23, I24, I25: the log replays to the stored state over legal transitions only; a refused operation
        leaves the database as it was; what is not PENDING has only SUCCEEDED dependencies; a node that is not
        retry-safe does its external work at most once; another run in the same file is never touched."""
        seen = Counter()

        def body(rng, session):
            for _ in range(14):
                run_id = rng.choice(("r1", "r2"))
                other = "r2" if run_id == "r1" else "r1"
                _, operation = session.operation(run_id)
                before, untouched = contents(session.workspace.path), session.workspace.engine().events(other)
                try:
                    operation()
                    seen["done"] += 1
                except ValueError:
                    seen["refused"] += 1
                    self.assertEqual(contents(session.workspace.path), before)
                self.assertEqual(session.workspace.engine().events(other), untouched)
                session.check(run_id, settled=True)
            seen.update(event["event"] for run in ("r1", "r2") for event in session.workspace.engine().events(run))
        self.session(body, 100)
        if len(seen) > 5 and seen["done"] > 500:  # not when a single seed is replayed
            self.assertEqual(set(TRANSITIONS) - {"RECOVERED"} - set(seen), set(), "the sessions never reached these")

    def test_dying_at_any_statement_loses_no_consistency(self):
        """I26: wherever the process dies, the stored state still replays from the log, and the next run settles every
        node without repeating work that is not retry-safe. Operations other than run happen entirely or not at all."""
        seen = Counter()

        def body(rng, session):
            for _ in range(10):
                run_id = rng.choice(("r1", "r2"))
                name, operation = session.operation(run_id)
                before = contents(session.workspace.path)
                is_run = name == "run"
                session.fuse.left = rng.randint(0, 45 if is_run else 14)
                try:
                    operation()
                except ValueError:
                    self.assertEqual(contents(session.workspace.path), before)
                except Died:
                    seen["died in run" if is_run else "died elsewhere"] += 1
                    session.fuse.left = None
                    after = contents(session.workspace.path)
                    if not is_run and after != before:
                        # Died while reading the state back: the change itself must be complete.
                        self.assertGreater(len(after[2]), len(before[2]))
                finally:
                    session.fuse.left = None
                session.check(run_id, settled=False)
                session.workspace.engine().run(run_id, session.handler(run_id), 2)
                session.check(run_id, settled=True)
        self.session(body, 100)
        if sum(seen.values()) > 100:
            self.assertGreater(min(seen["died in run"], seen["died elsewhere"]), 20, seen)


if __name__ == "__main__":
    unittest.main()
