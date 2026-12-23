"""Property tests for the protocol scripts: fixed bugs as whole input classes, and their invariants.

Standard library only. Each property runs over many seeded random cases; a failure names its seed,
BJM_PROPERTY_SEED=<seed> replays just that case and BJM_PROPERTY_SCALE multiplies the case counts.
"""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import tempfile
import unittest
from urllib.parse import quote

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SCALE = float(os.environ.get("BJM_PROPERTY_SCALE", "1"))
ONLY_SEED = os.environ.get("BJM_PROPERTY_SEED")


def load(name):
    spec = importlib.util.spec_from_file_location(f"prop_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


blind_review = load("blind_review")
review_votes = load("check_review_votes")
workflow = load("workflow")


def for_all(test, cases, body):
    seeds = [int(ONLY_SEED)] if ONLY_SEED is not None else range(max(1, int(cases * SCALE)))
    for seed in seeds:
        with test.subTest(seed=seed):
            body(random.Random(seed))


ZERO_WIDTH = ("​", "‌", "‍", "⁠", "﻿", "­")


def fullwidth(text, rng):
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" and rng.random() < 0.6 else c for c in text)


SHORT_ESCAPES = {'"': '\\"', "\\": "\\\\", "/": "\\/", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def json_text(text, rng):
    """The inside of a JSON string as any program may write it: short escapes, \\uXXXX in either case, or as it is."""
    def written(char):
        must = char in '"\\' or char < " "
        if char in SHORT_ESCAPES and rng.random() < (0.7 if must else 0.3):
            return SHORT_ESCAPES[char]
        if must or rng.random() < (0.8 if char > "~" else 0.1):
            units = char.encode("utf-16-be")
            return "".join(("\\u%04x" if rng.random() < 0.5 else "\\u%04X") % int.from_bytes(units[at:at + 2], "big")
                           for at in range(0, len(units), 2))
        return char
    return "".join(map(written, text))


def disguise(marker, rng):
    """Write a version marker in one of the ways found leaking through (v1.5.1, v1.14.0), or several at once."""
    text = marker
    for step in rng.sample(("case", "fullwidth", "zero-width", "whitespace", "backslash", "double-slash",
                            "dot-segment", "json-escape"), rng.randint(1, 4)):
        if step == "case":
            text = "".join(c.upper() if rng.random() < 0.5 else c for c in text)
        elif step == "fullwidth":
            text = fullwidth(text, rng)
        elif step == "zero-width":
            text = "".join(c + (rng.choice(ZERO_WIDTH) if rng.random() < 0.3 else "") for c in text)
        elif step == "whitespace":
            text = "".join(c + (rng.choice((" ", "\n", "\t", "\f", "　")) if rng.random() < 0.3 else "") for c in text)
        elif step == "backslash":
            text = text.replace("/", "\\")
        elif step == "double-slash":
            text = text.replace("/", "//")
        elif step == "dot-segment":
            text = text.replace("/", "/./")
        elif not any(c in text for c in "\n\t\r\f"):
            text = json.dumps(text.replace("/", "\\"), ensure_ascii=False)[1:-1]
    # Whole-text encoding comes last, as it does when a program writes the text out: a URL or a JSON string.
    outer = rng.random()
    if outer < 0.25:
        text = quote(text, safe="")
    elif outer < 0.5:
        text = json_text(text, rng)
    return text


def random_marker(rng):
    # One marker in three has Chinese characters, one of them outside the basic plane (two \uXXXX escapes in JSON).
    alphabet = "abcdefgh0123456789_-." + ("新旧流程稿件𠮷" if rng.random() < 0.33 else "")
    parts = ["".join(rng.choice(alphabet) for _ in range(rng.randint(2, 7)))
             for _ in range(rng.randint(1, 3))]
    marker = "/".join(parts)
    return marker if re.search(r"[a-h0-9新旧流程稿件𠮷]", marker) else "v" + marker


CLEAN = "qrstuwxyz QRSTUWXYZ 甲乙丙\n"


def clean_text(rng, low=1, high=60):
    text = "".join(rng.choice(CLEAN) for _ in range(rng.randint(low, high)))
    return text if text.strip() else "q" + text


class Inputs:
    """Three input files with names that cannot appear in clean text."""

    def __init__(self, brief, baseline, candidate):
        self._directory = tempfile.TemporaryDirectory(prefix="bjm9")
        root = Path(self._directory.name)
        self.paths = []
        for name, text in (("brief.md", brief), ("base9.md", baseline), ("cand9.md", candidate)):
            path = root / name
            path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
            self.paths.append(path)

    def __enter__(self):
        return self.paths

    def __exit__(self, *exc):
        self._directory.cleanup()


class BlindReviewProperties(unittest.TestCase):
    def test_every_disguised_marker_is_refused(self):
        """v1.5.1: case, full-width forms, invisible characters, spaces, backslashes, repeated or dotted
        slashes, JSON escaping and URL encoding no longer let a version marker through, alone or combined.
        v1.14.0: neither does a JSON string that writes line breaks as \\n or Chinese as \\uXXXX."""
        def body(rng):
            marker = random_marker(rng)
            leaked = clean_text(rng, 0, 20) + disguise(marker, rng) + clean_text(rng, 0, 20)
            texts = [clean_text(rng), clean_text(rng), clean_text(rng)]
            role = rng.randrange(3)
            texts[role] = leaked
            with Inputs(*texts) as paths:
                with self.assertRaisesRegex(ValueError, "known version identifier", msg=repr((marker, leaked))):
                    blind_review.read_inputs(*paths, [marker])

        for_all(self, 600, body)

    def test_counterexample_a_json_escaped_line_break_inside_a_marker(self):
        """Counterexample found by reading, fixed in v1.14.0: JSON-escaped paths and paths broken across lines
        were each caught (v1.5.1), but a path broken across lines and then JSON-escaped was not: the text holds
        a literal backslash-n, which normalized to "/n"."""
        leaked = json.dumps({"path": "runs/v\n2/out.md"})  # {"path": "runs/v\\n2/out.md"}
        with Inputs("brief", leaked, "candidate") as paths:
            with self.assertRaisesRegex(ValueError, "known version identifier"):
                blind_review.read_inputs(*paths, ["runs/v2/out.md"])

    def test_markers_inside_a_json_string_are_refused(self):
        """v1.14.0: JSON as many programs write it by default, with Chinese as \\uXXXX."""
        for marker, text in (("新流程", "用新流程写的"), ("稿件\\第一版", "D:\\稿件\\第一版\\a.txt"), ("𠮷田组", "𠮷田组写的"),
                             ('稿件"甲"版', '用稿件"甲"版写的'), ("runs/current", "runs/cur\frent"), ("runs/current", "runs/cur\r\nrent/a"), ("runs/current", "runs/\tcurrent"), ("v1.14", "v1.\n14")):
            for ascii_only in (True, False):
                with self.subTest(marker=marker, ascii_only=ascii_only), \
                        Inputs("brief", "baseline", json.dumps({"text": text}, ensure_ascii=ascii_only)) as paths:
                    with self.assertRaisesRegex(ValueError, "known version identifier"):
                        blind_review.read_inputs(*paths, [marker])

    def test_reading_json_escapes_only_adds_a_form(self):
        """The text as written is always searched too, so no text refused before v1.14.0 passes now; text with
        backslashes that is not JSON stays usable, and a broken escape is left as it is."""
        for text in (r"C:\notes\new\a.txt", r"\frac{1}{2}", r"^\s+\w{3}$", r"\u12", "\\", r"\ud800", r"\\u65b0"):
            with self.subTest(text=text):
                self.assertLessEqual(set(blind_review.forms(text)), blind_review.text_forms(text))
                with Inputs("brief", text + " x", "candidate") as paths:
                    blind_review.read_inputs(*paths, ["zz-label"])

    def test_text_of_only_invisible_characters_or_spaces_is_empty(self):
        """v1.5.1: a file with only a BOM, zero-width characters or whitespace is refused as empty."""
        def body(rng):
            filler = "".join(rng.choice(ZERO_WIDTH + (" ", "\n", "\t", "\r", "　"))
                             for _ in range(rng.randint(0, 12)))
            texts = [clean_text(rng), clean_text(rng), clean_text(rng)]
            role = rng.randrange(3)
            texts[role] = rng.choice(("", "﻿")) + filler
            with Inputs(*texts) as paths:
                with self.assertRaisesRegex(ValueError, "is empty"):
                    blind_review.read_inputs(*paths, [])

        for_all(self, 200, body)

    def test_clean_material_passes_and_the_packet_hides_which_output_is_which(self):
        """Invariant: clean texts are kept byte for byte, A and B are the two outputs in some order, and
        the key names that order and the packet's digest."""
        seen = set()

        def body(rng):
            texts = [clean_text(rng), clean_text(rng), clean_text(rng)]
            with Inputs(*texts) as paths:
                packet, key = blind_review.prepare(*paths, [random_marker(rng).replace("/", "")[:3] + "abc"])
            packet_data, key_data = json.loads(packet), json.loads(key)
            self.assertEqual(packet_data["brief"], texts[0])
            roles = key_data["roles"]
            self.assertEqual(sorted(roles.values()), ["baseline", "candidate"])
            by_role = {"baseline": texts[1], "candidate": texts[2]}
            self.assertEqual(packet_data["outputs"], {label: by_role[role] for label, role in roles.items()})
            self.assertEqual(key_data["packet_sha256"], hashlib.sha256(packet).hexdigest())
            seen.add(roles["A"])

        for_all(self, 120, body)
        if ONLY_SEED is None:
            self.assertEqual(seen, {"baseline", "candidate"}, "both orders should occur")


class ReviewVoteProperties(unittest.TestCase):
    def _write(self, directory, name, data):
        path = Path(directory) / name
        path.write_bytes(data)
        return path

    def test_any_ballot_bytes_give_a_listed_answer_and_never_raise(self):
        """v1.8.1: a BOM is accepted, and JSON nested arbitrarily deep is reported as invalid_json instead
        of raising; arbitrary bytes always map to one of the listed reasons."""
        reasons = {None, "unreadable", "invalid_json", "invalid_ballot", "reviewer_mismatch", "packet_mismatch"}
        digest = "a" * 64

        def body(rng):
            kind = rng.randrange(4)
            if kind == 0:
                depth = rng.choice((1, 10, 1000, 100000))
                data = ("[" * depth + "]" * depth).encode()
            elif kind == 1:
                data = bytes(rng.randrange(256) for _ in range(rng.randint(0, 40)))
            elif kind == 2:
                ballot = {"choice": rng.choice(("A", "B", "tie", "C", 1, None)),
                          "reviewer": rng.choice(("r1", "r2")), "packet_sha256": rng.choice((digest, "b" * 64))}
                data = json.dumps(ballot).encode()
            else:
                data = b'{"choice": "A", "choice": "B", "reviewer": "r1", "packet_sha256": "' + digest.encode() + b'"}'
            if rng.random() < 0.5:
                data = b"\xef\xbb\xbf" + data
            with tempfile.TemporaryDirectory() as directory:
                path = self._write(directory, "vote.json", data)
                problem = review_votes.ballot_problem("r1", path, digest)
            self.assertIn(problem, reasons)
            if kind == 3:
                self.assertEqual(problem, "invalid_json")  # duplicate keys are refused

        for_all(self, 300, body)

    def test_a_valid_ballot_is_accepted_with_or_without_a_bom(self):
        """v1.8.1: PowerShell 5.1 writes UTF-8 with a BOM; such ballots count."""
        def body(rng):
            digest = "".join(rng.choice("0123456789abcdef") for _ in range(64))
            data = json.dumps({"choice": rng.choice(("A", "B", "tie")), "reviewer": "r1",
                               "packet_sha256": digest}, ensure_ascii=rng.random() < 0.5).encode("utf-8")
            with tempfile.TemporaryDirectory() as directory:
                path = self._write(directory, "vote.json", rng.choice((b"", b"\xef\xbb\xbf")) + data)
                self.assertIsNone(review_votes.ballot_problem("r1", path, digest))

        for_all(self, 100, body)

    def test_a_deeply_nested_roster_raises_only_what_main_reports(self):
        """v1.8.1: load_roster fails with ValueError or RecursionError, which main turns into exit code 2."""
        def body(rng):
            depth = rng.choice((5, 1000, 100000))
            data = ('{"reviewers":' + "[" * depth + "]" * depth + "}").encode()
            with tempfile.TemporaryDirectory() as directory:
                path = self._write(directory, "roster.json", data)
                with self.assertRaises((ValueError, RecursionError)):
                    review_votes.load_roster(path)

        for_all(self, 30, body)


DOMAIN = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")


def model_domain_ok(domain):
    """Independent model of a valid domain slug: lowercase segments joined by single hyphens."""
    if not domain or len(domain) > 64 or not ("a" <= domain[0] <= "z"):
        return False
    segments = domain.split("-")
    return all(segment and all(c.isascii() and (c.islower() or c.isdigit()) for c in segment)
               for segment in segments)


class RouteProperties(unittest.TestCase):
    def test_domain_acceptance_matches_the_slug_model(self):
        """Invariant: route accepts a domain iff it is a lowercase slug of at most 64 characters."""
        alphabet = "abz09-_A. é"

        def body(rng):
            domain = "".join(rng.choice(alphabet) for _ in range(rng.choice((0, 1, 2, 5, 10, 64, 65))))
            if rng.random() < 0.3:  # mostly well-formed and close to the limit, which random characters never are
                domain = "a" + "".join(rng.choice("abz09") for _ in range(rng.choice((62, 63, 64))))
            intent = rng.choice(workflow.INTENTS)
            if model_domain_ok(domain):
                workflow.route(intent, domain)
            else:
                with self.assertRaises(ValueError):
                    workflow.route(intent, domain)

        for_all(self, 800, body)

    def test_results_are_fresh_and_consistent(self):
        """Invariant: each call returns new lists (a caller's change never leaks into later calls), depth
        follows complex, and the checks always start with the intent's own checks."""
        domains = ("software", "creative", "research", "data-pipeline", "x1")

        def body(rng):
            intent, domain, complex_ = rng.choice(workflow.INTENTS), rng.choice(domains), rng.random() < 0.5
            first = workflow.route(intent, domain, complex_)
            first["checks"].append("tampered")
            first["modules"].append("tampered")
            second = workflow.route(intent, domain, complex_)
            self.assertNotIn("tampered", second["checks"] + second["modules"])
            self.assertEqual(second["depth"], "structured" if complex_ else "quick")
            base = list(workflow.METHODS[intent][1])
            self.assertEqual(second["checks"][:len(base)], base)
            if domain != "software":
                self.assertEqual(second["modules"], [])

        for_all(self, 300, body)


def random_state(rng):
    refs = [f"r{index}" for index in range(rng.randint(1, 3))]
    versions = {ref: rng.choice(("v1", "v2")) for ref in refs if rng.random() < 0.9}
    checks, evidence = [], {}
    for index in range(rng.randint(1, 5)):
        kind = rng.choice(workflow.CHECK_KINDS)
        check = {"id": f"c{index}", "kind": kind, "depends_on": rng.sample(refs, rng.randint(1, len(refs))),
                 "required": rng.random() < 0.8, "allow_not_applicable": rng.random() < 0.3}
        if kind == "review" and rng.random() < 0.3:
            check["requires_isolation"] = True
        checks.append(check)
        if rng.random() < 0.85:
            receipt = {"reference": rng.choice(("ref", "")), "result": rng.choice(workflow.RESULTS),
                       "versions": {ref: rng.choice(("v1", "v2")) for ref in check["depends_on"]}}
            if kind == "test":
                receipt.update(exit_code=rng.choice((0, 0, 1)), executed=rng.choice((0, 1, 5)))
            if rng.random() < 0.5:
                receipt["reason"] = "n/a"
            if rng.random() < 0.5:
                receipt["context_isolation"] = rng.choice(("isolated", "shared"))
            evidence[check["id"]] = receipt
    if not any(check["required"] for check in checks):
        checks[0]["required"] = True
    maximum = rng.randint(0, 3)
    return {"versions": versions, "checks": checks, "evidence": evidence,
            "revision_count": rng.randint(0, maximum), "max_revisions": maximum}


class EvaluateProperties(unittest.TestCase):
    def test_ready_means_every_required_check_is_current_and_passing(self):
        """Invariant: READY only with no failure, nothing to recheck and every required version present;
        each required check is PASS or an allowed NOT_APPLICABLE."""
        def body(rng):
            state = random_state(rng)
            result = workflow.evaluate(state)
            if result["status"] == "READY":
                self.assertEqual((result["failures"], result["recheck"]), ([], []))
                for check in state["checks"]:
                    if check["required"]:
                        self.assertTrue(set(check["depends_on"]) <= set(state["versions"]))
                        allowed = ("PASS", "NOT_APPLICABLE") if check.get("allow_not_applicable") else ("PASS",)
                        self.assertIn(result["checks"][check["id"]], allowed)

        for_all(self, 1000, body)

    def test_check_order_does_not_change_the_verdict(self):
        """Invariant: listing the same checks in another order gives the same status and outcomes."""
        def body(rng):
            state = random_state(rng)
            first = workflow.evaluate(state)
            rng.shuffle(state["checks"])
            second = workflow.evaluate(state)
            self.assertEqual((second["status"], second["reason"], second["checks"]),
                             (first["status"], first["reason"], first["checks"]))
            self.assertEqual(sorted(second["failures"]), sorted(first["failures"]))
            self.assertEqual(sorted(second["recheck"]), sorted(first["recheck"]))

        for_all(self, 600, body)

    def test_an_optional_check_never_changes_the_status(self):
        """Invariant: adding a check with required false, whatever its evidence, leaves the status alone."""
        def body(rng):
            state = random_state(rng)
            before = workflow.evaluate(state)
            extra = random_state(rng)["checks"][0]
            extra = dict(extra, id="optional", required=False)
            state["checks"].insert(rng.randint(0, len(state["checks"])), extra)
            if rng.random() < 0.7:
                state["evidence"]["optional"] = {"reference": "ref", "result": rng.choice(workflow.RESULTS),
                                                 "reason": "said so", "exit_code": 0, "executed": 1,
                                                 "context_isolation": "isolated",
                                                 "versions": {ref: state["versions"].get(ref, "v1") for ref in extra["depends_on"]}}
            after = workflow.evaluate(state)
            self.assertEqual((after["status"], after["reason"]), (before["status"], before["reason"]))

        for_all(self, 600, body)

    def test_changing_a_bound_version_makes_passing_evidence_stale(self):
        """Invariant: evidence recorded for other versions is STALE, never PASS."""
        def body(rng):
            state = random_state(rng)
            check = rng.choice(state["checks"])
            ref = check["depends_on"][0]
            state["versions"][ref] = "v1"
            receipt = {"reference": "ref", "result": "PASS", "exit_code": 0, "executed": 1,
                       "context_isolation": "isolated",
                       "versions": {dep: state["versions"].get(dep, "v1") for dep in check["depends_on"]}}
            for dep in check["depends_on"]:
                state["versions"].setdefault(dep, "v1")
            receipt["versions"][ref] = "v2"
            state["evidence"][check["id"]] = receipt
            self.assertEqual(workflow.evaluate(state)["checks"][check["id"]], "STALE")

        for_all(self, 300, body)


class FingerprintProperties(unittest.TestCase):
    def test_fingerprint_is_the_sha256_of_the_file_across_chunk_boundaries(self):
        """Invariant: reading in 64 KiB chunks gives the same digest as hashing the whole file."""
        def body(rng):
            size = rng.choice((0, 1, 65535, 65536, 65537, 131072, rng.randint(0, 200000)))
            data = rng.randbytes(size)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "f.bin"
                path.write_bytes(data)
                self.assertEqual(workflow.fingerprint([str(path)]), {str(path): hashlib.sha256(data).hexdigest()})

        for_all(self, 40, body)


if __name__ == "__main__":
    unittest.main()
