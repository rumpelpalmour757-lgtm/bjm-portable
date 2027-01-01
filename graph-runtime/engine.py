"""Single-host graph scheduler with SQLite checkpoints and explicit approvals."""

from collections.abc import Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Context, Decimal
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
import bisect
import difflib
import hashlib
import hmac
import inspect
import json
import math
import os
import secrets
import sqlite3
import sys
import threading
import time


SQLITE_MAX_INTEGER = (1 << 63) - 1


def _positive_number(value, label):
    if type(value) not in (int, float) or not 0 < float(value) < math.inf:
        raise ValueError(f"{label} must be a positive number")
    return float(value)


def _nonempty_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value.strip()


def _valid_cost(cost):
    """Return cost as a float when it is a finite nonnegative number, else None."""
    try:
        if type(cost) in (int, float) and math.isfinite(float(cost)) and cost >= 0:
            return float(cost)
    except OverflowError:
        pass  # an integer too large for a float
    return None


def _raised_cost(exc):
    """The cost a handler's exception reports, else None: reading it can run code of the handler's author."""
    try:
        return _valid_cost(getattr(exc, "cost_usd", None))
    except Exception:
        return None


# Amounts are added as the decimals people write, in a context of its own: as floats, three charges of 0.7
# come to less than 2.1, so a budget of 2.1 would let a fourth paid call through.
_MONEY = Context(prec=60, traps=[])


def _amount(cost):
    """A finite nonnegative float as the decimal it is written as: 0.7, not 0.69999999999999995559."""
    return Decimal(repr(float(cost)))


def _total_cost(costs):
    """Their exact decimal sum."""
    total = Decimal(0)
    for cost in costs:
        total = _MONEY.add(total, _amount(cost))
    return total


def _shown_cost(total):
    """A total as a float; one that no longer fits a float counts as the largest float."""
    return min(float(total), sys.float_info.max)


def _output_cost(output):
    """The cost a decoded output reports, else None."""
    return _valid_cost(output.get("cost_usd")) if isinstance(output, dict) else None


def _cost_details(reported, estimate):
    """Event fields for one attempt: the cost it reported, else the operator's estimate, else nothing."""
    if reported is not None:
        return {"cost_usd": reported, "cost_source": "reported"}
    if estimate is not None:
        return {"cost_usd": estimate, "cost_source": "estimate"}
    return {}


def _accepts_cancel_event(handler):
    try:
        sig = inspect.signature(handler)
    except (TypeError, ValueError):
        return False
    named = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    return any(param.kind == inspect.Parameter.VAR_KEYWORD or (param.name == "cancel_event" and param.kind in named)
               for param in sig.parameters.values())


def _is_input_rejected(exc):
    return isinstance(exc, InputRejected) or (
        isinstance(exc, ValueError) and type(exc).__name__ == "InputRejected"
    )


def _error_text(exc, keep_message):
    """What is stored for a failed attempt: the exception's type, or InputRejected with its message."""
    text = type(exc).__name__
    if keep_message:
        try:
            text = f"InputRejected: {exc}"
        except Exception:
            text = "InputRejected"  # its message cannot be read
    # The database holds UTF-8 only, so a lone surrogate (an undecodable file name) is written as \udcxx.
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


