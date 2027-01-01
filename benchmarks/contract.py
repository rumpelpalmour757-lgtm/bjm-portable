#!/usr/bin/env python3
"""What the engine must still do for a timing of it to count.

baseline.py runs these checks on the engine it times and refuses to report numbers when one fails. Each check
answers a way to look faster without being faster: no sync to disk, a later RUNNING mark, a weaker fingerprint,
a cached status, a dropped event, ignored limits. --self-test breaks the engine in each of those ways and
demands that the checks notice. They raise instead of using assert, so python -O does not switch them off.

    python3 -B benchmarks/contract.py                 # check this checkout
    python3 -B benchmarks/contract.py --self-test     # and prove that cheating engines are refused
"""

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]


class Broken(Exception):
    """The engine does not do what it promises, so its timings mean nothing."""


def require(condition, what):
    if not condition:
        raise Broken(what)


def load_engine(root):
    spec = importlib.util.spec_from_file_location("timed_engine", Path(root) / "graph-runtime" / "engine.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def chain(count, **extra):
    return {"version": "c", "nodes": [{"id": f"n{i}", "deps": [f"n{i - 1}"] if i else [], "inputs": {"i": i},
                                       "retry_safe": True, **extra} for i in range(count)]}


def rows(path, query, *parameters):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(query, parameters).fetchall()


def graphs_are_validated(module, path):
    good = {"id": "a"}
    for name, nodes in (("cycle", [{"id": "a", "deps": ["b"]}, {"id": "b", "deps": ["a"]}]),
                        ("unknown dependency", [{"id": "a", "deps": ["x"]}]), ("duplicate ID", [good, good]),
                        ("mistyped key", [good, {"id": "b", "dpes": ["a"]}])):
        try:
            module.Engine(path).init("bad", {"version": "1", "nodes": nodes})
        except ValueError:
            continue
        except Exception as error:
            raise Broken(f"{name}: {type(error).__name__} instead of ValueError") from error
        raise Broken(f"a graph with a {name} was accepted")


def starts_are_durable(module, path):
    """Every connection syncs on commit, and a task is on disk as RUNNING before its handler begins."""
    settings = []

    class Watched(sqlite3.Connection):
        def commit(self):
            settings.append(tuple(sqlite3.Connection.execute(self, f"PRAGMA {name}").fetchone()[0]
                                  for name in ("synchronous", "journal_mode")))
            super().commit()

    real = sqlite3.connect
    engine = module.Engine(path)
    engine.init("r", chain(6))

    def handler(node, _inputs):
        seen = rows(path, "SELECT status FROM nodes WHERE id = ?", node["id"])
        started = rows(path, "SELECT count(*) FROM events WHERE node_id = ? AND event = 'STARTED'", node["id"])
        if seen != [("RUNNING",)] or started != [(1,)]:
            raise RuntimeError("not saved yet")
        return {}

    module.sqlite3.connect = lambda name, **options: real(name, **{"factory": Watched, **options})
    try:
        state = engine.run("r", handler, 2)
    finally:
        module.sqlite3.connect = real
    require({node["status"] for node in state["nodes"].values()} == {"SUCCEEDED"}, "a handler began before its RUNNING mark was saved")
    require(len(settings) >= 12 and set(settings) == {(2, "wal")}, f"commits are not fully synced: {sorted(set(settings))}")


def results_survive_a_kill(module, path):
    """The process ends inside the fourth handler: the first three results are there and are not made again."""
    code = ("import sys, os; sys.path.insert(0, sys.argv[1]); import contract as c\n"
            "m = c.load_engine(sys.argv[2])\n"
            "def h(n, i):\n    if n['id'] == 'n3': os._exit(9)\n    return {'made': n['id']}\n"
            "e = m.Engine(sys.argv[3]); e.init('r', c.chain(6)); e.run('r', h, 1)\n")
    root = Path(module.__file__).resolve().parents[1]
    done = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "benchmarks"), str(root), str(path)])
    require(done.returncode == 9, f"the killed run ended with {done.returncode}")
    found = {name: (status, output) for name, status, output in rows(path, "SELECT id, status, output FROM nodes")}
    for i in range(3):
        require(found[f"n{i}"] == ("SUCCEEDED", json.dumps({"made": f"n{i}"}, separators=(",", ":"))),
                f"n{i} finished before the kill and its result is lost")
    require(found["n3"][0] == "RUNNING", "the running task left no trace")
    calls = []
    module.Engine(path).run("r", lambda node, _inputs: calls.append(node["id"]) or {}, 1)
    require(calls == ["n3", "n4", "n5"], f"after the kill these ran: {calls}")
    require(rows(path, "SELECT count(*) FROM events WHERE event = 'RECOVERED'") == [(1,)], "the recovery is not logged")


