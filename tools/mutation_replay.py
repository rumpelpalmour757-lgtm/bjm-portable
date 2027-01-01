#!/usr/bin/env python3
"""Show that each property test would have caught the bug it is named after.

For every fixed bug listed below, and for a few checks that never failed on record (marked "guard"), the
script copies the repository to a temporary directory, puts the old behaviour back into the current code
(a small textual patch that must match exactly once), runs the property test written for that bug, and
records whether it fails and which seeds fail. It also runs the same tests on the unpatched copy, which must pass. Nothing in the working
tree is changed.

    python3 -B tools/mutation_replay.py            # table
    python3 -B tools/mutation_replay.py --json     # machine-readable
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_TESTS = "graph-runtime/tests"
SCRIPT_TESTS = "."

# (bug, release that fixed it, [(file, current text, old text)], (directory, unittest target))
MARKERS = "tests.test_properties.BlindReviewProperties.test_every_disguised_marker_is_refused"
MUTATIONS = [
    ("non-string operation leaves a node RUNNING", "v1.14.0",
     [("graph-runtime/engine.py", 'operation = spec["inputs"].get("operation")\n    return operation if isinstance(operation, str) else None',
       'return spec["inputs"].get("operation")')],
     (RUNTIME_TESTS, "test_properties.NonStringOperationProperties")),
    ("the run command crashed on a non-string operation", "v1.14.0",
     [("graph-runtime/workflow.py", '{op for op in (node["inputs"].get("operation") for node in runnable) if isinstance(op, str)}',
       '{node["inputs"].get("operation") for node in runnable}')],
     (RUNTIME_TESTS, "test_properties.NonStringOperationProperties")),
    ("approval tokens could start with '-'", "v1.5.1/v1.8.1",
     [("graph-runtime/engine.py", 'return "bjm_" + secrets.token_urlsafe(24)', "return secrets.token_urlsafe(24)")],
     (RUNTIME_TESTS, "test_properties.TokenProperties")),
    ("rejected content was sent for approval again", "v1.9.1",
     [("graph-runtime/engine.py", "                rejections.setdefault(", "                {}.setdefault(")],
     (RUNTIME_TESTS, "test_properties.ApprovalProperties")),
    ("an output with a lone surrogate stopped the run and left the node RUNNING", "v1.8.1",
     [("graph-runtime/engine.py", '                output.encode("utf-8")\n', "")],
     (RUNTIME_TESTS, "test_properties.OutputEncodingProperties")),
    ("InputRejected lost its reason", "v1.8.1",
     [("graph-runtime/engine.py", '_error_text(exc, state == "REJECTED")}', "_error_text(exc, False)}")],
     (RUNTIME_TESTS, "test_properties.InterruptProperties")),
    ("retry_on_interrupt was ignored after a cancel", "v1.13.1",
     [("graph-runtime/engine.py", 'return spec["retry_safe"] and spec.get("retry_on_interrupt", True)',
       'return spec["retry_safe"]')],
     (RUNTIME_TESTS, "test_properties.InterruptProperties")),
    ("costs were charged per node, not per attempt", "v1.13.1",
     [("graph-runtime/engine.py", 'charges[(row["node_id"], details["attempt"])] = cost',
       'charges[(row["node_id"], 0)] = cost')],
     (RUNTIME_TESTS, "test_properties.BudgetProperties")),
    ("per-operation worker limits were not enforced", "guard",
     [("graph-runtime/engine.py", " or in_flight[head[1]] < limits[head[1]]]", " or True]")],
     (RUNTIME_TESTS, "test_properties.WorkerLimitProperties")),
    ("a list of pairs was taken for a mapping of limits", "v1.10.1",
     [("graph-runtime/engine.py", "limits = {} if worker_limits is None else worker_limits",
       "limits = dict(worker_limits or {})")],
     (RUNTIME_TESTS, "test_properties.WorkerLimitProperties")),
    ("event cursors were not range-checked", "guard",
     [("graph-runtime/engine.py", "if after is not None and (type(after) is not int or not 0 <= after <= SQLITE_MAX_INTEGER):",
       "if after is not None and type(after) is not int:")],
     (RUNTIME_TESTS, "test_properties.EventPagingProperties")),
    ("punctuation-only quotes counted as grounded", "v1.8.1",
     [("graph-runtime/reviewers.py", '        and any(unicodedata.category(ch)[0] in "LN" for ch in quote)\n', "")],
     (RUNTIME_TESTS, "test_properties.GroundingProperties")),
    ("text was encoded after the reviewer process started", "v1.13.1",
     [("graph-runtime/reviewers.py", 'payload = input_text.encode("utf-8") if input_text is not None else None',
       "payload = input_text"),
      ("graph-runtime/reviewers.py", "proc.stdin.write(payload)", 'proc.stdin.write(payload.encode("utf-8"))')],
     (RUNTIME_TESTS, "test_properties.SubprocessEncodingProperties")),
    ("full-width and case variants of a marker slipped through", "v1.5.1",
     [("scripts/blind_review.py", 'value = unicodedata.normalize("NFKC", drop_format_characters(value)).casefold()', "value = value")],
     (SCRIPT_TESTS, "tests.test_properties.BlindReviewProperties.test_every_disguised_marker_is_refused")),
    ("zero-width characters hid a marker", "v1.5.1",
     [("scripts/blind_review.py", "return value.translate(table) if table else value", "return value")],
     (SCRIPT_TESTS, "tests.test_properties.BlindReviewProperties.test_every_disguised_marker_is_refused")),
    ("a file of only a BOM or zero-width characters was not empty", "v1.5.1",
     [("scripts/blind_review.py", "if not drop_format_characters(value).strip():", "if not value.strip():")],
     (SCRIPT_TESTS, "tests.test_properties.BlindReviewProperties.test_text_of_only_invisible_characters_or_spaces_is_empty")),
    ("ballots saved with a BOM were refused", "v1.8.1",
     [("scripts/check_review_votes.py", 'encoding="utf-8-sig"', 'encoding="utf-8"')],
     (SCRIPT_TESTS, "tests.test_properties.ReviewVoteProperties.test_a_valid_ballot_is_accepted_with_or_without_a_bom")),
    ("deeply nested ballots raised instead of invalid_json", "v1.8.1",
     [("scripts/check_review_votes.py", "    except (ValueError, RecursionError):\n        return \"invalid_json\", None",
       "    except ValueError:\n        return \"invalid_json\", None")],
     (SCRIPT_TESTS, "tests.test_properties.ReviewVoteProperties.test_any_ballot_bytes_give_a_listed_answer_and_never_raise")),
    ("commands other than init created the schema", "v1.12.1",
     [("graph-runtime/engine.py", "            if not initialize:\n", "            if False:\n")],
     (RUNTIME_TESTS, "test_properties.InitOnlyProperties")),
    ("a two-argument runner with cancel_event got three arguments", "v1.13.1",
     [("graph-runtime/workflow.py", '\n                  and p.name != "cancel_event"]', "]"),
      ("graph-runtime/workflow.py", "    return runner(*arguments, **options)\n",
       "    return runner(*((executable, node, dependencies) if options else arguments), **options)\n")],
     (RUNTIME_TESTS, "test_properties.ReviewerCallProperties")),
    ("a declared cross-model review was never refused", "v1.13.1",
     [("graph-runtime/reviewers.py", "def cross_model_problem(inputs, reviewer_model):\n",
       "def cross_model_problem(inputs, reviewer_model):\n    return None\n")],
     (RUNTIME_TESTS, "test_properties.CrossModelProperties")),
    ("retry refused UNCERTAIN retry-safe nodes", "v1.8.1",
     [("graph-runtime/engine.py",
       'if row["status"] not in ("FAILED", "UNCERTAIN") or not _decode(row["spec"])["retry_safe"]:',
       'if row["status"] != "FAILED" or not _decode(row["spec"])["retry_safe"]:')],
     (RUNTIME_TESTS, "test_properties.RetryProperties")),
    ("line breaks and spaces hid a marker", "v1.5.1",
     [("scripts/blind_review.py", 'tidy_separators(WHITESPACE.sub("", normalized))', "normalized")], (SCRIPT_TESTS, MARKERS)),
    ("backslashes hid a marker", "v1.5.1",
     [("scripts/blind_review.py", '.replace("\\\\", "/")', "")], (SCRIPT_TESTS, MARKERS)),
    ("repeated slashes hid a marker", "v1.5.1",
     [("scripts/blind_review.py", 'SEPARATOR_RUNS.sub("/", value)', "value")], (SCRIPT_TESTS, MARKERS)),
    ("./ segments hid a marker", "v1.5.1",
     [("scripts/blind_review.py", 'DOT_SEGMENTS.sub("", SEPARATOR_RUNS.sub("/", value))', 'SEPARATOR_RUNS.sub("/", value)')],
     (SCRIPT_TESTS, MARKERS)),
    ("URL encoding hid a marker", "v1.5.1",
     [("scripts/blind_review.py", '    if "%" in value:\n', "    if False:\n")], (SCRIPT_TESTS, MARKERS)),
    ("\\uXXXX and escaped line breaks in JSON hid a marker", "v1.14.0",
     [("scripts/blind_review.py", '    if "\\\\" in value:\n', "    if False:\n")], (SCRIPT_TESTS, MARKERS)),
    ("sys.exit() in a handler ended the run, KeyboardInterrupt from a handler kept it spinning", "v1.14.0",
     [("graph-runtime/engine.py", "            exc = future.exception()\n", "            exc = future.result() and None\n")],
     (RUNTIME_TESTS, "test_properties.HandlerOutcomeProperties")),
    ("an InputRejected message with a lone surrogate stopped the run and left its nodes RUNNING", "v1.14.0",
     [("graph-runtime/engine.py", 'return text.encode("utf-8", "backslashreplace").decode("utf-8")', "return text")],
     (RUNTIME_TESTS, "test_properties.HandlerOutcomeProperties")),
    ("a cost too large for a float stopped the run and left its nodes RUNNING", "v1.14.0",
     [("graph-runtime/engine.py", "    except OverflowError:\n        pass", "    except ZeroDivisionError:\n        pass")],
     (RUNTIME_TESTS, "test_properties.HandlerOutcomeProperties")),
    ("an error whose cost_usd cannot be read stopped the run and left its nodes RUNNING", "v1.14.0",
     [("graph-runtime/engine.py", '        return _valid_cost(getattr(exc, "cost_usd", None))\n    except Exception:\n',
       '        return _valid_cost(getattr(exc, "cost_usd", None))\n    except ZeroDivisionError:\n')],
     (RUNTIME_TESTS, "test_properties.HandlerOutcomeProperties")),
    ("a handler that changed its node changed the engine's own copy of it", "v1.14.0",
     [("graph-runtime/engine.py", 'given = _decode(nodes[node_id]["spec"])', "given = spec")],
     (RUNTIME_TESTS, "test_properties.HandlerOutcomeProperties")),
    ("costs that do not fit a float together stopped every later run", "v1.14.0",
     [("graph-runtime/engine.py", "return min(float(total), sys.float_info.max)", "return float(total)")],
     (RUNTIME_TESTS, "test_properties.BudgetProperties")),
    ("costs were added as floats, so a budget worth three calls started a fourth", "unreleased",
     [("graph-runtime/engine.py", "return Decimal(repr(float(cost)))", "return Decimal(float(cost))")],
     (RUNTIME_TESTS, "test_properties.BudgetProperties")),
    ("a mistyped or borrowed node key was dropped, and with it the order or the approval", "unreleased",
     [("graph-runtime/engine.py", "        if meant is not None:\n            return key, meant\n", "")],
     (RUNTIME_TESTS, "test_boundaries.GraphFileProperties")),
    ("two swapped letters in a node key dropped the order or the approval", "unreleased",
     [("graph-runtime/engine.py", "    return name != key and any(", "    return False and any(")],
     (RUNTIME_TESTS, "test_boundaries.GraphFileProperties")),
    ("a repeated JSON key dropped an approval", "unreleased",
     [("graph-runtime/workflow.py", "        if key in result:\n", "        if False:\n")],
     (RUNTIME_TESTS, "test_boundaries.GraphFileProperties")),
    ("deep JSON on the command line was a traceback", "unreleased",
     [("graph-runtime/workflow.py", "except (ValueError, RecursionError) as error", "except ValueError as error")],
     (RUNTIME_TESTS, "test_boundaries.GraphFileProperties")),
    ("a deep Codex message was a Python error", "unreleased",
     [("graph-runtime/reviewers.py", "except (ValueError, RecursionError) as exc", "except ValueError as exc")],
     (RUNTIME_TESTS, "test_boundaries.ReportProperties")),
    ("an integer too large for a float lost a paid report", "unreleased",
     [("graph-runtime/claude_review.py", '_valid_cost(result.get("total_cost_usd"))',
       '(lambda cost: None if cost is None else float(cost))(result.get("total_cost_usd"))')],
     (RUNTIME_TESTS, "test_boundaries.ReportProperties")),
    ("a gate under another spelling was dropped from a checkpoint", "unreleased",
     [("scripts/workflow.py", "        if close:\n            raise ValueError", "        if False:\n            raise ValueError")],
     (SCRIPT_TESTS, "tests.test_boundaries.CheckpointKeyProperties")),
    ("variation selectors and fillers hid a marker", "unreleased",
     [("scripts/blind_review.py", ' == "Cf" or any(low <= character <= high for low, high in IGNORABLE)', ' == "Cf"')],
     (SCRIPT_TESTS, "tests.test_boundaries.InvisibleCharacterProperties")),
    # What could go wrong in the faster engine: work shared between tasks, and rows that are no longer read.
    ("tasks that read the same output shared one object", "guard",
     [("graph-runtime/engine.py", "        return dict(value)\n", "        return value\n")],
     (RUNTIME_TESTS, "test_scheduling.SchedulingTests.test_handlers_that_share_dependencies_get_their_own_copies")),
    ("nested outputs were shared too", "guard",
     [("graph-runtime/engine.py", "if type(value) is dict and not any(isinstance(item, (dict, list)) for item in value.values()):",
       "if type(value) is dict:")],
     (RUNTIME_TESTS, "test_scheduling.SchedulingTests.test_handlers_that_share_dependencies_get_their_own_copies")),
    ("fingerprints covered the dependencies of the task before", "guard",
     [("graph-runtime/engine.py", 'if upstream[0] != spec["deps"]:', "if upstream[0] is None:")],
     (RUNTIME_TESTS, "test_differential")),
    ("a graph file with a byte order mark was refused", "unreleased",
     [("graph-runtime/workflow.py", 'args.graph.read_text(encoding="utf-8-sig")', 'args.graph.read_text(encoding="utf-8")')],
     (RUNTIME_TESTS, "test_boundaries.GraphFileProperties")),
    ("a timeout_seconds of some hundred digits ended in OverflowError", "unreleased",
     [("graph-runtime/reviewers.py", "    except OverflowError:  # an integer", "    except ZeroDivisionError:  # an integer")],
     (RUNTIME_TESTS, "test_boundaries.NumberProperties")),
    ("editing a node in an older database lost what it had cost", "v1.13.1",
     [("graph-runtime/engine.py", "**_cost_details(cost, None)} if cost else {}", "} if cost else {}")],
     (RUNTIME_TESTS, "test_boundaries.NumberProperties")),
    ("a stop reason under another name was dropped", "unreleased",
     [("scripts/workflow.py", "    _refuse_misspelled_reasons(state)\n", "")],
     (SCRIPT_TESTS, "tests.test_boundaries.CheckpointKeyProperties")),
    ("a checkpoint with a byte order mark was refused", "unreleased",
     [("scripts/workflow.py", 'encoding="utf-8-sig"', 'encoding="utf-8"')],
     (SCRIPT_TESTS, "tests.test_boundaries.CheckpointKeyProperties")),
    ("an edit left what depends on the node as it was", "guard",
     [("graph-runtime/engine.py", "for name in sorted(affected):\n                    revision", "for name in [node_id]:\n                    revision")],
     (RUNTIME_TESTS, "test_state_model.StateMachineProperties")),
    ("interrupted work that is not retry-safe was started again", "guard",
     [("graph-runtime/engine.py", 'state = "PENDING" if safe else "UNCERTAIN"\n            self._update', 'state = "PENDING"\n            self._update')],
     (RUNTIME_TESTS, "test_state_model.StateMachineProperties")),
    ("a task was handed to the pool before its RUNNING mark was saved", "guard",
     [("graph-runtime/engine.py", '"STARTED", attempt=attempt, fingerprint=fingerprint)\n                    db.commit()\n',
       '"STARTED", attempt=attempt, fingerprint=fingerprint)\n')],
     (RUNTIME_TESTS, "test_state_model.StateMachineProperties")),
    ("an operation cut short was saved halfway", "guard",
     [("graph-runtime/engine.py", "            with db:\n                yield db\n        finally:\n",
       "            yield db\n        finally:\n            sqlite3.Connection.commit(db)\n")],
     (RUNTIME_TESTS, "test_state_model.StateMachineProperties")),
    ("a retry left no trace in the log", "guard",
     [("graph-runtime/engine.py", '            self._event(db, run_id, node_id, "RETRY_REQUESTED", attempt=row["attempt"], previous=row["status"])\n', "")],
     (RUNTIME_TESTS, "test_state_model.StateMachineProperties")),
    ("a result was saved only with the next write", "guard",
     [("graph-runtime/engine.py", "                        db.commit()\n                        del futures[future]\n                        in_flight",
       "                        del futures[future]\n                        in_flight")],
     (RUNTIME_TESTS, "test_scheduling.SchedulingTests.test_a_result_is_saved_while_other_tasks_still_run")),
    ("a new pass began after a cancel from outside", "guard",
     [("graph-runtime/engine.py", "if not timed_out() and not effective_cancel.is_set():", "if not timed_out():")],
     (RUNTIME_TESTS, "test_scheduling.SchedulingTests.test_no_new_pass_starts_after_a_cancel_from_outside")),
    ("the deadline was not checked at tasks that have to wait", "guard",
     [("graph-runtime/engine.py", "                        if timed_out():\n                            return\n",
       "                        if not blocked and timed_out():\n                            return\n")],
     (RUNTIME_TESTS, "test_differential.DifferentialProperties"
                     ".test_same_events_when_the_deadline_passes_while_an_approval_is_prepared")),
    # The next five were never released: the rewritten scheduler had them while it was being developed.
    ("approvals were saved only at the end of a pass", "v1.14.0 (dev)",
     [("graph-runtime/engine.py", '''"AWAITING_APPROVAL", fingerprint=fingerprint)
                db.commit()
''', '''"AWAITING_APPROVAL", fingerprint=fingerprint)
''')],
     (RUNTIME_TESTS, "test_scheduling.SchedulingTests.test_an_approval_is_saved_before_the_next_one_is_prepared")),
    ("picked tasks were started only after the pass, past the deadline too", "v1.14.0 (dev)",
     [("graph-runtime/engine.py", "                    if timed_out():\n                        for node_id, _attempt",
       "                    if False:\n                        for node_id, _attempt"),
      ("graph-runtime/engine.py",
       "if not approvals or not launch(submit):", "if not approvals:")],
     (RUNTIME_TESTS, "test_properties.TimeoutDispatchProperties.test_task_approval_task_with_a_slow_approval")),
    ("the deadline was not checked between picking a task and starting it", "v1.14.0 (dev)",
     [("graph-runtime/engine.py", "                    if timed_out():\n                        for node_id, _attempt",
       "                    if False:\n                        for node_id, _attempt")],
     (RUNTIME_TESTS, "test_properties.TimeoutDispatchProperties.test_no_task_starts_late_wherever_the_deadline_falls")),
    ("one interrupt touched every task picked in a pass", "v1.14.0 (dev)",
     [("graph-runtime/engine.py",
       "                    node_id, attempt, spec, group, inputs, fingerprint = submit.pop(0)\n"
       '                    given = _decode(nodes[node_id]["spec"])  # the handler\'s own copy: it may change it\n'
       '                    write(node_id, status="RUNNING", attempt=attempt, fingerprint=fingerprint, error=None)\n'
       '                    self._event(db, run_id, node_id, "STARTED", attempt=attempt, fingerprint=fingerprint)\n',
       "                    for name, number, _s, _g, _i, mark in submit:\n"
       '                        if nodes[name]["status"] != "RUNNING":\n'
       '                            write(name, status="RUNNING", attempt=number, fingerprint=mark, error=None)\n'
       '                            self._event(db, run_id, name, "STARTED", attempt=number, fingerprint=mark)\n'
       "                    node_id, attempt, spec, group, inputs, fingerprint = submit.pop(0)\n"
       '                    given = _decode(nodes[node_id]["spec"])\n')],
     (RUNTIME_TESTS, "test_properties.InterruptProperties")),
    ("the deadline was checked before every approval once no task could start", "v1.14.0 (dev)",
     [("graph-runtime/engine.py", "                        if not heads:\n                            break\n",
       "                        if not heads:\n                            if blocked and timed_out():\n"
       "                                return\n                            break\n")],
     (RUNTIME_TESTS, "test_differential.DifferentialProperties"
                     ".test_same_events_when_the_deadline_passes_while_an_approval_is_prepared")),
]

SEED = re.compile(r"\(seed=(\d+)\)")


def copy_repository(target):
    for name in ("graph-runtime", "scripts", "tests"):
        shutil.copytree(ROOT / name, target / name, ignore=shutil.ignore_patterns("__pycache__", "*.db*"))


def run_tests(root, directory, target):
    completed = subprocess.run([sys.executable, "-B", "-m", "unittest", target], cwd=root / directory,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    output = completed.stdout + completed.stderr
    return completed.returncode, sorted({int(seed) for seed in SEED.findall(output)}), output


def run_clean(test):
    """Run one test on a copy of the current code; several bugs can share the result."""
    with tempfile.TemporaryDirectory(prefix="bjm-mutation-") as temp:
        copy_repository(Path(temp))
        code, _, output = run_tests(Path(temp), *test)
    return code, output


def replay(mutation):
    """Put one bug back and run its test."""
    bug, release, patches, (directory, target) = mutation
    with tempfile.TemporaryDirectory(prefix="bjm-mutation-") as temp:
        root = Path(temp)
        copy_repository(root)
        for path, current, old in patches:
            file = root / path
            text = file.read_text(encoding="utf-8")
            file.write_text(text.replace(current, old), encoding="utf-8")
            try:
                # Code that no longer compiles fails every test and would show nothing.
                compile(file.read_text(encoding="utf-8"), path, "exec")
            except SyntaxError as error:
                raise SystemExit(f"{bug}: the patch breaks {path}: {error}") from error
        code, seeds, output = run_tests(root, directory, target)
    return {"bug": bug, "fixed_in": release, "test": target,
            "fails_with_bug_restored": code != 0, "failing_seeds": seeds,
            "summary": output.strip().splitlines()[-1] if output.strip() else ""}


def check_patches():
    """Every patch must match once before anything runs, so a stale one is named at once, with all the others."""
    stale = [f"{bug}: expected one match in {path}, found {count}"
             for bug, _, patches, _ in MUTATIONS for path, current, _ in patches
             if (count := (ROOT / path).read_text(encoding="utf-8").count(current)) != 1]
    if stale:
        raise SystemExit("\n".join(stale))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="bugs replayed at the same time")
    args = parser.parse_args()
    check_patches()
    rows = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        tests = list(dict.fromkeys(test for *_, test in MUTATIONS))
        clean = dict(zip(tests, pool.map(run_clean, tests)))
        for code, output in clean.values():
            if code != 0:
                print(output, file=sys.stderr)
        for (*_, test), row in zip(MUTATIONS, pool.map(replay, MUTATIONS)):
            row["passes_on_current_code"] = clean[test][0] == 0
            rows.append(row)
            if not args.json:
                seeds = row["failing_seeds"]
                shown = ", ".join(map(str, seeds[:8])) + (" ..." if len(seeds) > 8 else "")
                print(f"{'CAUGHT' if row['fails_with_bug_restored'] and row['passes_on_current_code'] else 'MISSED':6}  "
                      f"{row['fixed_in']:14} {row['bug']} -> {row['test']} | {len(seeds)} failing seeds: {shown or '-'} | "
                      f"{row['summary']}", flush=True)
    if args.json:
        print(json.dumps(rows, indent=2))
    return 0 if all(row["fails_with_bug_restored"] and row["passes_on_current_code"] for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
