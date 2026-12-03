#!/usr/bin/env python3
"""The loop-stability experiment's Markdown record renderer (issue #999).

``axis_table``, ``render_analysis`` and ``render_record`` moved here verbatim
from ``sweep.py`` -- the per-axis worst-phase-margin tables, the DR-0001
verdict at the lightest sampled point, and the whole-record assembly. Pure
text assembly over already-measured values: no deck rendering, no ngspice
invocation, no measurement logic. The driver calls exactly one entry point,
``render_record``, once from ``main()`` with the measured rows;
``render_analysis`` and ``axis_table`` are its helpers, covered directly by
``sim/tests/test_loop_stability.py``.

The split is code motion, not a rewrite -- the same contract as the
soft-start loop-gain bench's ``record.py`` (issue #608), whose layout this
follows. Its acceptance check was a differential re-render: identical
fabricated rows, clock and provenance pushed through the pre-split and
post-split ``render_record``, byte-identical Markdown out. That is the
contract to preserve: a rendering change belongs in a commit that says so,
not in one that moves a function.

The ratified matrix is defined once, here (``DR0001``, ``ILOADS_A``,
``CEFFS_F``, ``ESRS_OHM``), because both sides read it and the dependency
between them points one way only, driver -> renderer: ``render_record``
states the full default grid DR-0001 enumerates, and the driver sweeps that
grid and judges a narrower one against it. ``sweep.py`` re-exports these
names, so ``sweep.ILOADS_A`` and friends keep resolving for the driver and
its tests.

Everything else comes from the harness directly, exactly as the driver
imports it: the margin bars, the AC band and resolution, the PVT axes and the
``Row`` type from ``harness.loop_margin`` (issue #630), the environment block
from ``harness.report``, and the ngspice version/hash probes and the
model-binning option from ``harness.runner``. ``sweep.py`` loads this file
by path under its unique name (``loop_stability_record``, issues #451/#693,
#700): the ``record.py`` stem is shared with
``sim/soft-start-loop-gain/testbench/``, so a bare ``import record`` would
bind whichever bench's sibling landed on ``sys.path`` first.
"""

from __future__ import annotations

import datetime as _dt
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent           # repo root

sys.path.insert(0, str(REPO_ROOT / "sim"))
from harness.loop_margin import (  # noqa: E402
    AC_DEC,
    F_START,
    F_STOP,
    GM_MIN_DB,
    PM_MIN_DEG,
    PROCESS_CORNERS,
    RESURGENCE_MAX_DB,
    TEMPS_C,
    Row,
    fmt_ma,
    fmt_uf,
    gm_str,
    pm_str,
    res_str,
    worst_of,
    worst_resurgence_of,
)
from harness.report import (  # noqa: E402
    environment as harness_environment,
    environment_lines,
)
from harness.runner import (  # noqa: E402
    MODEL_BINNING_OPTION,
    ngspice_binary_sha256,
    ngspice_version,
)

DR0001 = "spec/decision-records/DR-0001-output-cap-strategy.md"
# The swept (load, cap, ESR) axes are this experiment's own; the PVT axes
# (PROCESS_CORNERS / TEMPS_C / NOMINAL_SUPPLY_V / SUPPLY_TOL) are shared and
# come from harness.loop_margin above.
ILOADS_A = (0.0, 0.1e-3, 1e-3, 10e-3, 25e-3, 50e-3)
CEFFS_F = (0.33e-6, 1.0e-6, 4.7e-6)
ESRS_OHM = (0.001, 0.05, 0.2, 0.5)


# ---------------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------------
def axis_table(rows: list[Row], axis: str, label: str, fmt) -> list[str]:
    """Worst phase margin along one axis, minimised over every other axis."""
    buckets: dict[float, list[Row]] = {}
    for r in rows:
        buckets.setdefault(getattr(r, axis), []).append(r)
    out = [f"| {label} | worst PM (deg) | crossover at that point (Hz) | worst PVT corner |",
           "|---|---|---|---|"]
    for key in sorted(buckets):
        w = worst_of(buckets[key])
        f0 = "n/a" if w.f0_hz is None else f"{w.f0_hz:.4g}"
        out.append(f"| {fmt(key)} | {pm_str(w)} | {f0} | `{w.corner_id}` |")
    return out


