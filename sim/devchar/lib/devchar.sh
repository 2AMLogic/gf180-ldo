#!/usr/bin/env bash
# Shared driver helpers for the gf180mcu device-characterization decks.
#
# Every deck in sim/devchar is a *template* (`*.sp.in`) containing @TOKENS@ that
# this library substitutes to produce a concrete, runnable ngspice deck in a
# scratch build directory. Keeping deck / corner-loop / results separate is
# deliberate so the decks can later be folded into the shared sim harness (#2)
# without rewriting them.
#
# Usage from a deck directory's run.sh:
#
#   source "$(dirname "$0")/../lib/devchar.sh"
#   dc_init
#   dc_run <template.sp.in> <output.csv> KEY=VALUE ...
#
# Environment:
#   PDK_ROOT  - defaults to $HOME/.ciel
#   PDK       - defaults to gf180mcuD
#   DC_KEEP   - if set, generated decks are left in the build dir for inspection

set -euo pipefail

# dc_run() delegates its substitute / `ngspice -b` / FATAL_LOG_PATTERN /
# ladder-exhaustion body to harness_run_point() -- the single implementation
# every standalone bash driver shares (#966); see run_point.sh's header.
# shellcheck source=../../harness/lib/run_point.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../../harness/lib" && pwd)/run_point.sh"

: "${PDK_ROOT:=$HOME/.ciel}"
: "${PDK:=gf180mcuD}"

DC_MODELS=""
DC_BUILD=""
DC_ROOT=""

dc_init() {
  DC_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  DC_MODELS="$PDK_ROOT/$PDK/libs.tech/ngspice"
  DC_BUILD="$DC_ROOT/.build"

  if [ ! -f "$DC_MODELS/sm141064.ngspice" ]; then
    echo "FATAL: gf180mcu ngspice models not found at $DC_MODELS" >&2
    echo "       set PDK_ROOT (currently '$PDK_ROOT') to the ciel install root" >&2
    exit 1
  fi
  if ! command -v ngspice >/dev/null 2>&1; then
    echo "FATAL: ngspice not on PATH" >&2
    exit 1
  fi
  mkdir -p "$DC_BUILD"

  # Fatal-condition sentinel harness_run_point() greps every deck's log for.
  # The variable name is run_point.sh's contract (it reads $FATAL_LOG_PATTERN,
  # not a devchar-private copy); the value's single source of truth is
  # sim/harness/runner.py's FATAL_LOG_PATTERN (issue #157).
  FATAL_LOG_PATTERN="$(python3 - "$DC_ROOT" <<'EOF'
import sys
sys.path.insert(0, sys.argv[1] + "/..")
from harness.runner import FATAL_LOG_PATTERN
print(FATAL_LOG_PATTERN)
EOF
)"
  export FATAL_LOG_PATTERN
}

# dc_csv_header <outfile> <header-line>
# Truncates the CSV and writes the header. Provenance lives in the sibling
# README / conclusions, not in the CSV, so the files stay machine-readable.
dc_csv_header() {
  local out="$1"; shift
  mkdir -p "$(dirname "$out")"
  printf '%s\n' "$1" > "$out"
}

# dc_run <template> <outfile> KEY=VALUE ...
# Substitutes @KEY@ -> VALUE (plus the always-available @MODELS@ / @OUT@) and
# runs ngspice in batch mode. The deck itself appends rows to @OUT@.
#
# The substitute / `ngspice -b` / FATAL_LOG_PATTERN / ladder-exhaustion body
# is harness_run_point()'s (#966). The deck path doubles as the corner id so
# the shared "FATAL: ... on <deck> (see <log>)" diagnostics name this
# driver's own artifacts; its success echo of that id (the PVT-sweep fan-out's
# progress line) is discarded, since dc_run() has always been silent on
# stdout; and its `return 1` becomes the `exit 1` dc_run()'s callers expect
# (a deck driver, not an xargs worker). FATAL diagnostics go to stderr.
dc_run() {
  local tmpl="$1"; shift
  local out="$1"; shift

  local tag
  tag="$(basename "$tmpl" .sp.in)"
  local kv val
  for kv in "$@"; do
    val="${kv#*=}"
    tag="${tag}_${val}"
  done
  tag="$(printf '%s' "$tag" | tr -c 'A-Za-z0-9._-' '_')"

  local deck="$DC_BUILD/${tag}.sp"
  local log="$DC_BUILD/${tag}.log"
  if ! harness_run_point "$tmpl" "$deck" "$deck" "$log" \
    "MODELS=$DC_MODELS" "OUT=$out" "$@" >/dev/null; then
    exit 1
  fi

  if [ -z "${DC_KEEP:-}" ]; then
    rm -f "$deck" "$log"
  fi
}

# Corner / PVT matrices shared by every deck (issue #4 acceptance criteria).
DC_FET_CORNERS=(typical ff ss fs sf)
DC_RES_CORNERS=(res_typical res_ff res_ss)
DC_MIM_CORNERS=(mimcap_typical mimcap_ff mimcap_ss)
DC_MOSCAP_CORNERS=(moscap_typical moscap_ff moscap_ss)
DC_TEMPS=(-40 27 125)
DC_VINS=(2.97 3.30 3.63)
# The binding dropout test point is Vin = Vout + dropout, not Vin_min: at the
# 300 mV / 1.8 V operating point the pass device only has 2.10 V of Vsg, well
# below the 2.97 V supply floor (spec/architecture-survey.md section 3.1).
DC_VINS_DROPOUT=(2.10)
# Mid-voltage (5 V input stretch, see #7) supply set
DC_VINS_MV=(4.50 5.00 5.50)
