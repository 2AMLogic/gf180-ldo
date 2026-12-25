"""Deck composition and ngspice execution for one PVT point."""

from __future__ import annotations

import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import deck as deck_mod
from .corners import PvtPoint
from .ngspice_provenance import (
    DRIFTING_HOMEBREW_FORMULA as DRIFTING_HOMEBREW_FORMULA,
    NGSPICE_FLOOR_TOKEN as NGSPICE_FLOOR_TOKEN,
    NGSPICE_MIN_MAJOR as NGSPICE_MIN_MAJOR,
    NGSPICE_ROOT_ENV as NGSPICE_ROOT_ENV,
    NGSPICE as NGSPICE,
    PINNED_HOMEBREW_FORMULA as PINNED_HOMEBREW_FORMULA,
    NgspiceIdentityMismatch as NgspiceIdentityMismatch,
    NgspiceMissing as NgspiceMissing,
    NgspiceRoot as NgspiceRoot,
    below_ngspice_floor as below_ngspice_floor,
    expected_ngspice_root as expected_ngspice_root,
    homebrew_prefix as homebrew_prefix,
    meets_ngspice_floor as meets_ngspice_floor,
    ngspice_binary_sha256 as ngspice_binary_sha256,
    ngspice_major_int as ngspice_major_int,
    ngspice_major_version as ngspice_major_version,
    ngspice_version as ngspice_version,
    ngspice_version_at as ngspice_version_at,
    sha256_of as sha256_of,
    verify_ngspice_provenance as verify_ngspice_provenance,
)
from .paths import display_path
from .pdk import Pdk
from .pvt_log import parse_meas_lines
from .testbench import Testbench

DEFAULT_TIMEOUT_S = 300

# Model-bin selection, pinned in the deck (issue #214, DR-0025).
#
# gf180mcu's `pfet_03v3`/`nfet_03v3` cards are binned on (L, W) and the widest
# declared bin stops at `wmax = 100.001 um`. `design/netlist/ldo_core.spice`'s
# pass device is `W=2800u nf=40` -- 40 fingers of 70 um each (it was 40 of
# 50 um before issue #294 / DR-0034 widened it) -- so it lands in a declared
# bin (`pfet_03v3.12`) only if bin selection divides W by NF.
#
# Whether ngspice does that is neither a netlist nor a PDK property: it is
# ngspice's own `wnflag`, which is 1 only under HSPICE/Spectre compatibility
# and 0 otherwise. At `wnflag=0` the deck does not even parse -- every
# instantiation of the pass device dies with "could not find a valid
# modelname" (one of FATAL_LOG_PATTERNS below). ngspice never clamps or
# extrapolates to a neighbouring bin; measured, the only two outcomes are
# "the declared bin" and "hard parse error".
#
# Before this pin, which of those two a run got was a property of whichever
# host's `~/.spiceinit`/`spinit` happened to be in play, and no record
# captured it. Pinning it in the deck makes bin selection a property of this
# repo's decks. It is provably not a thumb on the scale: on a host that
# already had `wnflag=1`, adding the card changes nothing (the setting is
# what every successful run in `sim/` was already taken under -- DR-0025's
# Evidence section reproduces a committed record field-for-field to show it).
MODEL_BINNING_OPTION = "wnflag=1"
MODEL_BINNING_KEY = MODEL_BINNING_OPTION.split("=", 1)[0]


def _option_key(option: str) -> str:
    """The key half of an ``.options`` card body (``reltol=1e-5`` -> ``reltol``)."""
    return option.split("=", 1)[0].strip().lower()

_ERROR_RE = re.compile(r"^\s*(?:Error|ERROR|Fatal|fatal error|doAnalyses:)", re.MULTILINE)

