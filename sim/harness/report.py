"""Summaries, spec checks, and append-only evidence records.

The output format here is the one ratified in ``sim/README.md``: a run
produces a Markdown summary record at

    sim/<experiment-slug>/records/<record-id>.md

alongside a frozen netlist at ``netlist-snapshots/<record-id>.spice`` and the
raw per-corner ngspice logs at ``corners/<record-id>/<corner-id>.log``.

``<record-id>`` is ``<YYYYMMDD>-<HHMMSS>-<short-git-sha>``.

CLAUDE.md and ``sim/README.md``: "sim/ results are append-only evidence."
This module never overwrites an existing record -- on a collision it mints a
new (still conforming) record-id rather than clobbering, and corrections are
expected to reference the prior record via ``Supersedes``. Deleting evidence
is a human decision, not a script's.

Issue #934 split the Markdown renderers and the append-only writers out into
the sibling ``record_writer.py`` and re-exports them here by identity, so
``report.render_record`` and every ``from harness.report import ...`` caller
keep working unmodified. Defined below is the record *assembly*: provenance,
record-id allocation, summary statistics, spec-check evaluation and
``build_record`` -- the dict those renderers read.

This repo's ``sim/README.md`` adds one field bandgap's convention does not
need: **Operating conditions** (load current, output cap/ESR, enable state --
an LDO's spec lines are load- and output-network-conditioned; a bandgap has
no load pin). ``build_record`` below and ``render_record`` (re-exported from
``record_writer.py``) carry that field
through in the ratified position (after "Corner matrix run", before
"Statistical convention").
"""

from __future__ import annotations

import datetime as _dt
import getpass
import math
import platform
import re
import socket
import subprocess
import sys
from pathlib import Path

from . import HARNESS_VERSION
from .corners import (
    DEFAULT_SUPPLY_TOLERANCE,
    DEFAULT_TEMPERATURES_C,
    PvtPoint,
)
from .pdk import Pdk
from .record_writer import (
    TESTBENCH_DIR as TESTBENCH_DIR,
    SNAPSHOT_DIR as SNAPSHOT_DIR,
    CORNERS_DIR as CORNERS_DIR,
    RECORDS_DIR as RECORDS_DIR,
    RecordExists as RecordExists,
    write_netlist_snapshot as write_netlist_snapshot,
    format_check_failure as format_check_failure,
    grid_check_lines as grid_check_lines,
    environment_lines as environment_lines,
    render_record as render_record,
    reserve_record_path as reserve_record_path,
    write_markdown_record as write_markdown_record,
    write_record as write_record,
    _fmt as _fmt,
    _publish_exclusive as _publish_exclusive,
    _dc_path_cell as _dc_path_cell,
)
from .runner import (
    RUNG_NAMES,
    RUNG_UNKNOWN,
    PointResult,
    ngspice_binary_sha256,
    ngspice_version,
)
from .testbench import Testbench

#: Minimum number of distinct process corners for the matrix to count as
#: "full" without a written justification.
MIN_PROCESS_CORNERS = 3


def _git(*args: str, cwd: Path) -> str:
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, check=False
        )
        return out.stdout.strip()
    except OSError:  # pragma: no cover - git always present in this repo
        return ""


#: ``sim/<slug>/corners/<record-id>/...`` -- the staging tree a run fills
#: before its record mints (see ``_is_unminted_record_staging``). The trailing
#: ``/`` anchors ``<record-id>`` as a directory component, so a flat file such
#: as ``corners/notes.txt`` is not staging. ``netlist-snapshots/`` is not
#: exempt: snapshots are written only at mint, beside the non-exempt record.
_STAGING_DIR_RE = re.compile(
    rf"^sim/(?P<slug>[^/]+)/{CORNERS_DIR}/(?P<rid>[^/]+)/"
)


