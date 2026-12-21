#!/usr/bin/env bash
#
# One-shot VPS setup for the IDX Telegram Screener.
#
# Run this ONCE on a fresh Ubuntu 24.04 server, from the Biznet web console:
#
#   curl -sL https://raw.githubusercontent.com/andrebenas77/idx-telegram-screener/main/deploy/setup.sh | bash
#
# It installs the owner's SSH public key (so normal SSH logins work afterwards),
# then sets up Python, Telethon, Claude Code, swap, the clock, the repo, and the
# systemd units, rendered for whoever runs it (user, group and $HOME).
#
# Safe to re-run: every step checks before acting.
#
# Options (pass through curl with:  ... | bash -s -- --enable):
#   --units-only   skip steps 1-7: just re-render and re-install the systemd units
#                  (run this after a `git pull` that changed anything in deploy/)
#   --enable       also enable + start the timers and the bot listener. Refused
#                  until /etc/idx-screener.env exists, since every unit reads it.

set -euo pipefail

UNITS_ONLY=0
ENABLE=0
for arg in "$@"; do
    case "$arg" in
        --units-only) UNITS_ONLY=1 ;;
        --enable)     ENABLE=1 ;;
        *) echo "unknown option: $arg (expected --units-only and/or --enable)" >&2; exit 2 ;;
    esac
done

# Andre's SSH public key. Public keys are not secret — they are designed to be
# published (GitHub serves everyone's at github.com/<user>.keys). The matching
# PRIVATE key never leaves his PC.
PUBKEY="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICMJtd3jr09Nub42vrhRJRY0A3lUBpZIZXIFj5uiGqGV idx-screener-3"

REPO="https://github.com/andrebenas77/idx-telegram-screener.git"
DEST="$HOME/idx-telegram-screener"

say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
ok()   { printf '    \033[1;32m[ok]\033[0m %s\n' "$*"; }
warn() { printf '    \033[1;33m[!!]\033[0m %s\n' "$*"; }

# The units that make up a running box. idx-portfolio.timer is installed but never
# enabled here: VPS-SETUP.md keeps it off until the page has a safe place to live.
ENABLE_UNITS=(idx-screener.timer idx-trade-plan.timer idx-daily-report.timer
              idx-trade-preclose.timer idx-bot.service)