def render_analysis(rows: list[Row]) -> str:
    """Report worst phase margins by axis and the DR-0001 result at the #10 point."""
    min_load = min(r.iload_a for r in rows)
    min_ceff = min(r.ceff_f for r in rows)
    min_esr = min(r.esr_ohm for r in rows)
    light_rows = [
        r for r in rows
        if r.iload_a == min_load and r.ceff_f == min_ceff and r.esr_ohm == min_esr
    ]
    worst = worst_of(light_rows)
    n_pass = sum(r.passes for r in light_rows)
    verdict = "PASS" if n_pass == len(light_rows) else "FAIL"

    lines = [
        "## Structure of the result",
        "",
        "Each table shows the worst phase margin over the other sampled axes and PVT corners.",
        "",
        "**By load current**",
        "",
        *axis_table(rows, "iload_a", "I_load", fmt_ma),
        "",
        "**By effective output capacitance**",
        "",
        *axis_table(rows, "ceff_f", "C_eff", fmt_uf),
        "",
        "**By ESR**",
        "",
        *axis_table(rows, "esr_ohm", "ESR", lambda v: f"{v:g} ohm"),
        "",
        "At the lightest sampled load, minimum C_eff and minimum ESR (issue #10),",
        f"{fmt_ma(min_load)} / {fmt_uf(min_ceff)} / {min_esr:g} ohm,",
        f"the DR-0001 result is **{verdict}** ({n_pass}/{len(light_rows)} corners pass).",
        f"The worst phase margin there is {pm_str(worst)} deg at `{worst.corner_id}`.",
    ]
    return "\n".join(lines) + "\n"