def _is_unminted_record_staging(repo_root: Path, path: str) -> bool:
    """True when *path* is staging output of a record that has not minted yet.

    ``sim/<slug>/corners/<record-id>/`` holds a run's collected output from
    the moment the first corner lands until the record is minted under
    ``sim/<slug>/records/``. While no record with that id exists, that tree is
    scratch by definition -- nothing in git
    references it -- so for ``git_provenance``'s ``dirty`` flag it is not a
    modification of the committed tree. Counting it dirty is what once forced a
    resumed campaign to commit half-finished output into append-only evidence
    space just to keep the completing record citable (PR #745). Once the record
    is minted the same paths are evidence and count again.
    """
    m = _STAGING_DIR_RE.match(path)
    if not m:
        return False
    records_dir = repo_root / "sim" / m["slug"] / RECORDS_DIR
    minted = records_dir.is_dir() and any(
        p.name.startswith(m["rid"]) for p in records_dir.iterdir()
    )
    return not minted


def git_provenance(repo_root: Path) -> dict:
    commit = _git("rev-parse", "HEAD", cwd=repo_root)
    # --untracked-files=all so untracked output is reported per file: the
    # staging test needs the <record-id> path segment, which git collapses
    # away when it prints a whole untracked directory as a single line.
    entries = _git(
        "status", "--porcelain", "--untracked-files=all", cwd=repo_root
    ).splitlines()
    dirty = any(
        not (e.startswith("?? ")
             and _is_unminted_record_staging(repo_root, e[3:]))
        for e in entries
    )
    return {
        "commit": commit or "unknown",
        "short": (commit[:7] if commit else "unknown"),
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo_root) or "unknown",
        "dirty": dirty,
    }


def format_record_id(short_sha: str, when: _dt.datetime) -> str:
    """``<YYYYMMDD>-<HHMMSS>-<short-git-sha>`` -- see ``sim/README.md``.

    The git sha is the *only* provenance carried in the id; a dirty tree is
    reported inside the record body instead, so the id keeps the exact shape
    the ratified convention specifies.
    """
    return f"{when.strftime('%Y%m%d-%H%M%S')}-{short_sha}"


def allocate_record_id(
    repo_root: Path,
    records_dir: Path,
    when: _dt.datetime | None = None,
    git: dict | None = None,
) -> str:
    """Mint a fresh, unused ``<record-id>``.

    Append-only: if a record with this id already exists (same second, same
    commit) we advance the timestamp until the id is free rather than
    overwriting or inventing a non-conforming suffix. The id is not reserved
    here; the writers publish with exclusive creation and raise
    :class:`RecordExists` if another run took it first.
    """
    when = when or _dt.datetime.now(_dt.timezone.utc)
    short_sha = (git or git_provenance(repo_root))["short"]
    while True:
        record_id = format_record_id(short_sha, when)
        if not (records_dir / f"{record_id}.md").exists():
            return record_id
        when += _dt.timedelta(seconds=1)


#: Label column width of the provenance banner every driver prints before a
#: run. Set by the widest label (``ngspice sha256``), so every line's colon
#: lands in the same column.
_BANNER_LABEL_W = 14