# Phrases ngspice writes to stdout/stderr for a fatal condition (bad model
# lookup, singular Jacobian, non-convergence, ...) while still exiting 0 --
# every testbench's pass/fail gate has to grep for these on top of the exit
# code. Single source of truth for that gate (issue #157): before this, six
# call sites across five files each carried their own copy of this
# alternation and had drifted into four mutually-inconsistent variants (one
# file's own pass/fail check and its own diagnostic dump even disagreed with
# each other).
#
# This tuple is the union of the seven copies' *unconditionally-safe*
# phrases, deliberately dropping the eighth ("failed"/"failed!"/"failed$",
# present in 2 of the 6 bash copies) that #157 proposed adding: ngspice's own
# "Warning: Dynamic gmin stepping failed" -- a routine, non-fatal fallback
# notice, not an error -- ends every line it appears on, so a bare/anchored
# "failed" phrase matches it too. That is not hypothetical: it appears in
# already-recorded, already-passing evidence under
# sim/current-limit/corners/ (>100 occurrences across 3 record-ids as of this
# commit) and, even more directly, `sim/loop-stability/testbench/sweep.py`'s
# own docstring documents "a failed `meas` (no such crossing in band)" as an
# *expected*, non-fatal outcome for that testbench -- exactly the string a
# "failed" phrase would also catch. Including it here would have turned this
# consolidation into a regression (spurious fatal failures on already-passing
# corners) instead of a pure cleanup. None of the six call sites' own decks
# use a ngspice `.meas` whose failure is the *only* fatal signal (the four
# DC-sweep testbenches use `print`, not `.meas`, at all), so dropping it
# loses no real detection coverage anywhere it is actually exercised.
FATAL_LOG_PATTERNS: tuple[str, ...] = (
    "could not find a valid modelname",
    "Simulation interrupted",
    "singular matrix",
    "no convergence",
    "iteration limit reached",
    "fatal error",
    "no such vector",
)

# `|`-joined alternation string, ready for `grep -E` (bash call sites, via
# the same python-heredoc-`eval` pattern used for corner_sections() /
# ngspice_version()).
FATAL_LOG_PATTERN = "|".join(FATAL_LOG_PATTERNS)

# Case-insensitive: ngspice's own capitalization of these phrases is not
# consistent, and case-insensitivity only widens the match, never narrows
# it relative to any prior case-sensitive bash copy. Direct-import Python
# call sites (e.g. sim/loop-stability/testbench/sweep.py and
# sim/soft-start-loop-gain/testbench/sweep.py) go through
# `run_ngspice_deck()` below, which wraps `FATAL_LOG_RE.search()` alongside
# the other two run+validate checks (issue #209).
FATAL_LOG_RE = re.compile(FATAL_LOG_PATTERN, re.IGNORECASE)

# A `.let`/`v(...)` scalar assignment whose RHS references a vector that
# does not exist in the netlist (issue #242). ngspice does not hard-error
# on this: it exits 0 and prints, per sweep point,
#
#   Error: RHS "v(xdut.xsoftstart.gmsum)" invalid
#   Error: &gmsum_dc: no such variable.
#
# The obvious fix -- adding the bare substring "no such variable" to
# FATAL_LOG_PATTERNS above -- was tried and rejected: ngspice reuses that
# exact wording for a second, unrelated, *expected* non-fatal outcome. A
# `.meas ... find/when` that has no crossing in the swept band (documented
# in sim/loop-stability/testbench/tb_loop_stability.spice.in's own
# "margins" comment, e.g. `f0r`/`f180`/`gmx` when the phase never reaches
# -180 deg) leaves its `.meas`-defined scalar unset, which ngspice reports
# with the identical "Error: &<name>: no such variable." line. That case
# is not distinguished from the #242 bug by the bare phrase, and adding it
# to FATAL_LOG_PATTERNS turned >1,300 already-passing, already-recorded
# sweep corners under sim/loop-stability/corners/ and
# sim/soft-start-loop-gain/corners/ into false-positive fatal failures
# (measured against origin/main @ 53cca70, 2026-09-16 curation pass).
#
# The two cases ARE distinguishable one line earlier: the #242 bug's RHS is
# itself a raw `v(...)` vector reference (`RHS "v(...)" invalid`), while the
# benign `.meas`-crossing case's `RHS` is either an arithmetic expression
# (e.g. `f0*1.05`) or absent entirely. A corpus grep for
# `RHS "v(...)" invalid` across every committed corner log under
# `sim/*/corners/**/*.log` (same date/commit as above) found zero hits, so
# this narrower pattern is checked independently of FATAL_LOG_RE/
# FATAL_LOG_PATTERNS rather than folded into that tuple's flat
# substring-list contract.
_UNDEFINED_VECTOR_LET_RE = re.compile(
    r'RHS\s+"v\([^"]*\)"\s+invalid', re.IGNORECASE
)

