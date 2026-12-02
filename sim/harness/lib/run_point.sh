#!/usr/bin/env bash
# Shared "substitute deck template, run ngspice, check the log for fatal
# lines" driver for the standalone bash deck drivers:
#
#   sim/soft-start/testbench/run.sh
#   sim/op-point-sanity/testbench/run.sh
#   sim/devchar/lib/devchar.sh   (dc_run(); see below)
#
# (current-limit's and enable-shutdown's bash drivers were removed in #595;
# those benches run through their klt_run.py.) The standalone testbenches
# (deliberately standalone rather than
# sim/harness/ fragments -- see their own headers) each drove an
# independent copy of the same substitute/run/fatal-check body. This file
# is the single implementation: it took the shape of sim/devchar/lib/
# devchar.sh's dc_run() (#193) and generalized it with an explicit deck/log
# path pair instead of dc_run's build-dir/tag convention, since the PVT
# sweep testbenches already compute a per-point `corner_id` used for both
# the deck/log filenames and the fan-out's stdout line, and that computation
# (which varies per script -- soft-start folds a cap/ESR/Rload triple into
# it) is left to each caller. dc_run() kept its own copy of the body until
# #966 and now delegates here too: it passes its deck path as the corner_id
# (so the FATAL diagnostics name its own artifacts) and discards the stdout
# echo, leaving exactly one shell implementation of the run/check body.
#
# Usage from a testbench's run.sh:
#
#   source "$REPO_ROOT/sim/harness/lib/run_point.sh"
#   harness_run_point <template> <corner_id> <deck> <log> [KEY=VALUE ...]
#
# Expands a standalone @MODEL_PREAMBLE@ line from the harness fragment,
# then substitutes @KEY@ -> VALUE for each KEY=VALUE pair (in the order given)
# into <template>, writes the result to <deck>, and runs `ngspice -b` on
# it with output captured to <log>. The log is then checked against
# $FATAL_LOG_PATTERN, which the caller must have exported (single source
# of truth: sim/harness/runner.py's FATAL_LOG_PATTERN, issue #157), and
# against issue #310's pseudo-transient-op ladder-exhaustion gate (below).
#
# On success: echoes <corner_id> to stdout and returns 0.
# On failure: prints a "FATAL: ..." message plus context to stderr and
# returns 1 -- never `exit`, since callers run this function inside an
# `xargs -P "$JOBS"` fan-out where a hard exit would only kill one worker.

# This file's own location gives every caller's repo root for free, so the
# ladder-exhaustion check below (issue #317) needs no cooperation from the
# sourcing script -- unlike FATAL_LOG_PATTERN, which each caller pulls from
# sim/harness/runner.py (via sim/harness/lib/pdk_discover.sh, or devchar's
# dc_init()) and exports itself. Exported (a plain env
# var, not a function) because harness_run_point() runs inside callers'
# `xargs -P "$JOBS" -I{} bash -c 'run_point $0'` fan-out -- a fresh bash
# process per point -- and only exported state crosses that boundary; a
# module-scoped variable set once at source time would be invisible there
# (proven the hard way: BASH_SOURCE inside a function reconstructed via
# `export -f` in a child shell resolves to the literal string
# "environment", not this file's path, so recomputing the repo root lazily
# inside the function on every call is not an option either).
_RUN_POINT_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_RUN_POINT_REPO_ROOT="$(cd "$_RUN_POINT_LIB_DIR/../../.." && pwd)"
export _RUN_POINT_REPO_ROOT

# Use the same base ID as the Python sweep and rollup, including in xargs workers.
harness_format_corner_id() {
  python3 - "$_RUN_POINT_REPO_ROOT" "$@" <<'PYEOF'
import sys

repo_root, corner, temp, vin = sys.argv[1:]
sys.path.insert(0, repo_root + "/sim")
from harness.corners import format_corner_id

print(format_corner_id(corner, float(temp), float(vin)))
PYEOF
}
export -f harness_format_corner_id