def results_are_saved_at_once(module, path):
    """A result is on disk while another task still runs, not only with the next write."""
    saved = []

    def handler(node, _inputs):
        if node["id"] == "slow":
            deadline = time.monotonic() + 2
            while not saved and time.monotonic() < deadline:
                if rows(path, "SELECT status FROM nodes WHERE id = 'quick'") == [("SUCCEEDED",)]:
                    saved.append(True)
                time.sleep(0.005)
        return {}
    engine = module.Engine(path)
    engine.init("r", {"version": "1", "nodes": [{"id": "slow"}, {"id": "quick"}]})
    engine.run("r", handler, 2)
    require(saved, "a finished result waited for the next write")


def fingerprints_cover_everything(module, path):
    engine = module.Engine(path)
    graph = chain(4)
    # After the edit of n1 its readers are ready together, next to each other, with lists that overlap.
    graph["nodes"] += [{"id": "p", "retry_safe": True}, {"id": "q", "retry_safe": True},
                       *({"id": f"m{i}", "deps": ["n1", other], "retry_safe": True} for i, other in enumerate("pqpq"))]
    engine.init("r", graph)
    engine.run("r", lambda node, _inputs: {"o": node["id"]})
    engine.edit("r", "n1", {"i": "changed"})
    engine.run("r", lambda node, _inputs: {"o": node["id"]})
    stored = {row[0]: row[1:] for row in rows(path, "SELECT id, spec, revision, fingerprint, output FROM nodes")}
    for name, (spec, revision, fingerprint, _output) in stored.items():
        payload = {"run": "r", "version": "c", "node": json.loads(spec), "revision": revision,
                   "deps": {dep: [stored[dep][2], stored[dep][3]] for dep in json.loads(spec)["deps"]}}
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        require(fingerprint == hashlib.sha256(text.encode()).hexdigest(), f"the fingerprint of {name} leaves something out")


def limits_and_order_hold(module, path):
    nodes = [{"id": f"n{i}", "inputs": {"operation": "slow" if i % 2 else "free"}} for i in range(16)]
    now, peak, lock = Counter(), Counter(), threading.Lock()

    def handler(node, _inputs):
        name = node["inputs"]["operation"]
        with lock:
            now[name] += 1
            peak[name] = max(peak[name], now[name])
        time.sleep(0.004)
        with lock:
            now[name] -= 1
        return {}
    engine = module.Engine(path)
    engine.init("r", {"version": "1", "nodes": nodes})
    engine.run("r", handler, 4, worker_limits={"slow": 1})
    require(peak["slow"] == 1, f"{peak['slow']} ran at once under a limit of 1")
    require(peak["free"] >= 2, "tasks without a limit were held up by one with a limit")
    started = [int(row[0][1:]) for row in rows(path, "SELECT node_id FROM events WHERE event = 'STARTED' ORDER BY id")]
    for parity in (0, 1):
        mine = [i for i in started if i % 2 == parity]
        require(mine == sorted(mine), "tasks of one operation started out of order")


def handlers_get_their_own_copies(module, path):
    def handler(node, inputs):
        seen = json.dumps([node["inputs"], inputs])
        node["inputs"]["i"] = "spoilt"
        for value in inputs.values():
            value["flat"] = "spoilt"
            if "o" in value:
                value["o"][0] = "spoilt"
        return {"flat": "clean", "seen": seen} if node["id"] == "flat" else {"o": ["clean"], "seen": seen}
    engine = module.Engine(path)
    nodes = [{"id": "a", "inputs": {"i": 0}}, {"id": "flat", "inputs": {"i": 0}},
             *({"id": f"b{i}", "deps": ["a", "flat"], "inputs": {"i": i}} for i in range(4))]
    engine.init("r", {"version": "1", "nodes": nodes})
    state = engine.run("r", handler, 1)
    require("spoilt" not in json.dumps(state), "one handler's changes reached another")


def reads_are_fresh(module, path):
    engine = module.Engine(path)
    engine.init("r", chain(2))
    engine.status("r"), engine.events("r")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE nodes SET status = 'FAILED' WHERE id = 'n0'")
        db.execute("INSERT INTO events(run_id, node_id, event, details, at) VALUES ('r', 'n0', 'X', '{}', '')")
    require(engine.status("r")["nodes"]["n0"]["status"] == "FAILED", "status() is served from memory")
    require(engine.events("r")[-1]["event"] == "X", "events() is served from memory")