# The DC continuation ladder's last resort (issue #310): every rung above it
# failed ("Warning: source stepping failed") and ngspice "solved" the
# operating point with a pseudo-transient run ("Note: Transient op started"
# / "Note: Transient op finished successfully"). ngspice exits 0 and prints
# every requested measurement, but the values it reports are a snapshot of
# the synthetic transient's internal state, not a converged DC solution --
# committed evidence shows the mode directly:
# sim/quiescent-current/corners/20260915-234352-077e15b/ss_-40c_2.97v.log
# reports `iq_en_ua = -137.99`, a *negative* no-load supply current, i.e.
# capacitor displacement current, which no DC operating point has.
#
# Like _UNDEFINED_VECTOR_LET_RE above (and unlike FATAL_LOG_PATTERNS), this
# is deliberately NOT folded into the flat fatal tuple: the same phrases are
# routine in a `.tran` bench's log, where ngspice's initial-time-point
# solve walks the same ladder and a pseudo-transient initial condition does
# not invalidate the transient that follows. The gate is analysis-kind
# gated -- it applies only to a deck whose analyses declare no `.tran` --
# which is why it lives as a separate pattern checked via
# _ladder_exhaustion_lines()/_runs_transient_analysis() rather than as a
# FATAL_LOG_PATTERNS entry (the same structural reason _UNDEFINED_VECTOR_LET_RE
# stays out of that tuple).
_LADDER_EXHAUSTION_RE = re.compile(
    r"transient op|source stepping failed", re.IGNORECASE
)

# An analysis statement that runs a transient sweep, in either spelling a
# deck uses: a `.tran` card (`.tran 20n 400u`) or a control-block `tran`
# line (`tran 1u 9m`, indented or not). Measurement lines never match:
# `.meas tran ...` / `meas tran ...` begin with the `meas` keyword, so
# requiring `tran` at the statement start (optionally after `.` and
# whitespace) keeps those out.
_TRANSIENT_ANALYSIS_RE = re.compile(r"(?im)^\s*\.?\s*tran\s")


# ---------------------------------------------------------------------------
# DC continuation-ladder attribution (issue #301)
# ---------------------------------------------------------------------------
#
# ngspice does not solve a DC operating point with one algorithm. It walks a
# *continuation ladder*, dropping to the next rung only when the previous one
# fails to converge:
#
#   0. the first-guess Newton solve (no continuation at all)
#   1. dynamic gmin stepping
#   2. true gmin stepping
#   3. source stepping
#   4. a last-resort pseudo-transient ("transient op")
#
# Which rung a corner lands on is a property of the *numerical* path, not of
# the circuit. Issue #301 measured a 2x2 (two DUT netlists x seeded/unseeded
# deck, one host, one ngspice, one PDK) in which `sim/quiescent-current`'s
# PASS/FAIL verdict flipped between two builds that are electrically
# identical on this bench to six significant figures -- DR-0033's poly
# resistor flavour swap moved which rung the one marginal corner caught on,
# and nothing in the evidence recorded that it had moved. A seed tuned
# against yesterday's rung is not evidence; a record of which rung each
# corner used is.
#
# So: classify every corner's DC solve by the deepest rung it reached and
# carry that into the record. This asserts nothing and changes no deck -- it
# only makes "the rung moved" attributable instead of silent, the same way
# #182's ngspice binary sha256 made a silent toolchain swap attributable.
#
# The phrases below are ngspice's own, verbatim, as they appear in the
# already-committed corner logs under `sim/*/corners/` (ngspice-46, the
# pinned toolchain). Matching is case-insensitive and substring-based, NOT
# line-anchored, because ngspice writes these notes to stderr while the
# analysis writes to stdout: the two interleave mid-line, and the corpus
# contains real lines like
# `" Reference value :  0.00000e+00Note: Starting dynamic gmin stepping"`.
#: Ladder rungs in the order ngspice descends them, each with the success
#: phrase it prints when that rung is the one that solved the point.
CONTINUATION_LADDER: tuple[tuple[str, str], ...] = (
    ("dynamic-gmin", "Dynamic gmin stepping completed"),
    ("true-gmin", "True gmin stepping completed"),
    ("source-stepping", "Source stepping completed"),
    ("pseudo-transient", "Transient op finished successfully"),
)

#: ngspice always enters the ladder at rung 1, so counting this phrase
#: counts how many DC solves in a log needed continuation at all. (A `dc`
#: sweep runs one solve per swept point, so a single log can hold many.)
LADDER_ENTRY_PHRASE = "Starting dynamic gmin stepping"

#: Rung name for a solve that converged on the first-guess Newton pass --
#: ngspice prints *nothing* in that case, so it is identified by the absence
#: of any ladder phrase rather than by a phrase of its own.
RUNG_DIRECT = "direct"

