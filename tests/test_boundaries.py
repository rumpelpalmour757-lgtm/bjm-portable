"""Inputs at the edge of the protocol scripts: checkpoint keys, ballots with a tally, and invisible characters.

Tests named after a counterexample (tools/VERIFICATION.md, 11 and 12) hold the smallest case found before the fix.
"""

from collections import Counter
import json
from pathlib import Path
import sys
import tempfile
import unittest

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_properties import blind_review, for_all, review_votes, workflow  # noqa: E402


def checkpoint(**changes):
    return {"versions": {"draft": "v1"}, "checks": [{"id": "c", "kind": "review", "depends_on": ["draft"]}],
            "evidence": {"c": {"result": "PASS", "reference": "log", "versions": {"draft": "v1"}}}, **changes}


def respelled(words, rng):
    join = rng.choice(("_", "-", " ", "", "."))
    text = join.join(word.title() if rng.random() < 0.5 else word for word in words)
    return text.upper() if rng.random() < 0.2 else text


class CheckpointKeyProperties(unittest.TestCase):
    def test_a_stop_or_block_reason_under_any_spelling_never_comes_out_ready(self):
        """After v1.14.0 (ca544b0): a stop reason under another name was dropped, and the stopped task was READY."""
        def body(rng):
            first = rng.choice(("stop", "stopped", "stopping", "block", "blocked", "blocker", "blocking"))
            key = respelled((first, rng.choice(("reason", "reasons"))), rng)
            value = rng.choice(("out of budget", 1, True, ["x"], {"why": "x"}))
            try:
                status = workflow.evaluate(checkpoint(**{key: value}))["status"]
            except ValueError:
                return
            self.assertIn(key, ("stop_reason", "blocked_reason"))
            self.assertIn(status, ("STOPPED", "BLOCKED"))
        for_all(self, 500, body)
        self.assertEqual(workflow.evaluate(checkpoint(note="x", reason="y", stop_reason=None))["status"], "READY")

    def test_the_gates_hold_when_their_keys_are_spelled_right(self):
        self.assertEqual(workflow.evaluate(checkpoint(external_action={}))["status"], "BLOCKED")
        state = checkpoint()
        state["checks"][0]["requires_isolation"] = True
        self.assertEqual(workflow.evaluate(state)["status"], "RECHECK")

    def not_ready(self, state):
        try:
            self.assertNotEqual(workflow.evaluate(state)["status"], "READY")
        except ValueError:
            pass

    def test_counterexample_11_an_unapproved_action_under_another_spelling_is_ready(self):
        """externalAction instead of external_action: the action had no approval and the verdict was READY."""
        self.not_ready(checkpoint(externalAction={"action": "publish"}))

    def test_counterexample_11_a_dropped_isolation_requirement_is_ready(self):
        state = checkpoint()
        state["checks"][0]["requiresIsolation"] = True
        self.not_ready(state)

    def test_counterexample_11_a_dropped_revision_limit_allows_another_revision(self):
        state = checkpoint(maxRevisions=0)
        state["evidence"]["c"]["result"] = "FAIL"
        try:
            self.assertEqual(workflow.evaluate(state)["status"], "STOPPED")
        except ValueError:
            pass

    def test_a_gate_under_any_spelling_is_refused(self):
        gates = (("external_action", "state"), ("max_revisions", "state"), ("revision_count", "state"),
                 ("requires_isolation", "check"))

        def body(rng):
            gate, place = rng.choice(gates)
            key = respelled(gate.split("_"), rng)
            at = rng.randrange(len(gate) - 1)
            if gate[at] != "_" and gate[at + 1] != "_" and rng.random() < 0.5:
                key = gate[:at] + rng.choice((gate[at + 1:], gate[at] + gate[at:], gate[at + 1] + gate[at] + gate[at + 2:]))
            if key == gate:
                return
            state = checkpoint()
            (state if place == "state" else state["checks"][0])[key] = rng.choice((True, 0, 1, {"action": "publish"}))
            with self.assertRaisesRegex(ValueError, f"did you mean {gate}", msg=key):
                workflow.evaluate(state)
        for_all(self, 500, body)

    def test_an_isolation_requirement_in_other_words_is_refused(self):
        for key in ("requires_isolated", "requires_context_isolation", "needs_isolation", "isolation_required", "isolated"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "did you mean requires_isolation"):
                state = checkpoint()
                state["checks"][0][key] = True
                workflow.evaluate(state)

    def test_ordinary_notes_are_left_alone(self):
        state = checkpoint(**{key: "x" for key in (
            "note", "action", "revision", "revision_note", "revisions_log", "reviewer", "isolation_note", "external_links",
            "action_items", "max_tokens", "retry_note", "task", "owner", "external_reviewers", "count")})
        state["checks"][0].update({key: "x" for key in ("note", "isolation", "isolation_note", "title", "requires", "owner")})
        self.assertEqual(workflow.evaluate(state)["status"], "READY")

    def test_a_byte_order_mark_changes_no_json_input(self):
        """v1.8.1 and after v1.14.0 (cb6fd77): files written by Windows PowerShell 5.1 start with one."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            for read in (workflow._read_json, review_votes.read_json):
                for encoding in ("utf-8", "utf-8-sig"):
                    path.write_text(json.dumps(checkpoint(note="\u4e2d\u6587"), ensure_ascii=False), encoding=encoding)
                    self.assertEqual(read(path), checkpoint(note="\u4e2d\u6587"))


class TallyProperties(unittest.TestCase):
    def test_a_tally_counts_each_vote_once_and_follows_the_version_not_the_label(self):
        texts = {"brief": "b", "baseline": "one", "candidate": "two"}

        def body(rng):
            packet, key = blind_review.build(texts)
            _, both = blind_review.add_swapped(texts, key)
            key = json.loads(both)
            sides = [(entry["packet_sha256"], entry["roles"]) for entry in (key, key["swapped"])]
            self.assertEqual(sides[0][1]["A"], sides[1][1]["B"])
            expected, ballots = Counter(), []
            for _ in range(rng.randint(0, 9)):
                digest, roles = rng.choice(sides)
                wanted = rng.choice(("baseline", "candidate", "tie"))
                expected[wanted] += 1
                ballots.append((digest, next((label for label in roles if roles[label] == wanted), "tie")))
            result = review_votes.tally(ballots, dict(sides))
            self.assertEqual(result["versions"], {name: expected[name] for name in ("baseline", "candidate", "tie")})
            self.assertEqual(sum(result["labels"].values()), len(ballots))
            self.assertEqual({name: sum(first[name] for first in result["by_first"].values())
                              for name in result["versions"]}, result["versions"])
        for_all(self, 300, body)


class InvisibleCharacterProperties(unittest.TestCase):
    def refused(self, text):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / f"input-file-{name}.txt" for name in ("x", "y", "z")]
            for path, content in zip(paths, ("the brief", "another output", text)):
                path.write_text(content, encoding="utf-8")
            with self.assertRaises(ValueError):
                blind_review.read_inputs(*paths, ["prodrun9"])

    def test_format_characters_do_not_hide_a_marker(self):
        """v1.5.1, for every character of category Cf that Unicode marks as ignorable in the basic plane."""
        for code in (0xAD, 0x61C, 0x180E, *range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2060, 0x2065), 0xFEFF):
            with self.subTest(code=hex(code)):
                self.refused(f"made by prod{chr(code)}run9 today")

    def test_no_ignorable_character_hides_a_marker_or_makes_a_file(self):
        """Every default-ignorable block: joiners, fillers, variation selectors, tags."""
        for code in (0x34F, 0x115F, 0x1160, 0x17B4, 0x17B5, *range(0x180B, 0x1810), 0x3164, 0xFFA0,
                     *range(0xFE00, 0xFE10), 0xE0001, 0xE0041, 0xE0100, 0xE01EF):
            with self.subTest(code=hex(code)):
                self.refused(f"made by prod{chr(code)}run9 today")
                self.refused(chr(code) * 3)

    def test_an_invisible_character_before_an_accent_hides_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / f"input-file-{name}.txt" for name in ("x", "y", "z")]
            for path, content in zip(paths, ("the brief", "another output", "by re\u034f\u0301sum now")):
                path.write_text(content, encoding="utf-8")
            with self.assertRaises(ValueError):
                blind_review.read_inputs(*paths, ["r\u00e9sum"])

    def test_counterexample_12_a_variation_selector_hides_a_marker(self):
        """U+FE0F draws nothing but is category Mn, not Cf: prod<U+FE0F>run9 reads as prodrun9 and was let through."""
        self.refused("made by prod\ufe0frun9 today")


if __name__ == "__main__":
    unittest.main()