def print_provenance_banner(
    pdk: Pdk,
    record_id: str,
    *,
    host: str = "",
    dirty: bool = False,
    note: str = "",
) -> None:
    """The provenance banner a ``sim/`` driver prints before it runs anything.

    One definition, one padding width -- the four drivers that print this
    banner had drifted to two different label widths while carrying the same
    four facts. ``host`` adds the fleet-attribution line (issue #182) for the
    drivers that report it; ``note`` is appended to the record-id line (e.g.
    ``" (NOT WRITTEN: --no-write)"``).

    ``dirty`` is not cosmetic. ``git_provenance`` reports whether the working
    tree had uncommitted changes at run time, and a run taken from a dirty
    tree is not citable as a clean-tree result: the commit sha in the record
    id does not describe what was actually simulated. Drivers that render
    their own record body already say so there; printing it here is what tells
    an operator writing a record **by hand** that they must.
    """
    print(f"{'pdk':<{_BANNER_LABEL_W}}: {pdk.variant} @ {pdk.version}")
    print(f"{'ngspice':<{_BANNER_LABEL_W}}: {ngspice_version()}")
    # Issue #182: the version string alone was found to be insufficient --
    # two differently-built binaries reported the identical banner a month
    # apart. Print the resolved binary's content hash too, so a future
    # comparison can tell a rebuild from a real change.
    print(f"{'ngspice sha256':<{_BANNER_LABEL_W}}: {ngspice_binary_sha256()}")
    if host:
        print(f"{'host':<{_BANNER_LABEL_W}}: {host}")
    print(f"{'record id':<{_BANNER_LABEL_W}}: {record_id}{note}")
    if dirty:
        print(f"{'working tree':<{_BANNER_LABEL_W}}: DIRTY at run time; "
              "not citable as a clean-tree result")


def _is_finite(value) -> bool:
    try:
        return math.isfinite(value)
    except TypeError:
        return False


def _safe_mean(values: list[float]) -> float:
    """Mean that cannot overflow (or raise) when every sample is finite."""
    mean = sum(values) / len(values)
    if math.isfinite(mean):
        return mean
    # The plain sum overflowed. Normalise by the largest magnitude first so
    # every term lies in [-1, 1]: fsum of n such terms is bounded by n and
    # cannot overflow (dividing by n per term is not enough -- rounding can
    # push fsum's intermediates past float max; see PR #421 review).
    lo, hi = min(values), max(values)
    scale = max(abs(lo), abs(hi))
    mean = math.fsum(v / scale for v in values) / len(values) * scale
    # The true mean of finite samples lies within [lo, hi]; clamp so final
    # rounding of the rescale cannot step outside (or to +/-inf).
    return min(max(mean, lo), hi)


def _spread_pct(lo: float, hi: float, mean: float) -> float | None:
    """(hi - lo) / |mean| in percent; None if zero-mean or not finite.

    None means "unevaluable": spread checks fail closed on it. A spread that
    cannot be represented (overflow, or a denominator that underflows to
    zero once rescaled) is reported as None, never as zero or NaN.
    """
    if not mean or not math.isfinite(mean):
        return None
    spread = (hi - lo) / abs(mean) * 100.0
    if not math.isfinite(spread):
        # Rescale so intermediates cannot overflow.
        scale = max(abs(lo), abs(hi), abs(mean))
        denom = abs(mean) / scale
        if not denom or not math.isfinite(denom):
            # |mean| is so small relative to the range that the scaled
            # denominator underflows: the spread is not representable.
            return None
        spread = ((hi / scale) - (lo / scale)) / denom * 100.0
    return spread if math.isfinite(spread) else None


def summarize(results: list[PointResult], measure_names: list[str]) -> dict:
    """Min / max / mean / spread of each measurement across the PVT grid."""
    summary: dict[str, dict] = {}
    ok = [r for r in results if r.status == "ok"]
    for name in measure_names:
        raw = [(r.measurements[name], r.point.corner_id) for r in ok if name in r.measurements]
        if not raw:
            summary[name] = {"n": 0}
            continue
        # Non-finite samples (NaN/inf from a directly constructed result or an
        # overflowed parse) are never graded as numbers: they are counted, left
        # out of the statistics, and force the spread to None (unevaluable) so
        # a spread check fails closed instead of comparing against NaN.
        samples = [(v, c) for v, c in raw if _is_finite(v)]
        n_bad = len(raw) - len(samples)
        if not samples:
            summary[name] = {
                "n": len(raw),
                "min": None,
                "min_at": None,
                "max": None,
                "max_at": None,
                "mean": None,
                "spread_pct": None,
                "nonfinite": n_bad,
            }
            continue
        values = [v for v, _ in samples]
        lo_value, lo_at = min(samples, key=lambda s: s[0])
        hi_value, hi_at = max(samples, key=lambda s: s[0])
        mean = _safe_mean(values)
        spread_pct = None if n_bad else _spread_pct(lo_value, hi_value, mean)
        summary[name] = {
            "n": len(raw),
            "min": lo_value,
            "min_at": lo_at,
            "max": hi_value,
            "max_at": hi_at,
            "mean": mean,
            "spread_pct": spread_pct,
        }
        if n_bad:
            summary[name]["nonfinite"] = n_bad
    return summary


