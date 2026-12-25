#!/usr/bin/env python3
"""Per-point paired table of a staged soft-start A/B run (issue #783, #320).

    python3 sim/soft-start/testbench/extra_pair.py <summary.csv> [--tol 1e-3]

``klt_run.py --part extra --baseline-ref <ref>`` stages a ``summary.csv`` with
one row per (DUT, corner, C_out, ESR, R_load); this reads it back and prints
the table the record carries: the servo (``new``) and ideal-source
(``baseline``) ramp slopes of every point and its verdict against #320's
"ramp rate no worse than the idealized element". The Startup row's ramp
clause is an upper bound, so a faster ramp is the worse direction: a point is
``no worse`` when the servo slope exceeds the ideal-source slope by less than
``--tol`` relative, and ``worse`` beyond it. The default is 0.1 %, about
thirty times the largest same-DUT movement between two runs of this bench
(3.6e-5 V/ms on 1.28-3.36 V/ms, ``20261118-pdk-f6eeac7-ss``); the count at or
below the ideal source exactly is printed beside it, so a reader can apply a
stricter reading. A point either DUT did not solve is ``unsolved`` and is
listed, never dropped. Nothing here is evidence: the staged run is minted
with ``run_store_evidence.py``.
"""
from __future__ import annotations

import argparse
import csv
import sys

KEY = ("dut", "corner", "cout", "esr", "rload")


def load(path: str) -> dict[tuple, dict]:
    """``{(dut, corner, cout, esr, rload): row}`` of a staged summary."""
    with open(path, newline="") as f:
        return {tuple(r[c] for c in KEY): r for r in csv.DictReader(f)}


def _num(row: dict | None, key: str):
    try:
        return float(row[key])
    except (KeyError, TypeError, ValueError):
        return None


def verdicts(rows: dict, tol: float) -> list[dict]:
    """One dict per point, sorted by (corner, C_out, ESR, R_load)."""
    out = []
    for point in sorted({k[1:] for k in rows}):
        new, base = rows.get(("new",) + point), rows.get(("baseline",) + point)
        servo, ideal = _num(new, "slope_vpms"), _num(base, "slope_vpms")
        solved = all(r is not None and r.get("status") == "pass" for r in (new, base)) \
            and servo is not None and ideal is not None
        if solved:
            rel = servo / ideal - 1.0
            verdict = "no worse" if rel <= tol else "worse"
        else:
            rel = None
            verdict = "unsolved"
        out.append({"point": point, "servo": servo, "ideal": ideal, "rel": rel, "verdict": verdict,
                    "t_startup": (_num(new, "t_startup_ms"), _num(base, "t_startup_ms"))})
    return out


def render(points: list[dict], tol: float) -> str:
    f = lambda v: "—" if v is None else f"{v:.4f}"  # noqa: E731
    lines = ["| corner | C_out | ESR | R_load | servo slope (V/ms) | ideal slope (V/ms) "
             "| servo - ideal | verdict |", "|---|---|---|---|---:|---:|---:|---|"]
    for p in points:
        corner, cout, esr, rload = p["point"]
        delta = "—" if p["rel"] is None else f"{p['servo'] - p['ideal']:+.5f}"
        lines.append(f"| `{corner}` | {cout} | {esr} | {rload} | {f(p['servo'])} | {f(p['ideal'])} "
                     f"| {delta} | {p['verdict']} |")
    solved = [p for p in points if p["verdict"] != "unsolved"]
    tally = {v: sum(p["verdict"] == v for p in points) for v in ("no worse", "worse", "unsolved")}
    worst = max((p["rel"] for p in solved), default=0.0)
    dt = max((abs(p["t_startup"][0] - p["t_startup"][1]) for p in solved
              if None not in p["t_startup"]), default=0.0)
    lines += ["", f"{len(points)} points: {tally['no worse']} no worse at a tolerance of {tol:g} relative, "
              f"{tally['worse']} worse, {tally['unsolved']} unsolved. "
              f"{sum(p['rel'] <= 0 for p in solved)} solved points have the servo at or below the ideal "
              f"source exactly; the largest relative excess is {worst:+.3e} and the largest "
              f"|delta t_startup| is {dt:.5f} ms."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("summary", help="the staged summary.csv of a paired extra run")
    ap.add_argument("--tol", type=float, default=1e-3,
                    help="relative excess of servo over ideal-source slope still called no worse")
    args = ap.parse_args(argv)
    points = verdicts(load(args.summary), args.tol)
    if not points:
        print(f"{args.summary}: no rows", file=sys.stderr)
        return 1
    sys.stdout.write(render(points, args.tol))
    return 0


if __name__ == "__main__":
    sys.exit(main())
