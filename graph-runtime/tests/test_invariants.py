"""Invariants the Graph Runtime relies on without stating them, each checked on real runs.

Where the input space is small enough the check is exhaustive ("bounded exhaustive", in the
small-scope sense): every graph shape up to a node count, every kind and status assignment.
Larger inputs are sampled with seeded random cases (see proptools). BJM_EXHAUSTIVE=1 widens the
exhaustive bounds by one node; the default bounds keep the suite fast enough for CI.
"""

from contextlib import closing
from itertools import combinations, product
import json
import math
import os
import random
import sqlite3
import unittest

from proptools import Workspace, bjm_engine, check_state_invariants, downstream, for_all, random_dag

EXHAUSTIVE = os.environ.get("BJM_EXHAUSTIVE") == "1"


def all_dag_shapes(count):
    """Every DAG on nodes n0..n{count-1} whose edges point from a later node to an earlier one.

    Any DAG has a topological order, so up to renaming these are all DAGs with that many nodes.
    """
    pairs = [(later, earlier) for later in range(count) for earlier in range(later)]
    for chosen in product((False, True), repeat=len(pairs)):
        deps = {index: [] for index in range(count)}
        for (later, earlier), keep in zip(pairs, chosen):
            if keep:
                deps[later].append(f"n{earlier}")
        yield [deps[index] for index in range(count)]


def build_graph(shape, kinds, retry_safe=True):
    return {"version": "v", "nodes": [
        {"id": f"n{index}", "kind": kind, "deps": deps, "inputs": {"i": index}, "retry_safe": retry_safe}
        for index, (deps, kind) in enumerate(zip(shape, kinds))]}


def succeed(spec, inputs):
    return {"node": spec["id"]}


def started_nodes(engine, run_id, after=0):
    return [event["node_id"] for event in engine.events(run_id, after=after) if event["event"] == "STARTED"]


