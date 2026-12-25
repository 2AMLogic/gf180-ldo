#!/usr/bin/env python3
"""Loop-stability sweep driver for issue #10.

Runs the Tian dual-injection loop-gain testbench
(``tb_loop_stability.spice.in``) over the full matrix ratified in
``spec/decision-records/DR-0001-output-cap-strategy.md``:

    I_load in {0, 0.1, 1, 10, 25, 50} mA
    C_eff  in {0.33, 1.0, 4.7} uF
    ESR    in {0.001, 0.05, 0.2, 0.5} ohm
    T      in {-40, 27, 125} degC
    Vin    in {2.97, 3.3, 3.63} V
    process in {tt, ff, ss, fs, sf, res_ff, res_ss}
    = 4536 loop-gain points

    ``res_ff``/``res_ss`` were added by issue #54: since #51/#56 recompensated
    the loop as a Type-II gain shelf, ``Rz`` (a ``ppolyf_u_1k`` resistor) sets
    both the shelf gain and the shelf corner frequency, so it is a first-order
    compensation parameter rather than a second-order one -- and
    `sim/devchar/CONCLUSIONS.md` section 2 puts `ppolyf_u_1k`'s process
    (ff/ss) spread at ~40%, close to the ~17% margin the measured pass/fail
    boundary in `Rz` leaves. These two corners follow the same
    ``CORNERS="tt ff ss fs sf res_ff res_ss"`` seven-process set as the
    harness's PVT grid (``sim/harness/klt_batch.py``'s ``LDO_PROCESS``, from
    ``sim/harness/corners.py``'s ``CORNERS``); ``bjt_ff``/``bjt_ss``
    are omitted from that set for the same reason they are omitted here -- this
    design has no bipolar devices in the loop.

The load x cap x ESR axes are swept *inside* one ngspice deck per PVT point
(a ``foreach`` loop with ``alter``), so the whole matrix is 63 ngspice
invocations, not 4536. One raw log per PVT point lands under
``corners/<record-id>/<corner-id>.log`` -- the naming ratified in
``sim/README.md`` -- with one ``ROW`` line per (load, cap, ESR) config.

Output, per ``sim/README.md``:

    netlist-snapshots/<record-id>.spice        frozen DUT netlist
    corners/<record-id>/<corner-id>.log        raw ngspice output (63 files)
    corners/<record-id>/<worst>_curve.log      full T(f) curve at the worst point
    records/<record-id>-matrix.csv             all 4536 points, machine-readable
    records/<record-id>.md                     the append-only summary record

Nothing under ``records/``, ``corners/`` or ``netlist-snapshots/`` is ever
overwritten: a re-run mints a new record-id.

Usage::

    ./sim/loop-stability/testbench/sweep.py                # full matrix, writes a record
    ./sim/loop-stability/testbench/sweep.py --explore      # tt/27C/3.3V only, writes nothing
    ./sim/loop-stability/testbench/sweep.py --backend batch  # full matrix on the Spot batch fleet via `klt sim`
    ./sim/loop-stability/testbench/sweep.py --no-write --backend local -j2  # run locally (explicit), record nothing

Exit codes mirror ``sim/run_corners.py``: 0 pass, 1 a stability check failed,
2 a simulation failed, 3 an environment/usage problem.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime as _dt
import json
import math
import os
import shutil
import socket
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPDIR = HERE.parent                       # sim/loop-stability
REPO_ROOT = EXPDIR.parent.parent           # repo root
TEMPLATE = HERE / "tb_loop_stability.spice.in"
LDO_NETLIST = REPO_ROOT / "design" / "netlist" / "ldo_core.spice"

sys.path.insert(0, str(REPO_ROOT / "sim"))
from harness import deck, klt_grid  # noqa: E402
from harness.corners import build_grid, resolve_corners, supply_points  # noqa: E402
from harness.loader import load_script  # noqa: E402
from harness.loop_margin import (  # noqa: E402
    AC_DEC,
    ACCEPTED_ROWS_FILENAME,
    F_START,
    F_STOP,
    GM_MIN_DB,
    NOMINAL_SUPPLY_V,
    PM_MIN_DEG,
    PROCESS_CORNERS,
    RESURGENCE_MAX_DB,
    ROW_FIELDS,  # noqa: F401  (re-export: sim/tests assert sweep.ROW_FIELDS)
    Row,
    SUPPLY_TOL,
    TEMPS_C,
    VOUT_NOM_V,
    VOUT_TOL_FRAC,
    base_row_kwargs,
    fmt_esr,
    fmt_ma,
    fmt_uf,
    gm_str,
    parse_row_fields,
    pm_str,
    print_curve_log,
    res_str,
    worst_of,
    worst_resurgence_of,
)
from harness.paths import display_home, display_path  # noqa: E402
from harness.pdk import find_pdk, pin_klt_pdk_root  # noqa: E402
from harness.report import (  # noqa: E402
    allocate_record_id,
    format_record_id,
    git_provenance,
    print_provenance_banner,
    write_markdown_record,
)
from harness.runner import run_ngspice_deck  # noqa: E402

# The margin bars, the AC band/resolution, the PVT grid axes and the ``Row``
# verdict semantics this driver enforces live in ``harness/loop_margin.py``
# (issue #630): they are shared -- as the same Python objects -- with
# ``sim/soft-start-loop-gain/testbench/sweep.py``, whose records are only
# comparable with this experiment's because the two read one definition.
# Their rationale (DR-0001, DR-0008, issue #58's resolution policy) is
# documented there.
#
# This bench's own ``klt_run.py`` is a sibling under a hyphenated directory,
# so it is loaded by path under its own name rather than imported -- and this
# driver must not put its bench directory on ``sys.path`` or bind the bare
# module name, because both leak into whatever process loads this file
# (issue #630).
klt_run = load_script("loop_stability_klt_run", HERE / "klt_run.py")

# --- the record renderer (issue #999) ----------------------------------------
# ``record.py`` holds every Markdown renderer -- ``render_record``, called
# once from ``main()`` with the measured rows, and its ``render_analysis`` /
# ``axis_table`` helpers -- and the ONE definition of the ratified matrix
# (``DR0001``, ``ILOADS_A``, ``CEFFS_F``, ``ESRS_OHM``), which both sides
# read and which therefore lives on the far side of the driver -> renderer
# dependency. It is a sibling loaded by path under its unique name, exactly
# like ``klt_run.py`` above (issues #451/#693, #700): the ``record.py`` stem
# is shared with ``sim/soft-start-loop-gain/testbench/``, so a bare
# ``import record`` would bind whichever bench's sibling landed on
# ``sys.path`` first in this process. The ``sys.modules.get`` guard reuses an
# already-loaded copy instead of re-executing the file when this driver is
# itself loaded more than once in one process (the test suite loads it from
# two files), so ``sweep.record`` is one module object throughout -- the
# same guard ``sim/soft-start-loop-gain/testbench/sweep.py`` uses for its
# siblings (issue #608).
record = sys.modules.get("loop_stability_record")
if record is None:
    record = load_script("loop_stability_record", HERE / "record.py")

# Re-exports: the driver code below, ``sim/tests/test_loop_stability.py``
# and ``sim/tests/test_soft_start_loop_gain.py`` (which loads this driver)
# keep resolving every name this file always exposed after the #999 split.
DR0001 = record.DR0001
ILOADS_A = record.ILOADS_A
CEFFS_F = record.CEFFS_F
ESRS_OHM = record.ESRS_OHM
MODEL_BINNING_OPTION = record.MODEL_BINNING_OPTION
axis_table = record.axis_table
render_analysis = record.render_analysis
render_record = record.render_record

# --- `klt sim` request shape, batch backend (issue #615) -------------------
#
#: The fleet's whole-job ceiling, in seconds (``batch.max_job_seconds``;
#: ``klt``'s own default when the fleet publishes no ``MaxJobSeconds`` tag).
#: The harness kills the whole job at this age, and the interrupted report is
#: not a complete one, so EVERY unit of that job -- including the units that
#: had already finished -- comes back ``batch_job_timeout``. That is why one
#: slow unit must not be allowed to take 62 finished ones down with it.
KLT_JOB_CEILING_S = 3600
#: The fixed per-job overhead in klt's pre-submit bound,
#: ``job_bound_s = options.timeout_s * units + KLT_JOB_OVERHEAD_S``.
KLT_JOB_OVERHEAD_S = 120

#: ``request.batch.max_units_per_job``: klt splits the request into
#: ``ceil(units / N)`` balanced fleet jobs, so no one job's bound reaches the
#: ceiling above. The grid request is 63 units (7 process x 3 temps x
#: 3 supplies), so N = 29 gives 3 jobs per load/C_eff/ESR configuration.
#:
#: **29 is the largest N that fits, not a preference.** klt's own auto-sizing
#: form of this cap (``job_ceiling_check: "split"``) computes exactly
#: ``floor((KLT_JOB_CEILING_S - KLT_JOB_OVERHEAD_S) / timeout_s)``. The
#: ``timeout_s=900`` this bench's ``klt_run.job()`` originally submitted
#: forced ``floor(3480/900) = 3`` -- 21 jobs per configuration, 1512 fleet
#: jobs across the grid, which is the capacity problem issue #465 was parked
#: on. The measured per-unit runtime that resize was waiting for now exists:
#: issue #465's 2026-11-17 fleet probe ran the whole 63-corner PVT grid at
#: the pinned open_pdks ``f6eeac7`` on the batch runner (ngspice-47) -- mean
#: 1.39 s, max 1.95 s per unit. ``klt_run.job()`` therefore submits
#: ``timeout_s=120`` (a >60x margin on the measured worst unit) and N sizes
#: itself to ``floor(3480/120) = 29``; ``test_loop_stability.py`` derives N
#: from the built request's own ``timeout_s`` with ``==``, so the two cannot
#: drift apart silently.
#:
#: An explicit cap is *honored* rather than refused when its bound still
#: exceeds the ceiling (klayout-tools#4982 -- the bound is a fully-serial
#: upper bound, so klt only warns on stderr, and the fleet harness still kills
#: a job that really runs long). So nothing downstream fails loudly if this
#: pair drifts out of the inequality: ``test_loop_stability.py`` asserts it
#: from the built request's own ``options.timeout_s``, which is what makes a
#: later ``timeout_s`` bump in ``klt_run.py`` fail a test rather than silently
#: hand the fleet jobs it will kill. Do not combine this cap with
#: ``job_ceiling_check: "enforce"``; klt rejects that combination.
KLT_MAX_UNITS_PER_JOB = 29

#: ``request.batch.max_concurrent_jobs``: once a request is split, the shards
#: that the fleet's instance cap refuses come back ``lost_shard`` and are not
#: re-submitted by this repo's harness -- ``capacity_wait_s`` below is what
#: waits out a refusal (inside ``klt``). Bounding this request's jobs in
#: flight keeps its 3 shards from provoking that refusal in the first place.
KLT_MAX_CONCURRENT_JOBS = 3

#: ``request.batch.capacity_wait_s``: wait out a Spot capacity refusal with
#: backoff instead of failing the submit. This is the request-level form of
#: ``klt sim --wait-for-capacity`` the dispatch-host rules require of every
#: batch submit (600 s there is the minimum, not a cap). 600 s was exhausted
#: after 5-6 launch attempts during the 2026-11-19 saturation burst (#465):
#: the shared spot quota sat at the BATCH_MAX_VCPU ceiling for over half an
#: hour, every shard of 4 of the 72 requests came back ``lost_shard``, and
#: since a lost shard fails its corners terminally the whole grid died. 1800 s
#: rides out bursts of that length; shards are lost only when the quota is
#: truly gone for ~30 min.
KLT_CAPACITY_WAIT_S = 1800


# ---------------------------------------------------------------------------
# regulating-branch check
# ---------------------------------------------------------------------------
def nonregulating(rows: list[Row]) -> list[Row]:
    """Rows whose DC output is not on the regulating branch.

    A phase/gain margin is a statement about a *specific* operating point. The
    core has a second, non-regulating DC solution (the current-limit latch
    state -- see the deck's "removing the non-physical DC branch" comment),
    and margins extracted about it are meaningless numbers that look exactly
    like meaningful ones.
    Any row this returns voids the run rather than entering a record.

    NaN counts as non-regulating: an unparsable VOUT is not evidence that the
    bias point was right.
    """
    return [
        r for r in rows
        if not (abs(r.vout_v - VOUT_NOM_V) <= VOUT_TOL_FRAC * VOUT_NOM_V)
    ]


def dc_seed_lines(pvt) -> str:
    """`.nodeset` cards that start Newton on the REGULATING DC branch.

    ``ldo_ilimit`` clamps ``PASS_GATE`` to ``VIN`` through its ``CLG`` gate
    while the feedback node sits below the reference, and "FB low, so clamp
    on, so FB stays low" is a self-consistent DC solution at a finite,
    positive VOUT -- one the deck's ``Dclamp`` (which only denies VOUT the
    escape below -0.7 V) cannot see. Every AC analysis in the deck
    cold-starts its own operating-point solve, so each one is an independent
    chance to land on it; issue #51 hit that at exactly one of the 63 PVT
    corners.

    Every value here is a constant of the design or of the corner -- the
    ratified 1.8 V output target, the 1.2 V feedback node its divider
    defines, and ``ldo_ilimit``'s clamp gate parked at VIN, i.e. off -- so
    this carries no per-corner tuning. A ``.nodeset`` is a first-guess
    constraint that ngspice releases after the first solve pass: it selects
    which solution Newton converges to, it does not create one, and the
    caller re-checks every row's VOUT afterwards exactly as it does without
    the seed.

    ``ldo_softstart`` is deliberately NOT seeded (issue #307). Its old
    ``CLG`` node no longer exists (#189 replaced the clamp comparator with FB
    injection; ngspice warned "Nodeset on non-existent node" and ignored
    it), and its replacement clamp gate ``HG`` needs no seed: ``HG`` is
    driven from ``EN`` through ``XRh_ss`` with only MOS gates and a cap
    hanging off it, so at DC it is ``EN`` = ``VIN`` (clamp off) on every
    branch of this deck, where ``EN`` is a fixed source. Seeding it would
    restate the only DC value it can take. Checked on ngspice at
    ``ss_-40c_2.97v``: with the ``Xilimit`` seed alone the warning is gone
    and the retry still lands on the regulating branch (VOUT 1.79948 V).
    This matches ``sim/soft-start-loop-gain``'s ``dc_seed_lines()``.
    """
    return "\n".join([
        f".nodeset v(VOUT)={VOUT_NOM_V:g} v(XDUT.FB)={VOUT_NOM_V * 2 / 3:g}",
        f".nodeset v(XDUT.Xilimit.CLG)={pvt.vdd:g}",
    ])


def render_deck(pvt, pdk, iloads, ceffs, esrs, ac_dec, dc_seed="") -> str:
    return deck.render_file(TEMPLATE, {
        **deck.pvt_subs(pdk, pvt.corner, pvt.temp_c, pvt.vdd, LDO_NETLIST),
        "CORNER_ID": pvt.corner_id,
        "CORNER_NAME": pvt.corner.name,
        "AC_DEC": str(ac_dec),
        "F_START": F_START,
        "F_STOP": F_STOP,
        "ILOAD_LIST": " ".join(f"{v:g}" for v in iloads),
        "CEFF_LIST": " ".join(f"{v:g}" for v in ceffs),
        "ESR_LIST": " ".join(f"{v:g}" for v in esrs),
        "DC_SEED": dc_seed,
    })


def run_point(pvt, pdk, iloads, ceffs, esrs, ac_dec, workdir: Path, logdir: Path,
              dc_seed: str = ""):
    suffix = "_dcseed" if dc_seed else ""
    deck = workdir / f"{pvt.corner_id}{suffix}.spice"
    deck.write_text(render_deck(pvt, pdk, iloads, ceffs, esrs, ac_dec, dc_seed))
    log = logdir / f"{pvt.corner_id}{suffix}.log"
    try:
        text = run_ngspice_deck(deck, log, workdir)
    except RuntimeError as exc:
        return pvt, [], str(exc)
    rows, err = rows_from_log(pvt, text, len(iloads) * len(ceffs) * len(esrs), log)
    return pvt, rows, err


def rows_from_log(pvt, text: str, expected: int, log: Path):
    """Parse a corner's ``ROW`` lines and apply the regulating-branch check.

    Shared by the local ngspice path and the ``klt sim`` batch path
    (``klt_run.py`` writes the same ``ROW`` lines), so both enter a record
    through one parser and one VOUT test. Returns ``(rows, error | None)``.
    """
    rows: list[Row] = []
    for line in text.splitlines():
        if not line.startswith("ROW "):
            continue
        try:
            f = parse_row_fields(line)
        except ValueError as exc:
            return [], f"{exc} (see {display_path(log)})"
        rows.append(
            Row(
                corner_id=pvt.corner_id,
                corner=pvt.corner.name,
                temp_c=pvt.temp_c,
                vin_v=pvt.vdd,
                iload_a=float(f["iload_a"]),
                **base_row_kwargs(f),
            )
        )
    if len(rows) != expected:
        return rows, f"expected {expected} rows, parsed {len(rows)} (see {display_path(log)})"

    # A margin is only meaningful about the REGULATING bias point. The core has
    # a second, non-regulating DC solution (the current-limit latch state -- see
    # the .nodeset comment in the deck), and a margin extracted about it is
    # noise dressed up as a number. Any row whose VOUT is not within
    # VOUT_TOL_FRAC of the regulation target fails the whole run rather than
    # entering the record: this is the check that keeps the deck's convergence
    # seed honest if the design later moves.
    off = nonregulating(rows)
    if off:
        w = off[0]
        return rows, (
            f"{len(off)}/{len(rows)} points did not settle on the regulating DC "
            f"solution (|VOUT - {VOUT_NOM_V:g} V| > {VOUT_TOL_FRAC:.0%}); first is "
            f"{w.config_id} at VOUT = {w.vout_v:g} V. A loop-gain margin about a "
            f"non-regulating bias point is meaningless, so this run is void "
            f"(see {display_path(log)})"
        )
    return rows, None


def run_curve(pvt, pdk, row: Row, ac_dec, logdir: Path, workdir: Path, suffix: str) -> Path:
    """Re-run one single config with the whole T(f) curve printed to the log."""
    text = render_deck(pvt, pdk, [row.iload_a], [row.ceff_f], [row.esr_ohm], ac_dec)
    header = (
        f"* full loop-gain curve T(f) at the {suffix.replace('-', ' ')} point of this record\n"
        f"* corner={pvt.corner_id} iload={fmt_ma(row.iload_a)} "
        f"ceff={fmt_uf(row.ceff_f)} esr={fmt_esr(row.esr_ohm)}\n"
    )
    return print_curve_log(text, header, logdir / f"{pvt.corner_id}_{suffix}.log",
                           workdir / f"{pvt.corner_id}_{suffix}.spice")


# ---------------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------------
def write_matrix_csv(path: Path, rows: list[Row]) -> None:
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "corner_id", "process", "temp_c", "vin_v",
                "iload_ma", "ceff_uf", "esr_ohm", "vout_v",
                "dc_loop_gain_db", "f_crossover_hz", "phase_margin_deg",
                "f_180_hz", "gain_margin_db", "result",
                "resurgence_db", "resurgence_result",
            ]
        )
        for r in rows:
            w.writerow(
                [
                    r.corner_id, r.corner, f"{r.temp_c:g}", f"{r.vin_v:g}",
                    f"{r.iload_a * 1e3:g}", f"{r.ceff_f * 1e6:g}", f"{r.esr_ohm:g}",
                    f"{r.vout_v:.6g}", f"{r.dcgain_db:.4g}",
                    "" if r.f0_hz is None else f"{r.f0_hz:.6g}",
                    pm_str(r),
                    "" if r.f180_hz is None else f"{r.f180_hz:.6g}",
                    gm_str(r),
                    "PASS" if r.passes else "FAIL",
                    "" if r.resurgence_db is None else f"{r.resurgence_db:.4g}",
                    "FAIL" if r.resurges else "PASS",
                ]
            )


def write_accepted_rows(path: Path, rows: list[Row]) -> None:
    """The rows this sweep ACCEPTED, for a caller that ran it as a subprocess.

    `sim/soft-start-loop-gain/`'s anchor cross-check re-runs this sweep
    (`--no-write`) and joins its own anchor rows against the result. Only
    this sweep knows which attempt at a corner counted: a corner that missed
    the regulating DC branch gets one seeded retry, and its rejected first
    attempt stays on disk as ``<corner-id>.log`` beside the retry's
    ``<corner-id>_dcseed.log``. A caller re-deriving rows from the logs by
    filename admits the rejected attempt under the real corner id and cannot
    match the accepted retry at all (issue #974). This file is the accepted
    set, as this sweep selected it, under the canonical corner id.

    Full precision, deliberately unlike ``write_matrix_csv``: the cross-check
    judges movements of a few 0.01 deg / dB, and these are already the
    shared ``Row`` properties' own values. An infinite gain margin (no -180
    deg crossing in band) is written as JSON ``Infinity``; both ends of this
    file are this repo's own Python.
    """
    with path.open("w") as fh:
        json.dump(
            [
                {
                    "corner_id": r.corner_id, "ceff_f": r.ceff_f, "esr_ohm": r.esr_ohm,
                    "vout_v": r.vout_v, "f0_hz": r.f0_hz,
                    "pm_deg": r.pm_deg, "gm_db": r.gm_db,
                }
                for r in rows
            ],
            fh,
            indent=1,
        )
        fh.write("\n")


def klt_axes(process, temps, supplies, *, split: bool = True) -> dict:
    """The ``kb.Job`` keyword arguments for one ``klt sim`` request of this bench.

    The three PVT axes, plus the two request options a batch submit of this
    bench needs:

    * ``stage_model_inputs``: ship this host's model files with the job. An
      off-host backend otherwise simulates whatever open_pdks revision the
      runner image carries (``c6d73a3`` when issue #467 checked it), not the
      revision ``sim/harness/pdk.py`` pins, and a record minted that way cannot
      claim the pin. Staging is only half of that claim -- see
      :func:`harness.pdk.pin_klt_pdk_root` for the other half.
    * ``batch``: the whole-job ceiling split and its two companions. See
      ``KLT_MAX_UNITS_PER_JOB`` and below.

    ``split=False`` drops ``max_units_per_job``/``max_concurrent_jobs``: the
    DC-seed retry request covers a single PVT point, so it is one unit and one
    job, with nothing to split or to bound. It keeps ``capacity_wait_s``, which
    applies to any submit.

    Factored out of :func:`run_grid_klt` so a test can build the exact request
    the sweep would submit, offline -- see ``sim/tests/test_loop_stability.py``.
    """
    batch = {"capacity_wait_s": KLT_CAPACITY_WAIT_S}
    if split:
        batch = {"max_units_per_job": KLT_MAX_UNITS_PER_JOB,
                 "max_concurrent_jobs": KLT_MAX_CONCURRENT_JOBS, **batch}
    return {"process": tuple(process), "temps": tuple(temps), "supplies": tuple(supplies),
            "stage_model_inputs": True, "batch": batch}


def run_grid_klt(grid, corners, args, pdk, iloads, ceffs, esrs, logdir: Path, workdir: Path, klt_backend: str):
    """Run the PVT grid through ``klt sim`` (``klt_run.py``) instead of local ngspice.

    One request per (load, C_eff, ESR) configuration over the whole grid; the
    returned values are written per corner as ``<corner-id>.log`` ``ROW`` lines
    and parsed by ``rows_from_log()`` -- the same parser and the same
    regulating-branch VOUT check the local path uses. A corner that misses the
    regulating branch is re-run once, whole, with ``dc_seed_lines()`` in the
    body (log ``<corner-id>_dcseed.log``), exactly as the local path does.
    Returns ``(rows, failures, seeded, info)``; never falls back to local.
    """
    configs = [(il, ce, es) for il in iloads for ce in ceffs for es in esrs]
    axes = klt_axes((c.name for c in corners), args.temps, sorted({p.vdd for p in grid}))
    # Before anything is staged: klt resolves its own PDK install, so pin it to
    # the tree find_pdk() pin-checked (issue #615).
    pdk_root = pin_klt_pdk_root(pdk)
    klt_backend_arg = klt_backend  # "batch" or "local", passed to `klt sim --backend`
    print(f"klt sim   : {len(configs)} requests x {len(grid)} corners, backend {klt_backend}")
    print(f"klt pdk   : PDK_ROOT={display_home(pdk_root)} "
          f"(pin-checked {pdk.variant} @ {pdk.version})")
    if klt_backend == "batch":
        # Staging and the split are both no-ops on the local backend.
        print(f"klt batch : models staged with every job, <= {KLT_MAX_UNITS_PER_JOB} "
              f"units per job ({math.ceil(len(grid) / KLT_MAX_UNITS_PER_JOB)} jobs "
              f"per request, <= {KLT_MAX_CONCURRENT_JOBS} in flight)")
    results, problems, bad = klt_run.run_configs(
        configs, LDO_NETLIST, args.ac_dec, F_START, F_STOP, axes, workdir, logdir,
        klt_backend_arg, args.in_flight)
    for p in problems:
        print(f"  WARNING {p}", file=sys.stderr)

    def parse(pvt, res, suffix=""):
        text = klt_run.corner_log(pvt.corner_id, configs, res)
        log = logdir / f"{pvt.corner_id}{suffix}.log"
        log.write_text(text)
        return rows_from_log(pvt, text, len(configs), log)

    def run_retry(pvt):
        # One PVT point, so one unit and one fleet job: nothing to split.
        one = klt_axes((pvt.corner.name,), (pvt.temp_c,), (pvt.vdd,), split=False)
        res, probs, _ = klt_run.run_configs(
            configs, LDO_NETLIST, args.ac_dec, F_START, F_STOP, one, workdir, logdir,
            klt_backend_arg, args.in_flight, dc_seed=dc_seed_lines(pvt))
        return res, probs

    def say(pvt, event, detail):
        if event == "retry":
            print(f"  {pvt.corner_id:<22} DC branch miss, retrying with the regulating-branch seed")
        else:
            print(f"  {pvt.corner_id:<22} SIM ERROR  {detail}")

    def report(pvt, pt_rows, note):
        w = worst_of(pt_rows)
        print(f"  {pvt.corner_id:<22} worst PM {pm_str(w):>7} deg  GM {gm_str(w):>7} dB  "
              f"at {w.config_id}" + (note and "  [regulating-branch DC seed]"))

    rows, failures, seeded, _ = klt_grid.run_retry_grid(
        grid, results, bad, parse=parse, run_retry=run_retry,
        miss_marker="regulating DC solution", name=lambda pvt: pvt.corner_id,
        bad_key=lambda pvt: pvt.corner_id,
        bad_message="klt reported a problem for this corner (see warnings above)",
        retry_problem=lambda err, probs: err or "; ".join(probs), say=say, report=report)
    info = {"backend": klt_backend, "requests": len(configs), "klt": klt_run.klt_version(),
            "units_per_job": KLT_MAX_UNITS_PER_JOB, "pdk_root": display_home(pdk_root)}
    return rows, failures, seeded, info


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corners", nargs="+", default=list(PROCESS_CORNERS),
                    help=f"process corners (default: {' '.join(PROCESS_CORNERS)})")
    ap.add_argument("--temps", nargs="+", type=float, default=list(TEMPS_C))
    ap.add_argument("--supply-tol", type=float, default=SUPPLY_TOL)
    ap.add_argument("--loads-ma", nargs="+", type=float,
                    default=[v * 1e3 for v in ILOADS_A])
    ap.add_argument("--caps-uf", nargs="+", type=float,
                    default=[v * 1e6 for v in CEFFS_F])
    ap.add_argument("--esrs", nargs="+", type=float, default=list(ESRS_OHM))
    ap.add_argument("--ac-dec", type=int, default=int(AC_DEC),
                    help=f"AC points per decade (default: {AC_DEC}). The sweep "
                         "resolution is part of the measurement, not a "
                         "performance knob -- see the \"Sweep resolution\" "
                         "section of sim/loop-stability/README.md for how the "
                         "default is derived and what sampling error it "
                         "bounds. Running BELOW the default needs "
                         "--subset-reason, exactly as a narrowed PVT grid "
                         "does.")
    klt_grid.add_grid_args(ap, batch_unit="(load, C_eff, ESR) configuration")
    ap.add_argument("--resume-record", default="",
                    help="continue an interrupted batch run: reuse this record "
                         "id and its corners/ staging, skipping configurations "
                         "that already reported (issue #465). Pass the same "
                         "grid flags as the interrupted run; the record is "
                         "minted under the same id when the grid completes.")
    ap.add_argument("--explore", action="store_true",
                    help="tt/27C/3.3V only across load x cap x ESR; implies --no-write "
                         "(DR-0001's recommended first pass to locate the worst triple)")
    ap.add_argument("--author", default=os.environ.get("LOOP_STABILITY_AUTHOR", "agent-builder (issue #10)"))
    args = ap.parse_args()

    if args.explore:
        args.corners = ["tt"]
        args.temps = [27.0]
        args.supply_tol = 0.0
        args.no_write = True

    n_pvt = len(resolve_corners(args.corners)) * len(args.temps) * len(
        supply_points(NOMINAL_SUPPLY_V, args.supply_tol))
    selected = klt_grid.select_backend(args.backend, n_pvt)
    if selected is None:
        return 3
    backend, use_klt = selected
    if shutil.which("ngspice") is None:
        print("FATAL: ngspice not on PATH", file=sys.stderr)
        return 3
    try:
        pdk = find_pdk()
    except Exception as exc:  # pragma: no cover - environment problem
        print(f"FATAL: {exc}", file=sys.stderr)
        return 3

    # The committed netlists must be current with the schematics.
    stale = deck.require_fresh_netlists()
    if stale:
        print(stale, file=sys.stderr)
        return 3

    corners = resolve_corners(args.corners)
    supplies = supply_points(NOMINAL_SUPPLY_V, args.supply_tol)
    grid = build_grid(corners, args.temps, supplies)
    iloads = [v * 1e-3 for v in args.loads_ma]
    ceffs = [v * 1e-6 for v in args.caps_uf]
    esrs = list(args.esrs)
    n_points = len(grid) * len(iloads) * len(ceffs) * len(esrs)

    # Same "subsets need a reason" rule the shared harness enforces.
    full_pvt = (
        set(args.temps) >= set(TEMPS_C)
        and args.supply_tol >= SUPPLY_TOL
        and len(corners) >= 3
    )
    full_matrix = (
        full_pvt
        and set(args.loads_ma) >= {v * 1e3 for v in ILOADS_A}
        and set(args.caps_uf) >= {v * 1e6 for v in CEFFS_F}
        and set(args.esrs) >= set(ESRS_OHM)
        # Resolution is an axis of the measurement too (issue #58): a record
        # taken below the default AC_DEC is a narrower claim than the ratified
        # one in exactly the way a missing process corner is, so it needs the
        # same written reason rather than passing silently.
        and args.ac_dec >= int(AC_DEC)
    )
    if not args.no_write and not full_matrix and not args.subset_reason:
        print(
            "FATAL: this grid is narrower than the matrix DR-0001 ratifies.\n"
            "       Re-run with the full matrix, or pass --subset-reason '<why>' "
            "(copied verbatim into the record), or --no-write to just debug.",
            file=sys.stderr,
        )
        return 3

    prov = git_provenance(REPO_ROOT)
    dirty = prov["dirty"]
    if not args.no_write:
        if args.resume_record:
            record_id = args.resume_record
            if (EXPDIR / "records" / f"{record_id}.md").is_file():
                print(f"FATAL: record {record_id} is already minted; append-only "
                      "evidence is never rewritten -- start a new record.",
                      file=sys.stderr)
                return 3
        else:
            record_id = allocate_record_id(REPO_ROOT, EXPDIR / "records", git=prov)
    else:
        record_id = format_record_id(prov["short"], _dt.datetime.now(_dt.timezone.utc))
    logdir = EXPDIR / "corners" / record_id
    workdir = REPO_ROOT / "sim" / ".work" / "loop-stability" / record_id
    workdir.mkdir(parents=True, exist_ok=True)
    if not args.no_write:
        logdir.mkdir(parents=True, exist_ok=True)
    else:
        logdir = workdir

    print_provenance_banner(
        pdk, record_id, host=socket.gethostname(), dirty=dirty,
        note=" (NOT WRITTEN: --no-write)" if args.no_write else "")
    print(f"{'grid':<14}: {len(grid)} PVT points x "
          f"{len(iloads)}x{len(ceffs)}x{len(esrs)} load/cap/ESR = {n_points} loop-gain points")
    print()

    rows: list[Row] = []
    failures: list[str] = []
    seeded: list[str] = []
    klt_info: dict = {}
    if use_klt:
        # The `klt sim` path fills rows/failures/seeded; the local loops below
        # then have nothing to run (`local_grid` is empty).
        rows, failures, seeded, klt_info = run_grid_klt(
            grid, corners, args, pdk, iloads, ceffs, esrs, logdir, workdir,
            "local" if backend == "klt-local" else "batch")
    local_grid = [] if use_klt else grid
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {
            pool.submit(run_point, pvt, pdk, iloads, ceffs, esrs, args.ac_dec,
                        workdir, logdir): pvt
            for pvt in local_grid
        }
        retries = []
        for done in concurrent.futures.as_completed(futures):
            pvt, pt_rows, err = done.result()
            if err:
                # A corner that misses the regulating DC branch gets ONE
                # retry, with the `.nodeset` seed that starts Newton on it
                # (see dc_seed_lines()). The retry is checked by exactly the
                # same VOUT test as the first attempt -- the seed buys a
                # starting point, never a verdict -- and any corner that
                # needs it is named in the record, so the default, unseeded
                # path stays comparable with every record taken before this
                # one at every corner that does not.
                if "regulating DC solution" in err:
                    retries.append(pvt)
                    print(f"  {pvt.corner_id:<22} DC branch miss, retrying "
                          f"with the regulating-branch seed")
                    continue
                failures.append(f"{pvt.corner_id}: {err}")
                print(f"  {pvt.corner_id:<22} SIM ERROR  {err}")
                continue
            rows.extend(pt_rows)
            w = worst_of(pt_rows)
            print(f"  {pvt.corner_id:<22} worst PM {pm_str(w):>7} deg  "
                  f"GM {gm_str(w):>7} dB  at {w.config_id}")

    if retries:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = {
                pool.submit(run_point, pvt, pdk, iloads, ceffs, esrs, args.ac_dec,
                            workdir, logdir, dc_seed_lines(pvt)): pvt
                for pvt in retries
            }
            for done in concurrent.futures.as_completed(futures):
                pvt, pt_rows, err = done.result()
                if err:
                    failures.append(f"{pvt.corner_id} (with DC seed): {err}")
                    print(f"  {pvt.corner_id:<22} SIM ERROR  {err}")
                    continue
                seeded.append(pvt.corner_id)
                rows.extend(pt_rows)
                w = worst_of(pt_rows)
                print(f"  {pvt.corner_id:<22} worst PM {pm_str(w):>7} deg  "
                      f"GM {gm_str(w):>7} dB  at {w.config_id}  "
                      f"[regulating-branch DC seed]")

    # The accepted set, exposed before any verdict on it: a caller that ran
    # this sweep as a subprocess (the soft-start anchor cross-check, #974)
    # takes its reference from THIS file, never from the logs -- so a corner
    # that failed both attempts is simply absent, and every other corner of
    # this partial run is still comparable.
    write_accepted_rows(workdir / ACCEPTED_ROWS_FILENAME, rows)

    if failures:
        print("\nFATAL: simulation failures:", file=sys.stderr)
        for f in failures:
            print(f"  {f}", file=sys.stderr)
        return 2
    if not rows:
        print("FATAL: no rows parsed", file=sys.stderr)
        return 2

    rows.sort(key=lambda r: (r.corner, r.temp_c, r.vin_v, r.iload_a, r.ceff_f, r.esr_ohm))
    worst = worst_of(rows)
    failing = [r for r in rows if not r.passes]
    multi_cross = [r for r in rows
                   if r.f0_rising_hz is not None and r.f0_hz is not None
                   and r.f0_rising_hz > r.f0_hz]
    resurging = [r for r in rows if r.resurges]
    worst_res = worst_resurgence_of(rows)
    dr0001_pass = not failing
    overall_pass = dr0001_pass and not resurging

    print()
    print(f"points    : {len(rows)}")
    print(f"failing   : {len(failing)} (PM < {PM_MIN_DEG:g} deg or GM < {GM_MIN_DB:g} dB)")
    f0s = "n/a" if worst.f0_hz is None else f"{worst.f0_hz:.4g}"
    print(f"worst     : PM {pm_str(worst)} deg, GM {gm_str(worst)} dB, f0 {f0s} Hz")
    print(f"            at {worst.corner_id} / {worst.config_id}")
    print(f"DR-0001   : {'PASS' if dr0001_pass else 'FAIL'} against {DR0001}")
    print(f"resurging : {len(resurging)} (|T| > {RESURGENCE_MAX_DB:g} dB above the "
          f"first 0 dB crossing; worst {res_str(worst_res)} dB at "
          f"{worst_res.corner_id} / {worst_res.config_id})")
    print(f"OVERALL   : {'PASS' if overall_pass else 'FAIL'} "
          f"(both the DR-0001 margins and the DR-0008 precondition check)")

    if args.no_write:
        print("\n(--no-write: no record, snapshot or corner logs committed)")
        return 0 if overall_pass else 1

    # Full-curve evidence at the worst point, and at the best-margin point of
    # the same PVT corner for contrast.
    worst_pvt = next(p for p in grid if p.corner_id == worst.corner_id)
    curve_log = run_curve(worst_pvt, pdk, worst, args.ac_dec, logdir, workdir,
                          "worst-curve")

    snap = EXPDIR / "netlist-snapshots" / f"{record_id}.spice"
    snap.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(LDO_NETLIST, snap)

    records = EXPDIR / "records"
    records.mkdir(parents=True, exist_ok=True)
    csv_path = records / f"{record_id}-matrix.csv"
    write_matrix_csv(csv_path, rows)

    md = render_record(
        record_id=record_id, rows=rows, worst=worst, failing=failing,
        multi_cross=multi_cross, resurging=resurging, grid=grid, iloads=iloads,
        ceffs=ceffs, esrs=esrs, pdk=pdk, dirty=dirty, args=args,
        curve_log=curve_log, seeded=seeded, prov=prov, klt_info=klt_info,
    )
    # Append-only: the record-id was minted before the sweep ran, so re-check
    # that it is still free rather than clobbering whatever landed meanwhile.
    record_path = write_markdown_record(record_id, md, records)

    print()
    print(f"record           : {record_path}")
    print(f"matrix csv       : {csv_path}")
    print(f"netlist snapshot : {snap}")
    print(f"raw logs         : {logdir}/")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    sys.exit(main())
