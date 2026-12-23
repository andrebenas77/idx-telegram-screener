#!/usr/bin/env python3
"""Tests for the bot's /momentum command. No network, no panel, no Telegram.

    python3 scripts/momentum_cmd_test.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _momentum_and_send as ms  # noqa: E402
import bot_listener as bl  # noqa: E402
import trade_bot  # noqa: E402

CHAT = "42"


class Recorder:
    def __init__(self):
        self.sent, self.popen, self.momentum = [], [], 0


def patched(rec, running=False):
    bl.send = lambda token, chat_id, text, **kw: rec.sent.append(text) or True
    bl.run_in_progress = lambda: running
    bl.subprocess.Popen = lambda args, **kw: rec.popen.append((args, kw))


def msg(text):
    return {"chat": {"id": int(CHAT)}, "text": text, "message_id": 1}


def test_routes():
    real = bl.trigger_momentum
    for text in ("/momentum", "/mom", "/momentum@Newscreenerbenasbot", "/MOMENTUM"):
        rec = Recorder()
        bl.trigger_momentum = lambda token, chat_id, r=rec: setattr(r, "momentum", r.momentum + 1)
        bl._handle("tok", CHAT, msg(text))
        assert rec.momentum == 1, text
    bl.trigger_momentum = real


def test_spawns_detached_child():
    rec = Recorder(); patched(rec)
    bl.trigger_momentum("tok", CHAT)
    assert len(rec.popen) == 1 and not rec.sent
    args, kw = rec.popen[0]
    assert args[-1].endswith("_momentum_and_send.py") and kw.get("start_new_session") is True


def test_refused_while_a_run_holds_the_lock():
    rec = Recorder(); patched(rec, running=True)
    bl.trigger_momentum("tok", CHAT)
    assert not rec.popen and len(rec.sent) == 1 and "in progress" in rec.sent[0]


def test_other_chats_are_still_dropped():
    rec = Recorder(); patched(rec)
    bl._handle("tok", CHAT, {"chat": {"id": 999}, "text": "/momentum", "message_id": 2})
    assert not rec.popen and not rec.sent


def test_help_lists_it():
    assert "/momentum" in trade_bot.HELP


def test_builder_is_print_only():
    assert ms.BUILDER[-1] == "--print-only"
    src = (Path(ms.__file__).parent / "build_momentum_board.py").read_text(encoding="utf-8")
    assert '"--print-only"' in src and "if not args.print_only:" in src


def _fake_run(rc, out, err):
    return lambda *a, **k: subprocess.CompletedProcess(a, rc, stdout=out, stderr=err)


def test_child_reports_build_failures():
    real = ms.subprocess.run
    ms.subprocess.run = _fake_run(1, "", "Traceback ...\n[!!] no session with >= 60% coverage")
    assert ms.build() == ("", "[!!] no session with >= 60% coverage")
    ms.subprocess.run = _fake_run(0, "  \n", "")
    text, err = ms.build()
    assert not text and "no output" in err
    ms.subprocess.run = _fake_run(0, "IDX MOMENTUM - session 2026-12-22\n", "")
    assert ms.build() == ("IDX MOMENTUM - session 2026-12-22", "")

    def boom(*a, **k):
        raise subprocess.TimeoutExpired(a, 300)
    ms.subprocess.run = boom
    text, err = ms.build()
    assert not text and "took over" in err
    ms.subprocess.run = real


def test_child_sends_the_error_as_a_message():
    sent = []
    real = (ms.build, ms._msg, ms.nt.load_env)
    ms.nt.load_env = lambda p: {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": CHAT}
    ms._msg = lambda token, chat, text: sent.append(text) or True
    ms.build = lambda: ("", "boom")
    assert ms.main() == 1 and sent == ["The momentum board could not be built: boom"]
    ms.build = lambda: ("BOARD", "")
    assert ms.main() == 0 and sent[-1] == "BOARD"
    ms.build, ms._msg, ms.nt.load_env = real


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    real = (bl.send, bl.run_in_progress, subprocess.Popen)
    for t in tests:
        try:
            t()
        finally:
            bl.send, bl.run_in_progress, subprocess.Popen = real
        print(f"ok {t.__name__}")
    print(f"[ok] {len(tests)} tests")
