"""Check which blind-review ballots still need to be collected, and count a complete set by version."""

import argparse
import json
from pathlib import Path
import re
import sys


def _utf8_stdio():
    for stream, mode in ((sys.stdout, "strict"), (sys.stderr, "replace")):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors=mode)
            except (AttributeError, OSError, ValueError):
                pass


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def read_json(path):
    # utf-8-sig accepts the byte order mark that Windows PowerShell 5.1 writes for "UTF8".
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)


def load_roster(manifest_path):
    manifest = read_json(manifest_path)
    reviewers = manifest.get("reviewers") if isinstance(manifest, dict) else None
    if not isinstance(reviewers, dict) or not reviewers:
        raise ValueError("manifest requires a nonempty reviewers object")

    roster = {}
    paths = set()
    for name, entry in reviewers.items():
        if not name.strip() or not isinstance(entry, dict):
            raise ValueError("reviewers require a nonempty ID and an object")
        digest = entry.get("packet_sha256")
        filename = entry.get("vote_file")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError(f"{name}: packet_sha256 must be a lowercase SHA-256 digest")
        if not isinstance(filename, str) or not filename.strip():
            raise ValueError(f"{name}: vote_file must be a nonempty path")
        path = manifest_path.parent / filename
        try:
            path = path.resolve()
        except (OSError, RuntimeError):
            path = path.absolute()
        if path in paths:
            raise ValueError("vote files must be distinct")
        paths.add(path)
        roster[name] = (path, digest)
    return roster


def load_keys(paths):
    """Map each packet digest to the version behind A and B, from the keys blind_review.py wrote."""
    versions = {}
    for path in paths:
        key = read_json(path)
        for entry in (key, key.get("swapped")) if isinstance(key, dict) else (key,):
            if entry is None:
                continue
            digest = entry.get("packet_sha256") if isinstance(entry, dict) else None
            roles = entry.get("roles") if isinstance(entry, dict) else None
            if (not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
                    or roles not in ({"A": "baseline", "B": "candidate"}, {"A": "candidate", "B": "baseline"})):
                raise ValueError(f"{path}: not a mapping file written by blind_review.py")
            if versions.setdefault(digest, roles) != roles:
                raise ValueError(f"{path}: contradicts another mapping file")
    return versions


def tally(ballots, versions):
    """Count complete ballots by version, by label, and by which version stood first."""
    result = {
        "versions": {"baseline": 0, "candidate": 0, "tie": 0},
        "labels": {"A": 0, "B": 0, "tie": 0},
        "by_first": {role: {"baseline": 0, "candidate": 0, "tie": 0} for role in ("baseline", "candidate")},
    }
    for digest, choice in ballots:
        roles = versions[digest]
        version = roles.get(choice, "tie")
        result["versions"][version] += 1
        result["labels"][choice] += 1
        result["by_first"][roles["A"]][version] += 1
    return result


def read_ballot(name, path, digest):
    """Return the ballot's problem and its choice; one of the two is None."""
    try:
        ballot = read_json(path)
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "unreadable", None
    except (ValueError, RecursionError):
        return "invalid_json", None
    if not isinstance(ballot, dict) or ballot.get("choice") not in ("A", "B", "tie"):
        return "invalid_ballot", None
    if ballot.get("reviewer") != name:
        return "reviewer_mismatch", None
    if ballot.get("packet_sha256") != digest:
        return "packet_mismatch", None
    return None, ballot["choice"]


def ballot_problem(name, path, digest):
    return read_ballot(name, path, digest)[0]


def main():
    _utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="manager's frozen reviewer roster")
    parser.add_argument("--key", type=Path, action="append", default=[],
                        help="mapping file from blind_review.py; counts the votes by version once every ballot is in")
    args = parser.parse_args()
    try:
        roster = load_roster(args.manifest)
        versions = load_keys(args.key)
        unknown = [name for name, (_, digest) in roster.items() if args.key and digest not in versions]
        if unknown:
            raise ValueError(f"no mapping file covers the packet of: {', '.join(unknown)}")
    except RecursionError:
        parser.exit(2, "review votes: input JSON is nested too deeply\n")
    except (OSError, ValueError) as exc:
        parser.exit(2, f"review votes: {exc}\n")

    accepted = []
    needs_ballot = {}
    ballots = []
    for name, (path, digest) in roster.items():
        problem, choice = read_ballot(name, path, digest)
        if problem is None:
            accepted.append(name)
            ballots.append((digest, choice))
        else:
            needs_ballot[name] = problem
    report = {"accepted": accepted, "needs_ballot": needs_ballot}
    if args.key:
        # Nothing is unblinded while ballots are missing, so no later vote can lean on the count.
        report["tally"] = None if needs_ballot else tally(ballots, versions)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return int(bool(needs_ballot))


if __name__ == "__main__":
    raise SystemExit(main())