class SchedulingInvariants(unittest.TestCase):
    def test_dispatch_only_after_every_dependency_succeeded(self):
        """I1: a task starts only once each of its dependencies has succeeded in the current revision."""
        def body(rng):
            graph = random_dag(rng, 1, 10, kinds=("task", "task", "approval"))
            failing = {node["id"] for node in graph["nodes"] if rng.random() < 0.2}
            deps = {node["id"]: node["deps"] for node in graph["nodes"]}

            def handler(spec, inputs):
                if spec["id"] in failing:
                    raise RuntimeError("fails")
                return {"node": spec["id"]}

            with Workspace() as workspace:
                engine = workspace.engine()
                engine.init("r", graph)
                for _ in range(3):
                    state = engine.run("r", handler, rng.randint(1, 4))
                    for node_id, node in state["nodes"].items():
                        if node["status"] == "AWAITING_APPROVAL" and rng.random() < 0.7:
                            engine.approve("r", node_id, node["token"])
                    if rng.random() < 0.7:
                        try:
                            engine.edit("r", rng.choice(graph["nodes"])["id"], {"changed": rng.random()})
                        except ValueError:
                            pass  # refused: it would repeat work that must not be repeated
                succeeded = set()
                for event in engine.events("r"):
                    node_id = event["node_id"]
                    if event["event"] == "STARTED":
                        self.assertTrue(set(deps[node_id]) <= succeeded, (node_id, deps[node_id], succeeded))
                    elif event["event"] in ("SUCCEEDED", "APPROVED"):
                        succeeded.add(node_id)
                    elif event["event"] == "INVALIDATED":
                        succeeded.discard(node_id)
                check_state_invariants(self, engine, "r")

        for_all(self, 120, body)

    def test_attempts_count_up_by_one_per_start(self):
        """I2: each STARTED event carries the node's previous attempt plus one; nothing else changes it."""
        def body(rng):
            graph = random_dag(rng, 1, 6)
            with Workspace() as workspace:
                engine = workspace.engine()
                engine.init("r", graph)

                def flaky(spec, inputs):
                    if rng.random() < 0.4:
                        raise RuntimeError("flaky")
                    return {"node": spec["id"]}

                for _ in range(4):
                    engine.run("r", flaky, 2)
                    if rng.random() < 0.5:
                        engine.edit("r", rng.choice(graph["nodes"])["id"], {"changed": rng.random()})
                    for node_id, node in engine.status("r")["nodes"].items():
                        if node["status"] == "FAILED":
                            engine.retry("r", node_id)
                last = {}
                for event in engine.events("r"):
                    if event["event"] == "STARTED":
                        self.assertEqual(event["details"]["attempt"], last.get(event["node_id"], 0) + 1)
                        last[event["node_id"]] = event["details"]["attempt"]
                final = engine.status("r")["nodes"]
                for node_id, attempt in last.items():
                    self.assertEqual(final[node_id]["attempt"], attempt)

        for_all(self, 80, body)

    def test_rerunning_a_settled_run_writes_nothing(self):
        """I3: run is idempotent once nothing can start: no event, no state change."""
        def body(rng):
            graph = random_dag(rng, 1, 8, kinds=("task", "approval"))
            with Workspace() as workspace:
                engine = workspace.engine()
                engine.init("r", graph)
                failing = {node["id"] for node in graph["nodes"] if rng.random() < 0.3}

                def handler(spec, inputs):
                    if spec["id"] in failing:
                        raise RuntimeError("fails")
                    return succeed(spec, inputs)

                first = engine.run("r", handler, 3)
                count = len(engine.events("r"))
                again = engine.run("r", handler, rng.randint(1, 4))
                self.assertEqual(len(engine.events("r")), count)
                self.assertEqual(again, first)

        for_all(self, 80, body)

    def test_preflight_predicts_exactly_the_tasks_a_run_starts(self):
        """I4, bounded exhaustive: _runnable names exactly the tasks run starts when every task succeeds.

        Every DAG shape up to 2 nodes (3 with BJM_EXHAUSTIVE=1) times every kind and starting status,
        with 3-node cases sampled by default; RUNNING covers both retry-safe and unsafe interrupted work.
        """
        statuses = ("PENDING", "SUCCEEDED", "FAILED", "AWAITING_APPROVAL", "RUNNING", "UNCERTAIN", "REJECTED")
        cases = []
        for count in range(1, (3 if EXHAUSTIVE else 2) + 1):
            for shape in all_dag_shapes(count):
                for kinds in product(("task", "approval"), repeat=count):
                    for start in product(statuses, repeat=count):
                        for safe in (True, False):
                            cases.append((shape, kinds, start, safe))
        if not EXHAUSTIVE:
            rng = random.Random(4)
            shapes = list(all_dag_shapes(3))
            for _ in range(300):
                cases.append((rng.choice(shapes), tuple(rng.choice(("task", "approval")) for _ in range(3)),
                              tuple(rng.choice(statuses) for _ in range(3)), rng.random() < 0.5))
        for shape, kinds, start, safe in cases:
            if any(kind == "approval" and status == "RUNNING" for kind, status in zip(kinds, start)):
                continue  # approvals never run
            with self.subTest(shape=shape, kinds=kinds, start=start, retry_safe=safe), Workspace() as workspace:
                engine = workspace.engine()
                engine.init("r", build_graph(shape, kinds, safe))
                for index, status in enumerate(start):
                    workspace.set_status("r", f"n{index}", status)
                predicted = []
                engine.run("r", succeed, 2,
                           preflight=lambda queued, runnable: predicted.extend(spec["id"] for spec in runnable))
                self.assertEqual(sorted(predicted), sorted(started_nodes(engine, "r")))

    def test_final_states_match_a_model_for_every_small_graph_and_failure_set(self):
        """I5, bounded exhaustive: every DAG up to 3 nodes (4 with BJM_EXHAUSTIVE=1), every set of failing
        tasks, retry-safe or not, ends as the model says: a node succeeds iff it does not fail and all its
        dependencies succeed; a failing node whose dependencies succeed ends FAILED (retry-safe) or
        UNCERTAIN; everything else stays PENDING."""
        for count in range(1, (4 if EXHAUSTIVE else 3) + 1):
            names = [f"n{index}" for index in range(count)]
            for shape in all_dag_shapes(count):
                for size in range(count + 1):
                    for failing in combinations(names, size):
                        for safe in (True, False):
                            with self.subTest(shape=shape, failing=failing, retry_safe=safe), Workspace() as workspace:
                                engine = workspace.engine()
                                engine.init("r", build_graph(shape, ["task"] * count, safe))

                                def handler(spec, inputs, failing=failing):
                                    if spec["id"] in failing:
                                        raise RuntimeError("fails")
                                    return {"node": spec["id"]}

                                final = engine.run("r", handler, 3)["nodes"]
                                expected = {}
                                for name, deps in zip(names, shape):
                                    if any(expected[dep] != "SUCCEEDED" for dep in deps):
                                        expected[name] = "PENDING"
                                    elif name in failing:
                                        expected[name] = "FAILED" if safe else "UNCERTAIN"
                                    else:
                                        expected[name] = "SUCCEEDED"
                                self.assertEqual({name: node["status"] for name, node in final.items()}, expected)


