#!/usr/bin/env python3
"""Regression tests for scripts/build_screener.py, on fixtures only (no API calls).

Builds the crowdedness board into a temp dir from hand-made history, prices and broker
files, then reads the rendered HTML and the console summary the step-8 message is
written from.

    py -3.12 scripts/screener_build_test.py
"""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_screener as BS  # noqa: E402

TODAY = "2026-12-18"
DATES = ["2026-12-16", "2026-12-17", TODAY]


def grp(net=0, buy=0, sell=0, run=0, direction=None):
    return {"net_idr": net, "buy_idr": buy, "sell_idr": sell, "freq": 0,
            "value_per_trade": None, "ticket_ratio": None,
            "run_sessions": run, "run_direction": direction}


def broker_entry(net_foreign, groups, buyers=None):
    full = {g: grp() for g in ("institutional", "hnw", "scalper", "retail", "other")}
    full.update(groups)
    buyers = buyers or [{"code": "BK", "name": "JP Morgan", "group": "institutional",
                         "net_idr": 1}]
    return {"session": TODAY, "net_foreign_idr": net_foreign, "groups": full,
            "top_buyers": buyers, "top_sellers": buyers, "anomalies": []}


MASKED = [{"code": "--", "name": "", "group": "other", "net_idr": 0}]

BROKERS = {
    # Real flow, cohorts disagree: the board's own "Smart money".
    "BBCA": broker_entry(243e9, {"institutional": grp(213e9, 700e9, 487e9),
                                 "retail": grp(-121e9, 100e9, 221e9)}),
    # 18 Dec 2026 shape: every broker code masked, all nets exactly 0.
    "VKTR": broker_entry(0, {"other": grp(0, 209e9, 209e9)}, MASKED),
    # The mega-cap shape: cohorts traded, foreign figure exactly 0.
    "BMRI": broker_entry(0, {"institutional": grp(-40e9, 400e9, 440e9),
                             "retail": grp(20e9, 300e9, 280e9)}),
    # A thin name: an exact zero under the Rp5bn floor is believable.
    "TINY": broker_entry(0, {"retail": grp(0, 1e9, 1e9)}),
}


def price(close, vol, chg1d=0.5, rvol=1.0, pdate=TODAY):
    return {"close": close, "chg1d": chg1d, "chg5d": 1.0, "rvol": rvol, "vol": vol,
            "currency": "IDR", "price_date": pdate, "source": "sectors"}


PRICES = {
    "BBCA": price(5975, 187_284_500),
    # Up 6% on 3x volume: with flow ignored the price ladder would call this Confirmed.
    "VKTR": price(720, 257_000_000, chg1d=6.0, rvol=3.0),
    "BMRI": price(5000, 300_000_000),
    "TINY": price(100, 1_000_000),
}


class BoardBuild(unittest.TestCase):
    """Run build_screener.main() against fixtures in a temp dir."""

    def build(self, prices_doc=None, brokers=BROKERS, today=TODAY):
        td = tempfile.TemporaryDirectory(prefix="board-")
        self.addCleanup(td.cleanup)
        tmp = Path(td.name)
        build, docs = tmp / "build", tmp / "docs"
        build.mkdir()
        hist = tmp / "history.csv"
        lines = ["date,ticker,posts,channels"]
        for d in DATES:
            for t in brokers:
                lines.append(f"{d},{t},3,2")
        hist.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if prices_doc is None:
            prices_doc = {"date": today, "generated_at": "2026-12-19T07:42:29+07:00",
                          "price_date": TODAY, "prices": PRICES,
                          "sources": {"sectors": len(PRICES), "yahoo": 0}}
        (build / f"prices-{today}.json").write_text(json.dumps(prices_doc), encoding="utf-8")
        (build / f"brokers-{today}.json").write_text(json.dumps({
            "date": TODAY, "session_label": today, "available": True, "tickers": brokers}),
            encoding="utf-8")

        saved = (BS.HISTORY, BS.BUILD, BS.DOCS, sys.argv)
        BS.HISTORY, BS.BUILD, BS.DOCS = hist, build, docs
        sys.argv = ["build_screener.py", "--date", today]
        out = io.StringIO()
        try:
            with redirect_stdout(out):
                BS.main()
        finally:
            BS.HISTORY, BS.BUILD, BS.DOCS, sys.argv = saved
        return (docs / "index.html").read_text(encoding="utf-8"), out.getvalue()

    @staticmethod
    def row(page: str, sym: str) -> str:
        m = re.search(r'<td class="tk">(?:<span class="chev">▸</span>)?' + sym
                      + r'\b.*?</tr>', page, re.S)
        assert m, f"{sym} not on the board"
        return m.group(0)

    @staticmethod
    def cell(row: str, cls: str, nth: int = 0) -> str:
        return re.findall(rf'<td class="{cls}">(.*?)</td>', row, re.S)[nth]


