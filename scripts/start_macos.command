#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
export PYTHONUTF8=1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [ ! -x .venv/bin/dianjiang ] || ! .venv/bin/python -c "import ruamel.yaml" >/dev/null 2>&1; then
  if command -v uv >/dev/null; then
    if [ ! -x .venv/bin/python ]; then uv venv --python 3.11; fi
    uv pip install --python .venv/bin/python -e .
  else
    if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
    .venv/bin/python -m pip install -e .
  fi
fi
exec .venv/bin/dianjiang
