#!/usr/bin/env python3
"""Soft-start transient matrix through ``klt sim`` (issue #320).

    python3 sim/soft-start/testbench/klt_run.py --record-id <id> \\
        [--dut design/netlist/ldo_core.spice] [--baseline-ref origin/main] [--only tt,27,3.30] \\
        [--wait-for-capacity SECONDS]

Requests per DUT, covering the same 163 points run.sh does:

* ``main``  -- 1 uF / 100 mohm / 36 ohm over the 63-point matrix;
* ``extra`` -- the five run.sh EXTRA_CAPS configurations, each submitted as
  its own 1-instance request over the 20-point bracketing subset
  {tt ff ss res_ff res_ss} x {-40, 125 C} x {2.97, 3.63 V} and staged into
  ``extra-c<k>/``. Five instances in one 9 ms transient cannot fit the
  fleet's per-unit ceiling (one such unit measured 3127 s against a 3480 s
  ``timeout_s`` that is already the 1-unit maximum -- issue #738), so the
  deck shape is one instance per request, not five in one transient. With
  ``--backend batch`` every request of the invocation is in flight at once,
  and ``--wait-for-capacity`` (``batch.capacity_wait_s``, 600 s by default)
  is how long each one keeps re-launching through a fleet capacity refusal.
  A DUT's run that still fails is reported with its configuration, job id and
  refusal trail once every solved run's rows are staged; re-running the same
  command submits only what is missing.

Measurement definitions are tb_soft_start.spice.in's own ``meas`` lines,
moved to top-level ``.meas`` cards; ``slope_vpms`` is 1.0 V over
t(1.4 V) - t(0.4 V) exactly as summarize.py computes it. Not ported:
``dvout_min`` (its 105 us .. 8 ms window cannot be expressed as one scalar
expression in klt's single .control block without also catching the disable
edge) -- ``dvout_max`` is taken over the whole 9 ms window, which for a rising
startup is the same maximum. With ``--baseline-ref`` both DUTs run on the
same backend. Those bytes land in the git-ignored staging tree
``sim/.work/.stage/soft-start/`` (DR-0044, issue #646), never under
``sim/soft-start/corners/``: a run becomes evidence only when
``sim/run_store_evidence.py --kind corners`` mints it, committing the
manifest, the hand-written Markdown record and the ``klt-report.json``
envelopes; an unminted run leaves the tree clean. A record sharded with
``--process`` spans several invocations: every shard accumulates into the
same staged record, and the mint runs once, after the last shard (the store
refuses a second mint of the same record id).
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "sim"))
from harness import deck  # noqa: E402
from harness import klt_batch as kb  # noqa: E402
from harness import tb_adapter  # noqa: E402
from harness.klt_ab import (ABError, add_ab_args, discard_summary_rows, run_ab,  # noqa: E402
                            stale_tags, write_summary_csv)

MAIN = [("1u", "0.1", "36")]
EXTRA = [("0.33u", "0.001", "36"), ("0.33u", "0.5", "36"), ("4.7u", "0.001", "36"),
         ("4.7u", "0.5", "36"), ("1u", "0.1", "1e9")]
EXTRA_AXES = {"process": ("tt", "ff", "ss", "res_ff", "res_ss"), "temps": (-40, 125), "supplies": (2.97, 3.63)}


def body(configs) -> str:
    tmpl = (HERE / "klt_body.spice.in").read_text()
    head, rest = tmpl.split("*BEGIN-INSTANCE\n")
    inst, tail = rest.split("*END-INSTANCE\n")
    blocks = []
    for k, (cout, esr, rload) in enumerate(configs, 1):
        blocks.append(deck.render(inst, {
            "K": str(k), "COUT": cout, "ESR": esr, "RLOAD": rload,
        }, source="klt_body.spice.in instance block"))
    return deck.require_substituted(
        "\n".join([kb.DESIGN_PARAMS, kb.WNFLAG, head + "".join(blocks) + tail]),
        source="klt_body.spice.in")


def measurements(n: int) -> list:
    out = []
    for k in range(1, n + 1):
        vo, x = f"v(vout{k})", f"xdut{k}.xsoftstart"
        cards = {
            "t_v04": f"WHEN {vo}=0.4 RISE=1",
            "t_v14": f"WHEN {vo}=1.4 RISE=1",
            "t_startup": f"TRIG v(en) VAL=1.4 RISE=1 TARG {vo} VAL=1.764 RISE=1",
            "vout_max_en": f"MAX {vo} FROM=101u TO=8m",
            "vout_settled": f"FIND {vo} AT=7.9m",
            "icap_peak_a": f"MAX i(vcmeas{k}) FROM=100u TO=8m",
            "isup_peak_a": f"MAX i(vamm{k}) FROM=100u TO=8m",
            "ssr_end": f"FIND v({x}.ssr) AT=7.9m",
            "hg_end": f"FIND v({x}.hg) AT=7.9m",
            "vout_pp_late": f"PP {vo} FROM=7.5m TO=7.9m",
            "vout_off_tran": f"FIND {vo} AT=8.9m",
            "ssr_off_tran": f"FIND v({x}.ssr) AT=8.9m",
        }
        for name, spec in cards.items():
            out.append({"name": f"{name}_{k}", "spice": f".meas tran {name}_{k} {spec}"})
        out.append({"name": f"dvout_max_vpms_{k}", "expr": f"vecmax(deriv({vo}))*1e-3"})
    return out


def job(name, dut, configs, axes, wait_s: int = kb.DEFAULT_CAPACITY_WAIT_S) -> kb.Job:
    # stage_model_inputs: a record that claims the pinned open_pdks revision
    # (sim/harness/pdk.py) must show `worker_environment.pdk.models_staged:
    # true` (sim/README.md) -- the ship-this-host's-models route, not a trust
    # me about /opt/pdk. The 20261118 re-qualification first ran without it:
    # the fleet image happened to carry the pin, but the envelope must prove
    # the models, not the image's current mood.
    return kb.Job(name=name, body=body(configs), dut_netlist=dut,
                  analysis={"kind": "tran", "args": "1u 9m"},
                  measurements=measurements(len(configs)), timeout_s=3480,
                  stage_model_inputs=True, batch={"capacity_wait_s": wait_s}, **axes)


def derive(v: dict, k: int) -> dict:
    g = lambda n: v.get(f"{n}_{k}")  # noqa: E731
    d = {}
    if g("t_v04") is not None and g("t_v14") is not None:
        d["slope_vpms"] = 1.0 / ((g("t_v14") - g("t_v04")) * 1e3)
    for n in ("t_startup",):
        d[f"{n}_ms"] = None if g(n) is None else g(n) * 1e3
    d["icap_peak_ma"] = None if g("icap_peak_a") is None else g("icap_peak_a") * 1e3
    d["isup_peak_ma"] = None if g("isup_peak_a") is None else g("isup_peak_a") * 1e3
    for n in ("vout_max_en", "vout_settled", "ssr_end", "hg_end", "vout_pp_late",
              "vout_off_tran", "ssr_off_tran", "dvout_max_vpms"):
        d[n] = g(n)
    return d


def wait_seconds(text: str) -> int:
    """``--wait-for-capacity``'s value; klt refuses a negative one, but only
    after a resumed run has already dropped its retained shard map."""
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more seconds, got {value}")
    return value


def main(argv=None, *, preflight=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_ab_args(ap, REPO)
    ap.add_argument("--part", choices=("main", "extra", "both"), default="both")
    ap.add_argument("--process", default=None,
                    help="shard: run one process corner only (e.g. tt); output goes to <part>-<process>/ "
                         "so each batch job stays under the fleet's 3600 s whole-job ceiling")
    ap.add_argument("--wait-for-capacity", type=wait_seconds, default=kb.DEFAULT_CAPACITY_WAIT_S, metavar="SECONDS",
                    help="batch.capacity_wait_s of every request: how long klt re-launches a job the "
                         "fleet refuses for capacity (batch_no_capacity, batch_concurrency_cap) before "
                         "it fails (default: the dispatch-host rule's %(default)s s). The staged request "
                         "carries it, so a resumable re-run of the same record must repeat it")
    args = ap.parse_args(argv)
    dest, refused = tb_adapter.begin_run(REPO, "soft-start", args.record_id, args.only, preflight)
    if refused is not None:
        return refused
    parts = [("main", MAIN, {}),
             ("extra", EXTRA, EXTRA_AXES)]
    parts = [p for p in parts if args.part in (p[0], "both")]
    # Wrinkle 1 (issue #646): a sharded record is complete only when every
    # shard of every part has run. Each shard accumulates into the same staged
    # record below, so the mint runs once, after the last one -- name the
    # shards this invocation still owes.
    remaining = []
    if args.process:
        for part, _, axes in parts:
            remaining += [f"--part {part} --process {p}"
                          for p in axes.get("process", kb.LDO_PROCESS) if p != args.process]
    # Issue #738: a 5-instance extra deck cannot fit the fleet's per-unit
    # ceiling, so the extra part submits one request per configuration -- each
    # into its own extra-c<k>/ subdirectory, because klt_ab.run_ab writes
    # klt-report.json/body.spice/request.json un-suffixed into dest/<tag> and
    # five requests through one would overwrite each other's envelopes.
    # `remaining` above keeps the un-split part names: `--part extra
    # --process p` still runs a whole part-shard, across all five requests.
    requests = []
    for part, configs, axes in parts:
        if part == "extra":
            requests += [(f"extra-c{k}", [cfg], axes) for k, cfg in enumerate(configs, 1)]
        else:
            requests.append((part, configs, axes))

    def prepare(part, configs, axes):
        ax = kb.only_axes(args.only) or dict(axes)
        sub = part
        if args.process:
            ax["process"] = (args.process,)
            sub = f"{part}-{args.process}"
        return sub, configs, lambda n, d: job(n, d, configs, ax, args.wait_for_capacity)

    def submit(item):
        sub, configs, factory = item
        failures = {}
        try:
            res = run_ab(factory, Path(args.dut), args.baseline_ref, dest / sub, REPO, backend=args.backend,
                         run_root=REPO / "sim" / ".work" / "soft-start" / args.record_id / sub)
        except ABError as exc:
            res, failures = exc.results, exc.failures
        except kb.KltError as exc:
            res, failures = {}, {"new/baseline": exc}
        return sub, configs, res, failures

    out = dest / (f"summary-{args.process}.csv" if args.process else "summary.csv")
    requests = [prepare(*r) for r in requests]
    # An earlier invocation's rows measured on other inputs must not survive
    # into this one, whether or not their request solves or is even reached.
    # Every request is staged and compared before the summary changes, so an
    # invocation that cannot stage leaves it alone.
    if out.exists():
        stale = {(tag, *c) for sub, configs, factory in requests
                 for tag in stale_tags(factory, Path(args.dut), args.baseline_ref, dest / sub, REPO)
                 for c in configs}
        discard_summary_rows(out, ("dut", "cout", "esr", "rload"), stale)

    # On the batch backend every request is in flight at once, so a fleet
    # whose launch is refused for capacity keeps each job retrying on its own
    # --wait-for-capacity budget from the start (issue #783); any other
    # backend, and an --only point, goes one request at a time and submits
    # nothing after the first failure. Either way a failed run does not cost
    # the solved ones what they collected: their rows are staged, every
    # failure is reported with its job id and refusal trail, then the first
    # is raised.
    if args.backend == "batch" and not args.only:
        with ThreadPoolExecutor(max_workers=len(requests)) as pool:
            collected = list(pool.map(submit, requests))
    else:
        collected = []
        for item in requests:
            collected.append(submit(item))
            if collected[-1][3]:
                break

    rows, failed = [], []
    for sub, configs, res, failures in collected:
        for tag, exc in failures.items():
            which = "; ".join(f"cout={c} esr={e} rload={r}" for c, e, r in configs)
            failed.append((f"{sub} [{which}] {tag}", exc))
        for tag, vals in res.items():
            for cid, v in sorted(vals.items()):
                for k, (cout, esr, rload) in enumerate(configs, 1):
                    rows.append({"dut": tag, "corner": cid, "cout": cout, "esr": esr, "rload": rload,
                                 **derive(v, k), "status": v.get("_status"),
                                 "diagnostics": v.get("_diagnostics")})
    keys = list(dict.fromkeys(k for r in rows for k in r))  # union: a point missing a crossing lacks derived keys
    # Split-part/shard invocations accumulate into one staged record (#646):
    # merge with any summary a previous one wrote instead of clobbering it (#704).
    if rows:
        write_summary_csv(rows, out, keys, merge_key=("dut", "corner", "cout", "esr", "rload"))
    if failed:
        for label, exc in failed:
            print(f"{label}: {exc}", file=sys.stderr)
        raise failed[0][1]
    shards = ""
    if remaining:
        shards = ("shards  : still to run for this record -- " + "; ".join(remaining)
                  + "\n          mint only once, after the last shard (the store refuses a "
                  "second mint of the same record id)")
    tb_adapter.print_staged(dest, "soft-start", args.record_id, shards, csv=out.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
