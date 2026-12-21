#!/usr/bin/env python3
"""Regression test: the systemd units in deploy/ are rendered, never hand-edited.

The Dec 2026 restore exposed units that hard-coded User=screener and /home/screener/...
while the box ran as andrebenas77, so every timer fire failed silently. The units now
carry @USER@ / @GROUP@ / @HOME@ and deploy/setup.sh renders them via
deploy/render_units.py. This checks that contract from both ends.

    py -3.12 scripts/deploy_units_test.py
"""
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
sys.path.insert(0, str(DEPLOY))

import render_units as RU  # noqa: E402

VALS = {"USER": "alice", "GROUP": "staff", "HOME": "/home/alice"}
REPO_DIR = "/home/alice/idx-telegram-screener"


def units() -> list[Path]:
    return RU.unit_files(DEPLOY)


class CommittedUnits(unittest.TestCase):
    def test_units_exist(self):
        names = {p.name for p in units()}
        for want in ("idx-screener.service", "idx-bot.service", "idx-daily-report.service",
                     "idx-trade-plan.service", "idx-trade-preclose.service",
                     "idx-portfolio.service", "idx-screener.timer"):
            self.assertIn(want, names)

    def test_no_hard_coded_account_or_home(self):
        for p in units():
            text = p.read_text(encoding="utf-8")
            for line in text.splitlines():
                if line.lstrip().startswith("#"):
                    continue
                self.assertNotRegex(line, r"^(User|Group)=(?!@)", f"{p.name}: {line}")
                self.assertNotIn("/home/", line, f"{p.name}: {line}")

    def test_every_service_names_its_account(self):
        for p in units():
            if p.suffix != ".service":
                continue
            text = p.read_text(encoding="utf-8")
            self.assertIn("\nUser=@USER@\n", text, p.name)
            self.assertIn("\nGroup=@GROUP@\n", text, p.name)
            self.assertIn("\nWorkingDirectory=@HOME@/idx-telegram-screener\n", text, p.name)

    def test_only_known_placeholders(self):
        for p in units():
            found = set(RU.PLACEHOLDER.findall(p.read_text(encoding="utf-8")))
            self.assertLessEqual(found, set(RU.KNOWN), p.name)


class Rendering(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="units-")
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)
        self.written = RU.render_all(VALS, self.tmp, DEPLOY)

    def test_renders_every_unit(self):
        self.assertEqual(sorted(p.name for p in self.written), sorted(p.name for p in units()))

    def test_no_placeholder_survives_and_lf_only(self):
        for p in self.written:
            raw = p.read_bytes()
            self.assertNotIn(b"\r", raw, f"{p.name} has CRLF; systemd on the box wants LF")
            self.assertIsNone(re.search(rb"@[A-Z_]+@", raw), p.name)

    def test_values_land_where_systemd_reads_them(self):
        svc = (self.tmp / "idx-screener.service").read_text(encoding="utf-8")
        self.assertIn("\nUser=alice\n", svc)
        self.assertIn("\nGroup=staff\n", svc)
        self.assertIn(f"\nWorkingDirectory={REPO_DIR}\n", svc)
        self.assertIn("Environment=PATH=/home/alice/.local/bin:", svc)
        self.assertIn(f"ExecStart=/bin/bash {REPO_DIR}/scripts/run_daily.sh --trigger timer", svc)

    def test_every_repo_path_in_a_unit_exists_in_the_repo(self):
        # A rendered ExecStart pointing at a script that was renamed fails just as silently.
        for p in self.written:
            for m in re.finditer(re.escape(REPO_DIR) + r"/([\w./-]+)", p.read_text(encoding="utf-8")):
                rel = m.group(1)
                self.assertTrue((ROOT / rel).exists(), f"{p.name} points at missing {rel}")


class Refusals(unittest.TestCase):
    def test_bad_values_refused(self):
        for bad in ({**VALS, "USER": "Bad User"}, {**VALS, "GROUP": ""},
                    {**VALS, "HOME": "/home/with space"}, {**VALS, "HOME": "relative/home"},
                    {**VALS, "HOME": "/"}, {**VALS, "HOME": "/home/x%h"}):
            with self.assertRaises(RU.RenderError, msg=str(bad)):
                RU.check_values(bad)

    def test_unknown_placeholder_refused(self):
        with self.assertRaises(RU.RenderError):
            RU.render_text("User=@USER@\nExecStart=@REPO@/x\n", VALS, "t.service")

    def test_cli_exit_codes(self):
        td = tempfile.TemporaryDirectory(prefix="units-cli-")
        self.addCleanup(td.cleanup)
        out = Path(td.name)
        self.assertEqual(RU.main(["--out", str(out), "--user", "bob", "--group", "bob",
                                  "--home", "/srv/bob"]), 0)
        self.assertIn("User=bob", (out / "idx-bot.service").read_text(encoding="utf-8"))
        self.assertEqual(RU.main(["--out", str(out), "--user", "bob", "--group", "bob",
                                  "--home", "/srv/b b"]), 2)


class SetupScript(unittest.TestCase):
    def setUp(self):
        self.sh = (DEPLOY / "setup.sh").read_text(encoding="utf-8")

    def test_setup_renders_with_installing_account(self):
        self.assertIn('deploy/render_units.py', self.sh)
        self.assertIn('--user "$(id -un)" --group "$(id -gn)" --home "$HOME"', self.sh)
        self.assertNotIn("cp ", "\n".join(l for l in self.sh.splitlines()
                                          if "systemd/system" in l and "install" not in l))

    def test_enabled_set_exists_and_skips_portfolio(self):
        m = re.search(r"ENABLE_UNITS=\(([^)]*)\)", self.sh, re.S)
        self.assertIsNotNone(m)
        names = m.group(1).split()
        self.assertIn("idx-screener.timer", names)
        self.assertNotIn("idx-portfolio.timer", names)
        for n in names:
            self.assertTrue((DEPLOY / n).exists(), n)

    def test_docs_do_not_copy_raw_units(self):
        for doc in ("VPS-SETUP.md", "SETUP-SIMPLE.md"):
            text = (DEPLOY / doc).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"cp \S*deploy/idx-\S*\.(service|timer)", text), doc)
            self.assertIn("setup.sh --units-only", text, doc)


if __name__ == "__main__":
    unittest.main(verbosity=1)