class EditInvariants(unittest.TestCase):
    def test_edit_invalidates_exactly_the_downstream_closure(self):
        """I6: a changed edit resets the node and everything that depends on it, and nothing else;
        an edit that changes nothing writes nothing."""
        def body(rng):
            graph = random_dag(rng, 1, 10)
            target = rng.choice(graph["nodes"])
            with Workspace() as workspace:
                engine = workspace.engine()
                engine.init("r", graph)
                engine.run("r", succeed, 3)
                before = len(engine.events("r"))
                engine.edit("r", target["id"], dict(target["inputs"]))
                self.assertEqual(len(engine.events("r")), before)
                engine.edit("r", target["id"], {"value": target["inputs"]["value"] + 10})
                invalidated = [event["node_id"] for event in engine.events("r", after=before)]
                self.assertEqual(invalidated, sorted(downstream(graph, target["id"])))
                final = engine.status("r")["nodes"]
                for name, node in final.items():
                    expected = "PENDING" if name in invalidated else "SUCCEEDED"
                    self.assertEqual(node["status"], expected)
                    self.assertEqual(node["revision"], 2 if name in invalidated else 1)

        for_all(self, 120, body)

    def test_an_upstream_change_refuses_the_old_approval_token(self):
        """I7: a token issued for some content cannot approve different content."""
        def body(rng):
            depth = rng.randint(1, 4)
            nodes = [{"id": f"t{index}", "deps": [f"t{index - 1}"] if index else [], "inputs": {"v": 0},
                      "retry_safe": True} for index in range(depth)]
            nodes.append({"id": "gate", "kind": "approval", "deps": [f"t{depth - 1}"]})
            with Workspace() as workspace:
                engine = workspace.engine()
                engine.init("r", {"version": "v", "nodes": nodes})
                old = engine.run("r", succeed, 2)["nodes"]["gate"]
                edited = f"t{rng.randrange(depth)}"
                engine.edit("r", edited, {"v": 1})
                engine.run("r", succeed, 2)
                with self.assertRaises(ValueError):
                    engine.approve("r", "gate", old["token"])
                new = engine.status("r")["nodes"]["gate"]
                self.assertNotEqual(new["fingerprint"], old["fingerprint"])
                engine.approve("r", "gate", new["token"])

        for_all(self, 60, body)

    def test_a_forged_fingerprint_is_refused(self):
        """I7b: the stored fingerprint must match the recomputed one, so a token for a row someone changed
        directly in the database is refused."""
        with Workspace() as workspace:
            engine = workspace.engine()
            engine.init("r", {"version": "v", "nodes": [
                {"id": "t", "inputs": {}, "retry_safe": True},
                {"id": "gate", "kind": "approval", "deps": ["t"]}]})
            token = engine.run("r", succeed, 1)["nodes"]["gate"]["token"]
            with closing(sqlite3.connect(workspace.path)) as db, db:
                db.execute("UPDATE nodes SET output = ? WHERE id = 't'", (json.dumps({"node": "forged"}),))
            with self.assertRaisesRegex(ValueError, "stale or invalid approval token"):
                engine.approve("r", "gate", token)


