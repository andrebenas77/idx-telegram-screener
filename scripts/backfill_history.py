#!/usr/bin/env python3
"""
Append the data/history.csv rows a missed run would have written, from a mentions file
that a manual or laptop rebuild left in build/.

    py scripts/backfill_history.py build/mentions-2026-12-16.json
    py scripts/backfill_history.py build/mentions-2026-12-19.json=2026-12-18
    py scripts/backfill_history.py --dry-run build/mentions-*.json

FILE alone files the rows under the date inside the mentions file. FILE=DATE files them
under DATE, for a rebuild that ran on another day than the session it stands for (the
Saturday 19 Dec 2026 rebuild carries Friday 18 Dec's chatter and close, and the box never
runs on a weekend, so it is filed under 2026-12-18).

The rows come from fetch_mentions.update_history, the function a normal run calls, so a
backfilled session is exactly what the run would have written: one row per mentioned
ticker, posts and channel count, sorted by (date, ticker).

Refuses, and writes nothing, when:
  * a date already has DIFFERENT rows in the history (pass --replace to overwrite it);
  * a date is a Saturday or Sunday (pass --allow-weekend if that is really meant);
  * two files map to one date, or a file is malformed.
Identical rows already present are reported and skipped, so a re-run is a no-op.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date as Date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_mentions import HISTORY, history_rows, update_history  # noqa: E402


class BackfillError(ValueError):
    pass


def parse_spec(spec: str) -> tuple[Path, str | None]:
    path, _, label = spec.partition("=")
    return Path(path), (label or None)


def load_mentions(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise BackfillError(f"{path}: cannot read ({e})") from e
    tickers = d.get("tickers")
    if not isinstance(tickers, list) or not d.get("date"):
        raise BackfillError(f"{path}: not a mentions file (no date/tickers)")
    for t in tickers:
        if not (isinstance(t.get("ticker"), str) and isinstance(t.get("posts"), int)
                and isinstance(t.get("channels"), int) and t["posts"] >= 1
                and 1 <= t["channels"] <= t["posts"]):
            raise BackfillError(f"{path}: bad ticker row {t}")
    return d


def check_date(label: str, allow_weekend: bool) -> None:
    try:
        day = Date.fromisoformat(label)
    except ValueError as e:
        raise BackfillError(f"{label!r} is not YYYY-MM-DD") from e
    if day.weekday() >= 5 and not allow_weekend:
        raise BackfillError(f"{label} is a {day:%A}: history labels are weekday sessions "
                            f"(use FILE=DATE, or --allow-weekend)")


def existing_rows(history: Path) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if history.exists():
        with open(history, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out.setdefault(r["date"], []).append(r)
    return out


def _norm(rows) -> list[tuple]:
    return sorted((r["date"], r["ticker"], int(r["posts"]), int(r["channels"])) for r in rows)


def plan(specs: list[str], history: Path, replace: bool = False,
         allow_weekend: bool = False) -> list[dict]:
    """Validate everything first; return one action per file. Writes nothing."""
    have = existing_rows(history)
    seen_dates: dict[str, Path] = {}
    seen_files: set[Path] = set()
    actions = []
    for spec in specs:
        path, label = parse_spec(spec)
        d = load_mentions(path)
        label = label or d["date"]
        check_date(label, allow_weekend)
        if label in seen_dates:
            raise BackfillError(f"{path} and {seen_dates[label]} both map to {label}")
        if path.resolve() in seen_files:
            raise BackfillError(f"{path} given twice")
        seen_dates[label] = path
        seen_files.add(path.resolve())

        new = history_rows(label, d["tickers"])
        old = have.get(label, [])
        if old and _norm(old) == _norm(new):
            status = "present"
        elif old and not replace:
            raise BackfillError(f"{label} already has {len(old)} different rows in "
                                f"{history.name}; refusing to overwrite (use --replace)")
        else:
            status = "replace" if old else "add"
        actions.append({
            "file": path, "date": label, "status": status, "rows": len(new),
            "posts": sum(t["posts"] for t in d["tickers"]), "source_date": d["date"],
            "generated_at": d.get("generated_at"), "lookback_hours": d.get("lookback_hours"),
            "channels_failed": d.get("channels_failed") or [], "tickers": d["tickers"],
        })
    return actions


def apply(actions: list[dict], history: Path) -> int:
    n = 0
    for a in actions:
        if a["status"] in ("add", "replace"):
            update_history(history, a["date"], a["tickers"])
            n += a["rows"]
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Backfill data/history.csv from build/mentions-*.json")
    ap.add_argument("specs", nargs="+", metavar="FILE[=DATE]")
    ap.add_argument("--history", type=Path, default=HISTORY)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--replace", action="store_true",
                    help="overwrite a date that already has different rows")
    ap.add_argument("--allow-weekend", action="store_true")
    a = ap.parse_args(argv)

    try:
        actions = plan(a.specs, a.history, a.replace, a.allow_weekend)
    except BackfillError as e:
        print(f"[backfill] refused, nothing written: {e}", file=sys.stderr)
        return 2

    for x in actions:
        note = (f"  [!] failed channels: {', '.join(x['channels_failed'])}"
                if x["channels_failed"] else "")
        print(f"[backfill] {x['date']}  {x['status']:<7} {x['rows']:>3} rows "
              f"{x['posts']:>4} posts  <- {x['file'].name} "
              f"(generated {x['generated_at']}, lookback {x['lookback_hours']}h){note}")
    if a.dry_run:
        print("[backfill] dry run: history not written")
        return 0
    n = apply(actions, a.history)
    print(f"[backfill] wrote {n} rows to {a.history}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