#: Check kinds that are statistics over the whole PVT grid rather than
#: per-point assertions. These are the only kinds a degenerate grid can make
#: unevaluable (issue #253); ``min``/``max`` bounds are per-point and stay
#: fully graded no matter how small the grid is.
SPREAD_KINDS = ("max_spread_pct", "min_spread_pct")

#: Minimum number of completed samples for a spread statistic to mean
#: anything. Below this the max/min of the sample set are the same number by
#: construction, so ``spread_pct`` is identically 0 regardless of the DUT.
SPREAD_MIN_SAMPLES = 2


def _spread_is_evaluable(summary: dict, name: str) -> bool:
    """Can a spread check on ``name`` be decided from this grid at all?"""
    return (summary.get(name) or {}).get("n", 0) >= SPREAD_MIN_SAMPLES


def waived_checks(checks: dict[str, dict], summary: dict) -> list[dict]:
    """Spread checks this grid is too small to decide, with the reason why.

    Issue #253: ``sim/selftest.sh --quick`` collapses the grid to a single
    point, where ``spread_pct`` is 0 for *every* measurement by construction.
    That made ``smoke-bias``'s ``min_spread_pct`` floors -- whose whole
    purpose is to prove ``.temp`` / ``.lib`` actually move between points --
    permanently unsatisfiable, so ``--quick`` could never pass. The honest
    answer is neither "fail" nor "pass": the check was not evaluated, and the
    run must say so rather than bank a verdict the grid cannot support.

    Returns an empty list for any grid of >= ``SPREAD_MIN_SAMPLES`` points,
    so the full mandated PVT matrix is completely unaffected.
    """
    waived: list[dict] = []
    for name, spec in checks.items():
        if _spread_is_evaluable(summary, name):
            continue
        n = (summary.get(name) or {}).get("n", 0)
        for kind in SPREAD_KINDS:
            limit = spec.get(kind)
            if limit is None:
                continue
            waived.append(
                {
                    "measurement": name,
                    "kind": kind,
                    "limit": limit,
                    "n": n,
                    "reason": (
                        f"spread is undefined over {n} completed "
                        f"point{'' if n == 1 else 's'}; needs at least "
                        f"{SPREAD_MIN_SAMPLES}"
                    ),
                }
            )
    return waived


def scalar_bound_failures(value, spec: dict) -> list[str]:
    """Every way one measured scalar fails check ``spec`` (empty == it holds).

    The one scalar rule behind the record evaluator and both staging graders
    (issue #798). Fails closed on non-finite values: every comparison against
    NaN is False, and an infinity on the unbounded side of a one-sided check
    would otherwise pass (issue #420); that is the single ``"nonfinite"``
    entry. Otherwise each violated bound is reported -- ``"min"`` and
    ``"max"`` both, for an (inverted) range no value can satisfy -- so the
    record keeps every failure. ``min``/``max`` are inclusive. A spread
    bound is a grid-level statistic rather than a per-scalar bound, but a
    spec that bounds a measurement in any way still refuses a non-finite
    value for it. A spec with no bound at all (refused by
    ``testbench.validate_checks``) constrains nothing, and a missing value
    (``None``) fails: it is not a finite in-range number.
    """
    if not any(spec.get(k) is not None for k in ("min", "max", *SPREAD_KINDS)):
        return []
    if not _is_finite(value):
        return ["nonfinite"]
    failed: list[str] = []
    low, high = spec.get("min"), spec.get("max")
    if low is not None and value < low:
        failed.append("min")
    if high is not None and value > high:
        failed.append("max")
    return failed