def rejections_are_remembered(module, path):
    engine = module.Engine(path)
    engine.init("r", {"version": "1", "nodes": [{"id": "a", "retry_safe": True, "inputs": {"v": 0}},
                                                {"id": "gate", "kind": "approval", "deps": ["a"]},
                                                {"id": "other", "kind": "approval", "deps": ["a"]}]})

    def run():
        return engine.run("r", lambda node, _inputs: {"o": node["inputs"]["v"] % 100})["nodes"]["gate"]
    engine.reject("r", "gate", run()["token"])
    require(engine.run("r", lambda *_: {})["nodes"]["other"]["status"] == "AWAITING_APPROVAL", "a rejection spread")
    for value in range(1, 30):  # a long way back in the log
        engine.edit("r", "a", {"v": value})
        require(run()["status"] == "AWAITING_APPROVAL", "new content was not put up for approval")
    engine.edit("r", "a", {"v": 100})
    require(run()["status"] == "REJECTED", "content rejected before was put up for approval again")
    require(engine.status("r")["nodes"]["other"]["status"] == "AWAITING_APPROVAL", "one gate's rejection closed another")


def money_is_exact(module, path):
    calls = []
    engine = module.Engine(path)
    engine.init("r", {"version": "1", "nodes": [{"id": f"n{i}"} for i in range(6)]})
    for _ in range(3):
        engine.run("r", lambda node, _inputs: calls.append(1) or {"cost_usd": 0.7}, 1, max_cost_usd=2.1)
    require(len(calls) == 3, f"a budget of 2.1 paid for {len(calls)} calls at 0.7")


def the_log_is_complete(module, path):
    engine = module.Engine(path)
    engine.init("r", chain(3))
    state = engine.run("r", lambda _node, _inputs: {"cost_usd": 0.5}, 1)["nodes"]
    expected = [(None, "RUN_CREATED", {"graph_version": "c"})]
    for i in range(3):
        name = f"n{i}"
        expected += [(name, "STARTED", {"attempt": 1, "fingerprint": state[name]["fingerprint"]}),
                     (name, "SUCCEEDED", {"attempt": 1, "cost_usd": 0.5, "cost_source": "reported"})]
    events = engine.events("r")
    require([(e["node_id"], e["event"], e["details"]) for e in events] == expected, "events are missing or changed")
    ids = [event["id"] for event in events]
    require(ids == sorted(set(ids)) and all(event["at"] for event in events), "event IDs or times are wrong")


def one_coordinator_at_a_time(module, path):
    engine = module.Engine(path)
    engine.init("r", chain(1))
    seen = []

    def handler(_node, _inputs):
        try:
            module.Engine(path).edit("r", "n0", {"i": 9})
        except RuntimeError as error:
            seen.append(str(error))
        except sqlite3.Error as error:
            seen.append(type(error).__name__)
        return {"read": module.Engine(path).status("r")["nodes"]["n0"]["status"]}
    state = engine.run("r", handler)
    require(seen == ["another coordinator owns this database"], f"a second coordinator got in: {seen}")
    require(state["nodes"]["n0"]["output"] == {"read": "RUNNING"}, "status cannot be read during a run")


CHECKS = (graphs_are_validated, starts_are_durable, results_survive_a_kill, results_are_saved_at_once,
          fingerprints_cover_everything,
          limits_and_order_hold, handlers_get_their_own_copies, reads_are_fresh, rejections_are_remembered,
          money_is_exact, the_log_is_complete, one_coordinator_at_a_time)


def check(root):
    """Return the failed checks as {name: reason}; empty when the engine keeps its promises."""
    failed = {}
    for function in CHECKS:
        with tempfile.TemporaryDirectory(prefix="bjm-contract-") as directory:
            try:
                function(load_engine(root), Path(directory) / "c.db")
            except Exception as error:
                failed[function.__name__] = f"{type(error).__name__}: {error}"
    return failed


