#!/usr/bin/env python3
"""Run an SQLite-backed BJM graph with local and opt-in Claude/Codex CLI reviewers."""

import argparse
import hashlib
import inspect
import json
import math
from pathlib import Path
import shutil
import signal
import sqlite3
import sys
import threading
import time

from engine import Engine, InputRejected
from claude_review import OPERATION
from reviewers import CODEX_OPERATION, get_reviewer, utf8_stdio


def demo_handler(fail_before):
    def handle(node, dependencies):
        node_id = node["id"]
        if node_id == fail_before:
            raise TimeoutError("simulated timeout before any external action")
        inputs = node["inputs"]
        delay = inputs.get("delay_seconds", 0)
        if type(delay) not in (int, float) or not 0 <= delay <= 30:
            raise InputRejected("delay_seconds must be between 0 and 30")
        if delay:
            time.sleep(delay)
        operation = inputs.get("operation", "draft")
        if operation == "review":
            if len(dependencies) != 1:
                raise InputRejected("a demo review needs exactly one draft")
            draft_id, draft = next(iter(dependencies.items()))
            text = draft.get("text")
            if not isinstance(text, str) or not text.strip():
                raise InputRejected("demo review requires nonempty draft text")
            return {
                "verdict": "PASS",
                "reviewed_node": draft_id,
                "artifact_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "method": "simulated-review",
            }
        if operation != "draft":
            raise InputRejected(f"unknown demo operation: {operation}")
        text = inputs.get("text")
        if not isinstance(text, str) or not text.strip():
            raise InputRejected("demo draft requires nonempty text")
        return {"text": text, "method": "simulated-builder"}

    return handle


def _unique_keys(pairs):
    """Refuse a repeated key: Python would keep only the last, and a repeated deps could drop an approval."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def object_argument(value):
    try:
        data = json.loads(value, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    if not isinstance(data, dict):
        raise argparse.ArgumentTypeError("provide a JSON object")
    return data


def parser_for_cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init").add_argument("graph", type=Path)
    run = commands.add_parser("run")
    run.add_argument("--workers", type=int, default=2)
    run.add_argument("--claude", action="store_true", help="allow declared review nodes to send inputs to Claude Code")
    run.add_argument("--claude-workers", type=int, metavar="N",
                     help="limit concurrent Claude Code review nodes within the worker pool")
    run.add_argument("--codex", action="store_true", help="allow declared codex-review nodes to send inputs to Codex CLI")
    run.add_argument("--codex-workers", type=int, metavar="N",
                     help="limit concurrent Codex review nodes within the worker pool")
    run.add_argument("--max-cost-usd", type=float, metavar="USD",
                     help="stop dispatching new tasks once cumulative recorded cost reaches USD")
    run.add_argument("--call-cost-estimate-usd", type=float, metavar="USD",
                     help="with --max-cost-usd, charge USD for each Claude or Codex review attempt that "
                          "reports no cost (every Codex review; failed, timed-out or cancelled calls)")
    run.add_argument("--run-timeout", type=float, metavar="SECONDS",
                     help="stop the run and cancel active reviewers after SECONDS")
    run.add_argument("--fail-before", metavar="NODE", help="simulate a timeout in the demo adapter")
    commands.add_parser("status")
    events = commands.add_parser("events")
    events.add_argument("--after", metavar="ID", type=int, help="return events with an ID greater than ID")
    events.add_argument("--limit", metavar="N", type=int, help="return at most N events when --after is set")
    commands.add_parser("retry").add_argument("node")
    edit = commands.add_parser("edit")
    edit.add_argument("node")
    edit.add_argument("inputs", type=object_argument)
    approve = commands.add_parser("approve")
    approve.add_argument("node")
    approve.add_argument("token")
    approve.add_argument("--by", dest="reviewer", help="reviewer identity recorded with this approval")
    approve.add_argument("--note", help="optional note recorded with this approval")
    reject = commands.add_parser("reject")
    reject.add_argument("node")
    reject.add_argument("token")
    reject.add_argument("--reason", help="explicit reason recorded with this rejection")
    reject.add_argument("--by", dest="reviewer", help="reviewer identity recorded with this rejection")
    resolve = commands.add_parser("resolve")
    resolve.add_argument("node")
    resolve.add_argument("output", type=object_argument)
    return parser


def check_review_nodes(nodes, remedy):
    """Stop before any branch runs when a review node's own declaration is unusable."""
    reviews = []
    for node in nodes:
        if node["kind"] != "task":
            continue
        operation = node["inputs"].get("operation")
        adapter = get_reviewer(operation)
        if adapter is None:
            continue
        reviews.append(node)
        problem = adapter["problem"](node)
        if problem is not None:
            if operation == OPERATION:
                raise ValueError(f"{node['id']}: Claude review {problem}; {remedy}")
            prefix = "" if problem.startswith(f"{node['id']}:") else f"{node['id']}: "
            raise ValueError(f"{prefix}{problem}; {remedy}")
    return reviews


