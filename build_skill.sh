#!/usr/bin/env bash
# Build the docs, Python client bundle and release manifest together.
set -euo pipefail
cd "$(dirname "$0")"
if [[ -z "${PYTHON:-}" ]]; then
    if command -v python >/dev/null; then PYTHON=python; else PYTHON=python3; fi
fi
exec "$PYTHON" scripts/build_skill.py "$@"
