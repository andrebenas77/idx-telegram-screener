#!/usr/bin/env python3
"""
Score crowdedness from data/history.csv and render the dark HTML screener.

    py scripts/build_screener.py                 # newest date in history
    py scripts/build_screener.py --date 2026-07-24

Reads:  reference/config.json, reference/tickers.csv, data/history.csv,
        assets/template.html, build/mentions-<date>.json (optional, for header stats)
Writes: docs/index.html, docs/archive/<date>.html, docs/archive.html, docs/history.csv
"""
import argparse
import csv
import html
import json
import math
import statistics
import shutil
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "reference" / "config.json"
TICKERS = ROOT / "reference" / "tickers.csv"
HISTORY = ROOT / "data" / "history.csv"
TEMPLATE = ROOT / "assets" / "template.html"
BUILD = ROOT / "build"
DOCS = ROOT / "docs"
WIB = timezone(timedelta(hours=7))


def esc(s):
    return html.escape(str(s), quote=True)


def fmt_idr(v):
    """Compact signed IDR: +173.6bn, -1.49T. Values here are whole rupiah."""
    if v is None:
        return None
    a = abs(v)
    sign = "+" if v > 0 else ("-" if v < 0 else "")
    if a >= 1e12:
        return f"{sign}{a/1e12:,.2f}T"
    if a >= 1e9:
        return f"{sign}{a/1e9:,.1f}bn"
    if a >= 1e6:
        return f"{sign}{a/1e6:,.0f}m"
    return f"{sign}{a:,.0f}"


# An exact zero below this much traded value (IDR, one side) is believable: a thin name
# that no foreign broker touched. Above it, zero means the data is missing. Matches the
# Rp5bn liquidity floor used elsewhere. Override: config brokers.zero_flow_min_value_idr.
ZERO_FLOW_MIN_VALUE_IDR = 5_000_000_000


def traded_value_idr(flow, price):
    """The session's one-sided traded value in IDR, from whichever source has it.

    The broker payload's own gross (every broker's buys) and the price feed's close x
    volume are independent, so a masked broker tape is still caught when the price side
    is the only one that knows the stock traded.
    """
    cands = []
    g = (flow or {}).get("groups") or {}
    if g:
        buy = sum((v.get("buy_idr") or 0) for v in g.values())
        sell = sum((v.get("sell_idr") or 0) for v in g.values())
        cands.append(max(buy, sell))
    close, vol = (price or {}).get("close"), (price or {}).get("vol")
    if close and vol:
        cands.append(close * vol)
    return max(cands) if cands else None


def flow_missing_reason(flow, price, min_value_idr=ZERO_FLOW_MIN_VALUE_IDR):
    """Why this ticker's flow is MISSING rather than zero, or None when it is usable.

    Sectors sometimes serves a session with every broker code masked as "--": all the
    turnover lands on one anonymous code, so net foreign and every cohort net come back
    as exactly 0. On 18 Dec 2026 that hit VKTR with Rp209bn traded. Read literally, that
    says nobody positioned, which is false, and a zero foreign figure for a mega cap is
    the same failure in another shape. So an exact 0 on a name that really traded is
    treated as no data: no Flow figure and no signal.
    """
    net = (flow or {}).get("latest_net")
    if net is None or net != 0:
        return None
    traded = traded_value_idr(flow, price)
    if traded is None or traded < min_value_idr:
        return None
    return f"net foreign exactly 0 on Rp{fmt_idr(traded).lstrip('+')} traded"


CLOSE_DONE = (16, 15)   # IDX pre-closing ends ~16:15 WIB; fetch_prices uses the same cut


def board_close_date(pdata):
    """The close the board's prices belong to: the newest per-ticker price_date.

    The file-level price_date is just whichever ticker was fetched last, so one
    suspended name at the end of the list would otherwise relabel the whole board.
    """
    dates = [p.get("price_date") for p in (pdata.get("prices") or {}).values()
             if p.get("price_date")]
    return max(dates) if dates else pdata.get("price_date")


