#!/usr/bin/env python3
"""Throughput, P99 latency, peak memory, work done and code size of one checkout, for before-and-after comparison.

    python3 -B benchmarks/baseline.py --out before.json
    python3 -B benchmarks/baseline.py --root /path/to/other/checkout --out after.json
    python3 -B benchmarks/baseline.py --compare before.json after.json
    python3 -B benchmarks/baseline.py --growth          # how time grows when the graph doubles

Run both measurements with this same script, on the same idle machine. The engine must first pass contract.py,
and every scenario checks the results of what it timed; a failure stops the script without numbers.

Every sample is a fresh process with a fresh database, so peak memory belongs to that sample alone. Handlers
return at once: the figures are the engine's own cost, while real model calls take seconds. Clock times vary
with the machine: measure the same checkout twice to learn by how much before believing a small change. With fewer
than 100 latencies the "P99" is simply the slowest one, and is labelled max. The counters (commits, SQLite steps, bytes hashed) come from a separate untimed pass and do not.
"""

import argparse
import ast
from contextlib import closing
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import random
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import tokenize

import contract
from contract import ROOT, require

KB100 = 100_000
VM_STEP = 100


def text(rng, size):
    """Text no cache, interning or compression can shortcut; about a third of it is not ASCII."""
    alphabet = "abcdefghijklmnopqrstuvwxyz \n\"\\" + "\u6587\u5b57\u5ba1\u7a3f\u7ae0\u8282\u4eba\u7269\u60c5\u8282\u524d\u540e\u77db\u76fe"
    return "".join(rng.choices(alphabet, k=size))