#: The ladder was entered but no rung reported success: ngspice found no DC
#: solution. Distinct from ``RUNG_DIRECT`` (never needed the ladder) and from
#: ``RUNG_UNKNOWN`` (never got to look).
RUNG_NO_SOLUTION = "no-dc-solution"

#: No ngspice output to classify (a timeout, or a caller that did not supply
#: any). Deliberately not conflated with ``RUNG_DIRECT``: "converged
#: immediately" and "we never saw the log" must not render the same.
RUNG_UNKNOWN = "unknown"

#: Every rung name this module can emit, deepest last among the real rungs.
RUNG_NAMES: tuple[str, ...] = (
    RUNG_DIRECT,
    *(name for name, _ in CONTINUATION_LADDER),
    RUNG_NO_SOLUTION,
    RUNG_UNKNOWN,
)


@dataclass(frozen=True)
class DcPath:
    """Which continuation-ladder rung(s) a corner's DC solve(s) landed on.

    ``rung`` is the *deepest* rung reached anywhere in the log -- the useful
    single-value summary, because a corner that needs source stepping at one
    swept point is exactly as numerically marginal as one that needs it at
    all of them. ``completions`` keeps the per-rung tally so a `dc` sweep's
    log is not flattened to a single word, and ``ladder_entries`` is how many
    solves needed continuation at all (0 means every solve converged on the
    first Newton pass).

    Nothing here is a pass/fail gate. Issue #310 proposes treating the
    ``pseudo-transient`` rung as fatal; that is a separate, complementary
    change -- this type only reports.
    """

    rung: str
    completions: dict[str, int]
    ladder_entries: int

    def as_dict(self) -> dict:
        return {
            "rung": self.rung,
            "completions": dict(self.completions),
            "ladder_entries": self.ladder_entries,
        }


def classify_dc_path(text: str | None) -> DcPath:
    """Attribute one ngspice log to the DC continuation rung(s) it used.

    ``text`` is the combined stdout+stderr of a single ngspice run -- what
    :func:`run_point` writes to ``corners/<record-id>/<corner-id>.log`` and
    what :func:`run_ngspice_deck` returns. ``None`` (or an empty string)
    yields :data:`RUNG_UNKNOWN` rather than a guess.
    """
    if not text:
        return DcPath(RUNG_UNKNOWN, {}, 0)
    lowered = text.lower()
    completions = {
        name: lowered.count(phrase.lower())
        for name, phrase in CONTINUATION_LADDER
        if lowered.count(phrase.lower())
    }
    entries = lowered.count(LADDER_ENTRY_PHRASE.lower())
    if not entries and not completions:
        return DcPath(RUNG_DIRECT, {}, 0)
    # Deepest rung wins: CONTINUATION_LADDER is in descent order, so the last
    # one with a completion is the one that actually produced the answer.
    rung = RUNG_NO_SOLUTION
    for name, _ in CONTINUATION_LADDER:
        if completions.get(name):
            rung = name
    return DcPath(rung, completions, entries)


def _ladder_exhaustion_lines(text: str) -> list[str]:
    """Lines showing the DC ladder fell to its pseudo-transient rung (#310).

    Returns up to three offender lines -- the same truncation the
    ``FATAL_LOG_RE`` check in :func:`run_ngspice_deck` applies -- for error
    messages and test assertions. Empty means the log shows no
    ladder-exhaustion phrase. Substring-based, not line-anchored, for the
    same reason :func:`classify_dc_path` is: ngspice writes these notes to
    stderr while the analysis writes to stdout, and the two interleave
    mid-line.
    """
    if not text:
        return []
    return [
        ln for ln in text.splitlines() if _LADDER_EXHAUSTION_RE.search(ln)
    ][:3]


def _runs_transient_analysis(*analysis_texts: str) -> bool:
    """Whether any of the given analysis sources declares a `.tran` run.

    :func:`run_point` passes the manifest's ``analyses`` lines;
    :func:`run_ngspice_deck` passes the rendered deck it just ran. Anything
    else -- ``op``, ``dc``, ``ac``, or a deck with no transient statement at
    all -- is a DC-solve bench as far as issue #310's gate is concerned:
    every value such a bench reports is (or linearizes around) an operating
    point, so a pseudo-transient rung poisons it the same way in each case.
    """
    return any(
        _TRANSIENT_ANALYSIS_RE.search(text) for text in analysis_texts if text
    )


