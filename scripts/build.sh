#!/bin/sh
# There is no front end yet. "Build" means: neon.ts type-checks, every Python file compiles, and the
# whole app (REST schema and MCP tools) can be constructed without a database.
set -e
cd "$(dirname "$0")/.."
PY=python3; [ -x .venv/bin/python ] && PY=.venv/bin/python
npx --no-install tsc --noEmit
$PY -m compileall -q app scripts tests seed.py
$PY - <<'PY'
from app.main import create_app
paths = create_app("postgresql://build-check.invalid/none").openapi()["paths"]
print(f"build ok: neon.ts type-checks, Python compiles, {len(paths)} REST paths plus /mcp")
PY
