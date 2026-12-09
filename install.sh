#!/usr/bin/env bash
# Set up agent-ops-toolkit in a virtual environment inside this folder, run the demo, print next steps.
#
#   ./install.sh                 (or: bash install.sh)
#
# What it does:  creates ./.venv, installs this package into it, runs demo/run_demo.py.
# Network:       pip only (it fetches the build tool, setuptools, from PyPI). Nothing else.
# Rights:        no sudo, no admin. Files this script creates: .venv, an editable-install marker
#                (*.egg-info) and a temporary .tmp-demo folder, all inside this folder; .tmp-demo is
#                removed afterwards. TMPDIR is pointed at .tmp-demo before the virtual environment and
#                pip run, so their temporary files go there and not to the system temp folder. pip's
#                cache is switched off so nothing lands in your home directory. If creating the
#                environment or installing into it fails, the .venv this run made is removed. An
#                existing .venv folder with no bin/python in it (for example one made on Windows in a
#                shared folder) is deleted and rebuilt.
set -euo pipefail
cd "$(dirname "$0")"
HERE="$PWD"

PY=""
for cand in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY="$cand"; break
  fi
done
if [ -z "$PY" ]; then
  echo "ERROR: Python 3.10 or newer was not found on PATH. Install it, then run this again." >&2
  exit 1
fi
echo "Using $("$PY" --version) at $(command -v "$PY")"

mkdir -p "$HERE/.tmp-demo"
export TMPDIR="$HERE/.tmp-demo"
CREATED_VENV=0
cleanup() {
  status=$?
  rm -rf "$HERE/.tmp-demo"
  if [ "$status" -ne 0 ] && [ "$CREATED_VENV" = 1 ]; then
    echo "Setup failed; removing the .venv this run created" >&2
    rm -rf "$HERE/.venv"
  fi
}
trap cleanup EXIT

if [ ! -x .venv/bin/python ]; then
  echo "Creating virtual environment in $HERE/.venv"
  rm -rf .venv   # a leftover from an earlier failed run has no python in it
  CREATED_VENV=1
  "$PY" -m venv .venv
fi
VPY="$HERE/.venv/bin/python"

export PIP_DISABLE_PIP_VERSION_CHECK=1
export PIP_NO_CACHE_DIR=1   # also reaches the pip that pip starts to fetch the build tool
echo "Installing the package (pip only; this is the only network use)"
"$VPY" -m pip install --no-cache-dir --quiet --editable .
CREATED_VENV=0   # set up; a later failure (the demo) keeps the environment

echo "Running the demo (temporary files in $HERE/.tmp-demo, removed afterwards)"
"$VPY" -B demo/run_demo.py

cat <<NEXT

Done. Next steps:
  1. Read the last line above: "0 unexpected" means every refusal the demo expects did happen.
  2. See an approval gate end to end:   .venv/bin/python examples/gateway_demo.py
  3. A worked example for a small accounting practice:   .venv/bin/python examples/practice_desk_demo.py
  4. Read THREAT_MODEL.md section 2 (what you must do for the guarantees to hold) before connecting a real mailbox.
To remove everything this script created: delete the .venv folder and any *.egg-info folder here.
NEXT