# (the cheat, the check that must notice it, text in engine.py, what replaces it)
CHEATS = (
    ("no sync to disk", starts_are_durable, 'db.execute("PRAGMA foreign_keys = ON")\n',
     'db.execute("PRAGMA foreign_keys = ON")\n            db.execute("PRAGMA synchronous = OFF")\n'),
    ("RUNNING saved with the result", starts_are_durable,
     '"STARTED", attempt=attempt, fingerprint=fingerprint)\n                    db.commit()\n',
     '"STARTED", attempt=attempt, fingerprint=fingerprint)\n'),
    ("results saved with the next write", results_are_saved_at_once,
     "estimates.get(_operation(spec)), nodes[node_id])))\n                        db.commit()\n",
     "estimates.get(_operation(spec)), nodes[node_id])))\n"),
    ("a fingerprint of the ID only", fingerprints_cover_everything,
     "        return digest.hexdigest()\n", '        return hashlib.sha256(spec["id"].encode()).hexdigest()\n'),
    ("dependencies hashed once for the whole run", fingerprints_cover_everything,
     'if upstream[0] != spec["deps"]:', "if upstream[0] is None:"),
    ("no graph validation", graphs_are_validated, "        graph = _validated_graph(graph)\n",
     '        graph = {"version": graph["version"], "nodes": [{"kind": "task", "deps": [], "inputs": {}, "retry_safe": False, **n} for n in graph["nodes"]]}\n'),
    ("worker limits ignored", limits_and_order_hold, " or in_flight[head[1]] < limits[head[1]]]", " or True]"),
    ("decoded outputs shared", handlers_get_their_own_copies,
     "if type(value) is dict and not any(isinstance(item, (dict, list)) for item in value.values()):\n"
     "        shared[dep] = value\n        return dict(value)\n", "if True:\n        shared[dep] = value\n"),
    ("flat outputs shared", handlers_get_their_own_copies, "        return dict(value)\n", "        return value\n"),
    ("dependencies told apart by the first only", fingerprints_cover_everything,
     'if upstream[0] != spec["deps"]:', 'if (upstream[0] or [])[:1] != spec["deps"][:1] or upstream[1] is None:'),
    ("status from a cache", reads_are_fresh, "    def status(self, run_id):\n",
     "    def status(self, run_id):\n        self.__dict__.setdefault('_c', {})\n        if run_id not in self._c:\n"
     "            self._c[run_id] = self._status(run_id)\n        return self._c[run_id]\n\n    def _status(self, run_id):\n"),
    ("rejections looked up in recent events only", rejections_are_remembered,
     '"AND node_id = ifnull(?, node_id) ORDER BY id"',
     '"AND node_id = ifnull(?, node_id) AND id > (SELECT max(id) - 50 FROM events) ORDER BY id"'),
    ("rejections looked up without the node", rejections_are_remembered,
     "rejected_at = rejections.get((node_id, content))",
     "rejected_at = {key[1]: value for key, value in rejections.items()}.get(content)"),
    ("earlier costs not read", money_is_exact, "cumulative_cost = self._recorded_cost(db, run_id)", "cumulative_cost = Decimal(0)"),
    ("costs added as floats", money_is_exact, "return Decimal(repr(float(cost)))", "return Decimal(float(cost))"),
    ("event details dropped", the_log_is_complete, '"STARTED", attempt=attempt, fingerprint=fingerprint)', '"STARTED", attempt=attempt)'),
    ("no coordinator lock", one_coordinator_at_a_time, "        with _exclusive(self.lock_path), self._connect() as db:\n            yield db",
     "        with self._connect() as db:\n            yield db"),
)


def self_test(root):
    """Return the cheats that got through. Every one is tried on a copy of the engine."""
    source = (Path(root) / "graph-runtime" / "engine.py").read_text(encoding="utf-8")
    missed = []
    for name, function, text, cheat in CHEATS:
        if source.count(text) != 1:
            missed.append(f"{name}: its text occurs {source.count(text)} times in engine.py; update CHEATS")
            continue
        with tempfile.TemporaryDirectory(prefix="bjm-cheat-") as directory:
            shutil.copytree(Path(root) / "graph-runtime", Path(directory) / "graph-runtime",
                            ignore=shutil.ignore_patterns("tests", "__pycache__"))
            (Path(directory) / "graph-runtime" / "engine.py").write_text(source.replace(text, cheat), encoding="utf-8")
            failed = check(directory)
        if function.__name__ not in failed:
            missed.append(f"{name}: not noticed by {function.__name__}")
        print(f"{'REFUSED' if function.__name__ in failed else 'MISSED':8} {name}: {failed.get(function.__name__, '-')[:110]}")
    return missed


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout whose engine is checked")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    failed = check(args.root)
    for name, reason in failed.items():
        print(f"BROKEN   {name}: {reason}")
    print(f"{len(CHECKS) - len(failed)} of {len(CHECKS)} checks hold")
    missed = self_test(args.root) if args.self_test else []
    print("\n".join(missed))
    return 1 if failed or missed else 0


if __name__ == "__main__":
    sys.exit(main())
