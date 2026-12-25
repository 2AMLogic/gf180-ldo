"""A ``.nodeset`` seed file for one ``op`` corner a cold start cannot solve.

    python3 -m harness.klt_seed --body <staged body.spice> --only ss,-40,2.97 \\
        --sweep vilc 0 50m 1m --out seed.txt

Some DC operating points are a physical solution that Newton never reaches
from an all-zero guess: the quiescent-current bench at ss / -40 C / 2.97 V
falls through ngspice's whole continuation ladder (dynamic gmin, true gmin,
source stepping, then a pseudo-transient snapshot that is not a DC solution)
for both the DR-0037 servo DUT and the ideal-source baseline (issue #783). The
same circuit reaches that operating point by *continuation* -- the #472
benches sweep the load current up to 50 mA in steps, and every sweep point
starts from its predecessor's solution. This module does that once, locally,
for one corner, and hands the result to ``klt_run.py --nodeset``:

* the deck is the bench's own staged ``body.spice`` (the bytes the fleet runs,
  ``dut.spice`` beside it) under the corner's model sections and temperature,
  with the supply the ``klt`` deck would ``alter`` in;
* the analysis is one ``dc`` sweep of a bench source (``--sweep SOURCE START
  STOP STEP``), and the seed is every node voltage at the sweep's last point;
  the sweep's own scale vector (``v(v-sweep)`` / ``i(i-sweep)`` by source
  kind) is the swept value, not a node, and leaves no pair;
* the seed file is ``v(node)=volts`` pairs, ``PAIRS_PER_LINE`` to a line, with
  a ``*`` provenance header.

A ``.nodeset`` is a first guess ngspice releases after the first iteration, so
the seeded ``op`` still has to converge on its own and is still graded by the
bench's own checks. This is one local ``ngspice -b`` for one corner -- the
debug-probe class of run the dispatch-host rules allow -- never a grid: it
refuses anything but a single ``--only`` point.

Nothing here is evidence. The seed is a solver aid whose worth is judged by
the seeded run it enables; store the seed file with that run if the record
should show its start point.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import pdk
from .corners import CORNERS, format_corner_id
from .ngspice_provenance import ngspice_version

PAIRS_PER_LINE = 6
_SUFFIX = {"t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def spice_number(text: str) -> float:
    """``"50m"`` -> ``0.05``: a number with ngspice's scale suffix."""
    m = re.fullmatch(r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)([a-z]*)", text.strip(), re.IGNORECASE)
    if not m or (m.group(2) and m.group(2).lower() not in _SUFFIX):
        raise SystemExit(f"{text!r} is not a SPICE number")
    return float(m.group(1)) * _SUFFIX.get(m.group(2).lower(), 1.0)


def continuation_deck(models: Path, sections: tuple[str, ...], temp_c: float, supply: str, vin: float,
                      sweep: list[str]) -> str:
    """One standalone deck: the staged body under this corner, then the sweep."""
    libs = "\n".join(f".lib \"{models}\" {section}" for section in sections)
    return "\n".join([
        "* harness.klt_seed -- load continuation, one corner (issue #783)",
        libs,
        ".include \"body.spice\"",
        f".temp {temp_c:g}",
        ".control",
        "set filetype=ascii",
        f"alter {supply}={vin:g}",
        f"dc {' '.join(sweep)}",
        "write seed.raw all",
        "quit",
        ".endc",
        ".end",
        "",
    ])


def last_point(raw: Path) -> tuple[dict[str, float], int]:
    """``{vector name: value}`` at an ascii raw file's last point, and the point count.

    The ascii layout is ``No. Variables``/``Variables:`` headers, then
    ``Values:`` where each point opens with ``<point>\\t<value 0>`` and
    continues with one tab-indented value per remaining variable, in order.
    """
    lines = raw.read_text().splitlines()
    head = lines[:lines.index("Values:")]
    n = int(re.search(r"No\. Variables: (\d+)", "\n".join(head)).group(1))
    names = [ln.split("\t")[1:4] for ln in head[head.index("Variables:") + 1:head.index("Variables:") + 1 + n]]
    points: list[list[float]] = []
    for ln in lines[lines.index("Values:") + 1:]:
        if not ln.strip():
            continue
        if ln.startswith("\t"):
            points[-1].append(float(ln))
        else:
            points.append([float(ln.split()[1])])
    if not points or any(len(p) != n for p in points):
        raise SystemExit(f"{raw}: not a complete ascii raw file")
    return {name: value for (_, name, _), value in zip(names, points[-1])}, len(points)


