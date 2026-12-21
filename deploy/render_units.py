#!/usr/bin/env python3
"""
Render the systemd units in deploy/ for the account that installs them.

The committed units carry placeholders instead of a user name and home directory:

    @USER@    the account the jobs run as          (User=)
    @GROUP@   that account's primary group         (Group=)
    @HOME@    its home directory; the repo lives at @HOME@/idx-telegram-screener

Hard-coding them is what broke the last restore: the units said User=screener and
/home/screener/..., the box actually ran as andrebenas77, and every timer fire failed
silently until someone hand-edited the copies in /etc/systemd/system.

    python3 deploy/render_units.py --out /tmp/units            # current user, $HOME
    python3 deploy/render_units.py --user bob --group bob --home /home/bob --out DIR

deploy/setup.sh calls this, then installs DIR/* into /etc/systemd/system. It refuses
(exit 2) on a value systemd would mis-parse, or if any @NAME@ is left after rendering.
"""
from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from pathlib import Path

DEPLOY = Path(__file__).resolve().parent
PLACEHOLDER = re.compile(r"@([A-Z_]+)@")
KNOWN = ("USER", "GROUP", "HOME")
# Debian/Ubuntu's own NAME_REGEX for adduser, plus the 32-char limit.
NAME_OK = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
# systemd splits ExecStart on whitespace and treats % as a specifier, so a home with
# either would render a unit that parses but runs the wrong thing.
HOME_OK = re.compile(r"^/[A-Za-z0-9._/-]+$")


class RenderError(ValueError):
    pass


def unit_files(src: Path = DEPLOY) -> list[Path]:
    return sorted(p for p in src.iterdir() if p.suffix in (".service", ".timer"))


def check_values(values: dict[str, str]) -> None:
    for key in ("USER", "GROUP"):
        if not NAME_OK.match(values.get(key, "")):
            raise RenderError(f"{key}={values.get(key)!r} is not a valid account name")
    home = values.get("HOME", "")
    if not HOME_OK.match(home) or home == "/" or "//" in home or home.endswith("/"):
        raise RenderError(f"HOME={home!r} must be an absolute path with no spaces, "
                          f"% or trailing slash")


def render_text(text: str, values: dict[str, str], name: str = "<unit>") -> str:
    unknown = sorted({m for m in PLACEHOLDER.findall(text) if m not in KNOWN})
    if unknown:
        raise RenderError(f"{name}: unknown placeholder(s) {', '.join('@%s@' % u for u in unknown)}")
    out = PLACEHOLDER.sub(lambda m: values[m.group(1)], text)
    left = PLACEHOLDER.findall(out)
    if left:
        raise RenderError(f"{name}: placeholder(s) left after rendering: {left}")
    return out


def render_all(values: dict[str, str], out_dir: Path, src: Path = DEPLOY) -> list[Path]:
    check_values(values)
    files = unit_files(src)
    if not files:
        raise RenderError(f"no .service/.timer files in {src}")
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for f in files:
        text = render_text(f.read_text(encoding="utf-8"), values, f.name)
        dest = out_dir / f.name
        # newline="\n": a unit rendered on Windows must still be a Unix file.
        dest.write_text(text, encoding="utf-8", newline="\n")
        written.append(dest)
    return written


def default_values() -> dict[str, str]:
    user = getpass.getuser()
    try:
        import grp  # POSIX only; the unit test imports this module on Windows too
        group = grp.getgrgid(os.getgid()).gr_name
    except (ImportError, KeyError, AttributeError):
        group = user
    return {"USER": user, "GROUP": group, "HOME": os.path.expanduser("~")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, type=Path, help="directory for rendered units")
    ap.add_argument("--user")
    ap.add_argument("--group")
    ap.add_argument("--home")
    a = ap.parse_args(argv)

    vals = default_values() if not (a.user and a.group and a.home) else {}
    if a.user:
        vals["USER"] = a.user
    if a.group:
        vals["GROUP"] = a.group
    if a.home:
        vals["HOME"] = a.home.rstrip("/") or "/"
    try:
        written = render_all(vals, a.out)
    except RenderError as e:
        print(f"[render_units] {e}", file=sys.stderr)
        return 2
    print(f"[render_units] {len(written)} units for {vals['USER']}:{vals['GROUP']} "
          f"home {vals['HOME']} -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