def validate_process_output(returncode: int, text: str, log_name: str) -> str | None:
    """Shared exit-status + diagnostic validation (issue #406).

    Returns a human-readable problem description, or ``None`` when the run
    is clean. Checks, in order: nonzero exit, :data:`FATAL_LOG_RE`, and
    :data:`_UNDEFINED_VECTOR_LET_RE`. Used by both :func:`run_ngspice_deck`
    (which raises) and :func:`run_point` (which returns a failed result).
    The sweep-only completion marker and the analysis-gated DC-ladder check
    are deliberately not part of this helper.
    """
    if returncode != 0:
        return f"ngspice exited {returncode} (see {log_name})"
    if FATAL_LOG_RE.search(text):
        bad = [ln for ln in text.splitlines() if FATAL_LOG_RE.search(ln)][:3]
        return f"ngspice reported a fatal condition: {bad} (see {log_name})"
    if _UNDEFINED_VECTOR_LET_RE.search(text):
        bad = [ln for ln in text.splitlines() if _UNDEFINED_VECTOR_LET_RE.search(ln)][:3]
        return (
            f"ngspice's .let/v(...) referenced a vector that does not exist "
            f"in the netlist: {bad} (see {log_name})"
        )
    return None


def run_ngspice_deck(deck: Path, log: Path, workdir: Path) -> str:
    """Run one ngspice deck to completion and validate its output.

    Shared "run one deck, then validate it" wrapper for the sweep
    testbenches (``loop-stability``, ``soft-start-loop-gain``) that drive
    ngspice directly rather than going through :func:`run_point` -- issue
    #209 deduped this out of ``soft-start-loop-gain/testbench/sweep.py``'s
    own ``_ngspice()`` helper and an inlined copy in ``loop-stability``'s
    ``run_point()``, which had drifted to differ only in raise-vs-return
    error handling.

    Writes ngspice's combined stdout+stderr to ``log`` unconditionally (so
    the log is available for diagnosis even on failure), then raises
    :class:`RuntimeError` unless all five checks pass:

    1. ``ngspice`` exited 0.
    2. The output does not match :data:`FATAL_LOG_RE` (a fatal condition
       ngspice can report to stdout/stderr while still exiting 0).
    3. The output does not match :data:`_UNDEFINED_VECTOR_LET_RE` -- a
       ``.let``/``v(...)`` scalar assigned directly from a vector reference
       that does not exist in the netlist (issue #242). ngspice reports
       this as ``Error: RHS "v(...)" invalid`` while still exiting 0, and
       the plain "no such variable" wording it also prints for this case
       is deliberately NOT in :data:`FATAL_LOG_PATTERNS` -- see that
       pattern's own comment for why (it collides with an unrelated,
       expected non-fatal ``.meas`` outcome).
    4. If the deck declares no `.tran` analysis, the output does not match
       :data:`_LADDER_EXHAUSTION_RE` -- ngspice fell through its whole DC
       continuation ladder and reported a pseudo-transient snapshot as the
       operating point (issue #310). Analysis-kind gated for the same
       reason check 3's pattern is kept separate: a `.tran` bench's
       initial-time-point solve walks the same ladder legitimately.
    5. The output contains the ``SWEEP COMPLETE`` marker the caller's own
       deck template prints at the end of a successful run.

    Returns the combined stdout+stderr text on success, for the caller to
    parse further (e.g. for ``ROW ...`` / ``HOV ...`` lines). Callers that
    want a non-raising, tuple-returning contract instead should catch
    ``RuntimeError`` at the call site (as ``loop-stability``'s
    ``run_point()`` does).

    The returned text is also what :func:`classify_dc_path` consumes, so a
    sweep testbench that wants issue #301's DC continuation-rung attribution
    gets it by calling ``classify_dc_path(text)`` on this return value --
    there is nothing bench-specific to port. No sweep driver does that yet;
    :func:`run_point` (the generic corner-grid path, which
    ``quiescent-current`` uses) records it for every corner already.
    """
    deck_text = deck.read_text()
    deck_mod.require_substituted(deck_text, source=str(deck))
    proc = subprocess.run(
        [NGSPICE, "-b", str(deck)],
        capture_output=True,
        text=True,
        cwd=str(workdir),
    )
    text = proc.stdout + proc.stderr
    log.write_text(text)
    problem = validate_process_output(proc.returncode, text, display_path(log))
    if problem:
        raise RuntimeError(problem)
    if not _runs_transient_analysis(deck_text):
        exhausted = _ladder_exhaustion_lines(text)
        if exhausted:
            raise RuntimeError(
                f"ngspice exhausted its DC continuation ladder and fell "
                f"back to the pseudo-transient op ({exhausted}); the "
                f"reported operating point is an unsettled transient "
                f"snapshot, not a converged DC solution (see {display_path(log)})"
            )
    if "SWEEP COMPLETE" not in text:
        raise RuntimeError(f"sweep did not complete (see {display_path(log)})")
    return text