def _resolve_cli_executable(binary_name, label):
    program = shutil.which(binary_name)
    if program is None:
        raise ValueError(f"install the {label} binary and make it available on PATH")
    if Path(program).suffix.lower() in (".bat", ".cmd"):
        raise ValueError(
            f"refusing Windows batch script ({program}); install the native {label} binary and make it available on PATH"
        )
    return Path(program).absolute()


def _invoke_reviewer(runner, executable, node, dependencies, cancel_event):
    try:
        params = inspect.signature(runner).parameters
        accepts_cancel = "cancel_event" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        positional_count = sum(
            1 for p in params.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            and p.name != "cancel_event"
        )
    except (TypeError, ValueError):
        accepts_cancel = False
        positional_count = 3
    if positional_count == 2:
        if accepts_cancel:
            return runner(node, dependencies, cancel_event=cancel_event)
        return runner(node, dependencies)
    if accepts_cancel:
        return runner(executable, node, dependencies, cancel_event=cancel_event)
    return runner(executable, node, dependencies)


def run_tasks(engine, args, *, claude_command=None, codex_command=None, cancel_event=None):
    demo = demo_handler(getattr(args, "fail_before", None))
    executables = {}
    estimate = getattr(args, "call_cost_estimate_usd", None)

    def preflight(queued, runnable):
        # Every queued review's declaration is checked, but external CLIs are needed only if one can start now.
        check_review_nodes(queued, "fix its inputs with edit, or its deps in a new run")
        runnable_ops = {op for op in (node["inputs"].get("operation") for node in runnable) if isinstance(op, str)}
        if OPERATION in runnable_ops:
            if not getattr(args, "claude", False):
                raise ValueError("Claude review nodes require run --claude")
            executables[OPERATION] = (
                claude_command
                if claude_command is not None
                else _resolve_cli_executable("claude", "Claude Code")
            )
        if CODEX_OPERATION in runnable_ops:
            if not getattr(args, "codex", False):
                raise ValueError("Codex review nodes require run --codex")
            if getattr(args, "max_cost_usd", None) is not None and estimate is None:
                # The Codex adapter reports no cost, so the budget would never move for these nodes.
                raise ValueError(
                    "--max-cost-usd cannot limit Codex review nodes, which report no cost; "
                    "add --call-cost-estimate-usd USD to charge an estimate per attempt, or drop --max-cost-usd"
                )
            executables[CODEX_OPERATION] = (
                codex_command
                if codex_command is not None
                else _resolve_cli_executable("codex", "Codex CLI")
            )

    def handle(node, dependencies, cancel_event=None):
        operation = node["inputs"].get("operation", "draft")
        adapter = get_reviewer(operation)
        if adapter is not None and node["id"] != getattr(args, "fail_before", None):
            executable = executables.get(operation)
            if operation in (OPERATION, CODEX_OPERATION) and executable is None:
                # The engine only dispatches nodes it showed to preflight; never start an unchecked program.
                raise RuntimeError(f"{operation} node was not checked before the run")
            return _invoke_reviewer(adapter["runner"], executable, node, dependencies, cancel_event)
        return demo(node, dependencies)

    limits = {}
    if getattr(args, "claude_workers", None) is not None:
        limits[OPERATION] = args.claude_workers
    if getattr(args, "codex_workers", None) is not None:
        limits[CODEX_OPERATION] = args.codex_workers
    engine.run(
        args.run_id,
        handle,
        args.workers,
        preflight=preflight,
        worker_limits=limits,
        max_cost_usd=getattr(args, "max_cost_usd", None),
        cost_estimates=None if estimate is None else {OPERATION: estimate, CODEX_OPERATION: estimate},
        timeout_seconds=getattr(args, "run_timeout", None),
        cancel_event=cancel_event,
    )


