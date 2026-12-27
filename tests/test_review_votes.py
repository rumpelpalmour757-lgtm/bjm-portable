import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PACKAGE = Path(__file__).resolve().parents[1]


class ReviewVotesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = self.root / "roster.json"
        self.digest = hashlib.sha256(b"one published blind-review packet").hexdigest()

    def write_roster(self, *reviewers):
        roster = {name: {"packet_sha256": self.digest, "vote_file": f"{name}.json"}
                  for name in reviewers}
        self.manifest.write_text(json.dumps({"reviewers": roster}), encoding="utf-8")
        return roster

    def write_vote(self, file_owner, *, reviewer=None, digest=None, choice="A"):
        path = self.root / f"{file_owner}.json"
        path.write_text(json.dumps({"reviewer": reviewer or file_owner,
                                    "packet_sha256": digest or self.digest, "choice": choice}),
                        encoding="utf-8")
        return path

    def run_cli(self, expected, *extra):
        result = subprocess.run(
            [sys.executable, "-B", str(PACKAGE / "scripts/check_review_votes.py"), str(self.manifest), *extra],
            cwd=PACKAGE, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        return json.loads(result.stdout) if expected != 2 else result.stderr

    def test_collects_all_bad_receipts_without_requeueing_valid_votes(self):
        self.write_roster("left", "right", "absent", "partial", "old")
        first = self.write_vote("left")
        second = self.write_vote("right", choice="tie")
        kept = [first.read_bytes(), second.read_bytes()]
        (self.root / "partial.json").write_text('{"reviewer":', encoding="utf-8")
        self.write_vote("old", digest="0" * 64)

        report = self.run_cli(1)
        self.assertEqual(report, {"accepted": ["left", "right"], "needs_ballot": {
            "absent": "missing", "partial": "invalid_json", "old": "packet_mismatch",
        }})
        for name in report["needs_ballot"]:
            self.write_vote(name, choice="B")
        completed = self.run_cli(0)
        self.assertEqual(completed["needs_ballot"], {})
        self.assertEqual(len(completed["accepted"]), 5)
        self.assertEqual([first.read_bytes(), second.read_bytes()], kept)

    def test_swapped_and_invalid_votes_are_listed_together(self):
        self.write_roster("first", "second", "third", "duplicate")
        self.write_vote("first", reviewer="second")
        self.write_vote("second", choice="candidate")
        (self.root / "third.json").mkdir()
        duplicate = self.write_vote("duplicate")
        duplicate.write_text(duplicate.read_text().replace('"choice": "A"', '"choice": "A", "choice": "B"'))
        self.assertEqual(self.run_cli(1)["needs_ballot"], {
            "first": "reviewer_mismatch", "second": "invalid_ballot", "third": "unreadable",
            "duplicate": "invalid_json",
        })
        link = self.root / "third.json"
        link.rmdir()
        try:
            link.symlink_to(link)
        except (NotImplementedError, OSError):
            return
        self.assertEqual(self.run_cli(1)["needs_ballot"]["third"], "unreadable")

    def test_rejects_invalid_manifest_and_duplicate_paths(self):
        roster = self.write_roster("left", "right")
        roster["right"]["vote_file"] = "left.json"
        for reviewers, message in (({}, "nonempty"), (roster, "distinct"),
                                   ({"left": {"packet_sha256": "old"}}, "SHA-256")):
            with self.subTest(message=message):
                self.manifest.write_text(json.dumps({"reviewers": reviewers}), encoding="utf-8")
                self.assertIn(message, self.run_cli(2))
        self.manifest.write_text('{"reviewers":{"left":{},"left":{}}}', encoding="utf-8")
        self.assertIn("duplicate JSON key", self.run_cli(2))

    def test_byte_order_mark_is_accepted_and_deep_nesting_is_reported(self):
        self.write_roster("marked", "nested")
        marked = self.write_vote("marked")
        marked.write_bytes(b"\xef\xbb\xbf" + marked.read_bytes())
        (self.root / "nested.json").write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
        self.assertEqual(self.run_cli(1), {"accepted": ["marked"], "needs_ballot": {"nested": "invalid_json"}})

        self.manifest.write_bytes(b"\xef\xbb\xbf" + self.manifest.read_bytes())
        self.assertEqual(self.run_cli(1)["accepted"], ["marked"])
        self.manifest.write_text('{"reviewers": ' + "[" * 100000 + "]" * 100000 + "}", encoding="utf-8")
        error = self.run_cli(2)
        self.assertIn("nested too deeply", error)
        self.assertNotIn("Traceback", error)

    def test_consumes_digest_from_existing_blind_packet_key(self):
        for name, text in (("brief", "Judge clarity."), ("base", "Open at nine."),
                           ("candidate", "Hours start at 09:00.")):
            (self.root / f"{name}.txt").write_text(text, encoding="utf-8")
        key = self.root / "key.json"
        packet = subprocess.run(
            [sys.executable, "-B", str(PACKAGE / "scripts/blind_review.py"),
             str(self.root / "base.txt"), str(self.root / "candidate.txt"),
             "--brief", str(self.root / "brief.txt"), "--key-out", str(key)],
            capture_output=True, check=True, timeout=10,
        ).stdout
        self.digest = json.loads(key.read_bytes())["packet_sha256"]
        self.assertEqual(self.digest, hashlib.sha256(packet).hexdigest())
        self.write_roster("judge")
        self.write_vote("judge")
        self.assertEqual(self.run_cli(0), {"accepted": ["judge"], "needs_ballot": {}})

    def swapped_pair(self):
        """Prepare one comparison in both orders; return the key path and the digest where each version is A."""
        for name, text in (("brief", "Judge clarity."), ("base", "Open at nine."),
                           ("candidate", "Hours start at 09:00.")):
            (self.root / f"{name}.txt").write_text(text, encoding="utf-8")
        key = self.root / "key.json"
        subprocess.run(
            [sys.executable, "-B", str(PACKAGE / "scripts/blind_review.py"),
             str(self.root / "base.txt"), str(self.root / "candidate.txt"),
             "--brief", str(self.root / "brief.txt"), "--key-out", str(key),
             "--packet-out", str(self.root / "one.json"), "--swapped-packet-out", str(self.root / "two.json")],
            check=True, capture_output=True, timeout=10,
        )
        entry = json.loads(key.read_bytes())
        return key, {side["roles"]["A"]: side["packet_sha256"] for side in (entry, entry["swapped"])}

    def roster_of(self, digests):
        self.manifest.write_text(json.dumps({"reviewers": {
            name: {"packet_sha256": digest, "vote_file": f"{name}.json"} for name, digest in digests.items()
        }}), encoding="utf-8")

    def test_the_count_shows_a_judge_that_follows_position(self):
        key, first = self.swapped_pair()
        self.roster_of({"j1": first["baseline"], "j2": first["candidate"]})
        for name, digest in (("j1", first["baseline"]), ("j2", first["candidate"])):
            self.write_vote(name, digest=digest, choice="A")
        self.assertEqual(self.run_cli(0, "--key", str(key))["tally"], {
            "versions": {"baseline": 1, "candidate": 1, "tie": 0}, "labels": {"A": 2, "B": 0, "tie": 0},
            "by_first": {"baseline": {"baseline": 1, "candidate": 0, "tie": 0},
                         "candidate": {"baseline": 0, "candidate": 1, "tie": 0}},
        })

    def test_the_count_follows_the_version_through_a_swap(self):
        key, first = self.swapped_pair()
        self.roster_of({"j1": first["baseline"], "j2": first["candidate"], "j3": first["candidate"]})
        self.write_vote("j1", digest=first["baseline"], choice="B")
        self.write_vote("j2", digest=first["candidate"], choice="A")
        self.write_vote("j3", digest=first["candidate"], choice="tie")
        tally = self.run_cli(0, "--key", str(key))["tally"]
        self.assertEqual(tally["versions"], {"baseline": 0, "candidate": 2, "tie": 1})
        self.assertEqual(tally["labels"], {"A": 1, "B": 1, "tie": 1})

    def test_nothing_is_unblinded_while_a_ballot_is_missing(self):
        key, first = self.swapped_pair()
        self.roster_of({"j1": first["baseline"], "j2": first["candidate"]})
        self.write_vote("j1", digest=first["baseline"], choice="A")
        report = self.run_cli(1, "--key", str(key))
        self.assertIsNone(report["tally"])
        self.assertEqual(report["needs_ballot"], {"j2": "missing"})
        self.assertNotIn("tally", self.run_cli(1))

    def test_refuses_keys_that_do_not_cover_the_roster(self):
        key, first = self.swapped_pair()
        self.roster_of({"j1": first["baseline"], "stray": "0" * 64})
        self.assertIn("stray", self.run_cli(2, "--key", str(key)))
        entry = json.loads(key.read_bytes())
        for broken in ({**entry, "roles": {"A": "baseline", "B": "baseline"}}, {**entry, "swapped": 1}, [], None,
                       {**entry, "swapped": {**entry["swapped"], "packet_sha256": entry["packet_sha256"]}}):
            with self.subTest(broken=broken):
                key.write_text(json.dumps(broken), encoding="utf-8")
                self.assertIn("mapping file", self.run_cli(2, "--key", str(key)))