def percentile(samples, share):
    """The smallest sample that at least this share of the samples does not exceed."""
    ordered = sorted(samples)
    return ordered[max(0, -(-len(ordered) * share // 100) - 1)]


class Sample:
    """One process, one database. Scenarios add what they time to seconds, operations and latencies."""

    def __init__(self, root, directory, rng, counting):
        self.root, self.path, self.rng = Path(root), Path(directory) / "b.db", rng
        self.module = contract.load_engine(root)
        self.seconds, self.operations, self.latencies, self.counters = 0.0, 0, [], {}
        self.returned, self.entered = {}, []
        if counting:
            self.count()

    def count(self):
        counters = self.counters = {"commits": 0, "sqlite_steps": 0, "hashed_bytes": 0}
        connect, sha256 = sqlite3.connect, hashlib.sha256

        class Counted(sqlite3.Connection):
            def commit(self):
                counters["commits"] += 1
                super().commit()

        def counted_connect(name, **options):
            db = connect(name, **{"factory": Counted, **options})
            db.set_progress_handler(lambda: counters.__setitem__("sqlite_steps", counters["sqlite_steps"] + VM_STEP), VM_STEP)
            return db

        class CountedHash:
            """A hash object that also counts what reaches it through update() and through its copies."""

            def __init__(self, digest):
                self.digest, self.hexdigest = digest, digest.hexdigest

            def update(self, data):
                counters["hashed_bytes"] += len(data)
                self.digest.update(data)

            def copy(self):
                return CountedHash(self.digest.copy())

        def counted_sha256(data=b""):
            digest = CountedHash(sha256())
            digest.update(data)
            return digest
        self.module.sqlite3 = type("sqlite3", (), {**vars(sqlite3), "connect": staticmethod(counted_connect)})
        self.module.hashlib = type("hashlib", (), {"sha256": staticmethod(counted_sha256)})

    def timed(self, call, operations=1, latency=True):
        start = time.perf_counter()
        result = call()
        elapsed = time.perf_counter() - start
        self.seconds += elapsed
        self.operations += operations
        if latency:
            self.latencies.append(elapsed)
        return result

    def engine(self, nodes, run_id="r"):
        engine = self.module.Engine(self.path)
        engine.init(run_id, {"version": "b", "nodes": nodes})
        return engine

    def run(self, engine, nodes, workers, size=12, **options):
        """Time one run, and check that every handler got its parents' results and every result was stored."""
        made = {node["id"]: text(self.rng, size) for node in nodes if node.get("kind") != "approval"}
        received = {}

        def handler(node, inputs):
            self.entered.append(time.perf_counter())
            # Compared here and let go: keeping the texts would count the benchmark's memory as the engine's.
            received[node["id"]] = inputs == {dep: {"text": made[dep]} for dep in node["deps"]}
            return {"text": made[node["id"]]}
        state = self.timed(lambda: engine.run("r", handler, workers, **options), len(made), latency=False)
        self.latencies += [after - before for before, after in zip(self.entered, self.entered[1:])]
        require(len(self.entered) == len(made), "a task ran twice or not at all")
        for node in nodes:
            if node["id"] in made:
                require(state["nodes"][node["id"]]["output"] == {"text": made[node["id"]]}, "a result is wrong")
                require(received[node["id"]], "an input is wrong")
        with closing(sqlite3.connect(self.path)) as db:
            kept = db.execute("SELECT count(*), sum(status = 'SUCCEEDED') FROM nodes WHERE run_id = 'r' AND output IS NOT NULL").fetchone()
        require(kept == (len(made), len(made)), "results are missing from the database")
        return state


def tasks(sample, count, **inputs):
    return [{"id": f"n{i}-{sample.rng.randrange(10 ** 6)}", "inputs": {"i": i, **inputs}, "retry_safe": True} for i in range(count)]


def linked(nodes):
    for before, node in zip(nodes, nodes[1:]):
        node["deps"] = [before["id"]]
    return nodes


def wide(sample, count=2000):
    """Independent tasks: the cost of starting and recording one task."""
    nodes = tasks(sample, count)
    sample.run(sample.engine(nodes), nodes, 8)


def chain(sample, count=1000):
    """Each task waits for the one before it."""
    nodes = linked(tasks(sample, count))
    sample.run(sample.engine(nodes), nodes, 2)


def limited(sample, count=1000):
    """Every task belongs to one operation limited to one at a time, as with --claude-workers 1."""
    nodes = tasks(sample, count, operation="review")
    sample.run(sample.engine(nodes), nodes, 4, worker_limits={"review": 1})


def fan_in(sample, width=12, depth=3):
    """Every task reads all 100 KB results of the layer before it."""
    nodes = tasks(sample, width * depth)
    for i, node in enumerate(nodes[width:], width):
        first = (i // width - 1) * width
        node["deps"] = [other["id"] for other in nodes[first:first + width]]
    sample.run(sample.engine(nodes), nodes, 4, size=KB100)


def big_inputs(sample, count=60):
    """Each task carries a 100 KB manuscript in its inputs."""
    nodes = tasks(sample, count)
    for node in nodes:
        node["inputs"]["text"] = text(sample.rng, KB100)
    sample.run(sample.engine(nodes), nodes, 4)


def approvals(sample, count=400):
    """Each task has its own approval: issue all tokens in one run, then approve one by one (the latency)."""
    nodes = tasks(sample, count)
    gates = [{"id": f"gate-{node['id']}", "kind": "approval", "deps": [node["id"]]} for node in nodes]
    engine = sample.engine(nodes + gates)
    state = sample.run(engine, nodes + gates, 8)
    sample.latencies.clear()
    for gate in gates:
        after = sample.timed(lambda: engine.approve("r", gate["id"], state["nodes"][gate["id"]]["token"]), 0)
        require(after["nodes"][gate["id"]]["status"] == "SUCCEEDED", "an approval was not stored")


def history(sample, owner, gates=False):
    nodes = tasks(sample, 20)
    if gates:
        nodes += [{"id": f"gate-{node['id']}", "kind": "approval", "deps": [node["id"]]} for node in nodes]
    engine = sample.engine(nodes)
    if owner != "r":
        engine.init(owner, {"version": "b", "nodes": nodes})
    details = json.dumps({"attempt": 0, "error": "TimeoutError"}, separators=(",", ":"))
    with closing(sqlite3.connect(sample.path)) as db, db:
        db.executemany("INSERT INTO events(run_id, node_id, event, details, at) VALUES (?, ?, 'FAILED', ?, '2027-01-01')",
                       ((owner, nodes[i % 20]["id"], details) for i in range(40_000)))
    sample.run(engine, nodes, 2)
    last = engine.events("r")[-1]["id"]
    require(engine.events("r", after=last - 1)[-1]["id"] == last, "the end of the log cannot be read")


def own_history(sample):
    """A short run that already has 40,000 events of its own."""
    history(sample, "r")


def other_history(sample):
    """The same short run, with an approval behind each task, next to another run's 40,000 events."""
    history(sample, "other", gates=True)


def edit_cycle(sample, count=200):
    """Change one task of a finished run and run again, over and over: the daily loop of a reviewer."""
    nodes = tasks(sample, count)
    engine = sample.engine(nodes)
    engine.run("r", lambda _node, _inputs: {"text": "first"}, 8)
    for turn in range(60):
        name = sample.rng.choice(nodes)["id"]

        def once():
            engine.edit("r", name, {"turn": turn})
            return engine.run("r", lambda _node, _inputs: {"text": turn}, 1)
        node = sample.timed(once)["nodes"][name]
        require(node["output"] == {"text": turn} and node["revision"] > 1, "an edit was not redone")


def reading(sample, count=40):
    """status() of a finished run whose tasks made 100 KB each."""
    nodes = tasks(sample, count)
    engine = sample.engine(nodes)
    made = {node["id"]: {"text": text(sample.rng, KB100)} for node in nodes}
    engine.run("r", lambda node, _inputs: made[node["id"]], 4)
    for _ in range(40):
        state = sample.timed(lambda: engine.status("r"))
        require({name: node["output"] for name, node in state["nodes"].items()} == made, "status is wrong")


def command_line(sample, arguments=("status",)):
    """One `status` command on 20 tasks, start of Python included. Most of it is not the engine: see cli_floor."""
    nodes = tasks(sample, 20)
    sample.engine(nodes)
    command = [sys.executable, "-B", str(sample.root / "graph-runtime" / "workflow.py"), "--db", str(sample.path), "--run-id", "r"]
    for _ in range(12):
        done = sample.timed(lambda: subprocess.run([*command, *arguments], capture_output=True, encoding="utf-8"))
        require(done.returncode == 0, done.stderr)
        if arguments == ("status",):
            require(list(json.loads(done.stdout)["nodes"]) == [node["id"] for node in nodes], "the command printed something else")


def cli_floor(sample):
    """`status --help`: the same program with no work, the floor under command_line."""
    command_line(sample, ("status", "--help"))


def blind_review(sample, size=1_500_000):
    """Search two texts of 1.5 million characters for version markers."""
    spec = contract.importlib.util.spec_from_file_location("timed_blind_review", sample.root / "scripts" / "blind_review.py")
    module = contract.importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    folder = sample.path.parent
    outputs = [text(sample.rng, size), text(sample.rng, size)]
    paths = [folder / name for name in ("brief-text", "first-output-text", "second-output-text")]
    for path, content in zip(paths, ("brief", *outputs)):
        path.write_bytes(content.encode())
    texts = sample.timed(lambda: module.read_inputs(*paths, ["runs/v2", "\u65b0\u6d41\u7a0b"]), 1)
    require([texts["baseline"], texts["candidate"]] == outputs, "the material was changed")
    paths[2].write_bytes((outputs[1] + "runs\\u002Fv\u200b2").encode())
    try:
        module.read_inputs(*paths, ["runs/v2"])
    except ValueError:
        return
    require(False, "a hidden marker got through")


SCENARIOS = {function.__name__: function for function in (
    wide, chain, limited, fan_in, big_inputs, approvals, own_history, other_history, edit_cycle, reading, command_line, cli_floor, blind_review)}


def child(root, name, seed, counting, count):
    with tempfile.TemporaryDirectory(prefix="bjm-baseline-") as directory:
        sample = Sample(root, directory, random.Random(seed), counting)
        SCENARIOS[name](sample, *([count] if count else []))
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1 if sys.platform != "darwin" else 1024)
        except ImportError:
            peak = None  # Windows
        print(json.dumps({"seconds": sample.seconds, "operations": sample.operations, "latencies": sample.latencies,
                          "peak_kb": peak, "counters": sample.counters}))


def measure(root, name, seed, counting=False, count=0):
    done = subprocess.run([sys.executable, "-B", __file__, "--root", str(root),
                           "--child", name, str(seed), str(int(counting)), str(count)],
                          capture_output=True, encoding="utf-8")
    if done.returncode:
        raise SystemExit(f"{name}: no numbers, the sample failed\n{done.stderr[-2000:]}")
    return json.loads(done.stdout)


def code_size(root):
    """Lines that hold code, and the structure of it, for every program file. Structure does not shrink when lines are joined."""
    result = {}
    for path in sorted([*(Path(root) / "graph-runtime").glob("*.py"), *(Path(root) / "scripts").glob("*.py")]):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        documentation = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and ast.get_docstring(node, clean=False) is not None:
                documentation.update(range(node.body[0].lineno, node.body[0].end_lineno + 1))
        lines = set()
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type not in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER):
                lines.update(range(token.start[0], token.end[0] + 1))
        nodes = list(ast.walk(tree))
        result[path.relative_to(root).as_posix()] = {
            "code_lines": len(lines - documentation),
            "functions": sum(isinstance(node, (ast.FunctionDef, ast.Lambda)) for node in nodes),
            "branches": sum(isinstance(node, (ast.If, ast.IfExp, ast.For, ast.While, ast.ExceptHandler, ast.comprehension))
                            + (len(node.values) - 1 if isinstance(node, ast.BoolOp) else 0) for node in nodes),
            "syntax_nodes": len(nodes),
        }
    result["total"] = {key: sum(row[key] for row in result.values()) for key in next(iter(result.values()))}
    return result


def growth(root, seed):
    """Seconds for each size, and the exponent of the last doubling: 1 is linear, 2 is quadratic."""
    for name, sizes in (("wide", (1000, 2000, 4000)), ("chain", (1000, 2000, 4000)), ("limited", (1000, 2000, 4000)),
                        ("approvals", (200, 400, 800)), ("fan_in", (8, 16, 32))):
        seconds = [min(measure(root, name, seed + turn, count=size)["seconds"] for turn in range(2)) for size in sizes]
        print(f"{name:10} " + "  ".join(f"{size}: {value:6.2f}s" for size, value in zip(sizes, seconds))
              + f"  exponent {math.log2(seconds[-1] / seconds[-2]):.2f}", flush=True)


def digest(*paths):
    return hashlib.sha256(b"".join(Path(path).read_bytes() for path in paths)).hexdigest()


def baseline(root, names, repeat, seed):
    print("contract.py:", end=" ", flush=True)
    failed = contract.check(root)
    if failed:
        raise SystemExit("no numbers, the engine breaks its promises:\n" + "\n".join(f"{k}: {v}" for k, v in failed.items()))
    print(f"{len(contract.CHECKS)} checks hold")
    samples = {name: [] for name in names}
    for turn in range(repeat):  # round by round, so a slow spell of the machine does not fall on one scenario
        for name in names:
            samples[name].append(measure(root, name, seed + turn))
    result = {}
    for name in names:
        rates = [sample["operations"] / sample["seconds"] for sample in samples[name]]
        latencies = [value for sample in samples[name] for value in sample["latencies"]]
        result[name] = {
            "per_second": statistics.median(rates), "per_second_range": [min(rates), max(rates)],
            "p50_ms": percentile(latencies or [0], 50) * 1000, "p99_ms": percentile(latencies or [0], 99) * 1000,
            "latency_samples": len(latencies), "peak_mb": max(sample["peak_kb"] or 0 for sample in samples[name]) / 1024,
            "counters": measure(root, name, seed, counting=True)["counters"],
        }
        row = result[name]
        print(f"{name:13} {row['per_second']:9.1f}/s [{min(rates):.1f}-{max(rates):.1f}]  p50 {row['p50_ms']:8.2f}  "
              f"{'p99' if len(latencies) >= 100 else 'max'} {row['p99_ms']:8.2f} ms (n={row['latency_samples']})  peak {row['peak_mb']:6.1f} MB  {row['counters']}", flush=True)
    size = code_size(root)
    for name, row in size.items():
        print(f"{name:34} " + "  ".join(f"{key} {value}" for key, value in row.items()))
    return {"scenarios": result, "code": size, "seed": seed, "repeat": repeat,
            "checker_sha256": digest(__file__, contract.__file__),
            "engine_sha256": digest(Path(root) / "graph-runtime" / "engine.py"),
            "machine": {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "cpus": os.cpu_count(),
                        "system": platform.platform(), "load_before": os.getloadavg()[0] if hasattr(os, "getloadavg") else None}}


def compare(before, after):
    for key in ("checker_sha256", "seed", "repeat"):
        require(before[key] == after[key], f"the two files were not measured the same way: {key} differs")
    require(before["machine"]["python"] == after["machine"]["python"], "the two files come from different Pythons")
    print(f"{'':13} {'throughput':>22} {'p99 ms':>22} {'peak MB':>18}")
    for name, old in before["scenarios"].items():
        new = after["scenarios"][name]
        print(f"{name:13} " + " ".join(f"{old[key]:8.1f} -> {new[key]:8.1f} (x{new[key] / old[key] if old[key] else 0:.2f})"
                                       for key in ("per_second", "p99_ms", "peak_mb")))
        low, high = old["per_second_range"]
        if low <= new["per_second"] <= high:
            print(f"{'':13} throughput is within the spread of the old samples: no change shown")
        if old["counters"] != new["counters"]:
            print(f"{'':13} work: {old['counters']} -> {new['counters']}")
    for key, old in before["code"]["total"].items():
        print(f"{key:13} {old} -> {after['code']['total'][key]} ({after['code']['total'][key] / old - 1:+.0%})")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout to measure (default: this one)")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--seed", type=int, default=20270101)
    parser.add_argument("--only", action="append", choices=SCENARIOS)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    parser.add_argument("--growth", action="store_true")
    parser.add_argument("--child", nargs=4, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        child(args.root, args.child[0], int(args.child[1]), args.child[2] == "1", int(args.child[3]))
    elif args.compare:
        compare(*(json.loads(path.read_text(encoding="utf-8")) for path in args.compare))
    elif args.growth:
        growth(args.root.resolve(), args.seed)
    else:
        result = baseline(args.root.resolve(), args.only or list(SCENARIOS), args.repeat, args.seed)
        if args.out:
            args.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
