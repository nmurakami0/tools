"""Tests for pandan_export. All writes are confined to TemporaryDirectory fixtures."""
import contextlib
import io
import json
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path

import pandan_export as m

# 2026-12-06T00:26:39+09:00 .. 2026-12-06T00:57:36+09:00
DEC = {"dateRange": [818177199.7266742, 818179056.8160634], "id": "DEC", "timeZone": {"identifier": "Asia/Tokyo"}}
# 2026-11-30T23:30:00+09:00 (= 14:30 UTC) .. 2026-12-01T00:30:00+09:00: crosses a month boundary
NOV_END = {"dateRange": [817741800.0, 817745400.0], "id": "NOV_END", "timeZone": {"identifier": "Asia/Tokyo"}}


def write_plist(path, entries):
    with open(path, "wb") as f:
        plistlib.dump({"sessions": [json.dumps(e) for e in entries]}, f)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.plist = self.root / "prefs.plist"

    def tearDown(self):
        self.tmp.cleanup()

    def run_export(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = m.main(["--repo", str(self.repo), "--plist", str(self.plist), "--no-commit", *extra])
        return code, out.getvalue(), err.getvalue()

    def stored(self, month):
        return json.loads((self.repo / "sessions" / f"{month}.json").read_text())

    def test_normalize_converts_apple_epoch_and_keeps_raw_range(self):
        r = m.normalize(DEC)
        self.assertEqual(r["start"], "2026-12-06T00:26:39+09:00")
        self.assertEqual(r["end"], "2026-12-06T00:57:36+09:00")
        self.assertEqual(r["dateRange"], DEC["dateRange"])
        self.assertEqual(r["timeZone"], "Asia/Tokyo")

    def test_session_crossing_month_is_filed_by_local_start(self):
        write_plist(self.plist, [DEC, NOV_END])
        self.assertEqual(self.run_export()[0], 0)
        self.assertEqual([r["id"] for r in self.stored("2026-11")], ["NOV_END"])
        self.assertEqual([r["id"] for r in self.stored("2026-12")], ["DEC"])

    def test_pruned_sessions_are_kept_and_changed_ones_updated(self):
        write_plist(self.plist, [DEC, NOV_END])
        self.run_export()
        longer = dict(DEC, dateRange=[DEC["dateRange"][0], DEC["dateRange"][1] + 60])
        write_plist(self.plist, [longer])  # Pandan pruned NOV_END and extended DEC
        code, out, _ = self.run_export()
        self.assertEqual(code, 0)
        self.assertIn("+0 new, 1 updated", out)
        self.assertEqual([r["id"] for r in self.stored("2026-11")], ["NOV_END"])
        self.assertEqual(self.stored("2026-12")[0]["dateRange"], longer["dateRange"])

    def test_second_run_changes_nothing(self):
        write_plist(self.plist, [DEC, NOV_END])
        self.run_export()
        before = {p.name: p.read_text() for p in (self.repo / "sessions").iterdir()}
        code, out, _ = self.run_export()
        self.assertEqual(code, 0)
        self.assertIn("no changes", out)
        self.assertEqual(before, {p.name: p.read_text() for p in (self.repo / "sessions").iterdir()})

    def test_one_session_per_line(self):
        write_plist(self.plist, [DEC, NOV_END])
        self.run_export()
        lines = (self.repo / "sessions" / "2026-12.json").read_text().splitlines()
        self.assertEqual(lines[0], "[")
        self.assertEqual(lines[-1], "]")
        self.assertEqual(len(lines), 3)

    def test_missing_sessions_key_fails_without_writing(self):
        with open(self.plist, "wb") as f:
            plistlib.dump({"other": 1}, f)
        code, _, err = self.run_export()
        self.assertEqual(code, 1)
        self.assertIn("no 'sessions' array", err)
        self.assertFalse((self.repo / "sessions").exists())

    def test_dry_run_writes_nothing(self):
        write_plist(self.plist, [DEC])
        code, out, _ = self.run_export("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("+1 new", out)
        self.assertFalse((self.repo / "sessions").exists())

    def test_commit_only_when_changed(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        for k, v in [("user.name", "t"), ("user.email", "t@example.invalid"), ("commit.gpgsign", "false")]:
            subprocess.run(["git", "-C", str(self.repo), "config", k, v], check=True)
        write_plist(self.plist, [DEC])
        argv = ["--repo", str(self.repo), "--plist", str(self.plist), "--no-push"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m.main(argv), 0)
            self.assertEqual(m.main(argv), 0)
        log = subprocess.run(["git", "-C", str(self.repo), "log", "--format=%s"],
                             capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(len(log), 1)
        self.assertRegex(log[0], r"^data: pandan sessions as of \d{4}-\d{2}-\d{2} \(\+1 new, 0 updated\)$")


if __name__ == "__main__":
    unittest.main()