def scalar_bound_failure(value, spec: dict) -> str | None:
    """The first failure of :func:`scalar_bound_failures`, or ``None``."""
    failed = scalar_bound_failures(value, spec)
    return failed[0] if failed else None


def evaluate_checks(
    checks: dict[str, dict],
    results: list[PointResult],
    summary: dict,
) -> list[dict]:
    """Return a list of check failures (empty list == everything passed)."""
    failures: list[dict] = []
    known = {"description", "min", "max", *SPREAD_KINDS}
    for name, spec in checks.items():
        unknown = sorted(set(spec) - known)
        if unknown:
            raise ValueError(f"check {name!r} has unsupported key(s) {unknown}")
        # One shared scalar rule (issue #798): fail closed on NaN/inf -- every
        # comparison against NaN is False, and an infinity on the unbounded
        # side of a one-sided check would otherwise pass (issue #420).
        for result in results:
            if result.status != "ok" or name not in result.measurements:
                continue
            value = result.measurements[name]
            for kind in scalar_bound_failures(value, spec):
                failures.append(
                    {
                        "measurement": name,
                        "kind": kind,
                        "limit": None if kind == "nonfinite" else spec[kind],
                        "value": str(value) if kind == "nonfinite" else value,
                        "at": result.point.corner_id,
                    }
                )
        # Grid-level spread checks. max_spread_pct is the usual "this must be
        # stable over PVT" assertion; min_spread_pct is its inverse and exists
        # to prove the harness is actually *moving* the corner -- a measurement
        # that is supposed to be strongly PVT-sensitive but comes back flat
        # means .temp / .lib never took effect.
        for kind, limit in (
            ("max_spread_pct", spec.get("max_spread_pct")),
            ("min_spread_pct", spec.get("min_spread_pct")),
        ):
            if limit is None:
                continue
            # A spread is a statistic *over the grid*; with fewer than two
            # samples it is not a weak measurement, it is undefined (issue
            # #253). Evaluating it anyway turns every single-point run into a
            # guaranteed min_spread_pct FAIL and a vacuous max_spread_pct
            # PASS. Such checks are reported separately by waived_checks()
            # instead of being silently decided here. Two samples that happen
            # to be *equal* remain a genuine min_spread_pct failure -- the
            # gate is the sample count, never the observed value -- so a
            # real "the grid never moved" regression is still caught.
            if not _spread_is_evaluable(summary, name):
                continue
            observed = (summary.get(name) or {}).get("spread_pct")
            violated = (
                observed is None
                or (kind == "max_spread_pct" and observed > limit)
                or (kind == "min_spread_pct" and observed < limit)
            )
            if violated:
                failures.append(
                    {
                        "measurement": name,
                        "kind": kind,
                        "limit": limit,
                        "value": observed,
                        "at": "grid",
                    }
                )
    return failures


def environment(
    pdk: Pdk,
    ngspice: str,
    repo_root: Path,
    git: dict | None = None,
    ngspice_sha256: str | None = None,
) -> dict:
    """Reproducibility provenance for the record.

    ``git`` should be sampled *before* the run starts. The harness writes its
    own per-corner logs into the tracked evidence tree, so sampling afterwards
    would report every record as taken against a dirty tree.

    ``ngspice_sha256`` is optional and defaults to ``None`` (rather than
    computing it here) so this function stays usable with a fabricated
    ``ngspice`` string in tests that need no real ngspice install (see
    ``sim/tests/test_harness.py``'s "No PDK and no ngspice required"
    contract). Real callers should pass ``runner.ngspice_binary_sha256()`` --
    issue #182 found the self-reported version string alone insufficient to
    detect a silent binary content change between two evidence-gathering
    runs, since two differently-built binaries reported the identical
    version banner.
    """
    try:
        user = getpass.getuser()
    except Exception:  # pragma: no cover - unusual environments
        user = "unknown"
    return {
        "harness_version": HARNESS_VERSION,
        "ngspice": ngspice,
        "ngspice_sha256": ngspice_sha256,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "host": socket.gethostname(),
        "user": user,
        "pdk": pdk.provenance(),
        "git": git if git is not None else git_provenance(repo_root),
    }


