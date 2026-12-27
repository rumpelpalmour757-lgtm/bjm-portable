"""A reviewer CLI that has ended while a process it left behind still holds its output open."""

import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reviewers  # noqa: E402


LEADER = """
import pathlib, subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session={detached})
pathlib.Path({pid_file!r}).write_text(str(child.pid))
print("report", flush=True)
sys.exit({code})
"""


def alive(pid):
    """A killed orphan may stay a zombie where nothing reaps it (containers), so a zombie counts as ended."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return Path("/proc/self/stat").exists() is False


@unittest.skipIf(os.name == "nt", "Windows has no process group to clean up once the CLI has ended")
class OrphanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.pid_file = Path(directory.name) / "child.pid"
        self.addCleanup(self.kill_child)

    def kill_child(self):
        try:
            os.kill(int(self.pid_file.read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass

    def run_leader(self, *, detached=False, code=0, grace=0.2, **options):
        script = LEADER.format(detached=detached, pid_file=str(self.pid_file), code=code)
        with patch.object(reviewers, "QUIET_SECONDS", grace):
            return reviewers.run_subprocess_cancellable([sys.executable, "-c", script], **options)

    def assert_child_ends(self):
        pid = int(self.pid_file.read_text())
        deadline = time.monotonic() + 5
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(alive(pid))

    def test_a_finished_report_is_kept_and_the_orphan_is_ended(self):
        for code in (0, 3):
            with self.subTest(code=code):
                started = time.monotonic()
                stdout, _, returncode = self.run_leader(code=code, timeout=30)
                self.assertEqual((stdout.strip(), returncode), (b"report", code))
                self.assertLess(time.monotonic() - started, 15)
                self.assert_child_ends()

    def test_a_deadline_inside_the_grace_does_not_lose_the_report(self):
        stdout, _, returncode = self.run_leader(grace=60, timeout=2)
        self.assertEqual((stdout.strip(), returncode), (b"report", 0))

    def test_a_report_is_kept_even_if_the_orphan_left_the_group(self):
        stdout, _, returncode = self.run_leader(detached=True, timeout=30)
        self.assertEqual((stdout.strip(), returncode), (b"report", 0))

    def test_work_handed_to_a_background_process_is_waited_for(self):
        with patch.object(reviewers, "QUIET_SECONDS", 0.2):
            stdout, _, returncode = reviewers.run_subprocess_cancellable(
                ["sh", "-c", "(sleep 1.5; echo REPORT) & exit 0"], timeout=30)
        self.assertEqual((stdout, returncode), (b"REPORT\n", 0))

    def test_silence_until_the_deadline_is_still_a_timeout(self):
        with self.assertRaises(TimeoutError):
            reviewers.run_subprocess_cancellable(["sh", "-c", "sleep 60 & exit 0"], timeout=1)

    def test_a_large_exchange_loses_nothing(self):
        text = "稿件" * 400_000
        stdout, stderr, returncode = reviewers.run_subprocess_cancellable(
            [sys.executable, "-c", "import sys; d = sys.stdin.buffer.read(); sys.stderr.buffer.write(d); "
                                   "sys.stdout.buffer.write(d)"], input_text=text, timeout=60)
        self.assertEqual((stdout.decode(), stderr, returncode), (text, text, 0))

    def test_a_process_that_does_not_read_its_input_is_not_an_error(self):
        stdout, _, returncode = reviewers.run_subprocess_cancellable(
            [sys.executable, "-c", "print('report')"], input_text="x" * 5_000_000, timeout=60)
        self.assertEqual((stdout.strip(), returncode), (b"report", 0))

    def test_cancelling_after_the_cli_has_ended_ends_the_orphan(self):
        for waitid in (True, False) if hasattr(os, "waitid") else (False,):
            with self.subTest(waitid=waitid), patch.object(reviewers.os, "waitid", create=True,
                                                           new=getattr(os, "waitid", None)):
                if not waitid:
                    del reviewers.os.waitid
                self.pid_file.unlink(missing_ok=True)
                self.cancel_and_check()

    def cancel_and_check(self):
        cancel = threading.Event()

        def cancel_once_started():
            while not self.pid_file.exists() or not self.pid_file.read_text():
                time.sleep(0.02)
            time.sleep(0.5)
            cancel.set()

        threading.Thread(target=cancel_once_started, daemon=True).start()
        with self.assertRaises(reviewers.ReviewCancelled):
            self.run_leader(grace=60, timeout=30, cancel_event=cancel)
        self.assert_child_ends()

    def test_the_same_holds_where_waitid_is_missing(self):
        with patch.object(reviewers.os, "waitid", create=True, new=None):
            del reviewers.os.waitid
            stdout, _, returncode = self.run_leader(timeout=30)
        self.assertEqual((stdout.strip(), returncode), (b"report", 0))
        self.assert_child_ends()


if __name__ == "__main__":
    unittest.main()