# Fails <deck>/<log> against issue #310's DC-continuation-ladder-exhaustion
# gate, exactly as sim/harness/runner.py's run_point()/run_ngspice_deck() do
# for the harness-driven benches. Ngspice's last-resort rung -- the
# pseudo-transient "op" -- exits 0 and prints every requested measurement,
# but those values are a snapshot of an unsettled synthetic transient, not a
# converged DC operating point (see runner.py's _LADDER_EXHAUSTION_RE
# docstring for the committed-evidence citation). The gate is
# analysis-kind-gated: a deck that itself declares a `.tran` analysis is
# exempt, because its initial-time-point solve walks the same ladder
# legitimately.
#
# Deliberately shells out to sim/harness/runner.py's own
# _runs_transient_analysis()/_ladder_exhaustion_lines() rather than porting
# their regexes to bash ERE -- issue #317 exists precisely because this
# driver and runner.py had started as two independent implementations of the
# same "grep the log for fatal phrases" idea (FATAL_LOG_PATTERN, issue #157)
# and #310's newer, analysis-kind-gated phrases were never propagated here.
# Calling the Python functions directly makes drift structurally impossible
# instead of merely undesirable.
#
# Prints the matched offender line(s) to stdout and returns 1 when the
# ladder was exhausted on a non-`.tran` deck; returns 0 (no output)
# otherwise.
_harness_ladder_exhaustion_check() {
  local deck="$1" log="$2"
  python3 - "$_RUN_POINT_REPO_ROOT" "$deck" "$log" <<'PYEOF'
import sys

sys.path.insert(0, sys.argv[1] + "/sim")
from harness.runner import _ladder_exhaustion_lines, _runs_transient_analysis

deck_text = open(sys.argv[2]).read()
if _runs_transient_analysis(deck_text):
    sys.exit(0)

log_text = open(sys.argv[3]).read()
exhausted = _ladder_exhaustion_lines(log_text)
if not exhausted:
    sys.exit(0)
for line in exhausted:
    print(line)
sys.exit(1)
PYEOF
}
# Self-exporting (rather than requiring every caller's own `export -f
# harness_run_point ...` line to also list this helper) so the xargs
# fan-out above always has it, regardless of which testbench's run.sh
# sources this file.
export -f _harness_ladder_exhaustion_check

harness_run_point() {
  local tmpl="$1" corner_id="$2" deck="$3" log="$4"
  shift 4

  local args=()
  local kv key val
  for kv in "$@"; do
    key="${kv%%=*}"
    val="${kv#*=}"
    args+=("-e" "s|@${key}@|${val}|g")
  done
  local preamble="$_RUN_POINT_REPO_ROOT/sim/harness/model_preamble.spice.in"
  # sed's r command silently skips unreadable files. A marked deck must
  # never reach ngspice without its models and DR-0025 pin.
  if [[ ! -r "$preamble" ]] && grep -Fxq '@MODEL_PREAMBLE@' "$tmpl"; then
    echo "FATAL: cannot read model preamble $preamble" >&2
    return 1
  fi
  (
    set -o pipefail
    sed -e "/^@MODEL_PREAMBLE@$/r $preamble" -e '/^@MODEL_PREAMBLE@$/d' "$tmpl" |
      sed -e '' "${args[@]}" > "$deck"
  ) || return 1

  if ! ngspice -b "$deck" > "$log" 2>&1; then
    echo "FATAL: ngspice failed on $corner_id (see $log)" >&2
    tail -40 "$log" >&2
    return 1
  fi
  if grep -qE "$FATAL_LOG_PATTERN" "$log"; then
    echo "FATAL: ngspice reported an error on $corner_id (see $log)" >&2
    grep -nE "$FATAL_LOG_PATTERN" "$log" >&2
    return 1
  fi
  local ladder_offenders
  if ! ladder_offenders="$(_harness_ladder_exhaustion_check "$deck" "$log")"; then
    echo "FATAL: ngspice exhausted its DC continuation ladder on $corner_id and fell back to the pseudo-transient op; the reported operating point is an unsettled transient snapshot, not a converged DC solution (see $log)" >&2
    printf '%s\n' "$ladder_offenders" >&2
    return 1
  fi
  echo "$corner_id"
}