def matrix_conformance(tb: Testbench, points: list[PvtPoint]) -> dict:
    """Is this run the full PVT matrix CLAUDE.md mandates, or a subset?

    ``sim/README.md`` requires every record's *Corner matrix run* field to be
    the full matrix (−40/27/125 °C, ±10 % supply, process corners) "unless the
    record states why a subset was used". This returns what is missing so the
    CLI can insist on a written justification instead of quietly recording a
    thinner run.
    """
    temps = {round(p.temp_c, 6) for p in points}
    supplies = {round(p.vdd, 6) for p in points}
    process = {p.corner.name for p in points}

    required_temps = {round(t, 6) for t in DEFAULT_TEMPERATURES_C}
    nominal = tb.nominal_supply_v
    required_supplies = {
        round(nominal * (1.0 - DEFAULT_SUPPLY_TOLERANCE), 6),
        round(nominal, 6),
        round(nominal * (1.0 + DEFAULT_SUPPLY_TOLERANCE), 6),
    }

    missing: list[str] = []
    if not required_temps <= temps:
        missing.append(
            "temperature: missing "
            + ", ".join(f"{t:g} C" for t in sorted(required_temps - temps))
        )
    if not required_supplies <= supplies:
        missing.append(
            "supply: missing "
            + ", ".join(f"{v:.2f} V" for v in sorted(required_supplies - supplies))
        )
    if len(process) < MIN_PROCESS_CORNERS:
        missing.append(
            f"process: only {len(process)} corner(s) "
            f"({', '.join(sorted(process))}); at least {MIN_PROCESS_CORNERS} expected"
        )

    return {"full": not missing, "missing": missing}


def dc_path_census(results: list[PointResult]) -> dict:
    """How many corners landed on each DC continuation rung (issue #301).

    The grid-level companion to the per-corner ``dc_path`` field: a run that
    used to read "80 direct, 1 source-stepping" and now reads "81 direct" has
    moved numerically even if every printed measurement is unchanged. Keeping
    the census in the record means a reader comparing two records sees that
    in one line instead of diffing 81 raw ngspice logs.

    Rungs are emitted in ladder order (``runner.RUNG_NAMES``) and rungs no
    corner used are omitted, so the census reads as a short histogram rather
    than a mostly-zero table.
    """
    counts: dict[str, int] = {}
    for result in results:
        counts[result.dc_path.rung] = counts.get(result.dc_path.rung, 0) + 1
    ordered = {name: counts.pop(name) for name in RUNG_NAMES if name in counts}
    # Anything RUNG_NAMES does not know about (a future ngspice phrase) is
    # surfaced rather than dropped.
    ordered.update(dict(sorted(counts.items())))
    deepest = RUNG_UNKNOWN
    for name in RUNG_NAMES:
        if name in ordered and name != RUNG_UNKNOWN:
            deepest = name
    return {"by_rung": ordered, "deepest": deepest}