class ZeroFlowRule(unittest.TestCase):
    def test_masked_session_is_missing(self):
        why = BS.flow_missing_reason({"latest_net": 0, "groups": BROKERS["VKTR"]["groups"]},
                                     PRICES["VKTR"])
        self.assertIsNotNone(why)
        self.assertIn("exactly 0", why)
        self.assertIn("209", why)

    def test_mega_cap_zero_foreign_is_missing_from_price_side_alone(self):
        # No broker gross at all (the deprecated flows-<date>.json shape): close x vol
        # still shows Rp1.5tn traded, so the zero cannot be real.
        self.assertIsNotNone(BS.flow_missing_reason({"latest_net": 0}, PRICES["BMRI"]))

    def test_real_numbers_and_thin_zeros_stand(self):
        self.assertIsNone(BS.flow_missing_reason({"latest_net": 1}, PRICES["BBCA"]))
        self.assertIsNone(BS.flow_missing_reason({"latest_net": -5e9}, PRICES["BBCA"]))
        self.assertIsNone(BS.flow_missing_reason(
            {"latest_net": 0, "groups": BROKERS["TINY"]["groups"]}, PRICES["TINY"]))
        self.assertIsNone(BS.flow_missing_reason({"latest_net": None}, PRICES["BBCA"]))
        self.assertIsNone(BS.flow_missing_reason({"latest_net": 0}, {}),
                          "no evidence the name traded: leave the zero alone")

    def test_float_zero_and_threshold_edge(self):
        self.assertIsNotNone(BS.flow_missing_reason({"latest_net": 0.0}, PRICES["BMRI"]))
        p = {"close": 100, "vol": 50_000_000}                      # exactly Rp5bn
        self.assertIsNotNone(BS.flow_missing_reason({"latest_net": 0}, p))
        self.assertIsNone(BS.flow_missing_reason({"latest_net": 0}, p, min_value_idr=5e9 + 1))

    def test_traded_value_takes_the_larger_source(self):
        self.assertEqual(BS.traded_value_idr({"groups": BROKERS["VKTR"]["groups"]},
                                             {"close": 1, "vol": 5}), 209e9)
        self.assertEqual(BS.traded_value_idr({}, {"close": 10, "vol": 5}), 50)
        self.assertIsNone(BS.traded_value_idr({}, {}))


class ZeroFlowOnTheBoard(BoardBuild):
    @classmethod
    def setUpClass(cls):
        cls.page, cls.out = None, None

    def setUp(self):
        if ZeroFlowOnTheBoard.page is None:
            ZeroFlowOnTheBoard.page, ZeroFlowOnTheBoard.out = self.build()

    def test_masked_name_says_flow_missing_and_gets_no_signal(self):
        r = self.row(self.page, "VKTR")
        flow, sig = self.cell(r, "num", 4), self.cell(r, "ctr", 0)
        self.assertIn("flow missing", flow)
        self.assertIn("flow missing", sig)
        for banned in ("Confirmed", "Smart money", "Retail trap", "Anticipatory",
                       "Scalper churn", "Distribution"):
            self.assertNotIn(banned, r, f"VKTR must not carry a signal: {banned}")
        self.assertNotIn('class="det"', r)
        self.assertNotIn("+0", flow)

    def test_mega_cap_zero_says_flow_missing(self):
        r = self.row(self.page, "BMRI")
        self.assertIn("flow missing", self.cell(r, "num", 4))
        self.assertIn("flow missing", self.cell(r, "ctr", 0))
        self.assertNotIn("Retail trap", r)

    def test_real_flow_still_signals(self):
        r = self.row(self.page, "BBCA")
        self.assertIn("Smart money", r)
        self.assertNotIn("flow missing", r)

    def test_thin_zero_is_a_zero_not_missing(self):
        r = self.row(self.page, "TINY")
        self.assertNotIn("flow missing", r)

    def test_summary_names_the_missing_flow(self):
        line = [l for l in self.out.splitlines() if "Flow missing" in l]
        self.assertEqual(len(line), 1, self.out)
        self.assertIn("no signal", line[0])
        self.assertIn("BMRI", line[0])
        self.assertIn("VKTR", line[0])
        self.assertNotIn("TINY", line[0])
        self.assertNotIn("BBCA", line[0])
        flagged = [l for l in self.out.splitlines() if "flow signals:" in l]
        self.assertTrue(flagged and "VKTR" not in flagged[0] and "BMRI" not in flagged[0])

    def test_header_counts_the_missing(self):
        self.assertIn("flow missing for 2", self.page)


if __name__ == "__main__":
    unittest.main(verbosity=1)
