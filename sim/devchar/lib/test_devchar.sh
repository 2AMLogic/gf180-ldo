#!/usr/bin/env bash
# Regression tests for devchar.sh's dc_run(): the deck-template substitution,
# `ngspice -b`, FATAL_LOG_PATTERN check, DC-continuation-ladder-exhaustion
# gate (issue #310's pseudo-transient `op` rung check, propagated to this
# driver by issue #317) and DC_KEEP cleanup, exercised end-to-end through
# dc_run() itself -- which delegates that run/check body to
# sim/harness/lib/run_point.sh's harness_run_point() (#966; the same gate
# sim/harness/lib/test_run_point.sh covers for that function directly).
#
#   sim/devchar/lib/test_devchar.sh
#
# No PDK / real ngspice needed: dc_init() hard-fails without a real gf180mcu
# PDK install and a real `ngspice` on PATH (by design -- devchar's own decks
# need the real device models, unlike the PVT-sweep benches), which this
# repo's CI deliberately does not provision (see .github/workflows/ci.yml's
# "Explicitly excluded from CI" note). So this test skips dc_init(), sets
# the module variables it would have set (DC_BUILD, DC_MODELS and the
# exported FATAL_LOG_PATTERN harness_run_point() greps every log with)
# directly after sourcing devchar.sh, and puts a stub `ngspice` on PATH
# (same shape as sim/harness/lib/test_run_point.sh) that ignores the deck
# and emits whatever $FAKE_NGSPICE_LOG holds.
#
# Deliberately does NOT hand-port the ladder-exhaustion / transient-analysis
# regexes to bash: the stub logs below are checked by the real
# sim/harness/runner.py _ladder_exhaustion_lines() /
# _runs_transient_analysis() through harness_run_point(), so this test
# exercises the single source of truth, not a copy of it.
#
# dc_run() reports failure with `exit 1`, not `return 1` (it is a deck
# driver, not an xargs worker), so every call below runs in a subshell.

set -uo pipefail   # deliberately NOT -e: several cases assert a non-zero
                    # exit from dc_run().

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HERE/../../.." && pwd)"

WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

FAILURES=0
ok() { echo "ok - $1"; }
not_ok() { echo "not ok - $1"; FAILURES=$((FAILURES + 1)); }

# --- stub ngspice: ignore the deck, emit whatever $FAKE_NGSPICE_LOG holds --
mkdir -p "$WORK/bin"
cat > "$WORK/bin/ngspice" <<'STUB'
#!/usr/bin/env bash
cat "$FAKE_NGSPICE_LOG"
exit 0
STUB
chmod +x "$WORK/bin/ngspice"
export PATH="$WORK/bin:$PATH"

# NOTE on FAKE_NGSPICE_LOG: the stub `ngspice` is an external executable, so
# it only inherits *exported* state -- a plain shell-local assignment would
# be invisible to it. dc_run() has to run in a subshell (it `exit`s on
# failure) and a prefix assignment cannot precede `(`, so each case exports
# the variable inside its own subshell, which scopes it to that one call.

# shellcheck source=./devchar.sh
source "$HERE/devchar.sh"
# devchar.sh's own module-scope `set -euo pipefail` runs in THIS shell (a
# `source`, not a subshell) and turning `-o pipefail`/`-u` back on does not
# clear `-e` -- it has to be turned off explicitly, or every assertion
# below that expects a non-zero exit aborts this script on the first one.
set +e
set -uo pipefail

# What dc_init() would have set, minus its PDK/ngspice hard checks: a scratch
# build dir for dc_run()'s generated decks/logs, a stand-in models dir for
# @MODELS@, and the FATAL_LOG_PATTERN harness_run_point() greps every log
# with (pulled the same way dc_init() does -- single source of truth is
# sim/harness/runner.py, issue #157). DC_BUILD/DC_MODELS must be set AFTER
# the source (devchar.sh resets them to "" at module scope); FATAL_LOG_PATTERN
# is set here because the skipped dc_init() is what would normally export it.
DC_BUILD="$WORK/build"
DC_MODELS="$WORK/fake_models"
FATAL_LOG_PATTERN="$(python3 - "$REPO_ROOT" <<'PYEOF'
import sys

sys.path.insert(0, sys.argv[1] + "/sim")
from harness.runner import FATAL_LOG_PATTERN

print(FATAL_LOG_PATTERN)
PYEOF
)"
export FATAL_LOG_PATTERN
mkdir -p "$DC_BUILD"

# --- fixture deck templates ----------------------------------------------

# Token classes every dc_run() deck gets: the always-substituted @MODELS@ /
# @OUT@, plus the caller's own KEY=VALUE tokens (here CORNER / TEMP, as in
# sim/devchar/fets/run.sh). Shapes follow sim/devchar/fets/vth.sp.in.
cat > "$WORK/op_only.sp.in" <<'EOF'
* op-only DC-solve deck template (fixture)
.include @MODELS@/design.ngspice
.lib @MODELS@/sm141064.ngspice @CORNER@
.options temp=@TEMP@
vd d 0 dc 0.05
vg g 0 dc 0
x1 d g 0 0 nfet_03v3 w=10u l=0.28u
.control
dc vg 0 3.5 0.5
echo "nfet_03v3,@CORNER@,@TEMP@,10,0.28u,0" >> @OUT@
quit
.endc
.end
EOF

