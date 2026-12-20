#!/bin/sh
# Build a release tarball and print its sha256 (for update.sh).   ./deploy/make_release.sh
set -eu
cd "$(dirname "$0")/.."
V="$(python3 -c "import re;print(re.search(r'__version__ = \"(.+?)\"', open('printkiosk/__init__.py').read()).group(1))")"
OUT="printkiosk-agent-$V.tar.gz"
find . -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true
tar --exclude='printkiosk/devtools' -czf "$OUT" printkiosk README.md
echo "$OUT"
sha256sum "$OUT"
