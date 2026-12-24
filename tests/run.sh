#!/bin/bash
# Every check of this repository, in one command (GitHub Actions is not used since 2026-12-24):
#   1. the committed bundle matches src/,
#   2. the unit, golden and compatibility suite on this machine's Python (3.9 on macOS),
#   3. the same suite on Linux with Python 3.9, the tray backends and the installer, in Docker.
# The Win32 tray tests need the Win32 API and are skipped here: before a release that touches
# tray_win32.py or installer/install.ps1, run step 2 on a Windows machine (see CLAUDE.md).
# Usage: tests/run.sh   (Docker must be running; exits non-zero on the first failing step)
set -euo pipefail
cd "$(dirname "$0")/.."

PY=python3
[ -x /usr/bin/python3 ] && PY=/usr/bin/python3

echo "== bundle is up to date with src/"
"$PY" tools/bundle.py --check
echo "== unit, golden and compatibility tests on $("$PY" -V)"
(cd tests && "$PY" -m unittest discover -p "test_*.py")
echo "== Linux checks"
bash tests/docker/run.sh
echo "== all checks passed (Win32 tray tests not run)"