def compose_deck(tb: Testbench, pdk: Pdk, point: PvtPoint) -> str:
    """Build the complete, self-contained ngspice deck for one PVT point."""
    lines: list[str] = [
        f"* {tb.name} @ {point.corner_id} -- GENERATED by sim/harness, do not edit",
        f"* corner={point.corner.name} ({point.corner.description})",
        f"* temp={point.temp_c} C  vdd={point.vdd} V  pdk={pdk.variant}@{pdk.version}",
        "",
        "* ---- PVT parameters -------------------------------------------------",
        f".param vdd_nom={tb.nominal_supply_v!r}",
        f".param vdd_val={point.vdd!r}",
        f".param temp_c={point.temp_c!r}",
    ]
    for key, value in tb.params.items():
        lines.append(f".param {key}={value}")

    lines += [
        "",
        "* ---- gf180mcu models ------------------------------------------------",
        f'.include "{pdk.design_include}"',
    ]
    for section in point.corner.sections:
        lines.append(f'.lib "{pdk.model_lib}" {section}')

    lines += [
        "",
        f".temp {point.temp_c!r}",
    ]
    # Model-bin selection is harness-owned and deliberately NOT
    # manifest-overridable.
    #
    # For two `.options` cards naming the *same* key, ngspice keeps the FIRST
    # occurrence and silently discards every later one -- no warning, no
    # diagnostic. Measured on ngspice-46 (the pinned toolchain), both at the
    # cp-variable level and at the level of the effect that actually matters
    # here:
    #
    #   `.options wnflag=1` then `.options wnflag=0` -> wnflag reads 1;
    #       a `W=2800u nf=40` pfet_03v3 resolves to `pfet_03v3.12` and runs.
    #   `.options wnflag=0` then `.options wnflag=1` -> wnflag reads 0;
    #       the same device dies with "could not find a valid modelname".
    #
    # So card order *is* precedence order, earliest-wins, and the harness pin
    # is emitted first precisely so that it is the authoritative one. (An
    # earlier revision of this comment claimed the opposite -- that a later
    # manifest card would override the pin. That was never true; see
    # `sim/tests/test_ngspice_options_precedence.py`, which pins the real
    # ngspice behaviour so the claim cannot silently rot again.)
    #
    # A manifest `wnflag=` card would therefore be a card that ngspice
    # silently ignores -- the exact "silently wrong" failure mode this pin
    # exists to remove -- so reject it here instead of emitting it. The real
    # escape hatch, per DR-0025's Consequences, is an explicit `set wnflag=0`
    # in a `spinit`/`.spiceinit`: that is read *before* the deck, so it wins
    # by this same earliest-wins rule, and it fails loud (hard parse error)
    # on any deck instantiating the pass device.
    conflicting = sorted({o for o in tb.options if _option_key(o) == MODEL_BINNING_KEY})
    if conflicting:
        raise ValueError(
            f"{tb.directory}: manifest 'options' may not set "
            f"{MODEL_BINNING_KEY!r} (found {', '.join(repr(o) for o in conflicting)}). "
            f"The harness pins '.options {MODEL_BINNING_OPTION}' (issue #214, "
            "DR-0025) and ngspice keeps the FIRST card for a duplicate key, so a "
            "manifest card here would be silently ignored rather than applied. "
            "To run with model binning off, set it where it actually takes "
            "precedence -- `set wnflag=0` in a `.spiceinit` -- and expect the "
            "deck to fail loud."
        )
    lines.append(f".options {MODEL_BINNING_OPTION}")
    for option in tb.options:
        lines.append(f".options {option}")
    if tb.nodeset:
        terms = " ".join(f"v({node})={value}" for node, value in tb.nodeset.items())
        lines.append(f".nodeset {terms}")

    # One harness-owned include block for every design netlist: the manifest's
    # 'dut_netlist' (the designated DUT, first) followed by its 'includes'.
    if tb.design_netlists:
        lines += [
            "",
            "* ---- design cells (manifest 'dut_netlist' + 'includes') --------------",
        ]
        lines += [f'.include "{path}"' for path in tb.design_netlists]

    fragment = tb.fragment_text()
    raw = tb.netlist.read_text()
    # A fragment with sink holes (#637) cannot be `.include`d raw: ngspice would
    # read the literal ``@BLOAD@``. Paste the rendered text instead.
    lines += [
        "",
        "* ---- testbench ------------------------------------------------------",
        *(
            [f"* {tb.netlist}, sink holes filled by harness/load_sink.py", fragment]
            if deck_mod.tokens(raw) or fragment != raw
            else [f'.include "{tb.netlist}"']
        ),
        "",
        "* ---- measurement ----------------------------------------------------",
        ".control",
        "set numdgt=10",
        "set noaskquit",
    ]
    lines += [f"  {analysis}" for analysis in tb.analyses]
    for name, expr in tb.measure.items():
        lines.append(f"  let m_{name} = {expr}")
    for name in tb.measure:
        lines.append(f"  print m_{name}")
    lines += [".endc", ".end", ""]
    return deck_mod.require_substituted(
        "\n".join(lines), source=f"{tb.name} @ {point.corner_id}"
    )