SCHEMA = """
BEGIN;
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, version TEXT NOT NULL, graph TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (
    run_id TEXT NOT NULL REFERENCES runs(id), id TEXT NOT NULL, spec TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING', attempt INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1, fingerprint TEXT, token TEXT,
    output TEXT, error TEXT, PRIMARY KEY (run_id, id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), node_id TEXT,
    event TEXT NOT NULL, details TEXT NOT NULL, at TEXT NOT NULL
);
PRAGMA user_version = 1;
COMMIT;
"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _decode(value):
    return json.loads(value) if value is not None else None


def _own_copy(shared, dep, encoded):
    """A decoded output that the handler may change.

    An object of plain values is decoded once into shared and copied from there, so a long text is not
    parsed again, nor held again, for each task that reads it. Anything nested is decoded anew.
    """
    value = shared[dep] if dep in shared else _decode(encoded)
    if type(value) is dict and not any(isinstance(item, (dict, list)) for item in value.values()):
        shared[dep] = value
        return dict(value)
    return value


def _approval_token():
    """Return a random approval token that a command line cannot mistake for an option."""
    return "bjm_" + secrets.token_urlsafe(24)


NODE_KEYS = ("id", "kind", "deps", "inputs", "retry_safe", "retry_on_interrupt")
# Names other tools use for deps, without separators or capitals.
DEPS_ALIASES = {"after", "blockedby", "blockedon", "depend", "dependency", "dependencies", "dependon", "depends", "dependson",
                "needs", "prerequisites", "require", "requires", "waitfor", "waitsfor"}
# Long enough to be told from other words when mistyped (dependancies); "requires" is too near "required".
LONG_DEPS_ALIASES = ("dependencies", "dependency", "dependson", "prerequisites")


def _swapped_letters(name, key):
    """Whether name is key with two neighbouring letters swapped: too far apart for difflib in a short key."""
    return name != key and any(key[:at] + key[at + 1] + key[at] + key[at + 2:] == name for at in range(len(key) - 1))


def _misspelled_node_key(entry):
    """Find a key that looks like a mistyped or borrowed name for one the engine reads.

    Dropping such a key silently would drop a dependency or an approval gate. Any other key
    (a title, a note) is still ignored.
    """
    known = {"".join(filter(str.isalnum, key)): key for key in NODE_KEYS if key != "id"}
    for key, value in entry.items():
        if not isinstance(key, str) or key in NODE_KEYS:
            continue
        name = "".join(filter(str.isalnum, key)).lower()
        close = (difflib.get_close_matches(name, known, n=1, cutoff=0.8)
                 or [other for other in known if _swapped_letters(name, other)])
        meant = known[close[0]] if close else None
        if name in DEPS_ALIASES or difflib.get_close_matches(name, LONG_DEPS_ALIASES, n=1, cutoff=0.85):
            meant = "deps"
        if name in ("type", "nodetype") or _swapped_letters(name, "type") or meant == "kind":
            # Only a lost approval matters: every other node is a task anyway.
            lost = isinstance(value, str) and value.strip().lower() == "approval" and "kind" not in entry
            meant = "kind" if lost else None
        if meant is not None:
            return key, meant
    return None


def _validated_graph(graph):
    if not isinstance(graph, dict) or not isinstance(graph.get("version"), str) or not graph["version"].strip():
        raise ValueError("graph.version must be a nonempty string")
    if not isinstance(graph.get("nodes"), list) or not graph["nodes"]:
        raise ValueError("graph.nodes must be a nonempty list")
    nodes = {}
    for entry in graph["nodes"]:
        if not isinstance(entry, dict):
            raise ValueError("each node must be an object")
        node_id = entry.get("id")
        if not isinstance(node_id, str) or not node_id.strip() or node_id in nodes:
            raise ValueError("node IDs must be nonempty and unique")
        misspelled = _misspelled_node_key(entry)
        if misspelled is not None:
            raise ValueError(f"unknown key {misspelled[0]!r} on node {node_id}; did you mean {misspelled[1]!r}?")
        kind = entry.get("kind", "task")
        deps, inputs = entry.get("deps", []), entry.get("inputs", {})
        retry_safe = entry.get("retry_safe", False)
        if kind not in ("task", "approval") or not isinstance(retry_safe, bool):
            raise ValueError(f"invalid kind or retry_safe for {node_id}")
        if "retry_on_interrupt" in entry and (kind != "task" or type(entry["retry_on_interrupt"]) is not bool):
            raise ValueError(f"retry_on_interrupt must be a boolean on a task node: {node_id}")
        if not isinstance(deps, list) or not all(isinstance(dep, str) for dep in deps) or len(deps) != len(set(deps)):
            raise ValueError(f"deps must contain unique node IDs for {node_id}")
        if not isinstance(inputs, dict):
            raise ValueError(f"inputs must be an object for {node_id}")
        nodes[node_id] = dict(id=node_id, kind=kind, deps=deps, inputs=inputs, retry_safe=retry_safe)
        if "retry_on_interrupt" in entry:
            nodes[node_id]["retry_on_interrupt"] = entry["retry_on_interrupt"]
    if any(dep not in nodes for node in nodes.values() for dep in node["deps"]):
        raise ValueError("every dependency must name a declared node")
    try:
        tuple(TopologicalSorter({name: node["deps"] for name, node in nodes.items()}).static_order())
    except CycleError as exc:
        raise ValueError("graph has a dependency cycle") from exc
    return {"version": graph["version"], "nodes": list(nodes.values())}


@contextmanager
def _exclusive(lock_path):
    """Process-owned lock. OS releases it if the coordinator dies."""
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)

            def acquire():
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

            def release():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release():
                fcntl.flock(handle, fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as exc:
            raise RuntimeError("another coordinator owns this database") from exc
        try:
            yield
        finally:
            release()


class InputRejected(ValueError):
    """The input must change and this attempt produced no external effects."""


def _can_retry_interrupted(spec):
    return spec["retry_safe"] and spec.get("retry_on_interrupt", True)


def _operation(spec):
    """inputs.operation when it is a string; a list or an object names no worker limit or estimate."""
    operation = spec["inputs"].get("operation")
    return operation if isinstance(operation, str) else None


class Engine:
    def __init__(self, db_path, *, initialize=True):
        self.db_path = Path(db_path).resolve()
        self.lock_path = self.db_path.with_name(self.db_path.name + ".lock")
        schema_version = 0
        if self.db_path.exists():
            with self._connect() as db:
                schema_version = db.execute("PRAGMA user_version").fetchone()[0]
        if schema_version == 0:
            if not initialize:
                raise ValueError("database is not initialized; run init first")
            with _exclusive(self.lock_path), self._connect() as db:
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(SCHEMA)
        elif schema_version != 1:
            raise ValueError(f"unsupported database schema version: {schema_version}")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def _write(self):
        with _exclusive(self.lock_path), self._connect() as db:
            yield db

    @staticmethod
    def _run_info(db, run_id):
        row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown run: {run_id}")
        return row

    @staticmethod
    def _nodes(db, run_id):
        rows = db.execute("SELECT * FROM nodes WHERE run_id = ? ORDER BY rowid", (run_id,))
        return {row["id"]: dict(row) for row in rows}

    @staticmethod
    def _event(db, run_id, node_id, event, **details):
        db.execute(
            "INSERT INTO events(run_id,node_id,event,details,at) VALUES (?,?,?,?,?)",
            (run_id, node_id, event, _json(details), datetime.now(timezone.utc).isoformat()),
        )

    @staticmethod
    def _update(db, run_id, node_id, **fields):
        names = ", ".join(f"{name} = ?" for name in fields)
        db.execute(f"UPDATE nodes SET {names} WHERE run_id = ? AND id = ?",
                   (*fields.values(), run_id, node_id))

    @staticmethod
    def _node(db, run_id, node_id):
        # SQLite would take the number 2 for the ID "2", and cannot be asked for a lone surrogate at all.
        name = str(node_id).encode("utf-8", "replace").decode("utf-8")
        row = db.execute("SELECT * FROM nodes WHERE run_id = ? AND id = ?", (run_id, name)).fetchone()
        if row is None or row["id"] != node_id:
            raise ValueError(f"unknown node: {node_id}")
        return dict(row)

    @staticmethod
    def _hashed_deps(deps, nodes):
        """The start of a fingerprint, which tasks with the same dependencies share."""
        payload = {"deps": {dep: [nodes[dep]["fingerprint"], nodes[dep]["output"]] for dep in deps}}
        return hashlib.sha256(_json(payload)[:-1].encode())

    @staticmethod
    def _fingerprint(run_id, version, row, spec, hashed_deps):
        """SHA-256 of one JSON object with sorted keys: deps, already hashed, then the members below."""
        digest = hashed_deps.copy()
        rest = {"node": spec, "revision": row["revision"], "run": run_id, "version": version}
        digest.update(b"," + _json(rest)[1:].encode())
        return digest.hexdigest()

    @staticmethod
    def _approval_content(spec, nodes):
        """Digest what a reviewer sees: the approval's own inputs and its dependencies' outputs.

        Unlike the fingerprint it leaves out revisions, so the same content keeps the same digest
        after edits that change something and then change it back.
        """
        payload = {"inputs": spec["inputs"], "deps": {dep: nodes[dep]["output"] for dep in spec["deps"]}}
        return hashlib.sha256(_json(payload).encode()).hexdigest()

    @staticmethod
    def _rejections(db, run_id, node_id=None):
        """{(node ID, content digest): revision} of what reviewers rejected, each at its first rejection."""
        rejections = {}
        rows = db.execute("SELECT node_id, details FROM events WHERE run_id = ? AND event = ? "
                          "AND node_id = ifnull(?, node_id) ORDER BY id", (run_id, "APPROVAL_REJECTED", node_id))
        for row in rows:
            details = _decode(row["details"])
            if isinstance(details, dict) and isinstance(details.get("content_sha256"), str):
                rejections.setdefault((row["node_id"], details["content_sha256"]), details.get("revision"))
        return rejections

    @staticmethod
    def _queued(nodes):
        """Task specs still to run, in database order: pending, or interrupted and safe to start again."""
        queued = []
        for row in nodes.values():
            spec = _decode(row["spec"])
            if spec["kind"] == "task" and (row["status"] == "PENDING" or (
                    row["status"] == "RUNNING" and _can_retry_interrupted(spec))):
                queued.append(spec)
        return queued

    @staticmethod
    def _runnable(nodes, queued):
        """The queued tasks this run can start.

        A task behind an approval, or behind a node that stays failed, uncertain or rejected for the
        whole run, cannot start in this run and is left out.
        """
        deps = {spec["id"]: spec["deps"] for spec in queued}
        runnable = set()
        for name in TopologicalSorter(deps).static_order():
            if name in deps and all(nodes[dep]["status"] == "SUCCEEDED" or dep in runnable for dep in deps[name]):
                runnable.add(name)
        return [spec for spec in queued if spec["id"] in runnable]

    def init(self, run_id, graph, *, check=None):
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be a nonempty string")
        graph = _validated_graph(graph)
        if check is not None:
            check(graph["nodes"])
        encoded = _json(graph)
        with self._write() as db:
            existing = db.execute("SELECT graph FROM runs WHERE id = ?", (run_id,)).fetchone()
            if existing is not None:
                if existing["graph"] != encoded:
                    raise ValueError("run already exists with a different graph; choose a new run ID")
            else:
                db.execute("INSERT INTO runs VALUES (?,?,?)", (run_id, graph["version"], encoded))
                db.executemany("INSERT INTO nodes(run_id,id,spec) VALUES (?,?,?)",
                               [(run_id, node["id"], _json(node)) for node in graph["nodes"]])
                self._event(db, run_id, None, "RUN_CREATED", graph_version=graph["version"])
        return self.status(run_id)

    def status(self, run_id):
        with self._connect() as db:
            db.execute("BEGIN")
            version = self._run_info(db, run_id)["version"]
            rows = db.execute("SELECT id, status, attempt, revision, token, fingerprint, error, output "
                              "FROM nodes WHERE run_id = ? ORDER BY rowid", (run_id,)).fetchall()
        nodes = {}
        for row in rows:
            node = dict(row, output=_decode(row["output"]))
            nodes[node.pop("id")] = node
        return {"run_id": run_id, "graph_version": version, "nodes": nodes}

    def events(self, run_id, *, after=None, limit=None):
        """Read one run's ordered event rows, optionally from an exclusive cursor."""
        if after is not None and (type(after) is not int or not 0 <= after <= SQLITE_MAX_INTEGER):
            raise ValueError("after must be a nonnegative SQLite integer")
        if limit is not None:
            if after is None:
                raise ValueError("limit requires an after cursor")
            if type(limit) is not int or not 1 <= limit <= SQLITE_MAX_INTEGER:
                raise ValueError("limit must be a positive SQLite integer")

        with self._connect() as db:
            self._run_info(db, run_id)
            # Event IDs start at 1, and SQLite reads a negative LIMIT as no limit.
            rows = db.execute("SELECT * FROM events WHERE run_id = ? AND id > ifnull(?, 0) "
                              "ORDER BY id LIMIT ifnull(?, -1)", (run_id, after, limit))
            return [dict(row, details=_decode(row["details"])) for row in rows]

    def _recover(self, db, run_id, nodes, estimates, skip=()):
        for node_id, row in nodes.items():
            if row["status"] != "RUNNING" or node_id in skip:
                continue
            spec = _decode(row["spec"])
            safe = _can_retry_interrupted(spec)
            state = "PENDING" if safe else "UNCERTAIN"
            self._update(db, run_id, node_id, status=state, error="coordinator interrupted")
            # The interrupted attempt left no outcome, so only an operator estimate can be charged for it.
            cost = _cost_details(None, estimates.get(_operation(spec)))
            self._event(db, run_id, node_id, "RECOVERED" if safe else "UNCERTAIN", attempt=row["attempt"], **cost)
        db.commit()

    def _recorded_cost(self, db, run_id):
        """Total cost charged to this run, one amount per node attempt, as a Decimal.

        Amounts come from the event log, so they survive edit and retry. A later event for the same
        attempt replaces an earlier one. Databases written before attempt costs were logged keep
        counting the cost_usd stored in a succeeded node's output.
        """
        charges = {}
        # _json writes the key exactly so, which lets SQLite pass over the events without a cost.
        rows = db.execute("SELECT node_id, details FROM events WHERE run_id = ? AND node_id IS NOT NULL "
                          "AND instr(details, '\"cost_usd\"') ORDER BY id", (run_id,))
        for row in rows:
            details = _decode(row["details"])
            if isinstance(details, dict) and type(details.get("attempt")) is int:
                cost = _valid_cost(details.get("cost_usd"))
                if cost is not None:
                    charges[(row["node_id"], details["attempt"])] = cost
        for node_id, row in self._nodes(db, run_id).items():
            if row["status"] == "SUCCEEDED" and (node_id, row["attempt"]) not in charges:
                charges[(node_id, row["attempt"])] = _output_cost(_decode(row["output"])) or 0.0
        return _total_cost(charges.values())

    def _record_future_outcome(self, db, run_id, future, node_id, attempt, spec, interrupted, estimate, mirror):
        """Store one finished attempt and return the cost charged for it; mirror, the node's row, follows.

        Whatever the handler returned or raised is the outcome of this node alone. An error let through
        here would end the whole run and leave every started node RUNNING.
        """
        try:
            # exception() hands over what the handler raised, sys.exit() and KeyboardInterrupt included;
            # result() would raise those two here, as if the run itself had been told to stop.
            exc = future.exception()
            if exc is None:
                output = _json(future.result())
                output.encode("utf-8")
        except Exception as unusable:
            exc = unusable
        if exc is None:
            state, error, fields = "SUCCEEDED", {}, {"output": output}
            data = _decode(output)
            cost = _cost_details(_output_cost(data), estimate)
        else:
            # After a run timeout or an interrupt, retry_on_interrupt decides whether the node may be
            # edited and rerun (FAILED) or must wait for the operator (UNCERTAIN), as it does in _recover.
            safe = _can_retry_interrupted(spec) if interrupted else spec["retry_safe"]
            state = "REJECTED" if _is_input_rejected(exc) else ("FAILED" if safe else "UNCERTAIN")
            # Adapters write InputRejected messages themselves, so they are kept to say what to fix.
            error = fields = {"error": _error_text(exc, state == "REJECTED")}
            # InputRejected promises no external effect, so no estimate is charged for it.
            cost = _cost_details(_raised_cost(exc), None if state == "REJECTED" else estimate)
        self._update(db, run_id, node_id, status=state, **fields)
        mirror.update(status=state, **fields)
        self._event(db, run_id, node_id, state, attempt=attempt, **error, **cost)
        return cost.get("cost_usd", 0.0)

    def _settle_interrupted(self, db, run_id, futures, estimates, keep_waiting):
        """Close an interrupted run; safe to call again if another interrupt cuts it short."""
        db.rollback()  # drop a record the interrupt cut in half; it is written again below
        while futures:
            finished, _ = wait(futures, timeout=0.5 if keep_waiting else 0, return_when=FIRST_COMPLETED)
            for future in finished:
                node_id, attempt, spec, _ = futures[future]
                row = self._node(db, run_id, node_id)
                if row["status"] == "RUNNING" and row["attempt"] == attempt:
                    self._record_future_outcome(
                        db, run_id, future, node_id, attempt, spec, True,
                        estimates.get(_operation(spec)), row)
                    db.commit()
                del futures[future]
            if not keep_waiting and not finished:
                break
        # A node marked RUNNING whose handler never reached futures was cut off while being
        # dispatched: treat it like an attempt lost with the coordinator.
        still_running = {entry[0] for entry in futures.values()}
        self._recover(db, run_id, self._nodes(db, run_id), estimates, skip=still_running)
        self._event(db, run_id, None, "RUN_INTERRUPTED",
                    **({"still_running": sorted(still_running)} if still_running else {}))
        db.commit()

    def run(
        self,
        run_id,
        handler,
        workers=2,
        *,
        preflight=None,
        worker_limits=None,
        max_cost_usd=None,
        timeout_seconds=None,
        cancel_event=None,
        cost_estimates=None,
    ):
        """Dispatch tasks with an optional concurrency limit per inputs.operation.

        max_cost_usd stops new dispatches once the cost charged to the run reaches it. An attempt is
        charged the cost_usd its output reports, or the cost_usd attribute of the exception it raised;
        when it reports neither, it is charged cost_estimates[inputs.operation] if given, else nothing.
        """
        if type(workers) is not int or workers < 1:
            raise ValueError("workers must be a positive integer")
        limits = {} if worker_limits is None else worker_limits
        if not isinstance(limits, Mapping) or any(
                not isinstance(name, str) or type(limit) is not int or limit < 1
                for name, limit in limits.items()):
            raise ValueError("operation worker limits must be positive integers")
        limits = dict(limits)
        estimates = {} if cost_estimates is None else cost_estimates
        if not isinstance(estimates, Mapping) or any(not isinstance(name, str) for name in estimates):
            raise ValueError("operation cost estimates must be positive numbers")
        estimates = {name: _positive_number(value, "operation cost estimates") for name, value in estimates.items()}
        if max_cost_usd is not None:
            max_cost_usd = _positive_number(max_cost_usd, "max_cost_usd")
            cost_limit = _amount(max_cost_usd)
        if timeout_seconds is not None:
            timeout_seconds = _positive_number(timeout_seconds, "timeout_seconds")
        effective_cancel = cancel_event if cancel_event is not None else threading.Event()
        accepts_cancel = _accepts_cancel_event(handler)
        deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds

        with self._write() as db, ThreadPoolExecutor(max_workers=workers) as pool:
            version = self._run_info(db, run_id)["version"]
            nodes = self._nodes(db, run_id)
            if preflight is not None:
                queued = self._queued(nodes)
                preflight(queued, self._runnable(nodes, queued))
            self._recover(db, run_id, nodes, estimates)
            cumulative_cost = self._recorded_cost(db, run_id)
            # This process holds the database lock for the whole run, so an in-memory copy of the
            # node rows stays exact; every write below goes to both. Ready nodes (PENDING with every
            # dependency SUCCEEDED) are kept in database order, which is the order a full scan visits.
            nodes = self._nodes(db, run_id)
            order = {name: index for index, name in enumerate(nodes)}
            names = list(nodes)
            specs = {name: _decode(row["spec"]) for name, row in nodes.items()}
            children = {name: [] for name in nodes}
            waiting = {}
            for name, spec in specs.items():
                for dep in spec["deps"]:
                    children[dep].append(name)
                waiting[name] = sum(nodes[dep]["status"] != "SUCCEEDED" for dep in spec["deps"])
            approvals = []
            # One queue per limited operation and one for all other tasks (None), so that a full
            # operation is passed over as a whole instead of task by task.
            queues = {None: [], **{name: [] for name in limits}}

            def group_of(spec):
                group = _operation(spec)
                return group if group in limits else None

            def enqueue(node_id):
                spec = specs[node_id]
                bisect.insort(approvals if spec["kind"] == "approval" else queues[group_of(spec)], order[node_id])

            for name, row in nodes.items():
                if row["status"] == "PENDING" and not waiting[name]:
                    enqueue(name)
            rejections = self._rejections(db, run_id)
            upstream = (None, None, None)  # the last dependencies used, their hash, their reusable outputs
            futures = {}
            in_flight = dict.fromkeys(queues, 0)
            budget_logged = False
            timeout_logged = False

            def write(node_id, **fields):
                self._update(db, run_id, node_id, **fields)
                nodes[node_id].update(fields)

            def timed_out():
                """Cancel at the deadline and log it once; return whether the deadline has passed."""
                nonlocal timeout_logged
                if deadline is None or time.monotonic() < deadline:
                    return False
                effective_cancel.set()
                if not timeout_logged:
                    self._event(db, run_id, None, "RUN_TIMEOUT", timeout_seconds=timeout_seconds)
                    db.commit()
                    timeout_logged = True
                return True

            def dispatch():
                """One pass over the ready nodes in database order, as a scan of every node would make.

                Tasks picked in the pass are handed to the pool before each approval and at the end of
                the pass, so they keep the order of a full scan. An interrupt during the pass starts no
                task that is still only picked, and leaves it PENDING.
                """
                submit = []
                scan(submit)
                launch(submit)

            def launch(submit):
                """Start the picked tasks one by one, unless the deadline passed since they were picked.

                Each is marked RUNNING and committed just before it is handed to the pool, so an
                interrupt, a crash or a pool that cannot start a thread catches at most that one task.
                Picking writes nothing, so at the deadline the rest simply go back to the ready list,
                still PENDING with the attempt they had: no handler starts after RUN_TIMEOUT.
                Return whether the run may go on.
                """
                while submit:
                    if timed_out():
                        for node_id, _attempt, _spec, group, _inputs, _fingerprint in submit:
                            enqueue(node_id)
                            in_flight[group] -= 1
                        submit.clear()
                        return False
                    node_id, attempt, spec, group, inputs, fingerprint = submit.pop(0)
                    given = _decode(nodes[node_id]["spec"])  # the handler's own copy: it may change it
                    write(node_id, status="RUNNING", attempt=attempt, fingerprint=fingerprint, error=None)
                    self._event(db, run_id, node_id, "STARTED", attempt=attempt, fingerprint=fingerprint)
                    db.commit()
                    future = (
                        pool.submit(handler, given, inputs, cancel_event=effective_cancel)
                        if accepts_cancel
                        else pool.submit(handler, given, inputs)
                    )
                    futures[future] = (node_id, attempt, spec, group)
                return True

            def scan(submit):
                """Visit the ready nodes in database order; position is where the unvisited ones begin.

                Once every worker is busy or the budget is spent, no further task starts in this pass.
                One look at the deadline then stands for all tasks up to the next approval, and likewise
                for those whose operation is at its limit.
                """
                nonlocal budget_logged
                position, blocked = 0, False
                while True:
                    boundary = approvals[0] if approvals else len(names)
                    while True:
                        heads = []
                        for group, queue in queues.items():
                            first = bisect.bisect_left(queue, position)
                            if first < len(queue) and queue[first] < boundary:
                                heads.append((queue[first], group))
                        if not heads:
                            break
                        if timed_out():
                            return
                        if max_cost_usd is not None and cumulative_cost >= cost_limit:
                            if not budget_logged:
                                self._event(db, run_id, None, "BUDGET_REACHED",
                                            cost_usd=round(_shown_cost(cumulative_cost), 6), max_cost_usd=max_cost_usd)
                                db.commit()
                                budget_logged = True
                            blocked = True
                        blocked = blocked or len(futures) + len(submit) >= workers
                        free = [] if blocked else [
                            head for head in heads if head[1] is None or in_flight[head[1]] < limits[head[1]]]
                        if free:
                            position, group = min(free, key=lambda head: head[0])
                            submit.append(pick(names[position], group))
                        else:
                            position = boundary
                    # Tasks before this approval start before it is prepared, as in a full scan.
                    if not approvals or not launch(submit):
                        return
                    ask_for_approval(names[approvals.pop(0)])

            def upstream_of(spec):
                """Hash and decode dependencies once for neighbouring tasks that share them."""
                nonlocal upstream
                if upstream[0] != spec["deps"]:
                    upstream = (spec["deps"], self._hashed_deps(spec["deps"], nodes), {})
                return upstream[1:]

            def pick(node_id, group):
                """Take one task off its queue; launch() writes the RUNNING mark when it starts the handler."""
                spec, row = specs[node_id], nodes[node_id]
                hashed_deps, outputs = upstream_of(spec)
                fingerprint = self._fingerprint(run_id, version, row, spec, hashed_deps)
                inputs = {dep: _own_copy(outputs, dep, nodes[dep]["output"]) for dep in spec["deps"]}
                queue = queues[group]
                del queue[bisect.bisect_left(queue, order[node_id])]
                in_flight[group] += 1
                return node_id, row["attempt"] + 1, spec, group, inputs, fingerprint

            def ask_for_approval(node_id):
                spec, row = specs[node_id], nodes[node_id]
                fingerprint = self._fingerprint(run_id, version, row, spec, upstream_of(spec)[0])
                content = self._approval_content(spec, nodes)
                rejected_at = rejections.get((node_id, content))
                if rejected_at is not None:
                    # A reviewer already turned this exact content down; do not ask again.
                    error = f"ApprovalRejected: the same content was rejected at revision {rejected_at}"
                    write(node_id, status="REJECTED", fingerprint=fingerprint, token=None, error=error)
                    self._event(db, run_id, node_id, "REJECTION_KEPT", fingerprint=fingerprint,
                                revision=row["revision"], content_sha256=content, rejected_revision=rejected_at)
                else:
                    write(node_id, status="AWAITING_APPROVAL", fingerprint=fingerprint, token=_approval_token())
                    self._event(db, run_id, node_id, "AWAITING_APPROVAL", fingerprint=fingerprint)
                db.commit()

            def succeeded(node_id):
                for child in children[node_id]:
                    waiting[child] -= 1
                    if not waiting[child] and nodes[child]["status"] == "PENDING":
                        enqueue(child)

            try:
                while True:
                    if not timed_out() and not effective_cancel.is_set():
                        dispatch()
                    if not futures:
                        break
                    while True:
                        finished, _ = wait(futures, timeout=0.05, return_when=FIRST_COMPLETED)
                        if finished:
                            break
                        timed_out()
                    for future in finished:
                        # Record and commit first: an interrupt in between must still find the future.
                        node_id, attempt, spec, group = futures[future]
                        cumulative_cost = _MONEY.add(cumulative_cost, _amount(self._record_future_outcome(
                            db, run_id, future, node_id, attempt, spec, effective_cancel.is_set(),
                            estimates.get(_operation(spec)), nodes[node_id])))
                        db.commit()
                        del futures[future]
                        in_flight[group] -= 1
                        if nodes[node_id]["status"] == "SUCCEEDED":
                            succeeded(node_id)
            except KeyboardInterrupt:
                effective_cancel.set()
                # Leaving the pool waits for every started handler anyway, so wait here and keep
                # what they return instead of leaving their nodes RUNNING. A second interrupt stops
                # the waiting: what has returned is still recorded, the rest stays RUNNING.
                keep_waiting = True
                while True:
                    try:
                        self._settle_interrupted(db, run_id, futures, estimates, keep_waiting)
                        break
                    except KeyboardInterrupt:
                        keep_waiting = False
                raise
        return self.status(run_id)

    def retry(self, run_id, node_id):
        with self._write() as db:
            row = self._node(db, run_id, node_id)
            # A retry-safe node is UNCERTAIN only after an interruption with retry_on_interrupt false.
            if row["status"] not in ("FAILED", "UNCERTAIN") or not _decode(row["spec"])["retry_safe"]:
                raise ValueError("retry requires a failed or interrupted retry-safe node")
            self._update(db, run_id, node_id, status="PENDING", error=None)
            self._event(db, run_id, node_id, "RETRY_REQUESTED", attempt=row["attempt"], previous=row["status"])
        return self.status(run_id)

    def resolve(self, run_id, node_id, output):
        encoded = _json(output)
        with self._write() as db:
            row = self._node(db, run_id, node_id)
            if row["status"] != "UNCERTAIN":
                raise ValueError("resolve requires an uncertain node with an externally verified result")
            self._update(db, run_id, node_id, status="SUCCEEDED", output=encoded, error=None)
            cost = _cost_details(_output_cost(output), None)
            self._event(db, run_id, node_id, "RESOLVED", attempt=row["attempt"], **cost)
        return self.status(run_id)

    def approve(self, run_id, node_id, token, *, reviewer=None, note=None):
        return self._decide_approval(run_id, node_id, token, approved=True, reviewer=reviewer, note=note)

    def reject(self, run_id, node_id, token, *, reason=None, reviewer=None):
        return self._decide_approval(run_id, node_id, token, approved=False, reason=reason, reviewer=reviewer)

    def _decide_approval(self, run_id, node_id, token, *, approved, reviewer=None, note=None, reason=None):
        remarks = {field: _nonempty_text(value, field)
                   for field, value in (("reviewer", reviewer), ("note", note), ("reason", reason))
                   if value is not None}
        with self._write() as db:
            version = self._run_info(db, run_id)["version"]
            row = self._node(db, run_id, node_id)
            spec = _decode(row["spec"])
            nodes = {dep: self._node(db, run_id, dep) for dep in spec["deps"]}
            # Name the state first, so an operator is not sent looking for a mistyped token.
            if spec["kind"] != "approval":
                raise ValueError(f"{node_id} is not an approval node")
            if row["status"] == "REJECTED":
                raise ValueError(f"{node_id} was rejected; revise what it approves, then run again for a new token")
            if row["status"] == "SUCCEEDED":
                raise ValueError(f"{node_id} is already approved")
            if row["status"] != "AWAITING_APPROVAL":
                raise ValueError(f"{node_id} is not awaiting a decision; run the workflow until it issues a token")
            if (not isinstance(row["token"], str) or not isinstance(token, str)
                    or not hmac.compare_digest(row["token"].encode(), token.encode())
                    or any(nodes[dep]["status"] != "SUCCEEDED" for dep in spec["deps"])
                    or row["fingerprint"] != self._fingerprint(
                        run_id, version, row, spec, self._hashed_deps(spec["deps"], nodes))):
                raise ValueError("stale or invalid approval token")
            content = self._approval_content(spec, nodes)
            details = {"fingerprint": row["fingerprint"], **remarks}
            if approved:
                # run issues no token for rejected content, but an older version may have issued this one.
                rejected_at = self._rejections(db, run_id, node_id).get((node_id, content))
                if rejected_at is not None:
                    raise ValueError(f"{node_id}: the same content was rejected at revision {rejected_at}; "
                                     "revise what it approves, then run again for a new token")
                output = _json({"approved": True, **details})
                self._update(db, run_id, node_id, status="SUCCEEDED", token=None, output=output)
                self._event(db, run_id, node_id, "APPROVED", **details)
            else:
                error = f"ApprovalRejected: {remarks['reason']}" if "reason" in remarks else "ApprovalRejected"
                self._update(db, run_id, node_id, status="REJECTED", token=None, output=None, error=error)
                self._event(db, run_id, node_id, "APPROVAL_REJECTED", revision=row["revision"],
                            content_sha256=content, **details)
        return self.status(run_id)

    def edit(self, run_id, node_id, inputs):
        if not isinstance(inputs, dict):
            raise ValueError("inputs must be an object")
        with self._write() as db:
            row = self._node(db, run_id, node_id)
            nodes = self._nodes(db, run_id)
            spec = _decode(row["spec"])
            if _json(spec["inputs"]) != _json(inputs):
                # Everything downstream of the edited node: a walk over the reversed dependency edges.
                specs = {name: _decode(other["spec"]) for name, other in nodes.items()}
                children = {name: [] for name in nodes}
                for name, other in specs.items():
                    for dep in other["deps"]:
                        children[dep].append(name)
                affected = {node_id}
                frontier = [node_id]
                while frontier:
                    for child in children[frontier.pop()]:
                        if child not in affected:
                            affected.add(child)
                            frontier.append(child)
                if any(nodes[name]["status"] in ("RUNNING", "UNCERTAIN") for name in affected):
                    raise ValueError("resolve in-flight or uncertain external work, or retry it if it is "
                                     "retry-safe, before editing affected nodes")
                for name in sorted(affected):
                    previous = specs[name]
                    if (nodes[name]["status"] == "SUCCEEDED" and previous["kind"] == "task"
                            and not previous["retry_safe"]):
                        raise ValueError(f"editing would repeat completed external work: {name}; start a new run")
                spec["inputs"] = inputs
                self._update(db, run_id, node_id, spec=_json(spec))
                for name in sorted(affected):
                    revision = nodes[name]["revision"] + 1
                    # The output is about to be cleared. A database written before attempt costs were
                    # logged holds the cost only there, so the event carries it on.
                    cost = None
                    if nodes[name]["status"] == "SUCCEEDED":
                        cost = _output_cost(_decode(nodes[name]["output"]))
                    spent = {"attempt": nodes[name]["attempt"], **_cost_details(cost, None)} if cost else {}
                    self._update(db, run_id, name, status="PENDING", revision=revision, token=None,
                                 output=None, fingerprint=None, error=None)
                    self._event(db, run_id, name, "INVALIDATED", changed_node=node_id, revision=revision, **spent)
        return self.status(run_id)