def seed_text(voltages: dict[str, float], header: list[str]) -> str:
    lines = [f"* {h}" for h in header]
    pairs = [f"v({name[2:-1]})={v:.10g}" for name, v in voltages.items()
             if name.startswith("v(") and name.endswith(")") and not name.endswith("-sweep)")]
    for i in range(0, len(pairs), PAIRS_PER_LINE):
        lines.append(" ".join(pairs[i:i + PAIRS_PER_LINE]))
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--body", required=True, type=Path, help="a staged body.spice (dut.spice beside it)")
    ap.add_argument("--only", required=True, help="the one corner, e.g. ss,-40,2.97")
    ap.add_argument("--sweep", required=True, nargs=4, metavar=("SOURCE", "START", "STOP", "STEP"),
                    help="the continuation: `dc SOURCE START STOP STEP`")
    ap.add_argument("--supply", default="vsup", help="the supply source the klt deck alters (default vsup)")
    ap.add_argument("--out", required=True, type=Path, help="the seed file to write")
    args = ap.parse_args(argv)
    proc, temp, vin = (s.strip() for s in args.only.split(","))
    if proc not in CORNERS:
        raise SystemExit(f"--only {args.only}: unknown process corner {proc!r}")
    body = args.body.resolve()
    dut = body.parent / "dut.spice"
    if not body.is_file() or not dut.is_file():
        raise SystemExit(f"{body} (with dut.spice beside it) is not a staged klt request")
    if args.out.exists():
        raise SystemExit(f"{args.out} already exists; refusing to overwrite a seed file")
    source, start, stop, step = args.sweep
    temp_c, vin_v = float(temp), float(vin)
    pdk_root = pdk.find_pdk()
    models = pdk_root.path / "libs.tech" / "ngspice" / "sm141064.ngspice"
    ngspice = shutil.which("ngspice")
    if ngspice is None:
        raise SystemExit("ngspice is not on PATH: the continuation needs one local run")
    with tempfile.TemporaryDirectory(prefix="klt-seed-") as tmp:
        shutil.copyfile(body, Path(tmp) / "body.spice")
        shutil.copyfile(dut, Path(tmp) / "dut.spice")
        deck = Path(tmp) / "seed.cir"
        deck.write_text(continuation_deck(models, CORNERS[proc].sections, temp_c, args.supply, vin_v,
                                          [source, start, stop, step]))
        proc_run = subprocess.run([ngspice, "-b", deck.name], cwd=tmp, capture_output=True, text=True)
        if proc_run.returncode != 0 or not (Path(tmp) / "seed.raw").is_file():
            sys.stderr.write(proc_run.stdout[-2000:] + proc_run.stderr[-2000:])
            return 1
        voltages, n_points = last_point(Path(tmp) / "seed.raw")
        scale = next((n for n in ("v(v-sweep)", "i(i-sweep)") if n in voltages), None)
        if scale is None or abs(voltages[scale] - spice_number(stop)) > 1e-9 * max(1.0, abs(spice_number(stop))):
            raise SystemExit(f"the sweep did not reach {stop} (scale vector {scale!r}: "
                             f"{voltages.get(scale)!r})")
        del voltages[scale]
    header = [f"harness.klt_seed: node voltages at the last point of `dc {' '.join(args.sweep)}`",
              f"corner {format_corner_id(proc, temp_c, vin_v)}, supply {args.supply}={vin_v:g} V",
              f"body {body.name}: sha256 {_sha256(body)}", f"dut: sha256 {_sha256(dut)}",
              f"ngspice: {ngspice_version()}", f"open_pdks {pdk.PINNED_OPEN_PDKS_REVISION}",
              f"{n_points} sweep point(s); a first guess for `klt_run.py --nodeset`, not evidence"]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(seed_text(voltages, header))
    n = sum(1 for name in voltages if name.startswith("v(") and name.endswith(")"))
    print(f"seed    : {args.out} ({n} node voltages at {format_corner_id(proc, temp_c, vin_v)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
