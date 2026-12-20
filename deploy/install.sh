#!/bin/sh
# First-time install on Raspberry Pi OS (Lite, 64-bit). Idempotent: safe to run again.
#   sudo ./deploy/install.sh
# It installs CUPS and the agent, but does NOT start the service: fill in the config and run
# --selftest first (see README). Hardening (SSH, firewall, Tailscale, ...) is a separate guide:
# docs/HARDENING.md.
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root: sudo $0" >&2
  exit 1
fi

SRC="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(python3 -c "import re,sys;print(re.search(r'__version__ = \"(.+?)\"', open('$SRC/printkiosk/__init__.py').read()).group(1))")"
BASE=/opt/printkiosk-agent
REL="$BASE/releases/$VERSION"

echo "==> Installing packages (CUPS, python3-cups, venv)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends cups cups-client python3 python3-venv python3-cups

echo "==> Creating the service user"
if ! id printkiosk >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/printkiosk --shell /usr/sbin/nologin printkiosk
fi
usermod -aG lp,lpadmin printkiosk

echo "==> Installing release $VERSION into $REL"
mkdir -p "$REL"
rm -rf "$REL/printkiosk"
cp -r "$SRC/printkiosk" "$REL/printkiosk"
cp "$SRC/README.md" "$REL/README.md" 2>/dev/null || true
find "$REL" -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true
# --system-site-packages so the apt-installed python3-cups is visible. The agent has no pip dependencies.
python3 -m venv --system-site-packages "$REL/venv"
chown -R root:root "$BASE"
ln -sfn "$REL" "$BASE/current"

echo "==> Config and state directories"
mkdir -p /etc/printkiosk
if [ ! -f /etc/printkiosk/config.json ]; then
  cp "$SRC/deploy/config.example.json" /etc/printkiosk/config.json
  echo "    created /etc/printkiosk/config.json from the example: EDIT IT"
fi
chown root:printkiosk /etc/printkiosk /etc/printkiosk/config.json
chmod 750 /etc/printkiosk
chmod 640 /etc/printkiosk/config.json
mkdir -p /var/lib/printkiosk/tmp
chown -R printkiosk:printkiosk /var/lib/printkiosk
chmod 700 /var/lib/printkiosk /var/lib/printkiosk/tmp

echo "==> systemd unit (enabled, not started)"
install -m 644 "$SRC/deploy/printkiosk-agent.service" /etc/systemd/system/printkiosk-agent.service
systemctl daemon-reload
systemctl enable printkiosk-agent.service >/dev/null

echo "==> Making sure CUPS only listens locally"
if grep -qE '^\s*Listen\s+(\*|0\.0\.0\.0)' /etc/cups/cupsd.conf 2>/dev/null; then
  echo "    WARNING: CUPS listens on the network. See docs/HARDENING.md section 1."
fi

cat <<MSG

Done. Next steps:
  1. Add the printer to CUPS            (docs/PRINTER_SETUP.md)
  2. sudo nano /etc/printkiosk/config.json   (token from the admin page, printer name)
  3. sudo -u printkiosk /opt/printkiosk-agent/current/venv/bin/python -m printkiosk --selftest --print-test-page
  4. sudo systemctl start printkiosk-agent && journalctl -u printkiosk-agent -f
MSG