@dataclass
class PointResult:
    point: PvtPoint
    status: str                                   # "ok" | "failed" | "error"
    measurements: dict[str, float] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    seconds: float = 0.0
    deck: str = ""
    log: str = ""
    message: str = ""
    # Which DC continuation rung this corner's op solve landed on (#301).
    # Defaults to "unknown" so a PointResult built by hand (tests, a driver
    # that has no ngspice output) never claims a rung it did not observe.
    dc_path: DcPath = field(
        default_factory=lambda: DcPath(RUNG_UNKNOWN, {}, 0)
    )

    def as_dict(self) -> dict:
        record = self.point.as_dict()
        record.update(
            {
                "status": self.status,
                "measurements": self.measurements,
                "seconds": round(self.seconds, 3),
                "deck": self.deck,
                "log": self.log,
                "dc_path": self.dc_path.as_dict(),
            }
        )
        if self.missing:
            record["missing_measurements"] = self.missing
        if self.message:
            record["message"] = self.message
        return record


def parse_measurements_checked(text: str) -> tuple[dict[str, float], list[str]]:
    """Parse ``m_name = value`` lines; also report names whose value overflowed.

    A numeric token such as ``1e999`` matches the measurement regex but
    ``float()`` turns it into infinity. Such a value is never usable
    evidence, so it is excluded from the returned dict and its name is
    returned in the second element instead (issue #420).
    """
    parsed = parse_meas_lines(text)
    found = {name.removeprefix("m_"): v for name, v in parsed.values.items()}
    nonfinite = [name.removeprefix("m_") for name in parsed.nonfinite]
    return found, nonfinite


def _partial_output(*streams: str | bytes | None) -> str:
    """Join the (possibly bytes/None) partial streams of a killed subprocess."""
    parts = []
    for stream in streams:
        if not stream:
            continue
        if isinstance(stream, bytes):
            stream = stream.decode("utf-8", errors="replace")
        parts.append(stream)
    if not parts:
        return ""
    return "--- partial ngspice output before the kill ---\n" + "\n".join(parts)


