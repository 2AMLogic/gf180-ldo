#!/usr/bin/env python3
"""Run DRC and LVS on a registered gf180mcu layout cell -- one command.

    python3 layout/drclvs.py                     # bring-up test cell (default)
    python3 layout/drclvs.py --cell testcell      # same, named explicitly
    python3 layout/drclvs.py --cell passives      # the passive-bearing flow vehicle
    python3 layout/drclvs.py --cell pass_array    # the LDO's pass-device array (#285)
    python3 layout/drclvs.py --cell divider       # the feedback-divider array (#286)
    python3 layout/drclvs.py --check             # same, plus: the committed netlist must be current
    python3 layout/drclvs.py --check-env         # report which tools/PDK are visible, then stop
    python3 layout/drclvs.py --record            # also write layout/records/<record-id>.md
    python3 layout/drclvs.py --keep              # keep the run directory (default: keep only on failure)

Exit status is 0 only if **every** stage passed. The stages are described in
one place, "The stages" in layout/README.md: which run for a cell, in what
order, and what each does and does not prove.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from drclvs_common import (  # noqa: E402
    LAYOUT_DIR as LAYOUT_DIR,
    REPO_ROOT as REPO_ROOT,
    StageError as StageError,
    repo_arg as repo_arg,
    VARIANT_SWITCHES as VARIANT_SWITCHES,
    variant_switches as variant_switches,
)
from drc_stage import (  # noqa: E402
    DRC_REPORTS_DIR as DRC_REPORTS_DIR,
    run_klt_drc as run_klt_drc,
    native_drc_deck_vars as native_drc_deck_vars,
    list_rule_categories as list_rule_categories,
    run_pdk_drc as run_pdk_drc,
)
from erc_stage import (  # noqa: E402
    ERC_REPORTS_DIR as ERC_REPORTS_DIR,
    ERC_SPECS_DIR as ERC_SPECS_DIR,
    GEN_ERC_SPEC_SCRIPT as GEN_ERC_SPEC_SCRIPT,
    MUTATE_ERC_SCRIPT as MUTATE_ERC_SCRIPT,
    ErcSpec as ErcSpec,
    check_erc_control_findings as check_erc_control_findings,
    erc_finding_keys as erc_finding_keys,
    erc_result_rows as erc_result_rows,
    erc_section as erc_section,
    run_erc_control as run_erc_control,
    run_erc_spec_gen as run_erc_spec_gen,
    run_klt_erc as run_klt_erc,
    validate_erc_report as validate_erc_report,
)
from lvs_controls import (  # noqa: E402
    L_TOKEN_RE as L_TOKEN_RE,
    MOS_CONTROLS as MOS_CONTROLS,
    PASSIVE_CONTROLS as PASSIVE_CONTROLS,
    PASSIVE_ELEMENTS as PASSIVE_ELEMENTS,
    REQUIRED_CONTROL_TAGS as REQUIRED_CONTROL_TAGS,
    W_TOKEN_RE as W_TOKEN_RE,
    Control as Control,
    ControlNotApplicable as ControlNotApplicable,
    apply_control as apply_control,
    build_controls as build_controls,
    check_controls_apply as check_controls_apply,
    control_parameter as control_parameter,
    control_passive as control_passive,
    control_short_adjacent_taps as control_short_adjacent_taps,
    control_topology as control_topology,
    control_unit_width as control_unit_width,
    require_control_pair as require_control_pair,
)
from lvs_form import (  # noqa: E402
    LvsFormError,
    MIMCAP_CURATED_OPTION,
    rewrite_passives,
    unrendered_device_lines,
)

sys.path.insert(0, str(REPO_ROOT / "sim"))
from drclvs_cells import (  # noqa: E402
    CELLS as CELLS,
    CellSpec as CellSpec,
    DIVIDER_DIR as DIVIDER_DIR,
    DIVIDER_SPEC as DIVIDER_SPEC,
    PASSIVES_DIR as PASSIVES_DIR,
    PASSIVES_SPEC as PASSIVES_SPEC,
    PASS_ARRAY_DIR as PASS_ARRAY_DIR,
    PASS_ARRAY_SPEC as PASS_ARRAY_SPEC,
    SIM_NETLIST_DIR as SIM_NETLIST_DIR,
    TESTCELL_DIR as TESTCELL_DIR,
    TESTCELL_SPEC as TESTCELL_SPEC,
)
from harness.pdk import Pdk, PdkNotFound, find_pdk  # noqa: E402
from harness.report import (  # noqa: E402
    RecordExists,
    allocate_record_id,
    write_markdown_record,
)
from harness.xschem_export import XschemExportError, run_xschem_netlist  # noqa: E402

RECORDS_DIR = LAYOUT_DIR / "records"
# Committed klt report trees, mirroring 2AMLogic/gf180-bandgap's
# layout/drc/reports/<cell>/ and layout/lvs/reports/<cell>/ layout (issue
# #784): append-only evidence files named by the same record id as the run
# record they accompany, never overwritten (a re-run mints a new id).
LVS_REPORTS_DIR = LAYOUT_DIR / "lvs" / "reports"
WORK_DIR = LAYOUT_DIR / ".work"
XSCHEMRC = LAYOUT_DIR / "xschemrc"

# xschem's `format` (simulation) rendering of a PDK device, which must NOT
# appear in an LVS-form netlist. See layout/xschemrc.
SIM_FORM_RE = re.compile(r"^\s*[Xx]\S+\s+.*\b(nfet|pfet|ppolyf|npolyf|cap_)", re.M)


# --------------------------------------------------------------------------
# environment
# --------------------------------------------------------------------------

def tool_path(name: str) -> str | None:
    return shutil.which(name)


def check_env(verbose: bool = True) -> tuple[bool, Pdk | None]:
    """Check the tools and PDK files the flow requires."""
    ok = True
    rows = []
    for tool, why in (
        ("klayout", "runs the GDS generators (klayout -b -r) and, under klt, "
                    "the PDK's DRC deck"),
        ("klt", "klayout-tools: JSON-contracted DRC (klt drc --deck gf180mcu)"),
        ("xschem", "schematic capture; exports the LVS reference netlist"),
    ):
        path = tool_path(tool)
        rows.append((tool, path or "NOT FOUND", why))
        if path is None:
            ok = False

    pdk: Pdk | None = None
    try:
        pdk = find_pdk()
    except PdkNotFound as exc:
        ok = False
        pdk_line = f"NOT FOUND -- {exc}"
    else:
        pdk_line = f"{pdk.path} (variant {pdk.variant})"
        required_paths = [
            (pdk.klayout_dir / "drc" / "gf180mcu.drc", "DRC deck driver"),
            (pdk.klayout_dir / "drc" / "rule_decks", "DRC rule decks"),
            (pdk.klayout_dir / "pymacros", "PCell library"),
        ]
        for sub, label in required_paths:
            if not sub.exists():
                ok = False
                pdk_line += f"\n    MISSING {label}: {sub}"

    if verbose:
        print("tools:")
        for tool, path, why in rows:
            print(f"  {tool:<8} {path}")
            print(f"           {why}")
        print(f"\npdk:\n  {pdk_line}")
        if pdk is not None and pdk.variant[-1] not in VARIANT_SWITCHES:
            print(
                f"  WARNING: variant {pdk.variant} does not end in one of "
                f"{sorted(VARIANT_SWITCHES)}; the metal-stack switches below "
                f"will fall back to D."
            )
        print(f"\nresult: {'ok' if ok else 'INCOMPLETE'}")
        if not ok:
            print(
                "\nSee layout/README.md ('Getting the tools') for how to install "
                "what is missing."
            )
    return ok, pdk


# --------------------------------------------------------------------------
# stage 1 -- layout
# --------------------------------------------------------------------------

def build_gds(pdk: Pdk, spec: CellSpec, out: Path, log: Path) -> str:
    """Draw the cell. Returns whatever the generator printed about it.

    The generator is the only thing in this flow that knows what it actually
    drew -- how many unit cells, how wide the straps came out, how many via
    cuts fitted. ``--record`` quotes this verbatim (see ``write_record``), so
    those as-drawn numbers land in the append-only record rather than having
    to be transcribed by hand into it afterwards.
    """
    cmd = [
        "klayout", "-b", "-r", str(spec.gen_gds),
        "-rd", f"out={out}",
        "-rd", f"pdk={pdk.path}",
    ]
    output = run_logged(cmd, log, "layout build")
    if not out.is_file():
        raise StageError(f"layout build produced no {out} (see {log})")
    return output


# GDS record types whose payload is a pair of 6-entry modification/access
# timestamps (BGNLIB = 0x01, BGNSTR = 0x05): 12 bytes of "when was this
# written" that the generator refreshes on every run, so two byte streams of
# the same geometry differ in exactly these payloads.
_GDS_TIMESTAMP_RECORDS = frozenset((0x01, 0x05))


def _gds_records(data: bytes):
    """Yield ``(record_type, payload)`` for every GDS record in ``data``.

    GDSII is a flat sequence of records: a 2-byte big-endian length (the
    header's own 4 bytes included), the record type, the data type, then the
    payload. A malformed stream raises ValueError rather than yielding
    nonsense -- both files this walks were produced by KLayout, so a parse
    error means the file is not the format we think we are comparing.
    """
    offset = 0
    while offset < len(data):
        if offset + 4 > len(data):
            raise ValueError(f"truncated GDS record header at {offset}")
        length = int.from_bytes(data[offset:offset + 2], "big")
        if length < 4 or offset + length > len(data):
            raise ValueError(f"bad GDS record length {length} at {offset}")
        yield data[offset + 2], data[offset + 4:offset + length]
        offset += length


def gds_equal_modulo_timestamps(a: Path, b: Path) -> bool:
    """Do two GDS streams carry identical bytes except their timestamps?

    The committed GDS a report pins by content hash must be reproducible
    from the generator, but KLayout stamps BGNLIB/BGNSTR with the build
    time, so two consecutive builds of the same geometry never hash equal.
    This comparison zeroes exactly those timestamp payloads and compares
    everything else -- so "equal" means the streams agree on every geometry,
    layer, and structure byte, and a difference is a real geometry (or
    library-metadata) change, never the clock.
    """
    def normalized(path: Path) -> list[tuple[int, bytes]]:
        data = path.read_bytes()
        return [
            (rtype, b"\x00" * len(payload) if rtype in _GDS_TIMESTAMP_RECORDS
             else payload)
            for rtype, payload in _gds_records(data)
        ]

    return normalized(a) == normalized(b)


# --------------------------------------------------------------------------
# stage 2 -- schematic netlist
# --------------------------------------------------------------------------

def export_netlist(pdk: Pdk, spec: CellSpec, outdir: Path) -> str:
    """Netlist ``spec``'s cell in LVS form. Returns the normalized text."""
    env = dict(os.environ)
    env["PDK_ROOT"] = str(pdk.path.parent)
    env["PDK"] = pdk.variant
    env["GF180_PDK_PATH"] = str(pdk.path)
    env["XSCHEM_USER_LIBRARY_PATH"] = os.pathsep.join(
        str(p) for p in spec.xschem_library_paths
    )
    sch = spec.schematic
    try:
        text = run_xschem_netlist(sch, outdir, env, XSCHEMRC)
    except XschemExportError as exc:
        raise StageError(str(exc)) from exc

    # The PDK's passive symbols carry no `lvs_format`, so `lvs_netlist 1`
    # leaves every resistor and capacitor in xschem's simulation form even
    # when the FETs come out right (issue #313). Render those as the
    # primitive R/C elements the LVS deck's SPICE reader delegate wants:
    # resistors with `l=`/`w=`, capacitors with the PDK's own
    # `c_length=`/`c_width=` -- the pair klt's subckt-call reference
    # conversion derives a MIM capacitor's A/P from.
    # This runs BEFORE the SIM_FORM_RE guard on purpose: whatever
    # rewrite_passives() declined to touch is still a hard failure below.
    try:
        text, rewritten = rewrite_passives(text)
    except LvsFormError as exc:
        raise StageError(f"{exc}\n--- exported ---\n{text}") from exc

    if SIM_FORM_RE.search(text):
        raise StageError(
            "the exported netlist is in xschem's SIMULATION form "
            "(X-prefixed subcircuit calls), not the LVS form KLayout's SPICE "
            "reader needs.\n"
            "  This means `lvs_netlist` did not take effect. The usual cause is "
            "an xschem older than 3.4.6 -- the version Debian/Ubuntu package "
            "(3.4.4) has no `lvs_format` support at all and silently ignores "
            "the switch.\n"
            f"  `xschem --version` here: {tool_version('xschem', ['--version'])}\n"
            "  This repo pins 3.4.7; see docs/environment-setup.md.\n"
            f"--- exported ---\n{text}"
        )
    # Family-agnostic backstop behind SIM_FORM_RE, which only names the device
    # families this repo has needed so far: anything still X-prefixed AND
    # carrying a parameter tail is a device rendered from a symbol's `format`,
    # and KLayout's reader would silently compare it as an empty subcircuit.
    stragglers = unrendered_device_lines(text)
    if stragglers:
        raise StageError(
            "the exported netlist still contains device line(s) in xschem's "
            "SIMULATION form that layout/lvs_form.py does not know how to "
            "render as a primitive SPICE element:\n"
            + "".join(f"    {line}\n" for line in stragglers)
            + "  KLayout's SPICE reader would turn each of these into a call "
            "to an undefined subcircuit and compare it as an empty circuit, "
            "so the LVS verdict would be meaningless rather than wrong in an "
            "obvious way.\n"
            "  Add the family to layout/lvs_form.py (see its _FAMILIES table) "
            "if this design needs the device.\n"
            f"--- exported ---\n{text}"
        )
    if f".subckt {spec.cell}" not in text:
        raise StageError(
            f"the exported netlist has no `.subckt {spec.cell}` line -- "
            "xschem emitted the commented `**.subckt` form, which KLayout "
            "will not read. This is also an xschem-too-old symptom "
            f"(`xschem --version`: {tool_version('xschem', ['--version'])}; this repo pins 3.4.7).\n"
            f"--- exported ---\n{text}"
        )

    header = (
        f"* {spec.cell} -- generated by layout/drclvs.py from "
        f"{sch.relative_to(REPO_ROOT)}\n"
        f"* LVS reference netlist (xschem lvs_netlist form). Do not edit: edit\n"
        f"* the schematic and re-run the export.\n"
    )
    if rewritten:
        # Provenance: this netlist is not purely xschem's own rendering, and a
        # reader diffing it against an xschem export by hand deserves to know
        # which lines this repo produced and why.
        header += (
            f"* {rewritten} passive device line(s) rendered as primitive R/C\n"
            f"* elements by layout/lvs_form.py -- the PDK's resistor and MIM-cap\n"
            f"* symbols carry no lvs_format attribute (issue #313).\n"
        )
    return header + text


# --------------------------------------------------------------------------
# stage 5/6 -- LVS
# --------------------------------------------------------------------------

def build_klt_lvs_request(
    spec: CellSpec, pdk: Pdk, layout_ref: str, netlist_ref: str
) -> dict:
    """The ``klt lvs`` request document for one compare (issue #784).

    Mirrors 2AMLogic/gf180-bandgap's request shape (same layout/reference
    keys; reports land in the same ``layout/lvs/reports/<cell>/`` tree).
    Three knobs are this repo's own:

    * ``deck_options`` -- the curated deck's flavour selectors:
      ``poly_res`` per cell, the MIM flavour, and ``metal_top`` for the
      installed variant. ``mim_cap`` uses the curated deck's own class
      spelling (``lvs_form.MIMCAP_CURATED_OPTION``; the divergence from the
      PDK's current ``fF`` spelling is 2AMLogic/klayout-tools#7031).
    * ``reference.form: "subckt-call"`` + ``reference.deck: "gf180mcu"`` --
      the committed reference netlists are xschem ``lvs_netlist`` exports
      whose device cards name PDK model/class tokens (``pfet_03v3``,
      ``ppolyf_u_3k``); the conversion rewrites those tokens onto the
      deck's device classes.
    * ``options.compare_parameters`` (per-cell, from
      ``spec.lvs_compare_parameters``) and ``options.combine_devices``
      (per-cell, from ``spec.lvs_combine_devices``) -- see the CellSpec
      fields.

    Paths inside a request resolve against the request file's own
    directory, so callers pass ``layout_ref``/``netlist_ref`` relative to
    wherever the request will be written (committed tree or scratch run
    directory) -- never absolute host paths.
    """
    request: dict = {
        "layout": {
            "file": layout_ref,
            "deck": "gf180mcu",
            "top": spec.top_cell,
            "deck_options": {
                "poly_res": spec.poly_res,
                "mim_cap": MIMCAP_CURATED_OPTION,
                "metal_top": variant_switches(pdk)["metal_top"],
            },
        },
        "reference": {
            "netlist": netlist_ref,
            "top": spec.cell,
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": {"combine_devices": spec.lvs_combine_devices},
    }
    if spec.lvs_join_same_named_nets:
        request["layout"]["join_same_named_nets"] = True
    if spec.lvs_compare_parameters:
        request["options"]["compare_parameters"] = {
            device_class: list(params)
            for device_class, params in spec.lvs_compare_parameters.items()
        }
    return request


def run_klt_lvs(
    spec: CellSpec, request: dict, request_path: Path, report_path: Path, log: Path
) -> dict:
    """One ``klt lvs`` compare -- the flow's only LVS route.

    Writes ``request`` to ``request_path`` (paths inside it must already
    be relative to that file's directory -- see
    ``build_klt_lvs_request``), runs ``klt lvs`` from the repo root so the
    report's recorded paths are repo-scoped (``klt lvs --check`` can then
    re-hash them later), and writes the JSON envelope to ``report_path``
    via ``-o`` -- the committed-report artifact. Exit 0 is a match, 3 a
    mismatch (both successful runs); anything else is a StageError
    carrying klt's own output.
    """
    request_path.parent.mkdir(parents=True, exist_ok=True)
    request_path.write_text(json.dumps(request, indent=2) + "\n")
    rel_request = repo_arg(request_path)
    rel_report = repo_arg(report_path)
    proc = subprocess.run(
        [
            "klt", "lvs", str(rel_request),
            "--format", "json", "-o", str(rel_report),
        ],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(proc.stdout + proc.stderr)
    if proc.returncode not in (0, 3):
        raise StageError(
            f"klt lvs failed for {spec.key} (exit {proc.returncode}); "
            f"full log at {log}\n"
            + "\n".join((proc.stdout + proc.stderr).splitlines()[-20:])
        )
    try:
        report = json.loads(report_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise StageError(f"klt lvs wrote no readable report at {report_path}: {exc}")
    if report.get("status") not in ("match", "mismatch"):
        raise StageError(
            f"klt lvs reported no verdict for {spec.key}: "
            f"{json.dumps(report)[:300]}"
        )
    return {
        "match": report["status"] == "match",
        "report_path": report_path,
        "request_path": request_path,
        "engine": report.get("engine", "klayout"),
        "warnings": [
            entry["description"]
            for entry in report.get("mismatches", [])
            if entry.get("severity") == "warning"
        ],
    }


# --------------------------------------------------------------------------
# plumbing
# --------------------------------------------------------------------------

def run_logged(cmd: list[str], log: Path, what: str) -> str:
    log.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    output = proc.stdout + proc.stderr
    log.write_text(output)
    if proc.returncode != 0:
        raise StageError(
            f"{what} failed (exit {proc.returncode}); full log at {log}\n"
            + "\n".join(output.splitlines()[-20:])
        )
    return output


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------

def run(args: argparse.Namespace) -> int:
    spec = CELLS[args.cell]
    ok, pdk = check_env(verbose=args.check_env)
    if args.check_env:
        return 0 if ok else 2
    if not ok or pdk is None:
        print(
            "layout/drclvs.py: environment is incomplete. Run "
            f"`python3 layout/drclvs.py --cell {spec.key} --check-env` for details.",
            file=sys.stderr,
        )
        return 2

    rid = allocate_record_id(REPO_ROOT, RECORDS_DIR)
    run_dir = WORK_DIR / rid
    run_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    summary: dict = {"record_id": rid, "pdk": pdk.provenance(), "cell": spec.key}

    print(f"cell      : {spec.key} ({spec.cell})")
    print(f"record id : {rid}")
    print(f"pdk       : {pdk.path} ({pdk.variant}, {pdk.version})")
    print(f"run dir   : {run_dir}")
    print()

    # ---- 1. layout -------------------------------------------------------
    gds = run_dir / f"{spec.cell}.gds"
    generator_output = build_gds(pdk, spec, gds, run_dir / "build-gds.log")
    summary["generator_output"] = generator_output
    # Printed once the stage count is known: how many LVS negative controls a
    # cell supports is a property of its netlist (see build_controls), so the
    # `[i/N]` denominator cannot be settled until stage 2 has run.
    layout_line = f"layout      : {gds.name} ({gds.stat().st_size} bytes)"
    # A committed-GDS cell (issue #784) runs every later stage against the
    # COMMITTED bytes -- the artifact the committed klt reports pin by
    # content hash -- after proving the fresh build reproduces them:
    # re-minting the GDS (and the reports pinning it) is a deliberate act
    # (--mint-gds), never a side effect of running the flow.
    stage_gds = gds
    if spec.gds_path is not None:
        if args.mint_gds or not spec.gds_path.is_file():
            spec.gds_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(gds, spec.gds_path)
            summary["gds_minted"] = str(spec.gds_path.relative_to(REPO_ROOT))
            print(
                f"      gds       : minted {spec.gds_path.relative_to(REPO_ROOT)} "
                "from this build (reports below pin these bytes)"
            )
        elif not gds_equal_modulo_timestamps(gds, spec.gds_path):
            raise StageError(
                f"the freshly built {gds.name} differs from the committed "
                f"{spec.gds_path.relative_to(REPO_ROOT)} by more than GDS "
                "timestamps. Every committed klt report pins the committed "
                "bytes by content hash, so the flow refuses to run stages "
                "against a layout the evidence does not describe. If the "
                "generator change is intended, re-mint deliberately with "
                "`--mint-gds` and re-run `--record` to refresh the reports."
            )
        stage_gds = spec.gds_path
        layout_line += (
            f", committed at {spec.gds_path.relative_to(REPO_ROOT)}"
        )
    # --record runs are the evidence-taking runs: only they write reports
    # into the committed, append-only trees (each named by this run's record
    # id, so a record and its reports are 1:1). Plain runs keep every
    # artifact in the scratch run directory, exactly as before #784.
    committed_reports = args.record and spec.gds_path is not None
    if committed_reports:
        (DRC_REPORTS_DIR / spec.key).mkdir(parents=True, exist_ok=True)
        (LVS_REPORTS_DIR / spec.key).mkdir(parents=True, exist_ok=True)

    # ---- 2. schematic netlist -------------------------------------------
    with tempfile.TemporaryDirectory(prefix="gf180-ldo-lvs-netlist-") as tmp:
        netlist_text = export_netlist(pdk, spec, Path(tmp))
    committed = spec.netlist_dir / f"{spec.cell}.spice"
    if args.check:
        if not committed.is_file():
            failures.append(f"{committed.relative_to(REPO_ROOT)} is missing")
        elif committed.read_text() != netlist_text:
            diff = "\n".join(
                difflib.unified_diff(
                    committed.read_text().splitlines(),
                    netlist_text.splitlines(),
                    fromfile=f"committed/{spec.cell}.spice",
                    tofile=f"regenerated/{spec.cell}.spice",
                    lineterm="",
                )
            )
            failures.append(
                f"the committed LVS netlist is stale or the export is not "
                f"reproducible:\n{diff}"
            )
    else:
        spec.netlist_dir.mkdir(parents=True, exist_ok=True)
        committed.write_text(netlist_text)
    netlist = run_dir / f"{spec.cell}.spice"
    netlist.write_text(netlist_text)
    device_lines = [
        line for line in netlist_text.splitlines()
        if line and line[0].upper() in "MRCDQ" and not line.startswith("*")
    ]
    # ---- the evidence contract, checked before anything can report a pass -
    # The LVS negative controls only mean something if every control this
    # run will use can actually corrupt this cell's netlist. Prove that NOW,
    # so that a cell whose controls do not apply fails here rather than
    # after the intact LVS comparison has already printed `lvs: MATCH`.
    controls = check_controls_apply(spec, netlist_text)
    total = 5 + len(controls) + (2 if spec.erc else 0)
    stage_no = 1
    print(f"[{stage_no}/{total}] {layout_line}")
    stage_no += 1
    print(f"[{stage_no}/{total}] netlist     : {len(device_lines)} device line(s), LVS form")
    stage_no += 1
    summary["netlist_devices"] = len(device_lines)
    print(
        "      controls  : "
        + ", ".join(f"{c.tag} ({c.what})" for c, _ in controls.values())
        + " -- all applicable"
    )

    # ---- 3. klt drc ------------------------------------------------------
    klt_out = (
        DRC_REPORTS_DIR / spec.key / f"{rid}.drc.json"
        if committed_reports else run_dir / f"{spec.cell}.klt-drc.json"
    )
    klt_report = run_klt_drc(stage_gds, klt_out)
    klt_ok = klt_report["status"] == "clean"
    summary["klt_drc"] = {
        "status": klt_report["status"],
        "violations": klt_report["violation_count"],
        "dbu_um": klt_report["dbu_um"],
        "rule_counts": klt_report.get("rule_counts", {}),
        "report": klt_out.relative_to(REPO_ROOT) if committed_reports else None,
        "coverage": {
            key: (klt_report.get("coverage") or {}).get(key)
            for key in (
                "layers_in_stream_without_rules", "rules_skipped", "deck_scope"
            )
        },
    }
    print(
        f"[{stage_no}/{total}] klt drc     : {klt_report['status']} "
        f"({klt_report['violation_count']} violation(s), curated subset)"
        + (f" -> {klt_out.relative_to(REPO_ROOT)}" if committed_reports else "")
    )
    stage_no += 1
    if not klt_ok:
        failures.append(
            f"klt drc reported {klt_report['violation_count']} violation(s): "
            f"{klt_report.get('rule_counts')}"
        )

    # ---- 4. PDK drc deck, through klt ------------------------------------
    native_out = (
        DRC_REPORTS_DIR / spec.key / f"{rid}.drc-klayout.json"
        if committed_reports else run_dir / f"{spec.cell}.klt-drc-klayout.json"
    )
    pdk_drc = run_pdk_drc(pdk, spec, stage_gds, run_dir, run_dir / "pdk-drc.log", native_out)
    summary["pdk_drc"] = {
        "violations": pdk_drc["violations"],
        "rule_categories": pdk_drc["rule_categories"],
        "deck": pdk_drc["deck"],
        "decks_selection": pdk_drc["decks_selection"],
        "engine": pdk_drc["engine"],
        "asserted_categories": pdk_drc["asserted_categories"],
        "report": native_out.relative_to(REPO_ROOT) if committed_reports else None,
        "coverage": pdk_drc["coverage"],
    }
    print(
        f"[{stage_no}/{total}] pdk drc     : {pdk_drc['status']} "
        f"({pdk_drc['violations']} violation(s) across "
        f"{pdk_drc['rule_categories']} rule categories, "
        f"{pdk_drc['deck']} via klt --engine klayout, "
        f"decks={pdk_drc['decks_selection']}, categories asserted)"
        + (f" -> {native_out.relative_to(REPO_ROOT)}" if committed_reports else "")
    )
    stage_no += 1
    if pdk_drc["violations"]:
        failures.append(
            f"the PDK DRC deck reported {pdk_drc['violations']} violation(s); "
            f"see {pdk_drc['report']}"
        )

    # ---- 5. ERC supply spec + intact run (cells that register one) -------
    # Issue #785: emit the cell's supply spec from the committed GDS, run
    # `klt erc --deck gf180mcu --findings-only` against it, and validate the
    # envelope against the cell's own contract (disclosed findings, one
    # island per declared net, ties checked and not skipped). The committed
    # spec is regenerated from the committed bytes, so writing it here is
    # idempotent; the report tree is append-only, minted per record id.
    erc_report_intact = None
    if spec.erc is not None:
        erc_spec_path = ERC_SPECS_DIR / f"{spec.key}.erc.json"
        erc_out = (
            ERC_REPORTS_DIR / spec.key / f"{rid}.erc.json"
            if committed_reports
            else run_dir / f"{spec.cell}.erc.json"
        )
        spec_line = run_erc_spec_gen(spec, stage_gds, erc_spec_path)
        print(f"      {spec_line}")
        erc_report_intact = run_klt_erc(spec, stage_gds, erc_spec_path, erc_out)
        erc_failures, summary["erc"] = validate_erc_report(
            erc_report_intact, spec
        )
        summary["erc"]["spec"] = str(erc_spec_path.relative_to(REPO_ROOT))
        summary["erc"]["report"] = (
            str(erc_out.relative_to(REPO_ROOT)) if committed_reports else None
        )
        disclosed = ", ".join(
            f"{rule} on {net}" for rule, net in spec.erc.expected_findings
        ) or "none disclosed"
        print(
            f"[{stage_no}/{total}] klt erc     : "
            f"{summary['erc']['erc_status']} "
            f"({len(summary['erc']['findings'])}"
            f" finding(s); disclosed: {disclosed}; islands: "
            + ", ".join(
                f"{n['name']}={n['matched_islands']}"
                for n in summary["erc"]["nets"]
            )
            + ")"
            + (f" -> {erc_out.relative_to(REPO_ROOT)}" if committed_reports else "")
        )
        stage_no += 1
        failures.extend(f"ERC supply run: {failure}" for failure in erc_failures)

    # ---- LVS -------------------------------------------------------------
    reports_dir = LVS_REPORTS_DIR / spec.key
    request_path = (
        reports_dir / f"{rid}.lvs-request.json"
        if committed_reports
        else run_dir / f"{spec.cell}.lvs-request.json"
    )
    report_path = (
        reports_dir / f"{rid}.lvs.json"
        if committed_reports
        else run_dir / f"{spec.cell}.lvs.json"
    )
    request = build_klt_lvs_request(
        spec, pdk,
        os.path.relpath(stage_gds, request_path.parent),
        os.path.relpath(committed, request_path.parent),
    )
    lvs = run_klt_lvs(spec, request, request_path, report_path, run_dir / "lvs.log")
    summary["lvs"] = {
        "match": lvs["match"],
        "warnings": lvs["warnings"],
        "engine": f"klt lvs ({lvs['engine']})",
        "report": (
            str(report_path.relative_to(REPO_ROOT)) if committed_reports else None
        ),
    }
    mismatch_where = f"see {report_path}"
    print(
        f"[{stage_no}/{total}] lvs         : {'MATCH' if lvs['match'] else 'MISMATCH'} "
        f"[{summary['lvs']['engine']}]"
    )
    stage_no += 1
    for warning in lvs["warnings"]:
        print(f"                    note: {warning}")
    if not lvs["match"]:
        failures.append(f"LVS reported a mismatch; {mismatch_where}")

    # ---- LVS negative controls ------------------------------------------
    # The set was chosen, and proven applicable, by check_controls_apply()
    # back at stage 2: the cell's own topology/parameter pair (MOS_CONTROLS,
    # or PASSIVE_CONTROLS for an all-passive cell such as the divider), plus
    # one per passive element class the netlist contains. Each control runs
    # through the SAME ``klt lvs`` request shape the LVS stage used -- a
    # control exercised any other way would prove nothing about the report
    # being committed.
    summary["lvs_negative_controls"] = {}
    for control, bad_text in controls.values():
        tag, what, implication = control.tag, control.what, control.implication
        bad = run_dir / f"{spec.cell}.control-{tag}.spice"
        bad.write_text(bad_text)
        request = build_klt_lvs_request(
            spec, pdk,
            os.path.relpath(stage_gds, run_dir),
            bad.name,  # sits beside the scratch request below
        )
        result = run_klt_lvs(
            spec, request,
            run_dir / f"{spec.cell}.control-{tag}.lvs-request.json",
            run_dir / f"{spec.cell}.control-{tag}.lvs.json",
            run_dir / f"lvs-control-{tag}.log",
        )
        summary["lvs_negative_controls"][tag] = {
            "match": result["match"], "mutation": what,
        }
        verdict = "MISMATCH (expected)" if not result["match"] else "MATCH -- WRONG"
        print(f"[{stage_no}/{total}] control {tag:<10}: {what} -> {verdict}")
        stage_no += 1
        if result["match"]:
            failures.append(
                f"the LVS {tag} negative control ({what}) MATCHED, which means "
                f"{implication}. The LVS invocation is not actually comparing "
                "what it appears to compare -- a 'match' from it is worthless."
            )

    # ---- last: the ERC negative control (cells that register one) --------
    # After the LVS controls, through the same ERC invocation the intact
    # run took: sever the declared tie's connection in a disposable copy of
    # the committed GDS and require exactly one new erc.missing_tie on the
    # intended tie (issue #785 -- "a run that cannot fail is not evidence").
    if spec.erc is not None and erc_report_intact is not None:
        erc_control = run_erc_control(
            spec, stage_gds, ERC_SPECS_DIR / f"{spec.key}.erc.json",
            erc_report_intact, run_dir,
        )
        summary["erc_control"] = erc_control
        verdict = (
            "erc.missing_tie, as required"
            if erc_control["finding"] and not erc_control["failures"]
            else "NO FINDING -- INVALID RUN"
        )
        print(
            f"[{stage_no}/{total}] erc control: {erc_control['mutation']} "
            f"-> {verdict}"
        )
        stage_no += 1
        failures.extend(
            f"ERC negative control: {failure}"
            for failure in erc_control["failures"]
        )

    print()
    if failures:
        print("FAIL:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        print(f"\nrun directory kept at {run_dir}", file=sys.stderr)
        return 1

    print("OK: DRC clean (klt subset and the PDK's own deck), LVS matches, and")
    print(f"    all {len(controls)} negative controls correctly fail.")
    if spec.erc is not None:
        print("    The klt erc supply run is clean under the cell's disclosed")
        print("    findings, and its tie-severing control fails as required.")
    if args.record:
        try:
            path = write_record(rid, summary, pdk, spec)
        except RecordExists as exc:
            raise StageError(
                f"could not write the run record: {exc}. Records are "
                "append-only (CLAUDE.md): a concurrent --record run already "
                f"spent record id {rid} -- re-run this command to mint a "
                "fresh id rather than overwriting the existing record."
            ) from exc
        print(f"\nwrote {path.relative_to(REPO_ROOT)}")
    if args.keep:
        print(f"\nrun directory kept at {run_dir}")
    else:
        shutil.rmtree(run_dir, ignore_errors=True)
    return 0


def control_rows(summary: dict) -> str:
    """One record-table row per LVS negative control."""
    rows = []
    for tag, result in summary["lvs_negative_controls"].items():
        verdict = (
            "mismatch, as required" if not result["match"]
            else "MATCHED -- INVALID RUN"
        )
        rows.append(
            f"| LVS negative control, {tag} ({result['mutation']}) | **{verdict}** |"
        )
    return "\n".join(rows)


def write_record(rid: str, summary: dict, pdk: Pdk, spec: CellSpec) -> Path:
    """Render and write ``layout/records/<rid>.md``.

    Writing goes through ``harness.report.write_markdown_record()`` rather
    than a hand-rolled ``mkdir``/``write_text``, so a collision with a
    record another concurrent ``--record`` run already spent for this same
    ``rid`` raises :class:`RecordExists` instead of silently overwriting
    it -- see ``run()``'s handling of that exception.
    """
    klt = summary["klt_drc"]
    drc = summary["pdk_drc"]
    warnings = summary["lvs"]["warnings"]
    schematic_rel = spec.schematic.relative_to(REPO_ROOT)
    scope_note = "- " + (
        spec.scope_note
        or (
            f"It certifies exactly `{spec.cell}` as netlisted from "
            f"`{schematic_rel}`, nothing more or less. A full-`ldo_core` "
            "DRC/LVS claim requires running this same flow against "
            "`ldo_core`'s own top-level schematic and its full layout."
        )
    )
    controls = ", ".join(sorted(summary["lvs_negative_controls"]))

    def coverage_row(label: str, coverage: dict) -> str:
        """One disclosure row quoting a DRC report's own coverage block.

        Issue #784: the record must quote `layers_in_stream_without_rules`,
        `rules_skipped` and `deck_scope` verbatim per DRC report, so a
        "clean" claim can never silently mean "clean under the subset the
        deck happened to check".
        """
        layers = coverage.get("layers_in_stream_without_rules") or []
        skipped = coverage.get("rules_skipped") or []
        scope = coverage.get("deck_scope") or []
        if skipped:
            # Quote the whole field: a truncated list would let "clean" read
            # as covering rules the report says were skipped.
            skipped_text = f"{', '.join(skipped)} ({len(skipped)} rule(s))"
        else:
            skipped_text = "none"
        return (
            f"| DRC coverage -- {label} | "
            f"`layers_in_stream_without_rules`: {layers or 'none'}; "
            f"`rules_skipped`: {skipped_text}; "
            f"`deck_scope`: {scope or 'none'} |"
        )

    artifacts = []
    if spec.gds_path is not None:
        artifacts.append(
            f"- GDS `{spec.gds_path.relative_to(REPO_ROOT)}` -- committed "
            "(the input every report below pins by content hash); "
            "reproducibly generated by `klayout -b -r "
            f"{spec.gen_gds.relative_to(REPO_ROOT)} -rd out=<gds> "
            f"-rd pdk=<installed {pdk.variant} root>`"
            + (" -- **minted by this run**" if summary.get("gds_minted") else "")
        )
    for stage, entry in (("klt_drc", klt), ("pdk_drc", drc)):
        if summary[stage].get("report"):
            artifacts.append(
                f"- Report `{summary[stage]['report']}` "
                f"({stage == 'klt_drc' and 'curated deck' or 'PDK deck via klt --engine klayout'})"
            )
    if summary["lvs"].get("report"):
        artifacts.append(f"- Report `{summary['lvs']['report']}` (klt lvs)")
    if summary.get("erc"):
        artifacts.append(
            f"- Supply spec `{summary['erc']['spec']}` -- committed, emitted "
            "from the committed GDS by `klayout -b -r layout/erc/gen_spec.py`"
        )
        if summary["erc"].get("report"):
            artifacts.append(
                f"- Report `{summary['erc']['report']}` (klt erc, findings-only)"
            )

    body = f"""# DRC/LVS run `{rid}` -- `{spec.key}`

Produced by `python3 layout/drclvs.py --cell {spec.key} --record`. Append-only:
a re-run mints a new record rather than editing this one.

| | |
| --- | --- |
| Cell | `{spec.cell}` (layout top cell `{spec.top_cell}`){' -- ' + spec.description if spec.description else ''} |
| PDK | gf180mcu variant `{pdk.variant}`, open_pdks `{pdk.version}` |
| klayout | `{tool_version('klayout', ['-b', '-v'])}` |
| klt | `{tool_version('klt', ['--version'])}` |
| xschem | `{tool_version('xschem', ['--version'])}` |

## Results

| Stage | Result |
| --- | --- |
| DRC -- `klt drc --deck gf180mcu` | **{klt['status']}**, {klt['violations']} violation(s); layout dbu {klt['dbu_um']} um |
| DRC -- PDK deck via `klt drc --engine klayout` (`{drc['deck']}`, `decks={drc['decks_selection']}`, {drc['asserted_categories']} asserted categories) | **{drc['violations']} violation(s)** across {drc['rule_categories']} rule categories |
| LVS -- {summary['lvs']['engine']} vs. xschem export | **{'match' if summary['lvs']['match'] else 'MISMATCH'}** |
{control_rows(summary)}
{erc_result_rows(summary)}
{coverage_row('klt drc curated deck', klt.get('coverage') or {})}
{coverage_row('PDK deck (klt, engine klayout)', drc.get('coverage') or {})}

Schematic netlist: {summary['netlist_devices']} device line(s), exported in
xschem's `lvs_netlist` form from `{schematic_rel}`.
{erc_section(summary) if summary.get("erc") else ""}
## Committed artifacts

{chr(10).join(artifacts) if artifacts else 'None (scratch-only cell: every artifact lives in the gitignored run directory).'}

## What this does and does not establish

- The flow runs end to end: PDK PCell -> GDS -> DRC (two decks) -> LVS against
  a netlist exported from the schematic source, with {len(summary['lvs_negative_controls'])}
  negative control(s) ({controls}) proving the compare is live in each of
  those respects rather than silently comparing nothing.
{scope_note}
- `klt drc`'s deck is a curated subset (see `layout/README.md`, "Coverage,
  honestly"); the PDK deck's {drc['rule_categories']} categories are the number
  worth quoting.
"""
    note = spec.record_notes() if spec.record_notes else ""
    if note:
        body += "\n" + note.rstrip("\n") + "\n"
    if warnings:
        body += "\n## LVS deck notes\n\n"
        for warning in warnings:
            body += f"- {warning}\n"
    generator_output = (summary.get("generator_output") or "").strip()
    if generator_output:
        body += (
            "\n## What the generator drew\n\n"
            f"Verbatim stdout of `{spec.gen_gds.relative_to(REPO_ROOT)}` for this\n"
            "run -- the as-drawn geometry, measured by the generator from the\n"
            "layout it had just built, not transcribed by hand.\n\n"
            "```\n" + generator_output + "\n```\n"
        )
    return write_markdown_record(rid, body, RECORDS_DIR)


def tool_version(tool: str, args: list[str]) -> str:
    try:
        out = subprocess.run([tool, *args], capture_output=True, text=True, timeout=60)
        return (out.stdout + out.stderr).strip().splitlines()[0]
    except Exception:  # noqa: BLE001
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run DRC and LVS on a registered gf180mcu layout cell.",
    )
    parser.add_argument(
        "--cell", choices=sorted(CELLS), default=TESTCELL_SPEC.key,
        help="which registered cell to run DRC/LVS against (default: "
             f"{TESTCELL_SPEC.key!r}, the bring-up test cell). See CELLS in "
             "drclvs_cells.py to register a real block's layout.",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="also require the committed LVS netlist to be current and the "
             "export reproducible (do not rewrite it)",
    )
    parser.add_argument(
        "--check-env", action="store_true",
        help="report tool and PDK availability, then stop",
    )
    parser.add_argument(
        "--record", action="store_true",
        help="write an append-only run record under layout/records/ (and, "
             "for a committed-GDS cell, the klt DRC/LVS reports under "
             "layout/drc/reports/ and layout/lvs/reports/, named by the "
             "same record id)",
    )
    parser.add_argument(
        "--mint-gds", action="store_true",
        help="deliberately (re)write the cell's committed GDS from this "
             "run's fresh build. The committed GDS is what every committed "
             "klt report pins by content hash, so it never changes as a "
             "side effect -- re-run with --record afterwards to refresh "
             "the reports",
    )
    parser.add_argument(
        "--keep", action="store_true",
        help="keep the run directory even on success",
    )
    args = parser.parse_args(argv)
    try:
        return run(args)
    except StageError as exc:
        print(f"layout/drclvs.py: {exc}", file=sys.stderr)
        return 1
    except PdkNotFound as exc:
        print(f"layout/drclvs.py: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
