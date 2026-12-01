"""Markdown record rendering and append-only publication.

Relocated verbatim from ``sim/harness/report.py`` by issue #934, which
re-exports every public name here plus the three private helpers cross-module
callers reach through ``report`` (``_fmt``, ``_publish_exclusive``,
``_dc_path_cell``), so ``from harness.report import render_record`` -- and
every item-9 attested testbench, ``cli.py``, ``klt_record.py``,
``tb_adapter.py`` and ``layout/drclvs.py`` that goes through it -- keeps
working unmodified. Three groups:

- the ``sim/<experiment-slug>/`` subdirectory names ``sim/README.md`` defines:
  ``TESTBENCH_DIR``, ``SNAPSHOT_DIR``, ``CORNERS_DIR``, ``RECORDS_DIR``;
- the Markdown renderers: ``render_record`` (the ratified
  ``records/<record-id>.md`` summary) and the section renderers it composes,
  plus ``format_check_failure`` / ``grid_check_lines`` /
  ``environment_lines``, which the batch record writer ``klt_record.render``
  shares so both formats print the same grid-level facts (issues #609, #860);
- the append-only writers: ``write_netlist_snapshot``, ``write_record`` and
  ``write_markdown_record``, each publishing through ``_publish_exclusive``
  (``open(..., "x")`` -> ``O_CREAT|O_EXCL``) so the filesystem enforces the
  append-only invariant atomically (issue #422); a collision raises
  ``RecordExists``, and a correction mints a new record-id that points back
  via ``Supersedes``.

CLAUDE.md and ``sim/README.md``: "sim/ results are append-only evidence."

The renderers read only the plain record dict ``report.build_record``
assembles, and nothing here imports ``report`` back: importing this module
never loads it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .paths import display_pdk_path, scrub_source
from .runner import MODEL_BINNING_OPTION, RUNG_DIRECT, RUNG_UNKNOWN
from .testbench import Testbench

__all__ = [
    "TESTBENCH_DIR",
    "SNAPSHOT_DIR",
    "CORNERS_DIR",
    "RECORDS_DIR",
    "RecordExists",
    "write_netlist_snapshot",
    "format_check_failure",
    "grid_check_lines",
    "environment_lines",
    "render_record",
    "reserve_record_path",
    "write_markdown_record",
    "write_record",
]

#: Subdirectories of ``sim/<experiment-slug>/`` defined by ``sim/README.md``.
TESTBENCH_DIR = "testbench"
SNAPSHOT_DIR = "netlist-snapshots"
CORNERS_DIR = "corners"
RECORDS_DIR = "records"


def _fmt(value) -> str:
    """Human-readable scalar for the Markdown record."""
    if value is None:
        return "n/a"
    if isinstance(value, float):
        if value != 0 and (abs(value) < 1e-3 or abs(value) >= 1e5):
            return f"{value:.6e}"
        return f"{value:.6g}"
    return str(value)


class RecordExists(RuntimeError):
    """Refused to overwrite an existing append-only record."""


def _publish_exclusive(path: Path, text: str) -> None:
    """Create ``path`` with ``text``, failing if it already exists.

    The existence checks elsewhere in this module are only early, advisory
    refusals: between a check and a separate ``Path.write_text`` (which
    truncates) a concurrent writer could publish the same path and be
    clobbered. Exclusive creation (``open(..., "x")`` -> ``O_CREAT|O_EXCL``)
    makes the filesystem enforce the append-only invariant atomically.

    ``text`` must be fully rendered *before* calling, so a rendering failure
    never leaves a destination behind. If the write itself fails after the
    file was created, the partial file is left in place (never deleted or
    overwritten on retry; a retry raises :class:`RecordExists`).
    """
    try:
        fh = open(path, "x")
    except FileExistsError:
        raise RecordExists(
            f"{path} already exists; records are append-only -- mint a new record-id"
        ) from None
    with fh:
        fh.write(text)


def write_netlist_snapshot(tb: Testbench, experiment_dir: Path, record_id: str,
                           repo_root: Path | None = None) -> Path:
    """Freeze the DUT netlist for this record.

    ``sim/README.md``: ``netlist-snapshots/<record-id>.spice`` is "the frozen
    DUT netlist used for this record", so later edits to ``testbench/`` never
    change what an existing record refers to.

    When the manifest names design netlists (``dut_netlist`` and/or
    ``includes``), the DUT is spread across several files. They are
    concatenated into the same single snapshot file -- the designated DUT
    first, then the other design cells in include order, then the testbench
    fragment -- each behind a header naming its source path and sha256. That
    keeps the ratified one-snapshot-per-record shape while still freezing
    everything the record's numbers depend on: the DUT (the netlist most
    likely to change between records -- a new error amp, an extracted
    post-layout re-run for #16) *and* the stimulus that produced them.
    Testbenches with no design netlist at all (e.g. smoke-bias) snapshot just
    the fragment, as before.
    """
    # ``repo_root`` is passed when ``experiment_dir`` is a staging copy outside
    # ``sim/<slug>/`` (issue #511), so recorded source paths stay repo-relative.
    if repo_root is None:
        repo_root = experiment_dir.parent.parent
    out_dir = experiment_dir / SNAPSHOT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{record_id}.spice"
    if path.exists():
        raise RecordExists(f"{path} already exists; append-only evidence is never rewritten")

    def _rel(p: Path) -> str:
        try:
            return str(p.relative_to(repo_root))
        except ValueError:
            return str(p)

    chunks = [
        "\n".join(
            [
                f"* Frozen netlist snapshot for record {record_id}",
                "* This is a frozen copy taken at record time; testbench sink holes",
                "* (@BLOAD@) are filled. Do not edit.",
                "",
            ]
        )
    ]
    for entry, source in zip(tb.include_provenance(repo_root), tb.design_netlists):
        label = "DUT netlist" if source == tb.dut_netlist else "included design cell"
        chunks.append(
            "\n".join(
                [
                    "* ======================================================================",
                    f"* {label:<21}: {entry['path']}",
                    f"* sha256               : {entry['sha256']}",
                    "* ======================================================================",
                    "",
                ]
            )
            + source.read_text()
        )
    rendered = tb.fragment_text()
    chunks.append(
        "\n".join(
            [
                "* ======================================================================",
                f"* testbench fragment   : {_rel(tb.netlist)}",
                f"* sha256 (committed)   : {tb.netlist_sha256}",
                f"* sha256 (rendered)    : {hashlib.sha256(rendered.encode()).hexdigest()}",
                "* ======================================================================",
                "",
            ]
        )
        + rendered
    )
    _publish_exclusive(path, "\n".join(chunks))
    return path


def _corner_matrix_lines(record: dict) -> list[str]:
    grid = record["grid"]
    lines = [
        "- **Corner matrix run**:",
        "  - Process: " + ", ".join(c["name"] for c in grid["corners"]),
        "  - Temperature: " + ", ".join(f"{t:g} °C" for t in grid["temperatures_c"]),
        "  - Supply: " + ", ".join(f"{v:.2f} V" for v in grid["supplies_v"]),
        f"  - {grid['points']} point full-factorial grid "
        f"(process × temperature × supply), {grid['points_ok']} completed",
    ]
    if record["matrix"]["full"]:
        lines.append(
            "  - Full PVT matrix per CLAUDE.md (−40/27/125 °C, ±10 % supply, "
            "process corners)."
        )
    else:
        lines.append("  - **Subset of the mandated PVT matrix.** Gaps: "
                     + "; ".join(record["matrix"]["missing"]) + ".")
        lines.append("  - Justification: " + record["subset_reason"])
    return lines


def _operating_conditions_lines(record: dict) -> list[str]:
    """LDO-specific extension to sim/README.md's record (bandgap has none).

    Renders whatever key/value pairs the testbench manifest (or a
    ``--operating-conditions`` CLI override) supplied. Falls back to an
    explicit "not stated" line rather than silently omitting the field --
    sim/README.md requires the field to *say* it does not apply, not just
    leave it out, for claims that are load-dependent.
    """
    oc = record.get("operating_conditions") or {}
    lines = ["- **Operating conditions**:"]
    if not oc:
        lines.append(
            "  - Not stated by the testbench manifest. Acceptable only when this "
            "claim is provably load-independent (see sim/README.md); otherwise "
            "the testbench should set `operating_conditions` (load current, "
            "output cap/ESR, enable state)."
        )
        return lines
    for key, value in oc.items():
        label = key.replace("_", " ").strip()
        label = label[:1].upper() + label[1:] if label else label
        lines.append(f"  - {label}: {value}")
    return lines


def _dc_path_cell(dc_path: dict | None) -> str:
    """One corner's ``dc path`` table cell (issue #301).

    Shows the deepest rung the corner's DC solve(s) reached. A log holding
    several solves (a ``dc`` sweep runs one per swept point) also gets a
    ``xN`` suffix counting how many of them needed the ladder at all, so
    "one marginal point out of 400" and "all 400 marginal" do not render
    identically.
    """
    if not dc_path:
        return RUNG_UNKNOWN
    rung = dc_path.get("rung", RUNG_UNKNOWN)
    entries = dc_path.get("ladder_entries") or 0
    if entries > 1:
        return f"{rung} (x{entries})"
    return str(rung)


def _dc_path_lines(record: dict) -> list[str]:
    """The grid-level DC continuation-rung census (issue #301).

    Not a check and not a claim -- an attribution line. `sim/quiescent-
    current` was measured flipping PASS/FAIL between two DUT netlists that
    are electrically identical on that bench to six significant figures,
    purely because one marginal corner moved to a different rung of
    ngspice's DC continuation ladder. Recording the census makes that kind
    of move visible in a record-to-record diff instead of requiring someone
    to re-derive it from the raw logs after the fact.
    """
    census = record.get("dc_paths") or {}
    by_rung = census.get("by_rung") or {}
    lines = ["", "  DC solve path (ngspice continuation ladder, issue #301):", ""]
    if not by_rung:
        lines.append("  - not recorded for this run")
        return lines
    for rung, count in by_rung.items():
        lines.append(f"  - `{rung}`: {count} corner(s)")
    lines.append(
        f"  - Deepest rung used anywhere on this grid: `{census.get('deepest', RUNG_UNKNOWN)}`."
    )
    if set(by_rung) == {RUNG_DIRECT}:
        lines.append(
            "  - Every corner converged on the first-guess Newton pass; no "
            "corner needed gmin stepping, source stepping or a "
            "pseudo-transient op."
        )
    else:
        lines.append(
            "  - Rungs deeper than `direct` are not errors -- ngspice descends "
            "the ladder on its own. They mark which corners are numerically "
            "marginal, so a later run whose census differs has moved "
            "numerically even if every measurement above is unchanged."
        )
    return lines


def format_check_failure(failure: dict) -> str:
    """One check failure as the ``measurement kind=limit (got value)`` string
    both record writers print."""
    return (
        f"{failure['measurement']} {failure['kind']}={_fmt(failure['limit'])} "
        f"(got {_fmt(failure['value'])})"
    )


def grid_check_lines(
    failures: list[dict],
    waived: list[dict],
    summary: dict,
    checks: dict[str, dict],
) -> list[str]:
    """The grid-level failure, waiver and spread-summary lines of a Result
    section.

    The one renderer behind both record writers (issue #860): the local
    record's :func:`_result_lines` and the batch record's
    ``klt_record.render`` print the same grid-level facts from the same
    graded inputs, so a degenerate grid can never read as "every bound
    met" in one format while the other discloses the waived spread checks
    (issue #253's ``waived_checks`` rule). ``failures`` is
    :func:`evaluate_checks`' list -- only the ``at == "grid"`` entries are
    rendered here; the per-corner rows, DC diagnostics and provenance stay
    in each writer's own format.
    """
    lines: list[str] = []
    grid_failures = [format_check_failure(f) for f in failures if f.get("at") == "grid"]
    if grid_failures:
        lines.append("")
        lines.append("  Grid-level check failures: " + "; ".join(grid_failures) + ".")

    if waived:
        lines.append("")
        lines.append(
            "  **Grid-level checks NOT evaluated** (this grid is too small to "
            "define a spread — see sim/harness/report.py `waived_checks`): "
            + "; ".join(
                f"{w['measurement']} {w['kind']}={_fmt(w['limit'])} ({w['reason']})"
                for w in waived
            )
            + ". The verdict below covers the per-point bounds only; it is not "
            "evidence about PVT sensitivity."
        )

    lines.append("")
    lines.append("  Spread across the grid:")
    lines.append("")
    lines.append("  | measurement | min | max | mean | spread % | limits |")
    lines.append("  |---|---|---|---|---|---|")
    for name, stats in summary.items():
        spec = checks.get(name, {})
        limits = ", ".join(
            f"{key}={_fmt(spec[key])}"
            for key in ("min", "max", "max_spread_pct", "min_spread_pct")
            if key in spec
        ) or "—"
        if not stats.get("n"):
            lines.append(f"  | `{name}` | no data | | | | {limits} |")
            continue
        lines.append(
            f"  | `{name}` | {_fmt(stats['min'])} (`{stats['min_at']}`) "
            f"| {_fmt(stats['max'])} (`{stats['max_at']}`) "
            f"| {_fmt(stats['mean'])} | {_fmt(stats['spread_pct'])} | {limits} |"
        )
    return lines


def _result_lines(record: dict) -> list[str]:
    measure_names = list(record["measure"])
    failures_at: dict[str, list[str]] = {}
    for failure in record["checks"]["failures"]:
        failures_at.setdefault(failure["at"], []).append(format_check_failure(failure))

    lines = ["- **Result**:", ""]
    lines.append(
        "  | corner-id | " + " | ".join(measure_names) + " | dc path | pass/fail |"
    )
    lines.append("  |---|" + "---|" * (len(measure_names) + 2))
    for point in record["points"]:
        cells = [_fmt(point["measurements"].get(name)) for name in measure_names]
        problems = failures_at.get(point["corner_id"], [])
        if point["status"] != "ok":
            verdict = f"ERROR — {point.get('message', point['status'])}"
        elif problems:
            verdict = "FAIL — " + "; ".join(problems)
        else:
            verdict = "PASS"
        cells.append(_dc_path_cell(point.get("dc_path")))
        lines.append(f"  | `{point['corner_id']}` | " + " | ".join(cells) + f" | {verdict} |")

    lines += grid_check_lines(
        record["checks"]["failures"],
        record["checks"].get("waived") or [],
        record["summary"],
        record["checks"]["spec"],
    )

    lines += _dc_path_lines(record)

    verdict = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}[record["status"]]
    lines.append("")
    lines.append(f"  - **Overall: {verdict}**")
    return lines


def _ngspice_sha256_line(ngspice_sha256: str | None) -> str:
    """Format the Environment section's ngspice-binary-content line.

    See issue #182: the self-reported ``ngspice`` version string alone was
    found insufficient to detect a silent binary content change between two
    evidence-gathering runs a month apart (two differently-built binaries
    reported the identical version banner). Recording the resolved binary's
    sha256 makes that detectable in a future comparison; ``None`` means the
    caller did not supply one (e.g. an older code path, or a test using a
    fabricated environment), which is itself worth surfacing rather than
    silently omitting.
    """
    if ngspice_sha256:
        return f"`{ngspice_sha256}`"
    return (
        "not recorded (issue #182: pass runner.ngspice_binary_sha256() to "
        "build_record() to close this gap)"
    )


def environment_lines(
    env: dict,
    *,
    command: str | None = None,
    command_suffix: str = "",
    extra: list[str] | tuple[str, ...] = (),
) -> list[str]:
    """Render the shared ``## Environment`` provenance bullets of a record.

    One wording for every experiment's record (issue #609), rather than a
    hand-rolled copy per driver that drifts: the ``ngspice`` caveat cites
    issue #182 (the sha256 line records the resolved binary's hash, falling
    back to an explicit "not recorded" note when the caller could not supply
    one), and the ``Harness`` / ``python``
    line names which harness and interpreter produced the record. ``env`` is
    the dict :func:`environment` returns. ``command`` renders the
    experiment's ``- Command:`` bullet; ``extra`` carries caller-specific
    bullets (sha256s, wall time, a driver's own pinning notes), appended in
    order after the shared ones. ``command_suffix``, if given, rides on the
    Command bullet *after* the closing backtick (a driver may annotate the
    command, e.g. naming the fleet backend its grid ran on).
    ``render_record`` passes its
    corner-record-specific bullets through ``extra``; experiment drivers call
    this directly for their custom record bodies.
    """
    pdk = env["pdk"]
    git = env["git"]
    lines = [
        f"- PDK: {pdk.get('variant')} @ open_pdks `{pdk.get('open_pdks_version')}`"
        f" ({display_pdk_path(pdk.get('path') or '')}, found via"
        f" {scrub_source(str(pdk.get('discovered_via')))})",
        f"- ngspice: {env['ngspice']}",
        f"- ngspice binary sha256: {_ngspice_sha256_line(env.get('ngspice_sha256'))}",
        f"- Host: `{env.get('host', 'unknown')}` -- issue #182: this repo's evidence is"
        " produced across a fleet of independently-provisioned builder hosts, each"
        " with its own locally-installed ngspice; recording which host ran a given"
        " record is what makes a cross-host toolchain divergence attributable rather"
        " than looking like unexplained same-netlist drift.",
        f"- Harness: sim/harness {env['harness_version']}, python {env['python']}",
        f"- git: `{git['commit']}` on `{git['branch']}`"
        + (" (dirty)" if git["dirty"] else " (clean)"),
    ]
    if command is not None:
        lines.append(f"- Command: `{command}`" + command_suffix)
    lines.extend(extra)
    return lines


def render_record(record: dict, experiment: str) -> str:
    """Render the ratified ``records/<record-id>.md`` summary.

    Field set and order follow ``sim/README.md``: Record ID, Claim, Netlist
    provenance, Corner matrix run, Operating conditions (LDO-specific
    extension), Statistical convention, Result, Links, Timestamp / author,
    Supersedes.
    """
    record_id = record["record_id"]
    env = record["environment"]
    tb = record["testbench"]
    git = env["git"]

    # `includes` (#35) lists every design netlist frozen into this record;
    # `dut_netlist` (#12) names which of them is the DUT, and whether it came
    # from the schematic or from an extracted layout. The DUT is always the
    # first entry of `includes` when set (Testbench.design_netlists), so
    # `other_includes` is the supporting design cells around it.
    includes = tb.get("includes") or []
    dut_netlist_rel = tb.get("dut_netlist")
    other_includes = [entry for entry in includes if entry["path"] != dut_netlist_rel]
    if includes:
        kind = "extracted" if (dut_netlist_rel or "").startswith("layout/") else "schematic"
        provenance = (
            f"{kind} ("
            + ", ".join(f"`{entry['path']}`" for entry in includes)
            + f"), driven by `sim/{experiment}/{TESTBENCH_DIR}/{tb['netlist']}`"
        )
    else:
        provenance = f"schematic (`sim/{experiment}/{TESTBENCH_DIR}/{tb['netlist']}`)"
    if git["dirty"]:
        provenance += (
            f" — **taken against a dirty working tree** at commit `{git['commit']}`; "
            "not citable as a clean-tree result"
        )

    lines = [
        f"# Record {record_id}",
        "",
        f"- **Record ID**: {record_id}",
        f"- **Claim**: {record['claim'] or 'harness self-verification — no spec claim'}",
        f"- **Netlist provenance**: {provenance}",
    ]
    lines += _corner_matrix_lines(record)
    lines += _operating_conditions_lines(record)
    lines.append(
        "- **Statistical convention**: "
        + (record["statistical_convention"]
           or "N/A (corner-matrix claim, not a distribution claim)")
    )
    lines += _result_lines(record)
    lines += [
        "- **Links**:",
        f"  - Testbench: `sim/{experiment}/{TESTBENCH_DIR}/{tb['netlist']}`, "
        f"`sim/{experiment}/{TESTBENCH_DIR}/tb.json`",
    ]
    if dut_netlist_rel:
        lines.append(f"  - DUT netlist: `{dut_netlist_rel}`")
    if other_includes:
        lines.append(
            "  - Design cells: " + ", ".join(f"`{entry['path']}`" for entry in other_includes)
        )
    lines += [
        f"  - Netlist snapshot: `sim/{experiment}/{SNAPSHOT_DIR}/{record_id}.spice`",
        f"  - Raw logs: `sim/{experiment}/{CORNERS_DIR}/{record_id}/`",
        f"- **Timestamp / author**: {record['started_utc']}, {env['user']}",
        f"- **Supersedes**: {record['supersedes'] or '(none)'}",
        "",
        "## Environment",
        "",
        "Everything needed to re-run this record:",
        "",
    ]
    lines += environment_lines(env, extra=[
        f"- Testbench netlist sha256: `{tb['netlist_sha256']}`",
        *(
            [f"- DUT netlist sha256: `{tb['dut_netlist_sha256']}`"]
            if tb.get("dut_netlist_sha256") else []
        ),
        f"- Manifest sha256: `{tb['manifest_sha256']}`",
        *(
            f"- Included design netlist `{entry['path']}` sha256: `{entry['sha256']}`"
            for entry in other_includes
        ),
        f"- Model binning: deck pins `.options {MODEL_BINNING_OPTION}`"
        " -- gf180mcu bins on the per-finger width W/NF, and the pass device"
        " (`W=2800u nf=40`, i.e. 70 um per finger) resolves to a declared bin"
        " only with it; without it"
        " ngspice hard-errors rather than clamping, so a record either carries"
        " this setting or does not exist (issue #214,"
        " spec/decision-records/DR-0025)",
        f"- Wall time: {record['wall_seconds']} s",
    ])
    lines += [
        "",
        "Per-corner model sections used:",
        "",
    ]
    for corner in record["grid"]["corners"]:
        lines.append(f"- `{corner['name']}`: {' '.join(corner['sections'])}")
    lines += [
        "",
        "---",
        "",
        "Written by `sim/run_corners.py`. Append-only: never edit or delete this",
        "file — a re-run or correction mints a new record-id and points back here",
        "via **Supersedes** (see `sim/README.md`).",
        "",
    ]
    return "\n".join(lines)


def reserve_record_path(record_id: str, records_dir: Path) -> Path:
    """Return ``<records_dir>/<record_id>.md``, refusing an existing record.

    This is an early, *advisory* check, not an exclusive reservation: the
    returned path is not held for the caller. The actual no-overwrite
    guarantee is made at creation time by :func:`_publish_exclusive`, which
    every writer in this module uses to publish the file.

    ``allocate_record_id()`` only guarantees an id is free at *allocation*
    time, and a sweep can run for a long while between minting its record-id
    and spending it. Re-checking immediately before the write is what keeps
    two concurrent runs from silently clobbering each other's append-only
    evidence.

    Raises :class:`RecordExists` if the target already exists.
    """
    records_dir.mkdir(parents=True, exist_ok=True)
    path = records_dir / f"{record_id}.md"
    if path.exists():
        raise RecordExists(
            f"{path} already exists; records are append-only -- mint a new record-id"
        )
    return path


def write_markdown_record(record_id: str, text: str, records_dir: Path) -> Path:
    """Write already-rendered markdown to ``<records_dir>/<record_id>.md``.

    For experiment drivers that render their own record body rather than the
    generic corner-record schema ``render_record()`` produces. Never
    overwrites: raises :class:`RecordExists` on a collision.
    """
    path = reserve_record_path(record_id, records_dir)
    _publish_exclusive(path, text)
    return path


def write_record(record: dict, experiment_dir: Path) -> Path:
    """Write ``records/<record-id>.md``; never overwrite an existing record."""
    path = reserve_record_path(record["record_id"], experiment_dir / RECORDS_DIR)
    text = render_record(record, experiment_dir.name)  # render before creating
    _publish_exclusive(path, text)
    return path
