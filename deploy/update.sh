#!/bin/sh
# Pull-based, safe update with automatic rollback.
#   sudo ./update.sh <release.tar.gz URL or local path> <expected sha256>
# The release tarball must contain the printkiosk/ package and a README. The script:
#   verifies the checksum -> unpacks into a NEW release dir with a NEW virtualenv -> switches the
#   'current' symlink -> restarts -> runs --selftest -> ROLLS BACK if the self test fails.
set -eu

if [ "$(id -u)" -ne 0 ]; then echo "Run as root" >&2; exit 1; fi
if [ "$#" -ne 2 ]; then echo "Usage: $0 <tarball URL or path> <sha256>" >&2; exit 1; fi

SRC="$1"; WANT="$2"
BASE=/opt/printkiosk-agent
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

case "$SRC" in
  http://*) echo "Refusing plain http" >&2; exit 1 ;;
  https://*) curl --fail --silent --show-error --location --max-time 120 -o "$WORK/release.tar.gz" "$SRC" ;;
  *) cp "$SRC" "$WORK/release.tar.gz" ;;
esac

GOT="$(sha256sum "$WORK/release.tar.gz" | cut -d' ' -f1)"
if [ "$GOT" != "$WANT" ]; then
  echo "Checksum mismatch (got $GOT). Aborting; nothing changed." >&2
  exit 1
fi

mkdir "$WORK/x" && tar -xzf "$WORK/release.tar.gz" -C "$WORK/x"
PKG="$(find "$WORK/x" -maxdepth 2 -type d -name printkiosk | head -n1)"
[ -n "$PKG" ] || { echo "No printkiosk/ package in the tarball" >&2; exit 1; }
VERSION="$(python3 -c "import re;print(re.search(r'__version__ = \"(.+?)\"', open('$PKG/__init__.py').read()).group(1))")"

REL="$BASE/releases/$VERSION"
PREV="$(readlink -f "$BASE/current" 2>/dev/null || true)"
if [ "$PREV" = "$REL" ]; then echo "Version $VERSION is already installed."; exit 0; fi

echo "==> Installing $VERSION (previous: ${PREV:-none})"
rm -rf "$REL"; mkdir -p "$REL"
cp -r "$PKG" "$REL/printkiosk"
cp "$(dirname "$PKG")/README.md" "$REL/README.md" 2>/dev/null || true
python3 -m venv --system-site-packages "$REL/venv"          # a NEW virtualenv for every release
chown -R root:root "$REL"

rollback() {
  echo "!! Update failed: rolling back" >&2
  if [ -n "$PREV" ]; then ln -sfn "$PREV" "$BASE/current"; fi
  systemctl restart printkiosk-agent || true
  rm -rf "$REL"
  exit 1
}

ln -sfn "$REL" "$BASE/current"

echo "==> Self test of the new version (before restarting the service)"
if ! sudo -u printkiosk "$BASE/current/venv/bin/python" -m printkiosk --selftest; then rollback; fi

echo "==> Restarting"
systemctl restart printkiosk-agent
sleep 8
if ! systemctl is-active --quiet printkiosk-agent; then rollback; fi

# keep the 3 newest releases
ls -1dt "$BASE"/releases/* | tail -n +4 | xargs -r rm -rf
echo "Updated to $VERSION."