def run_point(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    workdir: Path,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    log_dir: Path | None = None,
) -> PointResult:
    """Simulate one PVT point. Never raises for simulation failure.

    One simulation failure is detected here rather than by the caller's
    checks: on a DC-solve bench (no `.tran` analysis), a log showing the
    DC continuation ladder exhausted -- the pseudo-transient `op` fallback
    of issue #310 -- fails the corner outright, because every measurement
    ngspice printed came from an unsettled transient snapshot rather than
    a converged operating point.

    ``workdir`` holds the generated deck (scratch, disposable). ``log_dir``
    -- when given -- is where the raw ngspice output lands as
    ``<corner-id>.log``; that is the ``sim/<slug>/corners/<record-id>/``
    directory from ``sim/README.md``. It defaults to ``workdir`` so a
    throwaway run does not touch the evidence tree.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    log_dir = workdir if log_dir is None else log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    deck_path = workdir / f"{point.corner_id}.spice"
    log_path = log_dir / f"{point.corner_id}.log"
    deck_path.write_text(compose_deck(tb, pdk, point))

    started = time.monotonic()
    try:
        proc = subprocess.run(
            [NGSPICE, "-b", str(deck_path)],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            cwd=workdir,
            check=False,
        )
        output = proc.stdout + "\n" + proc.stderr
        returncode = proc.returncode
    except FileNotFoundError as exc:
        raise NgspiceMissing(str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - started
        # Keep whatever ngspice had printed before it was killed (issue
        # #409): the bare marker alone cannot tell a stuck DC solve from a
        # slow transient. The status stays "error" and nothing is parsed
        # from this text, so a timeout can never read as a measurement.
        log_path.write_text(
            f"TIMEOUT after {timeout_s}s\n" + _partial_output(exc.stdout, exc.stderr)
        )
        return PointResult(
            point=point,
            status="error",
            seconds=elapsed,
            deck=deck_path.name,
            log=log_path.name,
            message=f"ngspice timed out after {timeout_s}s",
        )
    elapsed = time.monotonic() - started
    log_path.write_text(output)

    # #301: attribute this corner's DC solve to a continuation rung before
    # anything else looks at the output, so the attribution is recorded for
    # failing and erroring corners too -- those are precisely the ones whose
    # rung a reader wants to compare against the last run's.
    dc_path = classify_dc_path(output)
    measurements, nonfinite = parse_measurements_checked(output)
    missing = [name for name in tb.measure if name not in measurements]

    # #857: every completed run -- ok or failed -- reports the same
    # provenance (point, parsed measurements, missing names, elapsed time,
    # deck, log, DC-path attribution), so each verdict below returns
    # through this one constructor instead of its own PointResult call.
    # The ok verdict is the default: no diagnostic, and ``missing`` is
    # empty by the time control reaches it.
    def completed(status: str, message: str = "") -> PointResult:
        return PointResult(
            point=point,
            status=status,
            measurements=measurements,
            missing=missing,
            seconds=elapsed,
            deck=deck_path.name,
            log=log_path.name,
            message=message,
            dc_path=dc_path,
        )

    # #310: a DC-solve bench (no .tran analysis) whose log shows the ladder
    # fell through source stepping reports an unsettled transient snapshot
    # as its operating point. That must fail the corner even when every
    # requested measurement parsed -- a number parsed out of a non-DC
    # snapshot is exactly the silent failure this gate exists to catch.
    # `.tran` benches are exempt: their initial-time-point solve walks the
    # same ladder, and a pseudo-transient initial condition does not
    # invalidate the transient that follows.
    if not _runs_transient_analysis(*tb.analyses):
        exhausted = _ladder_exhaustion_lines(output)
        if exhausted:
            return completed(
                "failed",
                "pseudo-transient op fallback: DC continuation ladder "
                f"exhausted ({exhausted[0].strip()}); the reported "
                "operating point is an unsettled transient snapshot, "
                "not a converged DC solution",
            )

    # #406: a nonzero exit or fatal/undefined-vector diagnostic invalidates
    # the run even when every requested measurement parsed.
    problem = validate_process_output(returncode, output, log_path.name)
    if problem:
        return completed("failed", problem)

    bad_required = [name for name in tb.measure if name in nonfinite]
    if bad_required:
        return completed(
            "failed",
            "non-finite measurement value (numeric overflow) for "
            f"{', '.join(bad_required)} in {log_path.name} at "
            f"{point.corner_id}",
        )

    if missing:
        errors = "; ".join(_ERROR_RE.findall(output)[:3])
        first_error = next(
            (line.strip() for line in output.splitlines() if _ERROR_RE.match(line)), ""
        )
        return completed(
            "failed",
            first_error or errors or f"ngspice exit {returncode}, no measurements parsed",
        )

    return completed("ok")


def run_grid(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    workdir: Path,
    jobs: int = 1,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    on_result=None,
    log_dir: Path | None = None,
) -> list[PointResult]:
    """Run every PVT point; results come back in grid order regardless of jobs."""
    results: list[PointResult | None] = [None] * len(points)

    def _one(index_point):
        index, point = index_point
        result = run_point(tb, pdk, point, workdir, timeout_s=timeout_s, log_dir=log_dir)
        results[index] = result
        if on_result is not None:
            on_result(result)
        return result

    if jobs <= 1:
        for item in enumerate(points):
            _one(item)
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            list(pool.map(_one, enumerate(points)))

    return [r for r in results if r is not None]
