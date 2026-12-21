#!/usr/bin/env python3
"""Regression test for scripts/backfill_history.py and the history rows it writes.

Fixtures only: every case builds a tiny history.csv and mentions files in a temp dir.
The last class checks the real data/history.csv against the Dec 2026 rebuild files in
build/, and skips when those (git-ignored) files are absent, as on the VPS.

    py -3.12 scripts/backfill_history_test.py
"""
from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import backfill_history as BF  # noqa: E402

HEADER = "date,ticker,posts,channels\r\n"
BASE = (HEADER + "2026-12-11,BBCA,4,2\r\n" + "2026-12-14,BBCA,3,1\r\n"
        + "2026-12-14,TLKM,1,1\r\n")


def mentions(date: str, rows: list[tuple[str, int, int]]) -> dict:
    return {"date": date, "generated_at": f"{date}T07:40:00+07:00", "lookback_hours": 30,
            "channels_scanned": ["a", "b"], "channels_failed": [],
            "tickers": [{"ticker": t, "company": "", "posts": p, "channels": c,
                         "channel_list": [], "share": 0.0} for t, p, c in rows]}


class Fixture(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="bf-")
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)
        self.hist = self.dir / "history.csv"
        self.hist.write_bytes(BASE.encode())

    def mfile(self, name: str, payload: dict) -> str:
        p = self.dir / name
        p.write_text(json.dumps(payload), encoding="utf-8")
        return str(p)

    def run_cli(self, *args: str) -> int:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return BF.main([*args, "--history", str(self.hist)])

    def rows(self) -> list[dict]:
        with open(self.hist, encoding="utf-8") as f:
            return list(csv.DictReader(f))


class Backfill(Fixture):
    def test_appends_rows_a_run_would_write(self):
        f = self.mfile("mentions-2026-12-16.json",
                       mentions("2026-12-16", [("BBRI", 5, 2), ("ASII", 2, 1)]))
        self.assertEqual(self.run_cli(f), 0)
        raw = self.hist.read_bytes().decode()
        self.assertTrue(raw.startswith(BASE), "existing rows must be untouched")
        self.assertEqual(raw[len(BASE):], "2026-12-16,ASII,2,1\r\n2026-12-16,BBRI,5,2\r\n")

    def test_file_equals_date_relabels_a_weekend_rebuild(self):
        f = self.mfile("mentions-2026-12-19.json", mentions("2026-12-19", [("BRIS", 7, 1)]))
        self.assertEqual(self.run_cli(f), 2, "Saturday label must be refused")
        self.assertEqual(self.hist.read_bytes().decode(), BASE)
        self.assertEqual(self.run_cli(f"{f}=2026-12-18"), 0)
        self.assertEqual([(r["date"], r["ticker"]) for r in self.rows()][-1],
                         ("2026-12-18", "BRIS"))
        self.assertNotIn("2026-12-19", {r["date"] for r in self.rows()})

    def test_allow_weekend(self):
        f = self.mfile("m.json", mentions("2026-12-19", [("BRIS", 7, 1)]))
        self.assertEqual(self.run_cli("--allow-weekend", f), 0)
        self.assertIn("2026-12-19", {r["date"] for r in self.rows()})

    def test_identical_rerun_is_a_noop(self):
        f = self.mfile("m.json", mentions("2026-12-14", [("TLKM", 1, 1), ("BBCA", 3, 1)]))
        before = self.hist.read_bytes()
        self.assertEqual(self.run_cli(f), 0)
        self.assertEqual(self.hist.read_bytes(), before)
        acts = BF.plan([f], self.hist)
        self.assertEqual(acts[0]["status"], "present")

    def test_different_rows_refused_without_replace(self):
        f = self.mfile("m.json", mentions("2026-12-14", [("BBCA", 9, 2)]))
        self.assertEqual(self.run_cli(f), 2)
        self.assertEqual(self.hist.read_bytes().decode(), BASE)
        self.assertEqual(self.run_cli("--replace", f), 0)
        got = [(r["ticker"], r["posts"]) for r in self.rows() if r["date"] == "2026-12-14"]
        self.assertEqual(got, [("BBCA", "9")])

    def test_validation_is_all_or_nothing(self):
        good = self.mfile("g.json", mentions("2026-12-16", [("BBRI", 5, 2)]))
        bad = self.mfile("b.json", {"date": "2026-12-17", "tickers": [{"ticker": "X"}]})
        self.assertEqual(self.run_cli(good, bad), 2)
        self.assertEqual(self.hist.read_bytes().decode(), BASE, "nothing written on refusal")

    def test_two_files_one_date_refused(self):
        a = self.mfile("a.json", mentions("2026-12-16", [("BBRI", 5, 2)]))
        b = self.mfile("b.json", mentions("2026-12-17", [("BBRI", 5, 2)]))
        self.assertEqual(self.run_cli(a, f"{b}=2026-12-16"), 2)

    def test_dry_run_writes_nothing(self):
        f = self.mfile("m.json", mentions("2026-12-16", [("BBRI", 5, 2)]))
        self.assertEqual(self.run_cli("--dry-run", f), 0)
        self.assertEqual(self.hist.read_bytes().decode(), BASE)

    def test_channels_cannot_exceed_posts(self):
        f = self.mfile("m.json", mentions("2026-12-16", [("BBRI", 1, 2)]))
        self.assertEqual(self.run_cli(f), 2)


REBUILDS = {  # session label -> laptop rebuild file (Dec 2026 andrev2 outage)
    "2026-12-16": "mentions-2026-12-16.json",
    "2026-12-17": "mentions-2026-12-17.json",
    "2026-12-18": "mentions-2026-12-19.json",
}


@unittest.skipUnless(all((ROOT / "build" / f).exists() for f in REBUILDS.values()),
                     "Dec 2026 rebuild files not in build/ (git-ignored; fine on the VPS)")
class RealHistory(unittest.TestCase):
    """data/history.csv carries exactly the rows the 16-18 Dec runs would have written."""

    def setUp(self):
        with open(ROOT / "data" / "history.csv", encoding="utf-8") as f:
            self.by_date: dict[str, list[dict]] = {}
            for r in csv.DictReader(f):
                self.by_date.setdefault(r["date"], []).append(r)

    def test_backfilled_sessions_match_rebuilds(self):
        for label, fname in REBUILDS.items():
            d = json.loads((ROOT / "build" / fname).read_text(encoding="utf-8"))
            want = sorted((t["ticker"], t["posts"], t["channels"]) for t in d["tickers"])
            got = sorted((r["ticker"], int(r["posts"]), int(r["channels"]))
                         for r in self.by_date.get(label, []))
            self.assertEqual(got, want, label)

    def test_gap_and_weekend_left_alone(self):
        self.assertNotIn("2026-12-15", self.by_date, "no data exists for 15 Dec")
        self.assertNotIn("2026-12-19", self.by_date, "19 Dec rebuild is filed as 18 Dec")

    def test_whole_file_is_crlf_like_the_vps_writes(self):
        raw = (ROOT / "data" / "history.csv").read_bytes()
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