# No real devchar deck declares a .tran analysis today; the analysis-kind
# exemption must still hold for one.
cat > "$WORK/tran.sp.in" <<'EOF'
* .tran deck template (fixture)
.include @MODELS@/design.ngspice
.lib @MODELS@/sm141064.ngspice @CORNER@
.options temp=@TEMP@
vd d 0 dc 0.05
vg g 0 dc 0
x1 d g 0 0 nfet_03v3 w=10u l=0.28u
.control
tran 1u 9m
echo "row,@CORNER@,@TEMP@" >> @OUT@
quit
.endc
.end
EOF

# dc_run() names its artifacts <DC_BUILD>/<template basename>_<value> per
# KEY=VALUE pair, in the order given: op_only.sp.in + CORNER=ff TEMP=27.
OP_DECK="$DC_BUILD/op_only_ff_27.sp"
OP_LOG="$DC_BUILD/op_only_ff_27.log"
TRAN_DECK="$DC_BUILD/tran_ff_27.sp"
TRAN_LOG="$DC_BUILD/tran_ff_27.log"

# --- fixture logs ----------------------------------------------------------

# Shaped like the committed corpus (issue #310's own citation): source
# stepping fails and ngspice falls through to the pseudo-transient rung.
cat > "$WORK/ladder_exhausted.log" <<'EOF'
Note: Starting source stepping
Warning: source stepping failed
Note: Transient op started
Note: Transient op finished successfully
vth = -1.2345
EOF

# Converged on the first-guess Newton pass: no fatal phrase, no ladder phrase.
cat > "$WORK/clean.log" <<'EOF'
vth = -0.6789
EOF

# Matches FATAL_LOG_PATTERN's "no such vector" phrase (sim/harness/runner.py)
# on its second line, while ngspice still exits 0 -- which is exactly why
# the log is grepped rather than trusted.
cat > "$WORK/fatal.log" <<'EOF'
* (stub ngspice) running deck
Error: no such vector v(a)
EOF

# --- T1: op-only deck + ladder-exhausted log -> FAILS ---------------------
# A failed deck keeps its deck/log on disk for inspection regardless of
# DC_KEEP (the cleanup below is success-only), and the diagnostic names
# both artifacts -- the deck path doubles as harness_run_point()'s corner
# id -- plus the offending log line.
out="$(
  (
    export FAKE_NGSPICE_LOG="$WORK/ladder_exhausted.log"
    unset DC_KEEP
    dc_run "$WORK/op_only.sp.in" "$WORK/out.csv" "CORNER=ff" "TEMP=27"
  ) 2>"$WORK/t1.err"
)"
rc=$?
if [ "$rc" -ne 0 ] && [ -z "$out" ] \
  && grep -q "exhausted its DC continuation ladder on $OP_DECK" "$WORK/t1.err" \
  && grep -q "(see $OP_LOG)" "$WORK/t1.err" \
  && grep -qi "transient op" "$WORK/t1.err" \
  && [ -f "$OP_DECK" ] && [ -f "$OP_LOG" ]; then
  ok "T1: op-only deck + ladder-exhausted log fails, naming the deck, log and offending line; deck/log kept"
else
  not_ok "T1: op-only deck + ladder-exhausted log fails (rc=$rc, out=$out, stderr: $(cat "$WORK/t1.err"))"
fi

# --- T2: .tran deck + the SAME ladder-exhausted log -> PASSES (exempt) ----
# Also the success path with DC_KEEP unset: nothing on stdout (dc_run()
# discards harness_run_point()'s corner-id echo) and the deck/log are
# removed.
out="$(
  (
    export FAKE_NGSPICE_LOG="$WORK/ladder_exhausted.log"
    unset DC_KEEP
    dc_run "$WORK/tran.sp.in" "$WORK/out.csv" "CORNER=ff" "TEMP=27"
  ) 2>"$WORK/t2.err"
)"
rc=$?
if [ "$rc" -eq 0 ] && [ -z "$out" ] \
  && [ ! -e "$TRAN_DECK" ] && [ ! -e "$TRAN_LOG" ]; then
  ok "T2: .tran deck exempts the same ladder-exhausted log (analysis-kind gate); silent stdout, deck/log removed"
else
  not_ok "T2: .tran deck exempts the same ladder-exhausted log (rc=$rc, out=$out, stderr: $(cat "$WORK/t2.err"))"
fi

