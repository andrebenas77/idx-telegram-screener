#!/usr/bin/env python3
"""Send this morning's momentum board to Telegram. Spawned detached by bot_listener (/momentum).

It prints the same summary the 07:00 screener message carries, off the panel that run
refreshed. `build_momentum_board.py --print-only` writes nothing: docs/momentum.html is the
published board and data/panel/momentum_board.json feeds the trade plan, so asking from the
phone must never rewrite either.

A subprocess, not an import: the builder keeps state in module globals and loads the whole
panel, and a crash in it should cost one message, not the listener.

Telegram calls here raise instead of exiting (notify_telegram.call() sys.exit()s on a 4xx),
and every failure becomes a message rather than silence, as in _band_and_send.py.

    python3 scripts/_momentum_and_send.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import notify_telegram as nt  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
BUILDER = [sys.executable, str(SCRIPTS / "build_momentum_board.py"), "--print-only"]
TIMEOUT_S = 300


def _call(token, method, params):
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(nt.API.format(token=token, method=method), data=data)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def _msg(token, chat, text) -> bool:
    ok = True
    for chunk in nt.split_message(text):
        try:
            _call(token, "sendMessage", {"chat_id": chat, "text": chunk,
                                         "disable_web_page_preview": "true"})
        except Exception as e:                                   # noqa: BLE001
            print(f"[!!] could not send: {e!r}", file=sys.stderr)
            ok = False
    return ok


def build() -> tuple[str, str]:
    """(text, error): exactly one is non-empty."""
    try:
        r = subprocess.run(BUILDER, capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return "", f"it took over {TIMEOUT_S // 60} min to build"
    text = (r.stdout or "").strip()
    if r.returncode != 0 or not text:
        tail = (r.stderr or "").strip().splitlines()[-1:]
        return "", (tail[0] if tail else f"exit {r.returncode} with no output")[:300]
    return text, ""


def main() -> int:
    env = nt.load_env(nt.ENV)
    token, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[!!] telegram credentials absent", file=sys.stderr)
        return 1
    text, err = build()
    if err:
        _msg(token, chat, f"The momentum board could not be built: {err}")
        return 1
    return 0 if _msg(token, chat, text) else 1


if __name__ == "__main__":
    sys.exit(main())