def close_note(pdata):
    """Legend sentence saying which close the prices are, as HTML.

    Same-day when the prices were fetched after 16:15 WIB on the day they close;
    otherwise the previous close, named by date. The board used to say "previous
    close" even for an evening rebuild that carried the same day's close.
    """
    pdate = board_close_date(pdata)
    if not pdate:
        return "No prices were loaded for this board."
    fetched = None
    try:
        fetched = datetime.fromisoformat(pdata["generated_at"]).astimezone(WIB)
    except (KeyError, TypeError, ValueError):
        pass
    if fetched is None:
        return f"Prices are the close of <b>{esc(pdate)}</b>."
    on, at = fetched.strftime("%Y-%m-%d"), fetched.strftime("%H:%M")
    if on == pdate and (fetched.hour, fetched.minute) >= CLOSE_DONE:
        return (f"Prices are the <b>same-day close</b> of {esc(pdate)} "
                f"(fetched {at} WIB, after the 16:15 close).")
    if on == pdate:
        return (f"Prices are an <b>intraday snapshot</b> of {esc(pdate)} "
                f"(fetched {at} WIB, before the 16:15 close).")
    return (f"Prices are the <b>previous close</b>, {esc(pdate)} "
            f"(fetched {esc(on)} {at} WIB).")


def load_tickers():
    meta = {}
    with open(TICKERS, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if not r.get("ticker"):
                continue
            code = r["ticker"].strip().upper()
            meta[code] = {
                "company": (r.get("company") or "").strip(),
                "sector": (r.get("sector") or "").strip(),
                "liquid": str(r.get("liquid", "0")).strip() in ("1", "true", "True"),
            }
    return meta


def load_history():
    if not HISTORY.exists():
        sys.exit("No data/history.csv yet — run fetch_mentions.py first.")
    rows = []
    with open(HISTORY, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "date": r["date"], "ticker": r["ticker"].upper(),
                "posts": int(r["posts"]), "channels": int(r["channels"]),
            })
    return rows


def load_build_json(prefix, today):
    p = BUILD / f"{prefix}-{today}.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def sparkline(vals, w=90, h=22):
    if not vals:
        return ""
    mx = max(vals) or 1
    n = len(vals)
    bw = w / max(n, 1)
    bars = []
    for i, v in enumerate(vals):
        bh = (v / mx) * (h - 3)
        x = i * bw
        y = h - bh
        op = 0.45 + 0.55 * (v / mx)
        bars.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw*0.72:.1f}" height="{bh:.1f}" '
                    f'rx="1" fill="var(--accent)" opacity="{op:.2f}"/>')
    return f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" class="spark">{"".join(bars)}</svg>'