def random_json(rng, depth=0):
    choice = rng.randrange(7 if depth < 3 else 4)
    if choice == 0:
        return None
    if choice == 1:
        return rng.random() < 0.5
    if choice == 2:
        return rng.choice((rng.randint(-10**12, 10**12), rng.uniform(-1e6, 1e6)))
    if choice == 3:
        return "".join(rng.choice("ab汉字\n\"\\é\U0001F600") for _ in range(rng.randint(0, 6)))
    if choice in (4, 5):
        return [random_json(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    keys = [random_json(rng, 3) if rng.random() < 0.8 else "k" for _ in range(rng.randint(0, 4))]
    return {str(key): random_json(rng, depth + 1) for key in keys}


def shuffled(rng, value):
    if isinstance(value, dict):
        items = list(value.items())
        rng.shuffle(items)
        return {key: shuffled(rng, item) for key, item in items}
    if isinstance(value, list):
        return [shuffled(rng, item) for item in value]
    return value


class NodeLookupInvariants(unittest.TestCase):
    def test_only_the_exact_id_names_a_node(self):
        """SQLite would take the number 2 for "2"; a lone surrogate cannot even be looked up."""
        with Workspace() as workspace:
            engine = workspace.engine()
            engine.init("r", {"version": "1", "nodes": [{"id": "2", "kind": "approval"}, {"id": "?"}]})
            token = engine.run("r", lambda _node, _inputs: {})["nodes"]["2"]["token"]
            before = engine.status("r"), engine.events("r")
            for name in (2, 2.0, True, None, 2 ** 70, "02", "2 ", "\udcff", ["2"]):
                for call in (lambda: engine.approve("r", name, token), lambda: engine.reject("r", name, token),
                             lambda: engine.retry("r", name), lambda: engine.resolve("r", name, {}),
                             lambda: engine.edit("r", name, {"new": 1})):
                    with self.assertRaisesRegex(ValueError, "unknown node"):
                        call()
            self.assertEqual((engine.status("r"), engine.events("r")), before)


class EncodingInvariants(unittest.TestCase):
    def test_canonical_json_ignores_key_order_and_round_trips(self):
        """I8: fingerprints and approval digests hash _json, so it must not depend on key order and must
        decode back to the same value."""
        def body(rng):
            value = random_json(rng)
            text = bjm_engine._json(value)
            self.assertEqual(bjm_engine._json(shuffled(rng, value)), text)
            self.assertEqual(json.loads(text), value)
            self.assertEqual(bjm_engine._json(json.loads(text)), text)

        for_all(self, 500, body)

    def test_canonical_json_refuses_non_finite_numbers(self):
        """I8b: NaN and infinities would make equal outputs hash differently, so they are refused."""
        for number in (math.nan, math.inf, -math.inf):
            with self.assertRaises(ValueError):
                bjm_engine._json({"x": [number]})


DEFECTS = ("cycle", "unknown dep", "duplicate id", "duplicate dep", "bad kind", "retry_safe not bool",
           "retry_on_interrupt on approval", "inputs not object", "empty id")


class GraphValidationInvariants(unittest.TestCase):
    def test_valid_graphs_are_accepted_and_each_injected_defect_is_refused(self):
        """I9: _validated_graph accepts every well-formed DAG and refuses it after any single defect."""
        def body(rng):
            graph = random_dag(rng, 2, 8, kinds=("task", "approval"))
            normalized = bjm_engine._validated_graph(graph)
            self.assertEqual([node["id"] for node in normalized["nodes"]], [node["id"] for node in graph["nodes"]])
            defect = rng.choice(DEFECTS)
            broken = json.loads(json.dumps(graph))
            nodes = broken["nodes"]
            order = {node["id"]: index for index, node in enumerate(sorted(nodes, key=lambda n: int(n["id"][1:])))}
            first, last = sorted(nodes, key=lambda n: order[n["id"]])[0], sorted(nodes, key=lambda n: order[n["id"]])[-1]
            if defect == "cycle":
                last["deps"] = list(dict.fromkeys(last["deps"] + [first["id"]]))
                first["deps"] = list(dict.fromkeys(first["deps"] + [last["id"]]))
            elif defect == "unknown dep":
                rng.choice(nodes)["deps"].append("missing")
            elif defect == "duplicate id":
                nodes.append(dict(rng.choice(nodes)))
            elif defect == "duplicate dep":
                last["deps"] = [first["id"], first["id"]]
            elif defect == "bad kind":
                rng.choice(nodes)["kind"] = rng.choice(("Task", "job", "", None))
            elif defect == "retry_safe not bool":
                rng.choice(nodes)["retry_safe"] = rng.choice((1, "yes", None))
            elif defect == "retry_on_interrupt on approval":
                rng.choice(nodes).update(kind="approval", retry_on_interrupt=True)
            elif defect == "inputs not object":
                rng.choice(nodes)["inputs"] = rng.choice(([], "x", 1))
            else:
                rng.choice(nodes)["id"] = rng.choice(("", "  "))
            with self.assertRaises(ValueError, msg=defect):
                bjm_engine._validated_graph(broken)

        for_all(self, 400, body)


if __name__ == "__main__":
    unittest.main()