# --- T3: op-only deck + a clean (direct-solve) log -> PASSES, substituted --
# DC_KEEP=1 retains the generated deck and log so the substitution of every
# token class can be read back off disk, and the stub's output is what the
# log captured. T1 left its artifacts behind by design; start clean so it is
# T3's own retention that is asserted.
rm -f "$OP_DECK" "$OP_LOG"
out="$(
  (
    export FAKE_NGSPICE_LOG="$WORK/clean.log"
    export DC_KEEP=1
    dc_run "$WORK/op_only.sp.in" "$WORK/out.csv" "CORNER=ff" "TEMP=27"
  ) 2>"$WORK/t3.err"
)"
rc=$?
if [ "$rc" -eq 0 ] && [ -z "$out" ] \
  && grep -qF ".include $DC_MODELS/design.ngspice" "$OP_DECK" \
  && grep -qF ".lib $DC_MODELS/sm141064.ngspice ff" "$OP_DECK" \
  && grep -qF ".options temp=27" "$OP_DECK" \
  && grep -qF ">> $WORK/out.csv" "$OP_DECK" \
  && ! grep -qE '@[A-Z_]+@' "$OP_DECK" \
  && cmp -s "$OP_LOG" "$WORK/clean.log"; then
  ok "T3: op-only deck + a direct-solve log passes; @MODELS@/@OUT@/KEY=VALUE substituted; deck/log kept under DC_KEEP=1"
else
  not_ok "T3: op-only deck + a direct-solve log passes (rc=$rc, out=$out, stderr: $(cat "$WORK/t3.err"))"
fi

# --- T4: op-only deck + a FATAL_LOG_PATTERN match -> FAILS -----------------
# The exported FATAL_LOG_PATTERN is the one dc_run() honours (not a
# devchar-private copy), and the numbered matching line is echoed.
rm -f "$OP_DECK" "$OP_LOG"
out="$(
  (
    export FAKE_NGSPICE_LOG="$WORK/fatal.log"
    unset DC_KEEP
    dc_run "$WORK/op_only.sp.in" "$WORK/out.csv" "CORNER=ff" "TEMP=27"
  ) 2>"$WORK/t4.err"
)"
rc=$?
if [ "$rc" -ne 0 ] && [ -z "$out" ] \
  && grep -q "ngspice reported an error on $OP_DECK (see $OP_LOG)" "$WORK/t4.err" \
  && grep -q "2:Error: no such vector" "$WORK/t4.err" \
  && [ -f "$OP_DECK" ] && [ -f "$OP_LOG" ]; then
  ok "T4: op-only deck + a FATAL_LOG_PATTERN match fails, echoing the numbered offending line; deck/log kept"
else
  not_ok "T4: op-only deck + a FATAL_LOG_PATTERN match fails (rc=$rc, out=$out, stderr: $(cat "$WORK/t4.err"))"
fi

# --- T5/T6: the delegation itself: dc_run() -> harness_run_point() --------
# Pin the call dc_run() makes (#966) by recording it in place of the real
# shared driver: the template, then the deck path twice (as deck *and* as
# the corner id the shared FATAL diagnostics name), the log, @MODELS@/@OUT@
# first and the caller's KEY=VALUE tokens after, in order. The mock never
# reads the template, and its corner-id echo must not reach dc_run()'s
# stdout. This is also the only way to see dc_run()'s `exit 1` on the shared
# driver's `return 1` without manufacturing a second failure kind in the
# stub.
record_delegate() {
  harness_run_point() {
    printf '%s\n' "$@" > "$WORK/t5.args"
    echo "corner-id echo that dc_run() must swallow"
    return "$MOCK_RC"
  }
  dc_run "$WORK/op_only.sp.in" "$WORK/out.csv" "CORNER=ff" "TEMP=27"
}
printf '%s\n' "$WORK/op_only.sp.in" "$OP_DECK" "$OP_DECK" "$OP_LOG" \
  "MODELS=$DC_MODELS" "OUT=$WORK/out.csv" "CORNER=ff" "TEMP=27" > "$WORK/t5.expected"

out="$( (MOCK_RC=0; record_delegate) 2>"$WORK/t5.err")"
rc=$?
if [ "$rc" -eq 0 ] && [ -z "$out" ] && cmp -s "$WORK/t5.expected" "$WORK/t5.args"; then
  ok "T5: dc_run() delegates to harness_run_point(template, deck, deck, log, MODELS=, OUT=, caller tokens) and swallows its stdout echo"
else
  not_ok "T5: dc_run() delegates to harness_run_point() (rc=$rc, out=$out, args: $(cat "$WORK/t5.args" 2>/dev/null))"
fi

out="$( (MOCK_RC=1; record_delegate) 2>"$WORK/t5b.err")"
rc=$?
if [ "$rc" -eq 1 ] && [ -z "$out" ]; then
  ok "T6: dc_run() turns harness_run_point()'s return 1 into exit 1"
else
  not_ok "T6: dc_run() turns harness_run_point()'s return 1 into exit 1 (rc=$rc, out=$out)"
fi

echo
if [ "$FAILURES" -eq 0 ]; then
  echo "PASS: sim/devchar/lib/test_devchar.sh (6/6)"
  exit 0
else
  echo "FAIL: sim/devchar/lib/test_devchar.sh ($FAILURES failing)"
  exit 1
fi
