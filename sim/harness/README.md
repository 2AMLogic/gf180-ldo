# sim/harness — the PVT corner runner

Reproducible ngspice simulation against the gf180mcu PDK. This document covers
**how to run** the harness and **how to write a testbench**.

The *output* of a run — directory layout, record-id format, the summary record
field set, and the append-only rule — is defined by
[`sim/README.md`](../README.md), not here. That convention is authoritative;
this harness exists to produce records that conform to it.

Ported from the pattern ratified in
[2AMLogic/gf180-bandgap](https://github.com/2AMLogic/gf180-bandgap) (issue #2,
PR #23) — see `sim/README.md`'s provenance note for why this repo's evidence
format matches bandgap's Markdown convention rather than reinventing one. The
one deliberate divergence in the harness itself is the **Operating
conditions** record field below, which a bandgap (no load pin) does not need.

```
sim/
  run_corners.py            CLI entry point (stdlib python3, no venv)
  env.sh                    `source sim/env.sh` to export the same PDK to your shell
  selftest.sh               harness acceptance test (unit tests + end-to-end PVT run)
  pdk.json                  committed PDK defaults (variant, extra search roots)
  harness/                  the runner itself (this directory)
  tests/                    harness unit tests (no PDK, no ngspice required)
  .work/                    generated ngspice decks (git-ignored, disposable)

  <experiment-slug>/        one per claim under test -- see sim/README.md
    testbench/              tb.json + netlist fragment      <- you write these
    records/<record-id>.md  append-only summary record     <- a run writes this
```

## Quick start

```bash
python3 sim/run_corners.py --check-env     # is ngspice + the PDK present?
python3 sim/run_corners.py --list          # experiments, corners, corner sets
python3 sim/run_corners.py smoke-bias      # run the full PVT grid, mint a record
bash sim/selftest.sh                       # prove the harness works (writes nothing)
```

## Prerequisites

| Tool | Why | Install |
|---|---|---|
| `ngspice` | simulation | `brew install ngspice` / `apt-get install ngspice` |
| gf180mcu PDK | device models | `pip install ciel==2.6.1 && ciel enable --pdk-family gf180mcu -l gf180mcu_fd_pr f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` |
| `xschem` | schematic capture (optional for simulation) | `brew install xschem` / distro package |
| python3 ≥ 3.9 | the harness | stdlib only, no packages |

See [`docs/environment-setup.md`](../../docs/environment-setup.md) for the full
bootstrap (xschem build-from-source, the pinned gf180mcu hash, and the
`PDK_ROOT`/`PDK` shell convention).

The harness never hardcodes a PDK path. It resolves one, in order:

1. `GF180_PDK_PATH` — the *variant* directory, e.g. `~/.ciel/gf180mcuD`
   (the one containing `libs.tech/`).
2. `PDK_ROOT` (+ `PDK`, default `gf180mcuD`) — the open_pdks / OpenLane convention.
3. `sim/pdk.local.json` — machine-local, git-ignored.
4. `sim/pdk.json` — committed defaults.
5. Built-in search roots: `~/.ciel`, `~/.volare` (retired; pin-checked), `/usr/share/pdk`,
   `/usr/local/share/pdk`, `~/share/pdk`, `/opt/pdk`.

If nothing is found the runner exits 3 with install instructions rather than
producing a misleading result. `sim/run_corners.py --print-env` emits the
resolved paths as shell exports; `source sim/env.sh` applies them so that an
interactive ngspice or xschem session uses the identical PDK. `design/xschemrc`
does not repeat the search: `design/netlist.py` resolves the PDK through
`harness.pdk.find_pdk()` and exports `GF180_PDK_PATH`, `PDK_ROOT` and `PDK`
in the environment xschem runs with, so xschem and the corner runner never
disagree about which install is in use (`design/README.md`, "Exporting the
netlist").

## The PVT grid

`CLAUDE.md` requires PVT corners on every recorded result, and
[`spec/decision-records/DR-0002-input-flavor.md`](../../spec/decision-records/DR-0002-input-flavor.md)
fixes the input at 3.3 V ±10 %. The defaults are baked into `corners.py` and
are what a testbench gets unless its manifest says otherwise:

- **Temperature**: −40, 27, 125 °C
- **Voltage**: nominal ±10 % (3.3 V flavor → 2.97 / 3.3 / 3.63 V)
- **Process**: see below

gf180mcu has no single global corner switch — each device family carries its
own `.lib` section in `sm141064.ngspice`, so a named corner here is a bundle of
six sections (MOS, resistor, BJT, diode, MOS cap, MIM cap):

| Corner | Meaning |
|---|---|
| `tt` | everything typical |
| `ff` / `ss` | every device family fast / slow |
| `fs` / `sf` | fast-N/slow-P and slow-N/fast-P, passives typical |
| `res_ff` / `res_ss` | resistor sheet rho skewed, rest typical |
| `bjt_ff` / `bjt_ss` | BJT skewed, rest typical |

Corner sets: `tt` (1), `mos` (5, the default — pass FET and error-amp MOS
skew), `full` (9 — add this for anything whose accuracy rides on the
feedback divider's resistors, e.g. an accuracy or trim claim).
`full` × 3 temperatures × 3 supplies = 81 operating points, a few seconds.

Each point becomes one `<corner-id>` — `<process>_<temp>c_<supply>v`, the
naming `sim/README.md` ratifies — and one raw log under
`corners/<record-id>/`.

Override any axis from the command line:

```bash
python3 sim/run_corners.py smoke-bias --corner-set full -j 8
python3 sim/run_corners.py smoke-bias --corners tt res_ss --temps -40 125
python3 sim/run_corners.py smoke-bias --supply 5.0 --supply-tol 0.10   # not this design's input (DR-0002 defers 5 V)
```

**Subsets need a reason.** `sim/README.md` requires every record's *Corner
matrix run* field to be the full mandated matrix "unless the record states why
a subset was used". The runner enforces that: if the grid you asked for is
missing a mandated temperature, a mandated supply, or has fewer than three
process corners, it refuses to write a record unless you supply
`--subset-reason '<why>'` (which is copied verbatim into the record), or pass
`--no-write` because you are only debugging.

```bash
# debugging: runs, records nothing
python3 sim/run_corners.py smoke-bias --corners tt --temps 27 --supply-tol 0 --no-write

# a deliberate, justified subset: runs and records, with the reason on the record
python3 sim/run_corners.py smoke-bias --corners tt --temps 27 \
    --subset-reason "nominal-only mismatch sweep; distribution claim, see Statistical convention"
```

### `-j`/`--timeout` on CPU-heavy (Gear-integration) testbenches (#232)

The default `-j` is `harness.klt_grid.DEFAULT_JOBS` — 2 on any multi-core
host, capped for shared dispatch workers (issues #366/#621; `run_corners.py`
adopted it in #626) — and the default `--timeout` is 300 seconds/point. That
pair works fine for most testbenches, which are cheap enough per-point that
even 8-way parallelism on an 18-core host leaves headroom. The hazard sits in
the other direction for a testbench that runs `.options method=gear`
(currently `sim/startup/` and `sim/amp-selfosc/` — grep for `method=gear`
under `sim/*/testbench/` to find any others added later): Gear/BDF
integration is CPU-heavier per point than ngspice's default trapezoidal rule
(see `tb_startup.spice`'s header for a measured 11.7 s CPU/point at
tt/27C/3.30V), and several of those running at once contends hard enough for
CPU on a shared build host that per-point wall time balloons well past the
300 s default. Historical measurement, taken at the pre-#626 8-wide default:
issue #232 measured 27/81 points (33%) hitting a false timeout at
`-j 8 --timeout 300` on an 18-core host, none of which reproduced as a real
convergence problem once `-j` was lowered. #626 removed that default, but not
the hazard — it returns whenever you *raise* `-j` on a shared host. This is
host contention, not evidence of a circuit regression or a harness
correctness bug — do not read a `-j 8 --timeout 300` timeout on one of these
benches as a settling-time regression without first re-running at a lower
`-j`.

For a full corner-set run (e.g. `--corner-set full`, 81 points) on a
Gear-integration testbench, the capped default (`-j 2`) is contention-safe
but correspondingly slower; to go wider, raise `-j` only as far as the host's
other load allows and pair it with a raised `--timeout`:

```bash
python3 sim/run_corners.py startup --corner-set full -j 3 --timeout 900
```

`-j 3` leaves enough per-core headroom that Gear's heavier per-point cost
does not starve sibling ngspice processes; `--timeout 900` (vs. 300 s) is
slack for the rare point that is still legitimately slow under load, not a
relaxation of what counts as "settled". This combination cleanly completed
81/81 points in ~490 s wall time in the #232 investigation, vs. 27/81
timeouts at the then-default `-j 8` on the same host. `-j 3` is a starting
point tuned for an 18-core host with other load on it, not a universal
constant — a quieter or larger host may tolerate `-j 4`-`6`; if you still see
timeouts at `-j 3`, lower `-j` further (the capped default of 2 is the safe
floor) before raising `--timeout` again.

#### `startup` is no longer a ~12 s deck (#409)

The #232 figures above (and `tb_startup.spice`'s "11.7 s CPU" note) predate the
current DUT. Measured 2026-10-12 at tt/27 C/3.30 V, one point, `-j 1`, ngspice-46:

| deck | window | wall |
| --- | --- | --- |
| `_full` branch only | 0.5 ms | 1.0 s |
| `_min` branch only | 0.5 ms | 0.9 s |
| `_short` (near-short) branch only | 0.5 ms | 25 s (24,014 accepted + 11,087 rejected steps; matrix load 22 s) |
| all three branches | 0.5 ms | 95 s |
| all three branches, full 6 ms window | 6 ms | 929.6 s wall / 900.8 s user, PASS |

The near-short branch sits in a ~1 MHz current-limit limit cycle (output current
pulsing 0 to ~0.4 A, ~50 accepted steps per us); ngspice has one global timestep,
so the other two branches pay for it. It is CPU, not host contention (user time
~= wall time), and the 300 s default can never complete this deck. The nightly
`pvt-smoke` single-point run therefore passes `--timeout 2400`. A timeout is still
`ERROR` / exit 2 and its log now keeps ngspice's partial output.

The one-point smoke does not substitute for #345: it is a single nominal
corner, not the full-matrix acquisition / hand-over characterization.

## Writing a testbench

Create `sim/<experiment-slug>/testbench/` with a manifest and a netlist
fragment. The slug is the experiment directory from `sim/README.md`: one per
distinct claim under test, kebab-case.

`tb.json`:

```json
{
  "name": "my-experiment",
  "description": "one line, shows up in --list and in the record",
  "claim": "spec/ldo.md#dropout-voltage",
  "netlist": "my_tb.spice",
  "dut_netlist": "design/netlist/ldo_core.spice",
  "includes": ["../../../design/netlist/error_amp.spice"],
  "nominal_supply_v": 3.3,
  "supply_tolerance": 0.1,
  "temperatures_c": [-40, 27, 125],
  "corners": ["mos"],
  "analyses": ["op"],
  "params": {"iload": "50m"},
  "options": ["reltol=1e-5"],
  "nodeset": {"vout": "1.8", "loop": "0.7"},
  "operating_conditions": {
    "load_current": "50mA (full-load dropout point)",
    "output_cap": "1.0uF, ESR=100mOhm (nominal)",
    "enable_state": "enabled (EN = VIN), steady-state"
  },
  "measure": {"vdrop_mv": "(v(vin) - v(vout))*1e3", "iq_ua": "-i(vsup)*1e6"},
  "checks": {"vdrop_mv": {"max": 300.0, "description": "spec/ldo.md#dropout-voltage target"}}
}
```

`claim` is the default for the record's **Claim** field — the ratified spec
line this experiment substantiates. `--claim` overrides it per run.

`includes` and `dut_netlist` are the two halves of one mechanism: the design
netlists the harness includes for you. The netlist *fragment* (`netlist`
above, see "must not contain" below) may not `.include` anything, so anything
the fragment instantiates has to be named in the manifest. Both are emitted as
harness-owned `.include` lines ahead of the fragment, both are validated
against the same forbidden-directive rule, and both are frozen (path +
sha256, each behind its own header) into the record's single netlist snapshot.

- `includes` (#35) is the list of design cells — paths relative to the
  `testbench/` directory, e.g. `["../../../design/netlist/error_amp.spice"]`.
- `dut_netlist` (#12) *designates* which design netlist is the thing under
  test, written **repo-root relative** (e.g.
  `design/netlist/ldo_core.spice`). It is included first, and the record names
  it separately: the **Netlist provenance** field reads *schematic* normally
  and **extracted** when the path lives under `layout/` — that is how #16's
  post-layout re-run is recorded. Being repo-root relative is what makes it a
  usable CLI knob: `--dut-netlist PATH` re-points one manifest at a different
  netlist source per run (the same pattern as `--claim`) without forking the
  testbench. Naming the same file in both places includes it once.

Omit both for a testbench that instantiates only PDK primitives (e.g.
smoke-bias); omit just `dut_netlist` for a testbench that drives a design cell
without designating a DUT of its own (e.g. amp-openloop).

**`nodeset` (#40) biases the initial DC operating-point guess, without
constraining the converged answer.** A closed, high-gain feedback loop driven
from ngspice's default all-zero initial guess can have more than one
KCL/KVL-satisfying fixed point — plain Newton-Raphson can converge
"successfully" onto a non-physical one (e.g. the pass device latched off, with
an ideal current-sink load forcing the output rail to tens of volts to satisfy
KCL through parasitic leakage) instead of falling back to gmin/source
stepping, because it never fails to converge in the first place. `nodeset`
renders as `.nodeset v(<node>)=<value> ...`; pick values from a corner that
already converges to the physical solution (e.g. by adding a `print
v(<node>)` to a generated deck under `sim/.work/<slug>/<run-id>/` and
re-running it by hand with `ngspice -b`). It is a hint, not a constraint — it
only affects which basin of attraction the solver starts in. It is not a
universal fix: for a testbench that also sweeps load current or PVT supply
inside one deck (a `.dc`/`.tran` sweep, or several DUT instances sharing one
deck), a single nodeset value tuned to one bias point may still leave some
grid points on the wrong root, in which case treat that as a genuine open
problem per `sim/README.md` (see #40) rather than as evidence.

**Compliance-limited load sinks (#46) delete the *sink-sustained* unphysical
root instead of biasing the solver away from it.** (That qualifier is load
bearing and was added by #304 — see "What the bound cannot reach" below for
the sub-ground states it does *not* delete, and why no choice of knee can.)
`nodeset` above is a *hint* — for a
testbench that sweeps load current or PVT supply inside one deck (a
`.dc`/`.tran` sweep, or several DUT instances sharing one deck), a single
nodeset tuned to one bias point was found (#40, #46) to still leave a
persistent tail of grid points on the wrong root. The root cause: an ideal
current-sink load (`Iload VOUT 0 DC 50m`) demands its commanded current at
*any* terminal voltage, including tens of volts below ground — a genuine
second KCL/KVL-satisfying DC solution in which the pass device is off and
the sink pulls VOUT deeply negative to draw its current through forward-biased
substrate junctions in the PDK device models. No real load does that: a real
load stops sinking current once its terminal drops to (or below) its own
ground reference. Replacing the ideal sink with a **compliance-limited**
behavioral sink encodes that physical fact directly into the deck, so the
unphysical branch has no solution to converge to in the first place — this
is a stronger fix than a nodeset hint, and (unlike a nodeset) it is
insensitive to the sweep's or the multi-instance deck's own initial bias:

```spice
Vilc ILC 0 DC 1m
@BLOAD@
Vlmeas NLOAD 0 DC 0
```

`@BLOAD@` is a hole, not text a deck types: `sim/harness/load_sink.py` is the
one definition of the `Bload` card (#637), and every consumer of a deck
fragment fills it (`Testbench.fragment_text()`; the quiescent-current
`klt_body.spice` through `load_sink.render`). Rendered, it is

```spice
Bload VOUT NLOAD I = 'v(ilc) * 0.5 * (1 + tanh((v(vout) - 0.2) / 0.05))'
```

The variants are tokens, not retyped expressions: `@BLOAD_VIN_GATED@` adds the
supply gate `0.5 * (1 + tanh((v(vin) - 2.0) / 0.05))` (#478; only
`psrr-vs-freq-50ma` uses it), and `@BLOAD_FULL@` is the
`Bload_full VOUT_FULL NLOAD_FULL` instance of the three-instance
quiescent-current deck. Parameters live in `load_sink.bload()`: element-name
suffix, `vout`/`nload` node names, and `supply_gate` (the opt-in supply node).
Putting the gate on another bench is a token rename in its deck plus its own
PVT evidence; `sim/tests/test_load_sink.py` pins the rendered text.

- `Vilc` carries the *commanded* load current as a voltage (1 V == 1 A) —
  a control node only, so a `.dc`/`.tran` sweep of the load can drive it
  directly (`dc Vilc 1m 50m 49m`, or a `PWL` for a transient step) in place
  of sweeping/stepping the old `Iload` source.
- `Bload` is a behavioral current source that draws `v(ilc)` amperes out of
  `VOUT` through the ammeter `Vlmeas`, scaled by a smooth compliance factor
  `f(VOUT) = 0.5*(1 + tanh((VOUT - 0.2) / 0.05))` that is 1 for `VOUT` well
  above ground and 0 at or below it. At `VOUT >= 1.0 V` (this design's
  entire useful output range), `1 - f < 1.3e-14` and `df/dVOUT < 5.1e-13`
  per volt — under `2.6e-14 S` of small-signal conductance even at 50 mA,
  and smaller by another 14 orders of magnitude at the ~1.8 V the design
  actually regulates to. The sink is therefore an ideal current sink to well
  past double precision everywhere the design operates, including in
  small-signal (AC) analyses, where that residual conductance is negligible
  compared to the loop's own output impedance. (Pick the `0.2 V` knee and
  `0.05 V` softness to sit well below the lowest output voltage a deck
  legitimately visits — including transient undershoot — so the bound never
  engages on a real operating point.)
- `Vlmeas` is a zero-volt ammeter: `i(vlmeas)` reads the *actually delivered*
  current, so a testbench should measure and check it against the commanded
  value (e.g. `iload_50ma_ma: "i(vlmeas)[1]*1e3"`, checked with a tight
  `min`/`max` band) rather than assume compliance held. This is what turns
  "the sink is ideal to 1.3e-14" from a claim into a per-corner-checked fact.
  Pair it with a `vout`-range check where the deck has one (`dc_vout_v`,
  `vout_full_v`) so a record asserts *both* that the sink stayed ideal and
  that the solver landed on the physical root. The two together are also a
  *discriminator*, not just two checks: a sub-ground `vout` reported
  alongside the **commanded** load current is the sink-sustained root this
  section deletes, while a sub-ground `vout` reported alongside **zero**
  delivered current (`i(vlmeas) = 0`) is a state the sink was never in a
  position to delete — see immediately below.

Two properties of the fix are worth knowing, both established by hand at
`tt_27c_3.30v` under #46 and reproducible with `ngspice -b` on a deck under
`sim/.work/<slug>/<run-id>/`:

- **It is analysis-order independent, which a `nodeset` is not.** ngspice's
  `ac` command solves its own operating point, so an `.op` listed before it
  does not steer it. With the old ideal sink, running `ac` cold gives
  `vdb(vout)@1kHz = +25.2 dB` — a small-signal expansion about the sub-ground
  root, i.e. PSRR = −25 dB — while `op` *then* `ac` happens to recover
  `−77.91 dB`. With the compliance-limited sink both orderings give
  `−77.91 dB`. The unphysical root is gone, not merely avoided by a lucky
  initial guess.
- **In a multi-instance deck the artifact is not confined to the instance
  that has the sink.** `sim/quiescent-current/` runs three `ldo_core`
  instances in one `.op`; only `_full` has a load. With the old ideal sink
  `_full` sat at `vout_full = −28.65 V`, *and* the unloaded `_en` instance
  was also off its physical root (`vout_en = 1.014 V` with `fb = 0.677 V`,
  nowhere near its 1.2 V reference). All instances share one Newton
  iteration over one matrix, so a pathological branch drags its deck-mates
  with it — do not assume a sibling measurement is trustworthy just because
  its own sub-circuit looks innocent.

**What the bound cannot reach (#304): a sub-ground `.op` reported with
`i(vlmeas) = 0` is outside the sink's reach by construction.** Below its
knee the sink contributes *exactly* zero current and zero conductance —
`f(VOUT) = 0.5*(1 + tanh((VOUT − 0.2)/0.05))` underflows to `0.0` in IEEE
double for every `VOUT ≤ −0.7530773732699249 V`, because `tanh` of anything
past `−19.06` rounds to `−1.0` exactly. The load network is then
electrically *absent* from
the DC equations at that node: `Bload` is 0 A, and `Resr`/`Cout` are a DC
open. Whatever the solver reports down there is a property of the DUT
netlist plus its supplies alone, and **no reparameterisation of the load can
delete it**, because the load has no term left in the equations to remove.

The worked case is `sim/psrr-vs-freq` at `fs_125c_3.63v` in record
`20260923-084323-a6c95f8` — `dc_vout_v = −64.75 V`, `dc_iload_ma = 0`,
`psrr_1k_db = 0.0013`. Both harness-integrity checks caught it. It
reproduces only against that record's DUT netlist; on the netlist committed
since (DR-0033's resistor flavours, DR-0034's pass-device resize), the same
corner converges to the physical root — record
`20260923-233113-1a8fcf7` has it at `dc_vout_v = 1.7991 V`,
`dc_iload_ma = 1`. To reproduce the failing state:

```bash
git show a6c95f8:design/netlist/ldo_core.spice \
    > sim/.work/ldo_core_a6c95f8.spice        # sha 53827e92…
python3 sim/run_corners.py psrr-vs-freq --corners fs --temps 125 --no-write \
    --dut-netlist sim/.work/ldo_core_a6c95f8.spice
```

What it is, measured rather than assumed:

- **It is not a compliance-tightness problem.** At the reported state the
  bound is already *maximally* engaged (`f = 0.0` exactly, `i(vlmeas) = 0`).
  Re-running the corner with `(knee, softness)` of `(0.5, 0.05)`,
  `(1.0, 0.05)`, `(0.2, 0.01)`, `(0.2, 0.002)`, `(0.5, 0.01)` and
  `(1.0, 0.2)` all land on the physical root — but so does the strictly
  **looser** `(0.05, 0.2)`. A bound that "fixes" the corner by being loosened
  is not the mechanism; it is a perturbation of the solver's path. **Do not
  tune the knee against a failing corner** — it is coin-flipping, and it
  leaves the section's guarantee false everywhere else.
- **It is not a second physical solution either — it is not a solution at
  all.** Three independent measurements, all on the unmodified deck:
  1. *Every* element attached to `VOUT` is evaluated as feeding current
     *into* it at the accepted point (the pass PFET at `Vgs = 1.4e−4 V` and
     `|Vds| = 68.4 V` — far outside a 3.3 V device's validity — is evaluated
     at `Id = 959 µA`; the feedback divider adds `72 µA`; `FB`, `ISNS` and
     `VTH` all sit *above* `VOUT`), while the only element that could absorb
     any of it is evaluated at exactly `0 A`. A node with strictly positive
     net injection is not a DC solution.
  2. The answer is **seed-dependent**: seeding `.nodeset v(vout) = −64.75`
     converges to `−64.7147`, and re-seeding *that* value converges to
     `−64.7800` — two "answers" 65 mV apart, which is exactly
     `reltol × |V| = 1e−3 × 64.75 V`, the slack SPICE's *relative*
     convergence test allows at a node that far from ground.
  3. Seeded directly on the state so the solver starts on it, **one decade
     of `reltol` destroys it**: at `reltol = 1e−3` plain Newton accepts it
     without even entering the continuation ladder; at `1e−4`, `1e−5`,
     `1e−6` (and with `abstol = 1e−15 vntol = 1e−9`) the deck cannot
     converge there at all and returns the physical root.

  So the mechanism is the **DC continuation path**: `Dynamic gmin stepping`
  — the ladder's *first* rung (see "DC continuation-ladder attribution",
  #301) — walks out to a deeply sub-ground excursion and is told it has
  converged by a relative test that is worth ~1 mA of KCL residual out
  there. Consistent with that, every perturbation of the path alone, with
  the sink untouched, returns the physical root: `gminsteps=0` (drops
  straight to source stepping), `gminsteps=20`, `gmin=1e−13`, `reltol=1e−4`,
  `noopiter`, `.nodeset v(vout)=1.8` — and so does inserting a 0 V ammeter
  in the DUT's output lead, which is an electrical no-op.
- **Do not "fix" it with a load-side clamp.** The tempting next step — have
  the load *source* current below ground, modelling a real load's ESD/body
  diode — makes things strictly worse, and was measured:
  `Bclamp 0 VOUT I = '1.0*(−0.5−v(vout))*0.5*(1+tanh((−0.5−v(vout))/0.05))'`
  makes the deck converge to `VOUT = −0.4994 V` **from a cold start**
  (measured at the same `fs_125c_3.63v` on the `a6c95f8` DUT netlist), and
  it is robust there in a way the state above is not: the whole
  continuation ladder fails out at it (dynamic gmin → true gmin → source
  stepping) instead of escaping, and every sub-ground seed probed
  (`−0.2`, `−0.6`, `−64.75`) lands on the same value to eight digits
  (`−0.49938898 V`) rather than drifting by `reltol × |V|`. What it does
  *not* do is remove the physical root — it adds a **second** one that an
  unbiased start falls into: with the clamp installed,
  `.nodeset v(vout)=1.8` still returns `dc_vout_v = 1.7991029 V`,
  `dc_iload_ma = 1`. So the clamp trades a fragile numerical artefact for a
  robust, genuine unphysical root, and buys nothing. The reason is
  structural: with `VOUT` forced, this DUT sources ~76 mA anywhere below its
  regulation point (loop saturated, pass device on), so *any* continuous
  load current that rises from 0 above ground to something large below it
  must cross 76 mA somewhere below ground — and every crossing is a root.
  The as-built sink absorbs *nothing* below its knee, so there is no
  crossing and that whole family stays deleted (seeding `v(vout)` at `−0.2`
  or `−0.6` returns the physical root).

**The reusable part — how to tell a false convergence from a genuine second
root.** Re-solve the deck *seeded on the reported state*
(`.nodeset v(<node>)=<reported value>`) at `reltol = 1e-3` (as-shipped) and
again at `1e-4`. A genuine root survives both and lands on the same value to
several digits; a false convergence is accepted only by the looser test and
evaporates at the tighter one. Seed-sensitivity is the corroborating tell: a
genuine root is seed-independent to machine precision, a false one moves by
about `reltol × |V|`. Run it before writing "second physical solution" in a
record or a decision record — and keep the verdict out of the shipped deck:
tightening `reltol` deck-wide to suppress one corner is a repo-wide
numerics change that would move every recorded number, so it belongs in an
issue of its own, not in a deck fix.

This is a **testbench fix, not a harness-mechanism change** — no new
manifest field or runner code is needed, it is plain SPICE inside the
netlist fragment, so it composes with everything else `nodeset` and this
section describe. Reach for a compliance-limited sink instead of (or in
addition to) a `nodeset` hint whenever a deck's load sink is an ideal
current sink and the deck sweeps load/PVT/multiple instances in one run; a
`nodeset` alone remains the right (cheaper) tool for a single-instance
`.op`-only deck like `sim/dropout-vs-load/`. A deck that loads the DUT
**resistively** (e.g. `sim/startup/`) has no unphysical branch to begin with
and needs neither.

**Gotcha: `vdd_val`/`vdd_nom` are `.param`s, not vectors — reference the node
instead.** They work fine substituted into the *netlist fragment* itself
(`Vsup VIN 0 DC {vdd_val}`, standard SPICE `.param` substitution), but a bare
`vdd_val` inside a `measure`/`analyses` expression (evaluated by the control
block's `let`, not by SPICE's own parser) fails with `RHS "..." invalid` —
`let` only resolves plot vectors. Use the corresponding circuit node instead
(`v(vin)` gives the identical numeric value, since the fragment already tied
`VIN` to `{vdd_val}`).

`operating_conditions` is this repo's one addition to bandgap's convention
(see `sim/README.md`'s "LDO-specific extensions"): a free-form map rendered
verbatim as the record's **Operating conditions** field. Required whenever the
claim depends on load or the output network (dropout, load/line regulation,
stability, transients, startup — i.e. most LDO spec lines); omit only for
claims that are provably load-independent, and then say so explicitly, e.g.
`"operating_conditions": {"note": "N/A -- reference-only, output disconnected"}`.
A run's evidence record renders whatever keys are given (`load_current`,
`output_cap`, `enable_state`, or any other free-form key); if the manifest
supplies nothing at all, the record says so rather than silently omitting the
field. `--operating-conditions key=value` (repeatable) overrides/extends the
manifest per run, the same way `--claim` overrides the manifest's `claim`.

The netlist is a **fragment**, not a complete deck. It must not contain
`.include`, `.lib`, `.temp`, `.control`, `.endc` or `.end` — the harness owns
all of those, which is what lets one netlist sweep the whole grid unedited.
The loader rejects fragments that break this rule instead of silently pinning
every corner to 27 °C. The harness hands the fragment:

| Parameter | Value |
|---|---|
| `vdd_val` | supply for this PVT point |
| `vdd_nom` | nominal supply, for ratio measurements |
| `temp_c` | temperature for this PVT point (also applied via `.temp`) |

Each `measure` entry becomes `let m_<name> = <expr>` followed by `print` inside
the control block, so the expression must reduce to a **scalar**: fine for
`op`; for `tran`/`ac` reduce with `maximum()`, `mean()`, `v(out)[0]`, etc.

`checks` are evaluated after the sweep:

| Key | Applies to | Meaning |
|---|---|---|
| `min` / `max` | every point | hard limit; failure names the offending corner-id |
| `max_spread_pct` | the grid | `(max−min)/\|mean\|` must stay under the limit |
| `min_spread_pct` | the grid | must *exceed* it — asserts the sweep really moved |

`min_spread_pct` is a harness-integrity check: if `.temp` or a `.lib` section
silently failed to apply, a strongly PVT-sensitive measurement would come back
flat, and this catches that instead of reporting a suspiciously perfect result.

**Both spread kinds need at least two completed points to mean anything**
(issue #253). A spread over a single sample is not small, it is *undefined* —
`max` and `min` are the same number by construction, so `spread_pct` is 0 for
every measurement regardless of the DUT. On such a grid the harness therefore
**waives** spread checks rather than deciding them: it prints

```
CHECK WAIVED vbe min_spread_pct=20 not evaluated (spread is undefined over 1 completed point; needs at least 2)
```

annotates the `status:` line, and renders a "Grid-level checks NOT evaluated"
note into any record it writes. The waiver is gated on the **sample count**,
never on the observed value, so two points that happen to measure the same
number are still a genuine `min_spread_pct` failure — the "grid never moved"
regression this check exists for is still caught. Any grid of two or more
points (including every `corners: ["full"]` manifest, and every mandated
81-point matrix) waives nothing and is graded exactly as the table above says.

This is what makes single-point invocations usable — `sim/selftest.sh --quick`,
the one-point `startup` smoke in `.github/workflows/pvt-smoke.yml`, and ad-hoc
debugging runs like DR-0019's `--corners ff --temps 125 --supply 3.63
--supply-tol 0`. Their verdict covers the per-point bounds only; read it as
"every bound held", never as "PVT plumbing is proven to move".

## What a run writes

One run mints one `<record-id>` (`<YYYYMMDD>-<HHMMSS>-<short-git-sha>`). Two
files reach the repo
([DR-0041](../../spec/decision-records/DR-0041-new-evidence-bytes-go-to-the-artifact-store-git-keeps-manifests.md);
`sim/README.md`, "Stored evidence", is the full convention):

| Path | Contents |
|---|---|
| `records/<record-id>.md` | the append-only summary record (the fields from `sim/README.md`, including the LDO-specific Operating conditions field, plus an Environment section with PDK / ngspice / harness / git provenance and the per-corner model sections) |
| `manifests/artifacts/<experiment-slug>-<record-id>.manifest.json` | one entry per stored file below: `sha256`, `size`, `kind`, `producer`, its `artifact:<key>` `uri` and the logical `name` the file would have had under `sim/` |

The netlist snapshot and the raw logs are not committed. The run stages them,
in the repo's relative layout, under the git-ignored
`sim/.work/.stage/<experiment-slug>/sim/<experiment-slug>/` and stores them
through `klt artifact put` (`harness/evidence_store.py`):

| Name | Contents |
|---|---|
| `netlist-snapshots/<record-id>.spice` | frozen copy of the testbench fragment as ngspice saw it (`@BLOAD@` sink holes filled), with two labelled sha256 lines: `committed` (the fragment file on disk) and `rendered` (the exact bytes printed beneath the header) |
| `corners/<record-id>/<corner-id>.log` | raw ngspice output, one file per PVT point |

Those two paths are manifest `name`s, not files in the repo. To re-hash each
through the broker, run `klt artifact verify <manifest>`. Evidence already
committed under `netlist-snapshots/` and `corners/` is not moved, and other
record kinds still commit some files there; `sim/README.md`, "Stored
evidence", says which.

Nothing is ever overwritten: the runner refuses to write over an existing
record or snapshot, and mints a later record-id if one is somehow already
taken. Corrections and re-runs get a new record-id and reference the prior one
with `--supersedes <record-id>`. Do not edit or delete anything under
`records/`, `netlist-snapshots/` or `corners/`, or a manifest under
`manifests/artifacts/` — see the append-only rule in `sim/README.md`.

A run taken against a dirty working tree says so in the record's **Netlist
provenance** field and is not citable as a clean-tree result. Git state is
sampled *before* the run starts (the run itself writes new evidence files
into the tracked tree, which would otherwise always self-report as dirty).

Exit codes: `0` pass · `1` a check failed · `2` a simulation failed or did not
converge · `3` environment problem (no ngspice, no PDK, bad manifest,
unjustified PVT subset) · `10` the evidence store refused the run, before
simulating or at the put: nothing is committed and the staged bytes are kept.

### DC solve path attribution (#301)

Every corner is also attributed to the rung of ngspice's DC continuation
ladder its operating-point solve landed on — `direct` (the first-guess
Newton pass converged), `dynamic-gmin`, `true-gmin`, `source-stepping`, or
the last-resort `pseudo-transient`. It shows up in three places:

- the live progress line, as `[dc:<rung>]` on every corner;
- a `dc path` column in the record's per-corner Result table, suffixed
  `(xN)` when one log held several solves (a `dc` sweep runs one per swept
  point);
- a **DC solve path** census under the spread table, and a machine-readable
  `record["dc_paths"]` / per-point `record["points"][i]["dc_path"]`.

This asserts nothing and changes no deck. Its job is to make "the solver
moved" attributable rather than silent: issue #301 measured
`sim/quiescent-current`'s verdict flipping between two DUT netlists that are
electrically identical on that bench to six significant figures, purely
because one marginal corner changed rung. See `sim/README.md` → "A verdict
can move without the circuit moving" for how to read it (and for why tuning
a deck's `.nodeset` against a rung is the wrong response).

`runner.classify_dc_path(text)` is the whole mechanism and takes one
argument: a corner's combined ngspice stdout+stderr. `run_point()` — the
generic grid path every manifest-driven bench uses, `quiescent-current`
included — calls it automatically. A sweep testbench with its own driver
(`sim/loop-stability`, `sim/soft-start-loop-gain`) can adopt it by calling
`classify_dc_path()` on the text `run_ngspice_deck()` already returns; there
is nothing bench-specific to port, and no such bench has been migrated yet.

Generated decks land in `sim/.work/<experiment-slug>/<record-id>/` and are
git-ignored, so a failing corner can be reproduced by hand with
`ngspice -b sim/.work/<slug>/<record-id>/<corner-id>.spice`.

## smoke-bias

`sim/smoke-bias/` is the harness acceptance test, not a circuit deliverable and
not a spec claim (its `operating_conditions` says so explicitly — see
`testbench/tb.json`). Three independent branches, each proving a different
part of the plumbing:

1. an ideal resistor divider — must read exactly 0.5·vdd at all 81 points,
   proving parameter substitution and measurement parsing;
2. a PDK `ppolyf_u` resistor into a diode-connected `nfet_03v3` — proves the
   MOS and resistor `.lib` sections load and actually change between corners;
3. a diode-connected `npn_10p00x10p00` at 10 µA — Vbe is strongly CTAT, so it
   proves `.temp` and the BJT corner take effect.

Run it directly, or via `bash sim/selftest.sh` which also runs the unit tests
first and skips (rather than fails) the end-to-end stage when the PDK/ngspice
are not installed.
