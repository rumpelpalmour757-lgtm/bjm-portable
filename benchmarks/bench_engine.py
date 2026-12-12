#!/usr/bin/env python3
"""Measure Graph Runtime scheduling overhead on synthetic graphs with instant handlers.

The handlers return at once, so the numbers are the engine's own cost: SQLite reads and
writes, fingerprints, dispatch and bookkeeping. Real runs spend most of their time in the
handlers (model calls take seconds), so these figures bound overhead, not end-to-end time.

    python3 -B benchmarks/bench_engine.py            # default sizes
    python3 -B benchmarks/bench_engine.py --json     # machine-readable
    python3 -B benchmarks/bench_engine.py --engine old_engine.py   # time another engine file

Each figure is reported as P50 and P99 over --repeat fresh databases.
"""

import argparse
import importlib.util
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
Engine = None


def load_engine(path):
    spec = importlib.util.spec_from_file_location("bench_engine_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Engine


def wide(n):
    return {"version": "bench", "nodes": [
        {"id": f"t{i}", "inputs": {"text": f"x{i}"}, "retry_safe": True} for i in range(n)]}


def chain(n):
    return {"version": "bench", "nodes": [
        {"id": f"t{i}", "deps": [f"t{i - 1}"] if i else [], "inputs": {"i": i}, "retry_safe": True}
        for i in range(n)]}


def layered(width, depth):
    nodes = []
    for level in range(depth):
        for column in range(width):
            deps = [f"l{level - 1}_{c}" for c in range(width)] if level else []
            nodes.append({"id": f"l{level}_{column}", "deps": deps, "inputs": {"c": column},
                          "retry_safe": True})
    nodes.append({"id": "gate", "kind": "approval", "deps": [f"l{depth - 1}_{c}" for c in range(width)]})
    return {"version": "bench", "nodes": nodes}


def handler(spec, inputs):
    return {"text": spec["id"]}


def timed(fn):
    start = time.perf_counter()
    result = fn()
    return time.perf_counter() - start, result


def scenario(name, graph, workers, repeat):
    runs, edits, statuses, events = [], [], [], []
    for _ in range(repeat):
        with tempfile.TemporaryDirectory() as directory:
            engine = Engine(Path(directory) / "bench.sqlite3")
            engine.init("r", graph)
            elapsed, state = timed(lambda: engine.run("r", handler, workers))
            assert all(node["status"] in ("SUCCEEDED", "AWAITING_APPROVAL")
                       for node in state["nodes"].values()), name
            runs.append(elapsed)
            first = graph["nodes"][0]["id"]
            edits.append(timed(lambda: engine.edit("r", first, {"edited": True}))[0])
            statuses.append(timed(lambda: engine.status("r"))[0])
            events.append(timed(lambda: engine.events("r"))[0])
    row = {"scenario": name, "nodes": len(graph["nodes"]), "workers": workers, "samples": repeat}
    for label, samples in (("run", runs), ("edit", edits), ("status", statuses), ("events", events)):
        row[f"{label}_p50_s"], row[f"{label}_p99_s"] = percentiles(samples)
    return row


def percentiles(samples):
    """P50 and P99 with linear interpolation; with one sample both are that sample."""
    if len(samples) == 1:
        return samples[0], samples[0]
    cuts = statistics.quantiles(samples, n=100, method="inclusive")
    return statistics.median(samples), cuts[98]


SCENARIOS = {
    "wide-200": (lambda: wide(200), 4),
    "wide-1000": (lambda: wide(1000), 8),
    "chain-300": (lambda: chain(300), 2),
    "layered-20x10": (lambda: layered(20, 10), 8),
    "wide-3000": (lambda: wide(3000), 8),
    "chain-1500": (lambda: chain(1500), 2),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--only", action="append", choices=sorted(SCENARIOS))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--chain", type=int, action="append", default=[], metavar="N",
                        help="also time a chain of N nodes (repeatable), to show how cost grows with N")
    parser.add_argument("--engine", default=str(ROOT / "graph-runtime" / "engine.py"),
                        help="engine.py to time (default: this checkout's)")
    args = parser.parse_args()
    global Engine
    Engine = load_engine(args.engine)
    results = []
    names = args.only or ([] if args.chain else list(SCENARIOS))
    for size in args.chain:
        SCENARIOS[f"chain-{size}"] = (lambda size=size: chain(size), 2)
        names.append(f"chain-{size}")
    for name in names:
        build, workers = SCENARIOS[name]
        results.append(scenario(name, build(), workers, args.repeat))
        if not args.json:
            row = results[-1]
            print(f"{name:15} nodes={row['nodes']:5} n={row['samples']:3} "
                  + " ".join(f"{label}={row[label + '_p50_s']:.4f}/{row[label + '_p99_s']:.4f}s"
                             for label in ("run", "edit", "status", "events")), flush=True)
    if args.json:
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