def heat_badge(z):
    if z is None:
        return '<span class="pill pill-mute">–</span>'
    if z >= 2:
        return f'<span class="pill pill-hot">▲▲ {z:.1f}</span>'
    if z >= 1:
        return f'<span class="pill pill-warm">▲ {z:.1f}</span>'
    if z <= -1:
        return f'<span class="pill pill-cool">▼ {z:.1f}</span>'
    return f'<span class="pill pill-mute">{z:.1f}</span>'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="session date YYYY-MM-DD (default: newest in history)")
    args = ap.parse_args()

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    W = cfg["weights"]
    VWIN = cfg["validity_window_days"]
    HALF = cfg["decay_halflife_days"]
    STALE = cfg["stale_after_quiet_sessions"]
    RESET = cfg["theme_reset_gap"]
    UP = cfg.get("up_pct", 3.0)
    DOWN = cfg.get("down_pct", -3.0)
    RVOLHOT = cfg.get("rvol_hot", 1.8)
    EXT = cfg.get("ext_pct", 15.0)
    SEC = cfg.get("sectors", {})
    FLOW_RUN = SEC.get("flow_trend_sessions", 3)
    BRK = cfg.get("brokers", {})
    # Consecutive sessions of institutional buying before "quiet accumulation" fires.
    QUIET_RUN = BRK.get("quiet_run_sessions", 3)
    # Scalper churn: |net| under this share of the desk's own gross turnover means it
    # traded heavily and ended flat — activity without positioning.
    SCALP_FLAT = BRK.get("scalper_flat_ratio", 0.15)
    # ...but only call it churn when the turnover is big enough to matter (IDR).
    SCALP_MIN = BRK.get("scalper_min_gross_idr", 5_000_000_000)
    meta = load_tickers()
    rows = load_history()

    all_dates = sorted({r["date"] for r in rows})
    today = args.date or all_dates[-1]
    usable = [d for d in all_dates if d <= today]
    if not usable:
        sys.exit(f"No history on or before {today}")
    idx_asc = {d: i for i, d in enumerate(usable)}
    last_i = len(usable) - 1

    pdata = load_build_json("prices", today)
    prices = pdata.get("prices", {})
    price_date = board_close_date(pdata)
    news = load_build_json("news", today).get("news", {})

    # v3: per-broker cohort flow. brokers-<date>.json is preferred — it carries the
    # behavioural split (institutional / hnw / scalper / retail) AND a net foreign
    # figure derived from the same payload, which reproduces /foreign-flow/ exactly.
    # flows-<date>.json is the deprecated v2 shape, kept as a fallback for one release.
    bdata = load_build_json("brokers", today)
    flows, flow_session = {}, None
    if bdata.get("available"):
        flow_session = bdata.get("date")
        for sym, t in (bdata.get("tickers") or {}).items():
            g = t.get("groups") or {}
            def grp(name, field="net_idr"):
                return (g.get(name) or {}).get(field)
            flows[sym] = {
                "latest_net": t.get("net_foreign_idr"),
                "inst_net": grp("institutional"),
                "hnw_net": grp("hnw"),
                "scalper_net": grp("scalper"),
                "retail_net": grp("retail"),
                "inst_run": grp("institutional", "run_sessions") or 0,
                "inst_dir": grp("institutional", "run_direction"),
                "run_sessions": grp("institutional", "run_sessions") or 0,
                "run_direction": grp("institutional", "run_direction"),
                "retail_ratio": grp("retail", "ticket_ratio"),
                "scalper_ratio": grp("scalper", "ticket_ratio"),
                # Gross turnover lets us tell churn (trades a lot, ends flat) from
                # conviction (trades a lot, ends heavily one way).
                "scalper_gross": (grp("scalper", "buy_idr") or 0)
                                 + (grp("scalper", "sell_idr") or 0),
                "anomalies": t.get("anomalies") or [],
                # v3.1: the full picture for the Groups column and the expandable
                # detail. scalper and other were computed from day one but never
                # rendered, so MG's flow was invisible on the board.
                "groups": g,
                "top_buyers": t.get("top_buyers") or [],
                "top_sellers": t.get("top_sellers") or [],
            }
    else:
        fdata = load_build_json("flows", today)
        flows = (fdata.get("tickers") or {}) if fdata.get("available") else {}
        flow_session = fdata.get("date")

    # An exact zero on a name that traded is a data gap, not "no flow". Replace the
    # record so no cell and no signal can read the zeros as a position.
    zero_min = BRK.get("zero_flow_min_value_idr", ZERO_FLOW_MIN_VALUE_IDR)
    flow_missing = {}
    for sym in list(flows):
        why = flow_missing_reason(flows[sym], prices.get(sym), zero_min)
        if why:
            flow_missing[sym] = why
            flows[sym] = {"missing": why}

    def age(d):
        return last_i - idx_asc[d]

    series = defaultdict(dict)      # ticker -> {date: (posts, channels)}
    for r in rows:
        if r["date"] in idx_asc:
            series[r["ticker"]][r["date"]] = (r["posts"], r["channels"])

    posts_today_total = sum(v.get(today, (0, 0))[0] for v in series.values())

    def posts_on(t, d):
        return series[t].get(d, (0, 0))[0]

    def theme_age(t):
        if posts_on(t, today) == 0:
            return 0
        run_start = 0
        gap = 0
        for d in sorted(usable, reverse=True):
            a = age(d)
            p = posts_on(t, d)
            if a == 0:
                continue
            if p > 0:
                gap = 0
                run_start = a
            else:
                gap += 1
                if gap >= RESET:
                    break
        return run_start + 1

    recs = []
    for t, s in series.items():
        window_dates = [d for d in usable if age(d) < VWIN]
        decayed = sum(posts_on(t, d) * (0.5 ** (age(d) / HALF)) for d in window_dates)
        if decayed <= 0 and not meta.get(t, {}).get("liquid"):
            continue
        posts_today = posts_on(t, today)
        chans_today = s.get(today, (0, 0))[1]
        win_posts = [posts_on(t, d) for d in window_dates]
        mean = statistics.fmean(win_posts) if win_posts else 0.0
        sd = statistics.pstdev(win_posts) if len(win_posts) > 1 else 0.0
        z = (posts_today - mean) / sd if sd > 0 else None
        prev5 = [posts_on(t, d) for d in usable if 1 <= age(d) <= 5]
        peak5 = max(prev5) if prev5 else 0
        active_ages = [age(d) for d in usable if posts_on(t, d) > 0]
        last_active = min(active_ages) if active_ages else 999
        spark_dates = [d for d in usable if age(d) < cfg.get("spark_sessions", 10)]
        spark_vals = [posts_on(t, d) for d in sorted(spark_dates)]
        recent5_sum = sum(prev5) + posts_today
        recs.append({
            "ticker": t, "company": meta.get(t, {}).get("company", ""),
            "sector": meta.get(t, {}).get("sector", ""),
            "liquid": meta.get(t, {}).get("liquid", False),
            "posts": posts_today, "channels": chans_today, "decayed": decayed,
            "share": posts_today / posts_today_total if posts_today_total else 0.0,
            "z": z, "peak5": peak5, "last_active": last_active,
            "theme_age": theme_age(t), "spark": spark_vals, "recent5_sum": recent5_sum,
        })

    # Add liquid names never mentioned, so the Quiet/contrarian list can flag ignored blue-chips.
    present = {r["ticker"] for r in recs}
    for t, m in meta.items():
        if m["liquid"] and t not in present:
            recs.append({
                "ticker": t, "company": m["company"], "sector": m["sector"], "liquid": True,
                "posts": 0, "channels": 0, "decayed": 0.0, "share": 0.0, "z": None,
                "peak5": 0, "last_active": 999, "theme_age": 0, "spark": [], "recent5_sum": 0,
            })

    # Attach price/volume (Yahoo .JK) and news to each record (v2). Missing -> None/[].
    for r in recs:
        pr = prices.get(r["ticker"], {})
        r["chg1d"] = pr.get("chg1d")
        r["chg5d"] = pr.get("chg5d")
        r["rvol"] = pr.get("rvol")
        r["close"] = pr.get("close")
        r["news"] = news.get(r["ticker"], [])
        r["flow"] = flows.get(r["ticker"], {})

    active = [r for r in recs if r["decayed"] > 0]
    max_dp = max((r["decayed"] for r in active), default=1) or 1
    max_ch = max((r["channels"] for r in active), default=1) or 1
    max_sh = max((r["share"] for r in active), default=1) or 1
    for r in active:
        r["crowd"] = 100 * (
            W["decayed_posts"] * (r["decayed"] / max_dp)
            + W["channels"] * (r["channels"] / max_ch)
            + W["share"] * (r["share"] / max_sh)
        )

    def not_expired(r):
        return r["last_active"] < STALE

    crowded = sorted([r for r in active if not_expired(r)],
                     key=lambda r: -r["crowd"])[:cfg["top_n_crowded"]]
    crowded_set = {r["ticker"] for r in crowded}
    expired = sorted([r for r in active if r["last_active"] >= STALE],
                     key=lambda r: -r["peak5"])[:12]
    heating = sorted([r for r in active if not_expired(r) and r["z"] is not None
                      and r["z"] >= cfg["heating_min_z"]],
                     key=lambda r: -r["z"])[:12]
    # Cooling takes precedence over Aging: a fading name is cooling, not "still crowded but old".
    cooling = sorted([r for r in active if not_expired(r) and r["peak5"] > 0
                      and r["posts"] < cfg["cooling_drop_ratio"] * r["peak5"]],
                     key=lambda r: r["posts"] - r["peak5"])[:12]
    cooling_set = {r["ticker"] for r in cooling}
    aging = sorted([r for r in crowded if r["theme_age"] >= cfg["aging_min_theme_age"]
                    and r["ticker"] not in cooling_set],
                   key=lambda r: -r["crowd"])
    # Quiet = liquid names with no recent chatter at all (excludes expired, which had activity).
    quiet = sorted([r for r in recs if r["liquid"] and r["decayed"] <= 0
                    and r["recent5_sum"] <= cfg["quiet_max_recent_posts"]],
                   key=lambda r: r["ticker"])[:24]

    # header stats from build detail if present
    detail_p = BUILD / f"mentions-{today}.json"
    chans_scanned = msgs_scanned = None
    if detail_p.exists():
        d = json.loads(detail_p.read_text(encoding="utf-8"))
        chans_scanned = len(d.get("channels_scanned", []))
        msgs_scanned = d.get("messages_scanned")

    # ---- render fragments ----
    def crowd_bar(v):
        return (f'<div class="bar"><span style="width:{max(3, min(100, v)):.0f}%"></span>'
                f'</div><span class="barval">{v:.0f}</span>')

    def pct_cell(v):
        if v is None:
            return '<span class="mut">–</span>'
        cls = "up" if v > 0 else ("down" if v < 0 else "flat")
        return f'<span class="{cls}">{v:+.1f}%</span>'

    def rvol_cell(v):
        if v is None:
            return '<span class="mut">–</span>'
        hot = " rv-hot" if v >= RVOLHOT else ""
        return f'<span class="rv{hot}">{v:.1f}x</span>'

    def flow_cell(r):
        """Net foreign on top, the behavioural split beneath it.

        The split is the point of v3: net foreign alone can't distinguish an
        institution accumulating from a foreign-domiciled retail broker being sold.
        """
        f = r.get("flow") or {}
        if f.get("missing"):
            return f'<span class="mut miss" title="{esc(f["missing"])}">flow missing</span>'
        net = f.get("latest_net")
        if net is None:
            return '<span class="mut">–</span>'
        cls = "up" if net > 0 else ("down" if net < 0 else "flat")

        bits = []
        for label, key in (("inst", "inst_net"), ("hnw", "hnw_net"), ("ret", "retail_net")):
            v = f.get(key)
            if v:
                bits.append(f"{label} {fmt_idr(v)}")
        run, direction = f.get("inst_run"), f.get("inst_dir")
        if run and run >= 2 and direction in ("in", "out"):
            bits.append(f"inst {run}s {direction}")

        sub = f'<span class="sub">{esc(" · ".join(bits))}</span>' if bits else ""
        return f'<span class="{cls}">{esc(fmt_idr(net))}</span>{sub}'

    # Professionals first, so the eye lands on the money that matters.
    GROUP_ORDER = (("institutional", "inst"), ("hnw", "hnw"), ("scalper", "scalper"),
                   ("retail", "retail"), ("other", "other"))

    def groups_cell(r):
        """All five groups: net, plus each one's share of the day's traded value.

        The share is what net alone cannot say — it separates an institution-dominated
        tape (BBCA, inst 66% of turnover) from a retail one (BUMI, retail 25%), which
        changes how much the same signal is worth.
        """
        g = (r.get("flow") or {}).get("groups") or {}
        if not g:
            return '<span class="mut">–</span>'

        total = sum(((v.get("buy_idr") or 0) + (v.get("sell_idr") or 0))
                    for v in g.values())
        rows = []
        for key, label in GROUP_ORDER:
            v = g.get(key) or {}
            net = v.get("net_idr")
            gross = (v.get("buy_idr") or 0) + (v.get("sell_idr") or 0)
            if not gross and not net:
                rows.append(f'<span class="gl">{label}</span>'
                            f'<span class="gn mut">–</span><span class="gs mut">–</span>')
                continue
            cls = "up" if (net or 0) > 0 else ("down" if (net or 0) < 0 else "flat")
            share = f"{gross / total * 100:.1f}%" if total else "–"
            rows.append(f'<span class="gl">{label}</span>'
                        f'<span class="gn {cls}">{esc(fmt_idr(net or 0))}</span>'
                        f'<span class="gs">{share}</span>')
        return f'<div class="grp">{"".join(rows)}</div>'

    def detail_row(r, ncols):
        """Named brokers behind the numbers, hidden until the row is clicked."""
        f = r.get("flow") or {}
        buyers, sellers = f.get("top_buyers") or [], f.get("top_sellers") or []
        if not buyers and not sellers:
            return ""

        def side(rows, cls):
            out = []
            for b in rows:
                net = b.get("net_idr") or 0
                out.append(
                    f'<li><span class="bc">{esc(b.get("code",""))}</span>'
                    f'<span class="bn">{esc(b.get("name",""))}</span>'
                    f'<span class="bg">{esc(b.get("group",""))}</span>'
                    f'<span class="bv {cls}">{esc(fmt_idr(net))}</span></li>')
            return "".join(out) or '<li class="mut">none</li>'

        anom = "".join(f'<p class="anom">{esc(a)}</p>' for a in (f.get("anomalies") or []))
        return (f'<tr class="det" data-for="{esc(r["ticker"])}"><td colspan="{ncols}">'
                f'<div class="detwrap">'
                f'<div><h4>Top buyers</h4><ul class="bl">{side(buyers, "up")}</ul></div>'
                f'<div><h4>Top sellers</h4><ul class="bl">{side(sellers, "down")}</ul></div>'
                f'</div>{anom}</td></tr>')

    def flow_signal_of(r):
        """Flow beats price. Chatter measures retail attention; this asks who is on the
        other side of it. Returns ("", "") when no flow data was fetched for the ticker.

        Order matters: the two-sided reads (trap / smart money) are the highest-
        conviction because they require the cohorts to disagree, so they win.
        """
        f = r.get("flow") or {}
        net = f.get("latest_net")
        if net is None:
            return ("", "")
        inst, hnw, retail = f.get("inst_net"), f.get("hnw_net"), f.get("retail_net")
        run, direction = (f.get("inst_run") or 0), f.get("inst_dir")

        big = inst is not None and retail is not None

        # Professionals on one side, retail on the other — the strongest divergence,
        # so it outranks everything else. HNW is NOT required to agree: it is only 4
        # brokers and is noisy, and gating on it would have hidden the largest
        # institutional accumulation on the board (BBCA, inst +Rp322bn vs retail
        # -Rp139bn, with HNW selling). The cell shows the HNW leg so the nuance is
        # still visible even when the signal fires.
        if big and inst < 0 and retail > 0:
            return ("Retail trap", "sig-trap")
        if big and inst > 0 and retail < 0:
            return ("Smart money", "sig-smart")

        # Institutions quietly building while the price hasn't moved yet.
        c = r.get("chg1d")
        if run >= QUIET_RUN and direction == "in" and c is not None and abs(c) < UP:
            return ("Quiet accumulation", "sig-quiet")

        if direction == "out" and run >= FLOW_RUN:
            return ("Distribution (flow)", "sig-fdist")

        # LAST on purpose. "Churn" means heavy turnover that nets out flat — i.e.
        # activity without positioning. It is the absence of a read, so it must never
        # pre-empt one: evaluated earlier it masked MDKA's inst +Rp50.7bn on a
        # -Rp0.1bn scalper net.
        gross, snet = f.get("scalper_gross") or 0, f.get("scalper_net") or 0
        if gross >= SCALP_MIN and abs(snet) / gross < SCALP_FLAT:
            return ("Scalper churn", "sig-churn")
        return ("", "")

    def signal_of(r):
        # Missing flow means no read at all. Falling through to the price ladder would
        # publish a signal the flow might have overridden (a Retail trap, say).
        if (r.get("flow") or {}).get("missing"):
            return ("flow missing", "sig-miss")
        flow_sig = flow_signal_of(r)
        if flow_sig[0]:
            return flow_sig
        c, c5, rv = r.get("chg1d"), r.get("chg5d"), (r.get("rvol") or 0)
        hasnews = bool(r.get("news"))
        if c is None:
            return ("", "")
        if c <= DOWN and rv >= RVOLHOT:
            return ("Distribution", "sig-dist")
        if c >= UP and (hasnews or rv >= RVOLHOT):
            return ("Confirmed", "sig-conf")   # crowded + up + news/volume = sell-on-news risk
        if c5 is not None and c5 >= EXT:
            return ("Extended", "sig-ext")
        if abs(c) < UP and not hasnews:
            return ("Anticipatory", "sig-antic")
        return ("", "")

    def signal_cell(r):
        label, css = signal_of(r)
        return f'<span class="sig {css}">{label}</span>' if label else '<span class="mut">–</span>'

    def news_badge(r):
        items = r.get("news") or []
        if not items:
            return '<span class="mut">–</span>'
        top = items[0]
        return (f'<a class="newsdot" href="{esc(top.get("url","#"))}" target="_blank" rel="noopener" '
                f'title="{esc(top.get("headline",""))}">news ({len(items)})</a>')

    def price_snip(r):
        return " · " + pct_cell(r["chg1d"]) if r.get("chg1d") is not None else ""

    def newtag(r):
        return ' <span class="tag tag-new">NEW</span>' if r["theme_age"] <= cfg["heating_new_max_age"] else ""

    NCOLS = 13          # keep in sync with the <thead> in assets/template.html
    crowded_rows = []
    for i, r in enumerate(crowded, 1):
        det = detail_row(r, NCOLS)
        # Only a row that actually has broker detail looks clickable, so a ticker
        # outside the measured top-N never invites a click that does nothing.
        chev = '<span class="chev">▸</span>' if det else ""
        tr_open = f'<tr class="exp" data-tk="{esc(r["ticker"])}">' if det else "<tr>"
        crowded_rows.append(
            tr_open +
            f'<td class="rank">{i}</td>'
            f'<td class="tk">{chev}{esc(r["ticker"])}{newtag(r)}</td>'
            f'<td class="co">{esc(r["company"])}<span class="sec">{esc(r["sector"])}</span></td>'
            f'<td class="crd">{crowd_bar(r["crowd"])}</td>'
            f'<td class="num">{r["posts"]}<span class="sub">{r["channels"]} ch</span></td>'
            f'<td class="num">{pct_cell(r.get("chg1d"))}</td>'
            f'<td class="num">{pct_cell(r.get("chg5d"))}</td>'
            f'<td class="num">{rvol_cell(r.get("rvol"))}</td>'
            f'<td class="num">{flow_cell(r)}</td>'
            f'<td class="grpc">{groups_cell(r)}</td>'
            f'<td class="ctr">{signal_cell(r)}</td>'
            f'<td class="ctr">{news_badge(r)}</td>'
            f'<td class="spk">{sparkline(r["spark"])}</td>'
            "</tr>")
        if det:
            crowded_rows.append(det)
    crowded_html = ("".join(crowded_rows)
                    or '<tr><td colspan="12" class="empty">No mentions in the active window yet.</td></tr>')

    def news_section():
        out = []
        for r in crowded[:cfg.get("news_top_n", 5)]:
            items = r.get("news") or []
            head = (f'<div class="nw-tk">{esc(r["ticker"])} '
                    f'<span class="nw-co">{esc(r["company"])}</span> {price_snip(r).replace(" · ", "")}</div>')
            if items:
                lis = "".join(
                    f'<li><a href="{esc(n.get("url","#"))}" target="_blank" rel="noopener">'
                    f'{esc(n.get("headline",""))}</a>'
                    f'<span class="nw-meta">{esc(n.get("outlet",""))}'
                    + (f' · {esc(n.get("date",""))}' if n.get("date") else "") + '</span>'
                    + (f'<div class="nw-sum">{esc(n.get("summary",""))}</div>' if n.get("summary") else "")
                    + '</li>'
                    for n in items[:3])
                body = f'<ul class="nw-list">{lis}</ul>'
            else:
                body = '<div class="nw-none">No fresh news found in the last ~48h.</div>'
            out.append(f'<div class="nw-card">{head}{body}</div>')
        return "".join(out) or '<p class="empty">Run the news scan on the top crowded names to populate.</p>'

    def cards(items, metric):
        if not items:
            return '<p class="empty">Nothing here yet — this fills in as daily history builds.</p>'
        out = []
        for r in items:
            out.append(
                '<div class="card">'
                f'<div class="card-tk">{esc(r["ticker"])}{newtag(r) if metric=="heat" else ""}</div>'
                f'<div class="card-co">{esc(r["company"])}</div>'
                f'<div class="card-m">{metric_val(r, metric)}</div>'
                f'<div class="card-spk">{sparkline(r["spark"], w=110, h=20)}</div>'
                '</div>')
        return "".join(out)

    def metric_val(r, metric):
        if metric == "heat":
            return f'{heat_badge(r["z"])} · {r["posts"]} posts · Day {r["theme_age"]}' + price_snip(r)
        if metric == "aging":
            return f'Day {r["theme_age"]} · crowd {r["crowd"]:.0f} · {r["posts"]} posts' + price_snip(r)
        if metric == "cool":
            return f'{r["posts"]} posts today · peak5 {r["peak5"]} ▼' + price_snip(r)
        if metric == "expired":
            return f'quiet {r["last_active"]} sessions'
        if metric == "quiet":
            return f'{r["recent5_sum"]} posts / 5 sessions'
        return ""

    template = TEMPLATE.read_text(encoding="utf-8")
    gen = datetime.now(WIB).strftime("%Y-%m-%d %H:%M WIB")
    stat_bits = [f"{posts_today_total} ticker-posts", f"{len(active)} tickers active"]
    if chans_scanned is not None:
        stat_bits.insert(0, f"{chans_scanned} channels")
    if msgs_scanned is not None:
        stat_bits.append(f"{msgs_scanned} messages scanned")
    if price_date:
        src = pdata.get("sources") or {}
        tag = (f" ({src.get('sectors', 0)} sectors / {src.get('yahoo', 0)} yahoo)"
               if src else "")
        stat_bits.append(f"prices @ close {price_date}{tag}")
    if flow_session:
        miss = f", flow missing for {len(flow_missing)}" if flow_missing else ""
        stat_bits.append(f"broker flow @ {flow_session} ({len(flows)} tickers{miss})")
    page = (template
            .replace("{{DATE}}", esc(today))
            .replace("{{GENERATED}}", esc(gen))
            .replace("{{SUMMARY_STATS}}", esc(" · ".join(stat_bits)))
            .replace("{{CLOSE_NOTE}}", close_note(pdata))
            .replace("{{CROWDED_ROWS}}", crowded_html)
            .replace("{{NEWS_CARDS}}", news_section())
            .replace("{{HEATING_CARDS}}", cards(heating, "heat"))
            .replace("{{AGING_CARDS}}", cards(aging, "aging"))
            .replace("{{COOLING_CARDS}}", cards(cooling, "cool"))
            .replace("{{EXPIRED_CARDS}}", cards(expired, "expired"))
            .replace("{{QUIET_CARDS}}", cards(quiet, "quiet"))
            .replace("{{ARCHIVE_LINK}}", "archive.html"))

    DOCS.mkdir(exist_ok=True)
    (DOCS / "archive").mkdir(exist_ok=True)
    (DOCS / "index.html").write_text(page, encoding="utf-8")
    (DOCS / "archive" / f"{today}.html").write_text(
        page.replace('href="archive.html"', 'href="../archive.html"'), encoding="utf-8")
    if HISTORY.exists():
        shutil.copyfile(HISTORY, DOCS / "history.csv")

    # regenerate archive index
    files = sorted((p.stem for p in (DOCS / "archive").glob("*.html")), reverse=True)
    links = "\n".join(f'<li><a href="archive/{d}.html">{d}</a></li>' for d in files)
    arch = template
    for a, b in [("{{DATE}}", "Archive"), ("{{GENERATED}}", esc(gen)),
                 ("{{SUMMARY_STATS}}", f"{len(files)} daily screens"),
                 ("{{CROWDED_ROWS}}", ""), ("{{NEWS_CARDS}}", ""), ("{{HEATING_CARDS}}", ""),
                 ("{{AGING_CARDS}}", ""), ("{{COOLING_CARDS}}", ""), ("{{EXPIRED_CARDS}}", ""),
                 ("{{QUIET_CARDS}}", ""), ("{{ARCHIVE_LINK}}", "index.html"),
                 ("{{CLOSE_NOTE}}", "Each archived board says which close its prices are.")]:
        arch = arch.replace(a, b)
    marker = '<main class="wrap">'
    arch = arch.replace(marker, marker + f'<section class="panel"><h2>Archived screens</h2>'
                        f'<ul class="arch">{links}</ul></section>', 1)
    (DOCS / "archive.html").write_text(arch, encoding="utf-8")

    print(f"Built docs/index.html for {today}")
    print(f"  Most crowded: {', '.join(r['ticker'] for r in crowded[:8]) or '(none)'}")
    print(f"  Heating: {', '.join(r['ticker'] for r in heating[:6]) or '(none)'}")
    print(f"  Aging: {', '.join(r['ticker'] for r in aging[:6]) or '(none)'}")
    print(f"  Cooling: {', '.join(r['ticker'] for r in cooling[:6]) or '(none)'}")
    print(f"  Expired: {', '.join(r['ticker'] for r in expired[:6]) or '(none)'}")
    print(f"  Quiet/contrarian: {', '.join(r['ticker'] for r in quiet[:8]) or '(none)'}")
    print(f"  Prices loaded: {len(prices)} tickers (close {price_date or 'n/a'}) | "
          f"News: {sum(len(v) for v in news.values())} items on {len(news)} tickers")
    if flows:
        flagged = [(r["ticker"], signal_of(r)[0]) for r in crowded if flow_signal_of(r)[0]]
        print(f"  Broker flow: {len(flows)} tickers @ {flow_session or 'n/a'}"
              + (f" | flow signals: " + ", ".join(f"{t} ({s})" for t, s in flagged)
                 if flagged else " | no flow signals triggered"))
        if flow_missing:
            # The step-8 summary is written from this output: say "flow missing" for
            # these names and give them no signal, never "no flow" or a zero.
            print("  Flow missing (no data, no signal): "
                  + ", ".join(f"{t} ({why})" for t, why in sorted(flow_missing.items())))
    else:
        print("  Broker flow: none (run scripts/fetch_brokers.py, or check SECTORS_API_KEY)")


if __name__ == "__main__":
    main()