def render_record(*, record_id, rows, worst, failing, multi_cross, resurging,
                  grid, iloads, ceffs, esrs, pdk, dirty, args, curve_log,
                  prov, seeded=(), klt_info=None) -> str:
    rel = lambda p: str(Path(p).resolve().relative_to(REPO_ROOT))  # noqa: E731
    overall = "PASS" if not failing else "FAIL"
    by_corner: dict[str, list[Row]] = {}
    for r in rows:
        by_corner.setdefault(r.corner_id, []).append(r)

    def _pm_key(r: Row) -> float:
        return -1e9 if r.pm_deg is None else r.pm_deg

    def _worst_gm(bucket: list[Row]) -> Row:
        return min(bucket, key=lambda r: (r.gm_db, _pm_key(r)))

    def _verdict(bucket: list[Row]) -> str:
        return "PASS" if all(r.passes for r in bucket) else "**FAIL**"

    def _at(r: Row) -> str:
        return f"{fmt_ma(r.iload_a)} / {fmt_uf(r.ceff_f)} / {r.esr_ohm:g} ohm"

    def _hz(v) -> str:
        return "n/a" if v is None else f"{v:.4g}"

    corner_tbl = ["| corner-id | worst PM (deg) | worst PM at (I_load / C_eff / ESR) | "
                  "f_crossover at worst PM (Hz) | worst GM (dB) | "
                  "worst GM at (I_load / C_eff / ESR) | result |",
                  "|---|---|---|---|---|---|---|"]
    for cid in sorted(by_corner, key=lambda c: _pm_key(worst_of(by_corner[c]))):
        bucket = by_corner[cid]
        w_pm, w_gm = worst_of(bucket), _worst_gm(bucket)
        corner_tbl.append(
            f"| `{cid}` | {pm_str(w_pm)} | {_at(w_pm)} | {_hz(w_pm.f0_hz)} | "
            f"{gm_str(w_gm)} | {_at(w_gm)} | {_verdict(bucket)} |"
        )

    # worst config across all PVT, per (load, cap, ESR) cell
    by_cfg: dict[tuple, list[Row]] = {}
    for r in rows:
        by_cfg.setdefault((r.iload_a, r.ceff_f, r.esr_ohm), []).append(r)
    cfg_tbl = ["| I_load | C_eff | ESR | worst PM (deg) | worst PM at PVT corner | "
               "worst GM (dB) | worst GM at PVT corner | result |",
               "|---|---|---|---|---|---|---|---|"]
    for key in sorted(by_cfg):
        bucket = by_cfg[key]
        w_pm, w_gm = worst_of(bucket), _worst_gm(bucket)
        cfg_tbl.append(
            f"| {fmt_ma(key[0])} | {fmt_uf(key[1])} | {key[2]:g} ohm | {pm_str(w_pm)} | "
            f"`{w_pm.corner_id}` | {gm_str(w_gm)} | `{w_gm.corner_id}` | "
            f"{_verdict(bucket)} |"
        )

    # DR-0008's precondition check, per load current: the axis DR-0008's own
    # 720-point spot check was taken along.
    by_load_res: dict[float, list[Row]] = {}
    for r in rows:
        by_load_res.setdefault(r.iload_a, []).append(r)
    res_tbl = ["| I_load | points resurging | worst resurgence (dB) | at (C_eff / ESR / PVT corner) |",
               "|---|---|---|---|"]
    for key in sorted(by_load_res):
        bucket = by_load_res[key]
        w = worst_resurgence_of(bucket)
        n_res_load = sum(1 for r in bucket if r.resurges)
        res_tbl.append(
            f"| {fmt_ma(key)} | {n_res_load}/{len(bucket)} | {res_str(w)} | "
            f"{fmt_uf(w.ceff_f)} / {w.esr_ohm:g} ohm / `{w.corner_id}` |"
        )

    n_pass = len(rows) - len(failing)
    pms = [r.pm_deg for r in rows if r.pm_deg is not None]
    best = max(rows, key=_pm_key)
    procs = ", ".join(sorted({r.corner for r in rows}))
    temps_seen = ", ".join(f"{t:g}" for t in sorted({r.temp_c for r in rows}))
    supplies_seen = ", ".join(f"{v:.2f}" for v in sorted({r.vin_v for r in rows}))
    n_inf_gm = sum(1 for r in rows if math.isinf(r.gm_db))
    analysis = render_analysis(rows)

    # Which of DR-0001's two bars actually bites is a property of the loop
    # being measured, not a constant -- so read it off the data rather than
    # asserting it. A loop whose phase only asymptotes to -180 deg has no
    # finite gain margin to fail; one that crosses -180 deg below its 0 dB
    # crossing fails both bars at once, and saying so is the whole point.
    n_gm_fail = sum(1 for r in rows if r.gm_db < GM_MIN_DB)
    n_pm_fail = sum(1 for r in rows if r.pm_deg is None or r.pm_deg < PM_MIN_DEG)
    margin_counts = (
        f"Each margin is counted against its own bar: {n_pm_fail}/{len(rows)} "
        f"points miss the >= {PM_MIN_DEG:g} deg phase-margin bar and "
        f"{n_gm_fail}/{len(rows)} miss the >= {GM_MIN_DB:g} dB gain-margin bar "
        f"(a point that misses both is in both counts). {n_inf_gm}/{len(rows)} "
        f"points have no -180 deg crossing in 0.01 Hz - 1 GHz and so report "
        f"an infinite gain margin."
    )

    if klt_info:
        klt_md = (
            f" (`--backend {klt_info['backend']}`)\n"
            f"- Backend: `klt sim`, {klt_info['requests']} requests (one per load/C_eff/ESR "
            f"configuration) over the PVT grid, client `{klt_info['klt']}` "
            f"(`klt_run.py`, issue #366). The per-corner logs and the full-curve "
            f"log are `ROW` lines of values `klt` returned (the report JSON of each "
            f"request is under `corners/{record_id}/klt-reports/`), so the ngspice "
            f"version/hash and host above describe only the local full-curve re-run, "
            f"not the grid; the grid ran on the engine and host named in those reports."
            # `stage_model_inputs` and the fleet-job split are no-ops on the
            # klt-local backend, so only a batch record may claim either.
            + (
                f"\n- PDK on the grid: the model files of the pin-checked install above "
                f"were staged with every job (`options.stage_model_inputs`, with the `klt` "
                f"client pinned to that install via `PDK_ROOT={klt_info['pdk_root']}`), so "
                f"the grid ran the pinned open_pdks revision and not whatever revision the "
                f"runner image carries -- expect `pdk_stamp_comparison: mismatch` in each "
                f"report, which is the reason for staging. Each request was split into "
                f"fleet jobs of at most {klt_info['units_per_job']} units "
                f"(`batch.max_units_per_job`) so no job reaches the fleet's whole-job "
                f"ceiling, which would report every unit of it `batch_job_timeout` "
                f"(issue #615)."
                if klt_info["backend"] == "batch" else ""
            )
        )
    else:
        klt_md = ""
    env = harness_environment(
        pdk=pdk,
        ngspice=ngspice_version(),
        repo_root=REPO_ROOT,
        git=prov,
        ngspice_sha256=ngspice_binary_sha256(),
    )
    env_md = "\n".join(
        environment_lines(
            env,
            command="./sim/loop-stability/testbench/run.sh",
            command_suffix=klt_md,
            # DR-0025, Consequences: "New records carry a model-binning line
            # in their Environment section." The harness canonical wording,
            # so every record path renders one wording of the same pin.
            extra=[
                f"- Model binning: deck pins `.options {MODEL_BINNING_OPTION}`"
                " -- gf180mcu bins on the per-finger width W/NF, and the pass device"
                " (`W=2800u nf=40`, i.e. 70 um per finger) resolves to a declared bin"
                " only with it; without it"
                " ngspice hard-errors rather than clamping, so a record either carries"
                " this setting or does not exist (issue #214,"
                " spec/decision-records/DR-0025)",
            ],
        )
    )
    subset = args.subset_reason.strip()
    subset_md = (f"\n  - **Subset reason**: {subset}\n" if subset else "")
    if seeded:
        seeded_md = (
            "\n  - **DC branch seed used at "
            f"{len(seeded)}/{len(grid)} PVT corner(s)**: "
            + ", ".join(f"`{c}`" for c in sorted(seeded))
            + ". Those corners first missed the regulating DC solution and\n"
            "    were re-run once with `.nodeset` cards that start Newton with\n"
            "    `ldo_softstart`/`ldo_ilimit`'s `PASS_GATE` clamps released --\n"
            "    see `dc_seed_lines()` in `sweep.py` and the \"removing the\n"
            "    non-physical DC branch\" comment in the deck. The seed selects\n"
            "    which of the circuit's DC solutions Newton converges to and is\n"
            "    released after the first solve pass; the retry is held to the\n"
            "    same VOUT check as the first attempt, and the raw log for it is\n"
            "    `<corner-id>_dcseed.log`. Every other corner ran unseeded, so\n"
            "    its numbers are directly comparable with earlier records.\n"
        )
    else:
        seeded_md = ""
    subset_md = subset_md + seeded_md
    multi_md = ""
    if multi_cross:
        multi_md = (
            f"\n  - **Multiple 0 dB crossings** detected at {len(multi_cross)} point(s); "
            "the reported phase margin is taken at the first falling crossing. "
            "See the `f0_rising_hz` column of the raw logs.\n"
        )

    # The DR-0008 precondition check (issue #59). Reported as its own verdict,
    # never folded into the DR-0001 PASS/FAIL above.
    worst_res = worst_resurgence_of(rows)
    n_measured_res = sum(1 for r in rows if r.resurgence_db is not None)
    if resurging:
        res_verdict = (
            f"**{len(resurging)}/{len(rows)} points** have `|T|` back above "
            f"{RESURGENCE_MAX_DB:g} dB somewhere above their first 0 dB crossing, "
            f"worst **{res_str(worst_res)} dB** at `{worst_res.corner_id}` / "
            f"{fmt_ma(worst_res.iload_a)} / {fmt_uf(worst_res.ceff_f)} / "
            f"{worst_res.esr_ohm:g} ohm. Where that happens, the phase margin "
            f"tabulated above is read at a crossing that is not the last one, "
            f"and DR-0008's finding is that on this design the crossing sits on "
            f"the far side of a resonance whose right-half-plane pole pair has "
            f"already advanced the phase by ~ +180 deg -- so `180 + phase` "
            f"returns a large positive number for a loop that is oscillating."
        )
    else:
        res_verdict = (
            f"**No point** in this matrix has `|T|` above "
            f"{RESURGENCE_MAX_DB:g} dB anywhere above its first 0 dB crossing "
            f"(worst {res_str(worst_res)} dB, at `{worst_res.corner_id}` / "
            f"{fmt_ma(worst_res.iload_a)} / {fmt_uf(worst_res.ceff_f)} / "
            f"{worst_res.esr_ohm:g} ohm), i.e. every point crosses unity once "
            f"and stays below it. That removes the *necessary* condition for "
            f"the DR-0008 misreading, it does not by itself prove the loop gain "
            f"has no right-half-plane poles."
        )
    resurgence_md = f"""
- **Precondition check (DR-0008 / issue #59): gain resurgence above the first
  0 dB crossing** -- reported and failed **separately** from the two DR-0001
  bars above, and deliberately not folded into the PASS/FAIL column.

  A Bode phase/gain margin is a stability test only when `T(s)` has no
  right-half-plane poles. `design/error_amp.sch` closes a local feedback loop
  inside the amplifier that stays closed when the LDO loop is broken at
  `ERRAMP_OUT`/`PASS_GATE`, so that precondition is a real question here;
  `spec/decision-records/DR-0008-loop-gain-rhp-pole-precondition.md` records
  that it did not hold for the amplifier as committed at `b304bd5`. This row
  is the cheap frequency-domain signature of that failure: `resurgence_db` is
  the largest `|T|` in dB anywhere above the first (falling) 0 dB crossing,
  scanned from a fixed 5% above the crossing (issue #69 -- a constant
  independent of `AC_DEC`, so the value is comparable across records taken at
  different resolutions) so the crossing itself is never reported as its own
  resurgence. For a loop that rolls off monotonically through crossover the
  quantity is negative by construction, which is why the bar is
  **<= {RESURGENCE_MAX_DB:g} dB** with no slack in it.

  {res_verdict}

  This is **necessary-but-not-sufficient** evidence of a right-half-plane pole
  pair: a well-damped but under-margined loop could in principle resurge
  without one. It does **not** replace `sim/amp-selfosc/`, which measures the
  oscillation directly in the time domain and remains the load-bearing check
  per DR-0008. Measured at {n_measured_res}/{len(rows)} points (a point with
  no 0 dB crossing at all has no region above one, and already fails the
  phase-margin bar on its own account).

  By load current:

{chr(10).join(res_tbl)}
"""

    return f"""# Record {record_id}

- **Record ID**: {record_id}
- **Claim**: `{DR0001}` -- stability criterion "worst-corner phase margin
  >= {PM_MIN_DEG:g} deg **and** gain margin >= {GM_MIN_DB:g} dB across the full matrix",
  verified over the ratified `I_load` x `C_eff` x `ESR` x PVT matrix
  (issue #10). This is the stability evidence for the LDO loop; per #10's
  scope note it is *the* phase-margin record, and #12's spec-line testbench
  suite should reference it rather than duplicate a phase-margin testbench.
- **Netlist provenance**: schematic (`design/ldo_core.sch`, via
  `design/netlist/ldo_core.spice`){' -- **DIRTY WORKING TREE at run time; not citable as a clean-tree result**' if dirty else ''}.
  The DUT is the **real** loop: `design/error_amp.sch` (transistor-level,
  Miller-compensated) and `design/ldo_ilimit.sch` (the real limit block), with
  the pass device and the 300k/600k feedback divider from
  `design/ldo_core.sch`. No behavioural amplifier is used. The only
  idealizations in the loop are the ones the other records already name:
  the ideal 1.2 V source this deck drives `ldo_core`'s `VREF` port with,
  standing in for a bandgap block that does not exist yet (issue #174 /
  DR-0021 promoted `VREF` from an internal net to a top-level port; the
  source itself is unchanged, it just lives in the deck now), and `Fbias`
  inside `ldo_ilimit`. The load is an ideal DC current
  source (see "Operating conditions"), which is the conservative choice for a
  stability measurement.
- **Corner matrix run**:
  - Process: {procs}
  - Temperature: {temps_seen} degC
  - Supply: {supplies_seen} V
  - {len(grid)} PVT points x {len(iloads)} load x {len(ceffs)} cap x {len(esrs)} ESR
    = **{len(rows)} loop-gain points** (the full
    {len(PROCESS_CORNERS) * len(TEMPS_C) * 3 * len(ILOADS_A) * len(CEFFS_F) * len(ESRS_OHM)}-point
    grid DR-0001 (plus issue #54's `res_ff`/`res_ss` process corners)
    enumerates, when run with the defaults).{subset_md}
- **Operating conditions**:
  - Load current: {', '.join(fmt_ma(v) for v in iloads)}, modelled as an ideal DC
    current source (infinite small-signal impedance -- the conservative LDO
    stability model; a resistive load would add damping in parallel with the
    output pole and flatter the result). 0 mA means no external load, i.e.
    only the feedback divider's ~6 uA, per DR-0001.
  - Output cap: C_eff in {{{', '.join(fmt_uf(v) for v in ceffs)}}} with
    ESR in {{{', '.join(f'{v:g}' for v in esrs)}}} ohm, in series, at the output
    pin. These are DERATED EFFECTIVE values per DR-0001, not nominal
    component values. The 1 mOhm point is the numerical stand-in for
    "ESR -> 0" (no ESR zero to help), which DR-0001 makes a required point.
  - Enable state: enabled (EN = VIN), steady state.
  - Loop break: `ERRAMP_OUT` -> `PASS_GATE`, the two deliberately-unconnected
    ports `design/ldo_core.sch` exposes. Tian/Middlebrook dual injection
    (series voltage + shunt current), so the reported loop gain is exact
    regardless of the source/load impedance ratio at the break, and the DC
    operating point is the true closed-loop one (the injection source is a
    DC short).
  - Capless operation is **not** swept: DR-0001 scopes it out of the primary
    design as a separate fork.
- **Statistical convention**: N/A (corner-matrix claim, not a distribution
  claim -- no Monte Carlo).
- **Result**:
  - **Overall: {overall}** against `{DR0001}`
    ({n_pass}/{len(rows)} points pass, {len(failing)} fail). This verdict is
    the DR-0001 phase/gain-margin criterion and nothing else; the DR-0008
    precondition check below is reported as its own, separate verdict.
  - **Worst point**: `{worst.corner_id}` at
    I_load = {fmt_ma(worst.iload_a)}, C_eff = {fmt_uf(worst.ceff_f)},
    ESR = {worst.esr_ohm:g} ohm --
    **phase margin {pm_str(worst)} deg** (bar: >= {PM_MIN_DEG:g} deg),
    gain margin {gm_str(worst)} dB (bar: >= {GM_MIN_DB:g} dB),
    crossover {_hz(worst.f0_hz)} Hz, DC loop gain {worst.dcgain_db:.4g} dB.
  - **Best point** (for range): `{best.corner_id}` at
    {fmt_ma(best.iload_a)} / {fmt_uf(best.ceff_f)} / {best.esr_ohm:g} ohm --
    phase margin {pm_str(best)} deg.
  - Phase margin across the whole matrix spans
    {min(pms):.2f} deg to {max(pms):.2f} deg.
  - {margin_counts}{multi_md}

  Per-PVT-corner worst case (worst over that corner's
  {len(iloads) * len(ceffs) * len(esrs)} load/cap/ESR configurations; each
  margin is minimised on its own, so the two may name different
  configurations, and the result covers every one of them),
  sorted worst-first:

{chr(10).join(corner_tbl)}

  Worst case per load/cap/ESR configuration (worst over all {len(grid)} PVT
  points; each margin is minimised on its own, so the two may name
  different PVT corners, and the result covers every PVT point), which is
  where the structure of the failure is visible:

{chr(10).join(cfg_tbl)}
{resurgence_md}
- **Links**:
  - Testbench: `sim/loop-stability/testbench/tb_loop_stability.spice.in`,
    `sim/loop-stability/testbench/sweep.py`,
    `sim/loop-stability/testbench/run.sh`
  - Testbench self-test (validates the Tian extraction, the margin extraction
    and the resurgence extraction against loops with an analytically known
    loop gain -- one monotonic, one deliberately resurging):
    `sim/loop-stability/testbench/tb_tian_selftest.spice`,
    `sim/loop-stability/testbench/selftest.py`
  - Precondition the resurgence row is evidence for:
    `spec/decision-records/DR-0008-loop-gain-rhp-pole-precondition.md`; the
    load-bearing time-domain measurement of the same precondition is
    `sim/amp-selfosc/`
  - Netlist snapshot: `sim/loop-stability/netlist-snapshots/{record_id}.spice`
  - Raw logs (one per PVT point, {len(iloads) * len(ceffs) * len(esrs)} `ROW`
    lines each): `sim/loop-stability/corners/{record_id}/`
  - Full loop-gain curve T(f) at the worst point: `{rel(curve_log)}`
  - Full {len(rows)}-point matrix, machine-readable:
    `sim/loop-stability/records/{record_id}-matrix.csv`
- **Timestamp / author**: {_dt.datetime.now(_dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}, {args.author}
- **Supersedes**: {args.supersedes or '(none -- first record for this experiment)'}

{analysis}
## Environment

Everything needed to re-run this record:

{env_md}
- AC sweep: `dec {args.ac_dec} {F_START} {F_STOP}` per injection, two injections
  per point{'' if args.ac_dec == int(AC_DEC) else f' (**not** the default `dec {AC_DEC}` -- see Subset reason)'}.
  The resolution is part of this measurement, not a performance setting
  (issue #58). Sampling a resonance of quality factor `Q` on a log grid worst
  case (peak midway between two samples, relative detuning
  `d = 10^(1/(2*dec)) - 1`) reads `20*log10(sqrt((2*Q*d)^2 + 1))` dB low, so
  `dec {args.ac_dec}` holds any resonance up to
  **Q ~ {math.sqrt(10 ** 0.1 - 1) / (2 * (10 ** (1 / (2 * args.ac_dec)) - 1)):.0f}**
  to within 1 dB -- a tenth of the {GM_MIN_DB:g} dB gain-margin bar. `dec 50`,
  which every record through `20260802-171044-db620a6` used, held that only to
  Q ~ 11. This is a stated capability, not a proof of sufficiency: no finite
  grid resolves an arbitrarily sharp feature. See "Sweep resolution" in
  `sim/loop-stability/README.md`.

---

Written by `sim/loop-stability/testbench/sweep.py`, in the `sim/README.md`
record format. Append-only: never edit or delete this file -- a re-run or
correction mints a new record-id and points back here via **Supersedes**.
"""