def build_record(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    results: list[PointResult],
    ngspice: str,
    repo_root: Path,
    record_id: str,
    started_utc: str,
    wall_seconds: float,
    claim: str = "",
    supersedes: str = "",
    statistical_convention: str = "",
    subset_reason: str = "",
    operating_conditions: dict[str, str] | None = None,
    git: dict | None = None,
    ngspice_sha256: str | None = None,
) -> dict:
    measure_names = list(tb.measure)
    summary = summarize(results, measure_names)
    failures = evaluate_checks(tb.checks, results, summary)
    waived = waived_checks(tb.checks, summary)
    n_ok = sum(1 for r in results if r.status == "ok")

    if n_ok != len(results):
        status = "error"
    elif failures:
        status = "fail"
    else:
        status = "pass"

    corners = []
    seen = set()
    for point in points:
        if point.corner.name not in seen:
            seen.add(point.corner.name)
            corners.append(
                {
                    "name": point.corner.name,
                    "sections": list(point.corner.sections),
                    "description": point.corner.description,
                }
            )

    # CLI-supplied fields (--operating-conditions key=value) win over the
    # testbench manifest's defaults, same override precedence as --claim.
    resolved_oc = dict(tb.operating_conditions)
    if operating_conditions:
        resolved_oc.update(operating_conditions)

    return {
        "record_id": record_id,
        "experiment": tb.experiment,
        "status": status,
        "started_utc": started_utc,
        "wall_seconds": round(wall_seconds, 2),
        "claim": claim or tb.claim,
        "supersedes": supersedes,
        "statistical_convention": statistical_convention,
        "operating_conditions": resolved_oc,
        "subset_reason": subset_reason,
        "matrix": matrix_conformance(tb, points),
        "testbench": tb.provenance(repo_root),
        "environment": environment(pdk, ngspice, repo_root, git, ngspice_sha256=ngspice_sha256),
        "grid": {
            "corners": corners,
            "temperatures_c": sorted({p.temp_c for p in points}),
            "supplies_v": sorted({p.vdd for p in points}),
            "points": len(points),
            "points_ok": n_ok,
        },
        "dc_paths": dc_path_census(results),
        "measure": dict(tb.measure),
        "checks": {
            "spec": tb.checks,
            "passed": not failures,
            "failures": failures,
            # Non-empty only on a degenerate (< 2 point) grid -- see
            # waived_checks(). Rendered into the record so a thin run can
            # never read as "every check passed" when some were never
            # evaluated at all (issue #253).
            "waived": waived,
        },
        "summary": summary,
        "points": [r.as_dict() for r in results],
    }


def parse_row_fields(
    line: str, fields: tuple[str, ...], tag: str = "ROW"
) -> dict[str, str]:
    """Parse one ``<tag> k=v k=v ...`` line into its fields.

    The deck writes key=value rather than bare positional fields for a
    load-bearing reason: a failed ``meas`` (no such crossing in band) leaves
    its value empty, and an empty *positional* field vanishes into the
    whitespace, so every field after it is read as the wrong quantity. That
    is not hypothetical -- record ``20260801-191742-84f67b8`` has 387 rows
    whose ``f0_rising_hz`` was read as ``f180_hz`` for exactly this reason,
    which is why its multiple-crossing self-check reported 14 points instead
    of 401. Missing keys are an error rather than a default, so a deck/driver
    drift can never again be silently absorbed as a plausible number.

    ``fields`` is the caller's own expected-field tuple (e.g. its module's
    ``ROW_FIELDS``) rather than something this module hardcodes, since
    different experiments' decks echo different field lists.

    ``tag`` is the leading word of the line kind being parsed, used only to
    name it in the error messages (the deck's hand-over lines are ``HOV``,
    not ``ROW``). It defaults to ``ROW`` so every pre-existing message is
    unchanged; the parsing and strictness do not depend on it.
    """
    result: dict[str, str] = {}
    for tok in line.split()[1:]:
        key, sep, val = tok.partition("=")
        if not sep:
            raise ValueError(f"{tag} field {tok!r} is not key=value: {line!r}")
        if key in result:
            raise ValueError(f"{tag} field {key!r} repeated: {line!r}")
        result[key] = val
    missing = [k for k in fields if k not in result]
    unknown = [k for k in result if k not in fields]
    if missing or unknown:
        raise ValueError(
            f"{tag} line does not match the deck's field list "
            f"(missing {missing}, unknown {unknown}): {line!r}"
        )
    return result
