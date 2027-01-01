#!/usr/bin/env python3
"""Compare the speed of two checkouts by measuring them in turn, so a slow spell of the machine hits both.

    python3 -B benchmarks/paired.py /path/to/old/checkout --only chain --rounds 30

Two baseline.py files taken an hour apart can differ by 10 to 15 percent without any change to the code.
Each round runs both checkouts on the same data, in alternating order. The interval is where the median of the
paired ratios lies with about 95% confidence, if the rounds are independent; if it contains 1, no change is shown.
On a noisy machine even that is not enough: compare the old checkout with a copy of itself first, and believe no
difference smaller than the one that shows.
"""

import argparse
from pathlib import Path
import statistics

import baseline
import contract


def interval(ratios):
    """The sign-test interval for a median: no assumption about how the ratios are spread."""
    ordered, count = sorted(ratios), len(ratios)
    skip = max(0, int((count - 1.96 * count ** 0.5) / 2))
    return ordered[skip], ordered[count - 1 - skip]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("old", type=Path)
    parser.add_argument("--new", type=Path, default=contract.ROOT)
    parser.add_argument("--only", action="append", choices=baseline.SCENARIOS)
    parser.add_argument("--rounds", type=int, default=10)
    args = parser.parse_args()
    roots = (args.old.resolve(), args.new.resolve())
    for root in roots:
        failed = contract.check(root)
        if failed:
            raise SystemExit(f"{root}: no numbers, the engine breaks its promises: {failed}")
    for name in args.only or baseline.SCENARIOS:
        rates, latencies = {root: [] for root in roots}, {root: [] for root in roots}
        for turn in range(args.rounds):
            for root in roots if turn % 2 else roots[::-1]:
                sample = baseline.measure(root, name, 20270101 + turn)
                rates[root].append(sample["operations"] / sample["seconds"])
                latencies[root] += sample["latencies"]
        old, new = roots
        ratios = [after / before for before, after in zip(rates[old], rates[new])]
        low, high = interval(ratios)
        print(f"{name:13} {statistics.median(rates[old]):9.1f} -> {statistics.median(rates[new]):9.1f}/s  "
              f"x{statistics.median(ratios):.3f} [{low:.3f}-{high:.3f}]  "
              f"p99 {baseline.percentile(latencies[old], 99) * 1000:.2f} -> {baseline.percentile(latencies[new], 99) * 1000:.2f} ms"
              f"{'  no change shown' if low <= 1 <= high else ''}", flush=True)


if __name__ == "__main__":
    main()