# --- systemd units ---------------------------------------------------------
# The committed units say User=@USER@ and @HOME@/idx-telegram-screener, never a real
# name: the last restore failed silently because they said `screener` and the box ran
# as andrebenas77. Render them for THIS account, then install the rendered copies.
install_units() {
    local tmp
    tmp="$(mktemp -d)"
    python3 "$DEST/deploy/render_units.py" --out "$tmp" \
        --user "$(id -un)" --group "$(id -gn)" --home "$HOME"
    sudo install -m 644 -o root -g root "$tmp"/*.service "$tmp"/*.timer /etc/systemd/system/
    rm -rf "$tmp"
    sudo systemctl daemon-reload
    ok "units installed for $(id -un) (home $HOME)"

    if [[ $ENABLE -eq 1 ]]; then
        if sudo test -s /etc/idx-screener.env; then
            sudo systemctl enable --now "${ENABLE_UNITS[@]}"
            ok "enabled: ${ENABLE_UNITS[*]}"
            systemctl list-timers 'idx-*' --no-pager | sed 's/^/    /'
        else
            warn "/etc/idx-screener.env missing or empty: NOT enabling anything."
            warn "Fill it in, then re-run with: bash $DEST/deploy/setup.sh --units-only --enable"
        fi
    else
        ok "not enabled yet. Once /etc/idx-screener.env is filled in:"
        echo "      bash $DEST/deploy/setup.sh --units-only --enable"
    fi
}

if [[ $UNITS_ONLY -eq 1 ]]; then
    [[ -f "$DEST/deploy/render_units.py" ]] || { warn "no repo at $DEST: run the full setup first"; exit 1; }
    say "Rendering systemd units for $(whoami)"
    sudo -v
    install_units
    exit 0
fi

if [[ $EUID -eq 0 ]]; then
    warn "Running as root. That works, but SSH will be set up for root only."
    warn "If you meant to use a normal account, press Ctrl+C and log in as that user."
    sleep 3
fi

say "IDX Screener — one-shot setup"
echo "    user: $(whoami)   host: $(hostname)   time: $(date)"

# --- 1. SSH key -----------------------------------------------------------
# Done first and separately: if anything later fails, SSH access still works
# and the rest can be finished comfortably from a real terminal.
say "1/8  Installing SSH key for $(whoami)"
mkdir -p "$HOME/.ssh"
touch "$HOME/.ssh/authorized_keys"
if grep -qF "$PUBKEY" "$HOME/.ssh/authorized_keys"; then
    ok "key already present"
else
    echo "$PUBKEY" >> "$HOME/.ssh/authorized_keys"
    ok "key added"
fi
chmod 700 "$HOME/.ssh"
chmod 600 "$HOME/.ssh/authorized_keys"
ok "permissions set"

say "Checking sudo (you may be asked for your password once)"
sudo -v

# --- 2. Clock -------------------------------------------------------------
say "2/8  Setting timezone to Asia/Jakarta"
sudo timedatectl set-timezone Asia/Jakarta
ok "$(date)"

# --- 3. Packages ----------------------------------------------------------
say "3/8  Installing system packages (this is the slow part, ~2 min)"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    python3 python3-pip git jq curl ca-certificates >/dev/null
ok "python3, git, jq, curl installed"

# --- 4. Telethon ----------------------------------------------------------
say "4/8  Installing Telethon (reads your Telegram channels)"
# Ubuntu 24.04 marks the system Python as externally managed; --break-system-packages
# is the supported way to install a user-level package on top of it.
pip3 install --user --quiet --break-system-packages telethon 2>/dev/null \
    || pip3 install --user --quiet telethon
ok "telethon installed"

# --- 5. Swap --------------------------------------------------------------
# This box has 2 GB and Claude Code wants more; swap is what makes it viable.
say "5/8  Adding 4 GB swap"
if [[ -f /swapfile ]]; then
    ok "swapfile already exists"
else
    sudo fallocate -l 4G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile >/dev/null
    sudo swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
    ok "4 GB swap active"
fi
free -h | sed 's/^/    /'

# --- 6. Claude Code -------------------------------------------------------
say "6/8  Installing Claude Code"
if command -v claude >/dev/null 2>&1 || [[ -x "$HOME/.local/bin/claude" ]]; then
    ok "already installed"
else
    curl -fsSL https://claude.ai/install.sh | bash
fi
export PATH="$HOME/.local/bin:$PATH"
grep -q '.local/bin' "$HOME/.bashrc" 2>/dev/null \
    || echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.bashrc"
if command -v claude >/dev/null 2>&1; then
    ok "$(claude --version 2>/dev/null || echo installed)"
else
    warn "claude not on PATH yet — log out and back in, then run: claude --version"
fi

# --- 7. The screener ------------------------------------------------------
say "7/8  Downloading the screener"
if [[ -d "$DEST/.git" ]]; then
    git -C "$DEST" pull --rebase --quiet || warn "pull failed; keeping existing copy"
    ok "updated $DEST"
else
    git clone --quiet "$REPO" "$DEST"
    ok "cloned to $DEST"
fi
chmod +x "$DEST/scripts/run_daily.sh" 2>/dev/null || true
# idx-daily-report.service execs this one directly (no /bin/bash in front of it).
chmod +x "$DEST/scripts/run_daily_report.sh" 2>/dev/null || true
mkdir -p "$DEST/secrets" "$DEST/build"

# --- 8. systemd units -----------------------------------------------------
say "8/8  Installing the systemd units (rendered for $(whoami))"
install_units

IP="$(curl -s --max-time 5 https://api.ipify.org || echo 'your-server-ip')"

cat <<BANNER

============================================================
  SETUP COMPLETE
============================================================

  SSH now works. From PowerShell on your PC:

      ssh -i "\$HOME/.ssh/id_ed25519_idxvps" $(whoami)@${IP}

  You should NOT be asked for a server password — only for
  your key passphrase.

  Still to do (these need you, they can't be automated):
    1. Copy secrets/.env + reference/channels.txt from your PC
    2. python3 scripts/tg_login.py     (type the Telegram code)
    3. Create the bot with @BotFather
    4. Fill in /etc/idx-screener.env
    5. Switch the units on (already installed for $(whoami)):
         bash $DEST/deploy/setup.sh --units-only --enable

  Tell Claude "setup.sh finished" and it will walk you
  through the rest from a normal terminal.

============================================================

BANNER