def _validate_run_options(args):
    # Checked before the database is opened, so a bad limit leaves the file as it was.
    if args.workers < 1:
        raise ValueError("--workers must be a positive integer")
    if args.claude_workers is not None and args.claude_workers < 1:
        raise ValueError("--claude-workers must be a positive integer")
    if args.codex_workers is not None and args.codex_workers < 1:
        raise ValueError("--codex-workers must be a positive integer")
    if args.max_cost_usd is not None and (not math.isfinite(args.max_cost_usd) or args.max_cost_usd <= 0):
        raise ValueError("--max-cost-usd must be a positive number")
    estimate = args.call_cost_estimate_usd
    if estimate is not None and (not math.isfinite(estimate) or estimate <= 0):
        raise ValueError("--call-cost-estimate-usd must be a positive number")
    if estimate is not None and args.max_cost_usd is None:
        raise ValueError("--call-cost-estimate-usd requires --max-cost-usd")
    if args.run_timeout is not None and (not math.isfinite(args.run_timeout) or args.run_timeout <= 0):
        raise ValueError("--run-timeout must be a positive number")


def _validate_decision_options(args):
    for opt, field in (("reviewer", "--by"), ("note", "--note"), ("reason", "--reason")):
        value = getattr(args, opt, None)
        if value is not None and not value.strip():
            raise ValueError(f"{field} must be a nonempty string")


def main():
    utf8_stdio()
    parser = parser_for_cli()
    args = parser.parse_args()
    previous_sigterm = None
    on_main = threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM")
    if on_main:
        def _sigterm_to_interrupt(signum, frame):
            raise KeyboardInterrupt
        previous_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _sigterm_to_interrupt)
    try:
        if args.command == "run":
            _validate_run_options(args)
        elif args.command in ("approve", "reject"):
            _validate_decision_options(args)
        if args.command != "init" and not args.db.is_file():
            raise ValueError("database does not exist; initialize the run first")
        engine = Engine(args.db, initialize=args.command == "init")
        run_id = args.run_id
        if args.command == "init":
            # utf-8-sig accepts the byte order mark that Windows PowerShell 5.1 writes for "UTF8".
            graph = json.loads(args.graph.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_keys)
            engine.init(run_id, graph, check=lambda nodes: check_review_nodes(nodes, "correct the graph"))
        elif args.command == "run":
            if args.fail_before and args.fail_before not in engine.status(run_id)["nodes"]:
                raise ValueError(f"unknown demo fault node: {args.fail_before}")
            run_tasks(engine, args)
        elif args.command == "retry":
            engine.retry(run_id, args.node)
        elif args.command == "edit":
            engine.edit(run_id, args.node, args.inputs)
        elif args.command == "approve":
            engine.approve(run_id, args.node, args.token, reviewer=args.reviewer, note=args.note)
        elif args.command == "reject":
            engine.reject(run_id, args.node, args.token, reason=args.reason, reviewer=args.reviewer)
        elif args.command == "resolve":
            engine.resolve(run_id, args.node, args.output)
        if args.command == "events":
            result = engine.events(run_id, after=args.after, limit=args.limit)
        else:
            result = engine.status(run_id)
    except KeyboardInterrupt:
        sys.stderr.write("workflow: interrupted\n")
        sys.stderr.flush()
        raise SystemExit(130)
    except (KeyError, OSError, RuntimeError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"workflow: {error}\n")
    finally:
        if on_main and previous_sigterm is not None:
            signal.signal(signal.SIGTERM, previous_sigterm)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
