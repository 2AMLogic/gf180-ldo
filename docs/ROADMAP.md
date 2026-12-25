# gf180-ldo roadmap

A low-dropout regulator on the gf180mcu open PDK, built on xschem, ngspice and
klayout-tools, with every claim backed by a committed testbench.

Live status is in `WORK_PLAN.md` (issue labels and state), `signoff/README.md`
and `signoff/records/t1-tier-report.json` (the T1 items) and
`sim/CHARACTERIZATION.md` (the spec rows).

This file says what comes next and why. The generated `WORK_PLAN.md` and the
graded [`signoff/records/t1-tier-report.json`](../signoff/records/t1-tier-report.json)
win where they disagree with it.

## Now

No items. The operator restates this section.

## Next

- **Re-land the VIN-referenced soft-start ramp ceiling on the current DUT**
  (#302, DR-0035 and DR-0039; PR #344 is parked and conflicting). Done when
  `sim/psrr-vs-freq` and `sim/psrr-vs-freq-50ma` pass 45/45 and clean-tree
  startup, quiescent-current and loop-stability runs exist on the changed DUT.
  Targets PSRR and Line reg; releases #327, #345 and #346.
- **One H-Res poly flavour per die** (#312, PR #347 parked): `error_amp` still
  mixes `ppolyf_u_1k` and `ppolyf_u_3k` on `main`. Releases the error
  amplifier layout (#284), the LVS flavour check (#324) and the `klt yield`
  campaign for item 6 (#449).
- **Sub-block layouts**: error amplifier (#284, after #312), current limit
  (#290) and soft start (#291), both after #320. Each is done when its cell is
  registered in `layout/drclvs.py` and its `--cell` run reads DRC clean and
  LVS MATCH.

## Later

- **Top-level assembly** (#288, epic #173): needs #284, #290 and #291. Answers
  whether the as-built core area meets the < 0.1 mm2 Area row. Delivers items
  2, 3, 4 and 11 (#524).
- **Post-layout re-verification** (#16): needs #288. Which rows regress on the
  extracted netlist, and does each go back to layout or to a decision record.
- **Low-ESR recompensation** (#501): can the 50 mA loop be stable with a bare
  ceramic output capacitor at the DR-0034 pass width without a new topology.
- **Startup speed and standing current** (#212, #259, #43): what startup
  current budget at 1 uF the Startup row should state.
- **Challenge #5 maturation** (#170): follows #173.

## Blocked and waiting

- **Load-transient row** (#483, PR #502): narrowing the test condition to
  ESR >= 200 mOhm is a ratification PR, not mergeable on review alone; the
  1 uF evidence it asked for landed in PR #564.
- **Bias generator evidence** (#320): held until the batch submission path
  exposes job state and retains results.
- **PR #344** (#302) is held until the runs listed under Next exist on a
  clean tree.

## Not planned

- On-chip thermal shutdown or foldback (README notes 5 and 9), and an
  output-noise bound (waived, README note 7).
- Replacing `error_amp` or the pass-array generator with a sibling block's
  (DR-0038, DR-0040).
- Relaxing a ratified row to make a result pass; that takes a decision record.
