"""Evidence-record discovery and freshness for sim/CHARACTERIZATION.md.

The record-selection and netlist-snapshot / artifact-store freshness
subsystem of ``build_characterization_report.py``, which re-exports it by
identity (issue #949): which record under ``sim/<slug>/records/`` a row
cites, and whether that record measured the *current* DUT. Split out as a
stdlib-only leaf so the report builder keeps only verdict extraction, the
DR-0018 envelope, the spec table and Markdown rendering -- the seam issue
#945 already drew between the two test suites. Nothing here is re-exported
from anywhere else, and nothing here imports the builder, ``spec/`` or
``sim/harness/``.

Nothing here re-simulates anything and nothing here is evidence in its own
right: the evidence is the append-only records under ``records/`` and the
frozen netlist snapshots under ``netlist-snapshots/``. This module only
reads those plus the current ``design/netlist/*.spice`` files.

## How "fresh" vs "stale" is determined

Freshness is bound to the *designated DUT of the source being graded*
(issue #393), not to "any design netlist the snapshot happens to contain".
``DUT_BY_SLUG`` names, for every experiment, which ``DUT_CANDIDATES`` entry
that experiment measures; a record is "fresh" only if the frozen snapshot
(``sim/<slug>/netlist-snapshots/<record-id>.spice``) holds the *current*
content of that one netlist, verbatim, byte for byte. Matching the *other*
candidate never counts: a stale ``ldo_core`` snapshot that also carries the
current standalone ``error_amp`` as an included supporting cell is STALE for a
core source.

Three evidence shapes are understood:

* Harness snapshots carry provenance headers (``* DUT netlist : <path>`` /
  ``* included design cell : <path>``, each with its sha256). The section
  for the expected netlist's path is the only text compared. If a
  ``DUT netlist`` section exists it must be the expected netlist (a
  different designated DUT, or two of them, is UNKNOWN); a supporting cell
  never satisfies the match for a source whose DUT is another file.
* Legacy snapshots (no section headers: a verbatim netlist copy, optionally
  with a one-line ``* source :`` header) are compared as a whole against the
  source's expected netlist only, using the explicit ``DUT_BY_SLUG`` mapping.
* Store-backed records (issue #597) have no snapshot file to read at all:
  since DR-0041 (issue #511) ``python3 sim/run_corners.py <bench>`` puts the
  frozen snapshot in the fleet artifact store and commits only the run's
  manifest (``manifests/artifacts/<slug>-<record-id>.manifest.json``, whose
  entries name the stored ``sim/<slug>/netlist-snapshots/<record-id>.spice``)
  plus the Markdown record. Such a record is graded from the sha256 lines its
  *own committed record* states under Environment -- ``DUT netlist sha256``
  for the netlist its Links section designates as the DUT, and one
  ``Included design netlist <path> sha256`` per supporting design cell --
  compared against the sha256 of the current netlist. A sha256 comparison
  stands in for the byte-containment test, and the designated-DUT rule is
  the same one the harness-snapshot shape applies: a record designating some
  other DUT is UNKNOWN, and a supporting cell never satisfies the match for a
  source whose DUT is another file. Nothing is fetched from the store and no
  ``klt`` call is made -- this module reads committed bytes only, because CI
  regenerates the report on every run with no broker in reach.

A record whose identity cannot be established (slug not in the mapping,
provenance naming some other DUT, headers but no section for the expected
netlist, ambiguous DUT sections, a store-backed record stating no sha256 for
the expected netlist) is UNKNOWN with the reason rendered in the report --
never guessed from a different netlist. A record that is neither snapshotted
nor store-backed -- a metadata-only correction record pointing back at an
earlier measurement -- is UNKNOWN, and is not selected over a record that is
a measurement. Selection (``latest_substantive_record()``) and rendering
share one grading entry point (``record_freshness()``) and the same expected
DUT, so they cannot disagree.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re

__all__ = [
    "REPO_ROOT",
    "SIM_DIR",
    "DUT_CANDIDATES",
    "DUT_BY_SLUG",
    "SECTION_HEADER_RE",
    "LEGACY_SOURCE_RE",
    "MANIFEST_SUBDIR",
    "SNAPSHOT_SUBDIR",
    "RECORD_DUT_PATH_RE",
    "RECORD_DUT_SHA_RE",
    "RECORD_INCLUDED_SHA_RE",
    "expected_dut",
    "latest_substantive_record",
    "freshness",
    "stored_snapshot_manifest",
    "stored_freshness",
    "record_freshness",
    "dut_current_shas",
]

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SIM_DIR = REPO_ROOT / "sim"

# The only two design netlists any experiment in sim/ instantiates as its
# "device under test" (as opposed to a supporting cell it merely includes).
# Keyed by the label used in the report.
DUT_CANDIDATES = {
    "ldo_core": REPO_ROOT / "design" / "netlist" / "ldo_core.spice",
    "error_amp": REPO_ROOT / "design" / "netlist" / "error_amp.spice",
}

# Which DUT_CANDIDATES entry each experiment designates as its device under
# test (issue #393). Explicit rather than inferred: freshness compares a
# snapshot against this one netlist only. A slug absent here has unknown
# identity and is reported "unknown", never matched against a guess.
DUT_BY_SLUG = {
    "amp-openloop": "error_amp",
    "psrr-dc": "error_amp",
    "amp-selfosc": "ldo_core",
    "current-limit": "ldo_core",
    "dropout-vs-load": "ldo_core",
    "enable-shutdown": "ldo_core",
    "line-regulation": "ldo_core",
    "load-regulation": "ldo_core",
    "load-transient": "ldo_core",
    "loop-stability": "ldo_core",
    "mc-output-accuracy": "ldo_core",
    "op-point-sanity": "ldo_core",
    "psrr-vs-freq": "ldo_core",
    "psrr-vs-freq-50ma": "ldo_core",
    "quiescent-current": "ldo_core",
    "soft-start": "ldo_core",
    "soft-start-loop-gain": "ldo_core",
    "startup": "ldo_core",
    "vref-transfer": "ldo_core",
    "vref-transfer-50ma": "ldo_core",
}

# Harness provenance header: one per concatenated section. The hash line is
# either a single unlabelled `* sha256 :` or one-or-more labelled lines
# (`* sha256 (committed) :` / `* sha256 (rendered) :`, issue #826).
SECTION_HEADER_RE = re.compile(
    rb"^\* =+\n\* (DUT netlist|included design cell|testbench fragment)[ ]*: ([^\n]+)\n"
    rb"(?:\* sha256[^:\n]*:[^\n]*\n)+\* =+\n",
    re.MULTILINE,
)
LEGACY_SOURCE_RE = re.compile(rb"^\* source[ ]*: ([^\n]+)$", re.MULTILINE)

# Store-backed records (issue #597). Where `sim/harness/evidence_store.py`
# installs a run's artifact manifest, relative to the repo root, and the
# directory name its snapshot entry is named under -- kept as a relative
# constant so repointing REPO_ROOT (as the tests do) repoints this too.
MANIFEST_SUBDIR = pathlib.Path("manifests") / "artifacts"
SNAPSHOT_SUBDIR = "netlist-snapshots"
# The record's own statement of what went into its snapshot, as
# `sim/harness/report.py` renders it: the Links bullet naming the designated
# DUT, the Environment line giving that netlist's sha256, and one
# self-describing line per other design cell frozen alongside it.
RECORD_DUT_PATH_RE = re.compile(
    r"^[ \t]*-[ \t]*DUT netlist:[ \t]*`([^`\n]+)`[ \t]*$", re.MULTILINE
)
RECORD_DUT_SHA_RE = re.compile(
    r"^[ \t]*-[ \t]*DUT netlist sha256:[ \t]*`([0-9a-f]{64})`[ \t]*$", re.MULTILINE
)
RECORD_INCLUDED_SHA_RE = re.compile(
    r"^[ \t]*-[ \t]*Included design netlist[ \t]*`([^`\n]+)`[ \t]*"
    r"sha256:[ \t]*`([0-9a-f]{64})`[ \t]*$",
    re.MULTILINE,
)


# ---------------------------------------------------------------------------
# Evidence-record discovery
# ---------------------------------------------------------------------------

def expected_dut(slug: str) -> str | None:
    """The DUT_CANDIDATES label ``slug`` designates as its DUT, if mapped."""
    return DUT_BY_SLUG.get(slug)


def latest_substantive_record(
    slug: str, dut: str | None = None
) -> tuple[pathlib.Path | None, pathlib.Path | None]:
    """The most recent record-id under sim/<slug>/records/ that is itself a
    measurement -- i.e. one that froze a netlist snapshot of its own, rather
    than a metadata-only correction record pointing back at an earlier one
    (sim/README.md's Supersedes/correction convention). Record ids sort
    chronologically as strings (YYYYMMDD-HHMMSS-sha), so newest means
    lexicographically last.

    A record counts as a measurement when its snapshot is *committed* at
    ``sim/<slug>/netlist-snapshots/<record-id>.spice`` **or** when its
    committed artifact manifest names that snapshot as a stored object
    (``stored_snapshot_manifest()``) -- the DR-0041 shape, where the bytes
    went to the fleet artifact store and only the manifest and the record
    were committed (issue #597). Requiring the file alone skipped every
    store-backed record, so the row kept citing an older one; requiring
    neither would promote correction records, which have no snapshot in
    either place and must keep being skipped. The returned snapshot path is
    None for a store-backed record: there is no file to read, and
    ``record_freshness()`` grades it from the record instead.

    Recency alone is not the selector, though: the newest record whose
    snapshot still matches the *current* DUT wins over a strictly newer
    record measured against a DUT that has since been replaced (issue #311).
    Record ids are minted when a branch runs its bench, not when it merges,
    so a branch that mints a record while ``main``'s DUT changes underneath
    it lands a record that is both newest *and* pre-swap -- which, selected
    on recency alone, downgrades the row from fresh to stale even though a
    matching record is sitting right there in the same directory. That is
    exactly what #308's ``20260923-093349-7674ddf`` (pre-DR-0033 DUT) would
    have done to ``20260923-005938-b62ac83`` (post-swap) on the Iq row.

    Freshness is judged by ``record_freshness()`` -- the same test the report
    applies to whatever record this returns -- so there is exactly one
    definition of "matches the current DUT" here, for both shapes.

    Fallbacks, both unchanged in behaviour: when no record matches the
    current DUT the newest record that *is* a measurement is returned (so a
    genuinely stale row still reports as stale, citing its newest evidence),
    and when no record is a measurement at all the newest record is returned
    with no snapshot so the gap is still visible rather than silently empty.
    """
    records_dir = SIM_DIR / slug / "records"
    snapshots_dir = SIM_DIR / slug / "netlist-snapshots"
    if not records_dir.is_dir():
        return None, None
    if dut is None:
        dut = expected_dut(slug)
    records = sorted(records_dir.glob("*.md"), reverse=True)
    newest_measurement: tuple[pathlib.Path, pathlib.Path | None] | None = None
    for record in records:
        snapshot: pathlib.Path | None = snapshots_dir / f"{record.stem}.spice"
        if not snapshot.is_file():
            if stored_snapshot_manifest(record) is None:
                continue  # neither committed nor stored: a correction record
            snapshot = None
        if newest_measurement is None:
            newest_measurement = (record, snapshot)
        if record_freshness(record, snapshot, dut)[0] == "fresh":
            return record, snapshot
    if newest_measurement is not None:
        return newest_measurement
    return (records[0], None) if records else (None, None)


def _repo_rel(path: pathlib.Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def freshness(
    snapshot: pathlib.Path | None, dut: str | None
) -> tuple[str, str | None, str | None]:
    """Is ``snapshot`` a measurement of the *current* netlist ``dut``?

    ``dut`` is a ``DUT_CANDIDATES`` label: the netlist the source being
    graded designates as its device under test (issue #393). Returns
    ``(status, matched-dut-label, reason)`` with status in {fresh, stale,
    unknown}; ``reason`` explains an unknown (and is None otherwise).
    """
    if snapshot is None or not snapshot.is_file():
        return "unknown", None, "no netlist snapshot committed for this record"
    if dut is None or dut not in DUT_CANDIDATES:
        return "unknown", None, "no expected DUT is mapped for this experiment"
    current = DUT_CANDIDATES[dut].read_bytes()
    expected_path = _repo_rel(DUT_CANDIDATES[dut]).encode()
    data = snapshot.read_bytes()

    headers = list(SECTION_HEADER_RE.finditer(data))
    if not headers:
        # Legacy: whole file is a verbatim netlist copy. An optional
        # `* source :` line must not name some other design netlist.
        src = LEGACY_SOURCE_RE.search(data)
        if src is not None and src.group(1).strip() != expected_path:
            return (
                "unknown",
                None,
                f"snapshot source `{src.group(1).strip().decode()}` is not the "
                f"expected DUT `{expected_path.decode()}`",
            )
        return ("fresh", dut, None) if current in data else ("stale", None, None)

    sections = []  # (kind, path, body)
    for i, m in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(data)
        sections.append((m.group(1), m.group(2).strip(), data[m.end():end]))

    designated = [sec for sec in sections if sec[0] == b"DUT netlist"]
    if len(designated) > 1:
        return "unknown", None, "snapshot designates more than one DUT section"
    if designated and designated[0][1] != expected_path:
        return (
            "unknown",
            None,
            f"snapshot designates `{designated[0][1].decode()}` as its DUT, "
            f"not the expected `{expected_path.decode()}`",
        )
    matching = [
        sec for sec in sections
        if sec[1] == expected_path and sec[0] in (b"DUT netlist", b"included design cell")
    ]
    if not matching:
        return (
            "unknown",
            None,
            f"snapshot has no section for the expected DUT `{expected_path.decode()}`",
        )
    if any(current in body for _kind, _path, body in matching):
        return "fresh", dut, None
    return "stale", None, None


def stored_snapshot_manifest(record: pathlib.Path) -> pathlib.Path | None:
    """``record``'s committed manifest, if its snapshot went to the store.

    Under DR-0041 (issue #511) ``run_corners.py`` stores the frozen netlist
    snapshot instead of committing it, and commits
    ``manifests/artifacts/<slug>-<record-id>.manifest.json`` with an entry
    named ``sim/<slug>/netlist-snapshots/<record-id>.spice``. That entry is
    the committed proof that this record *is* a measurement with a snapshot,
    which is the one thing selection needs to know (issue #597).

    Returns None when there is no such manifest, or when its entries do not
    name this record's snapshot -- a metadata-only correction record has
    neither, so it keeps being skipped exactly as before. A manifest that is
    unreadable or not shaped as ``{"entries": [{"name": ...}, ...]}`` also
    counts as absent rather than raising: the report builder this module
    serves is a read-only rollup over committed evidence and must still
    print a full report, and ``scripts/check_artifact_manifests.py verify``
    is what validates manifests and their stored bytes.
    """
    slug = record.parent.parent.name
    rid = record.stem
    path = REPO_ROOT / MANIFEST_SUBDIR / f"{slug}-{rid}.manifest.json"
    if not path.is_file():
        return None
    try:
        entries = json.loads(path.read_text()).get("entries")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(entries, list):
        return None
    wanted = f"sim/{slug}/{SNAPSHOT_SUBDIR}/{rid}.spice"
    for entry in entries:
        if isinstance(entry, dict) and entry.get("name") == wanted:
            return path
    return None


def stored_freshness(
    record: pathlib.Path, dut: str | None
) -> tuple[str, str | None, str | None]:
    """``freshness()`` for a record whose snapshot is in the artifact store.

    Same question and the same three answers, from committed bytes only: the
    record states under Environment the sha256 of every design netlist frozen
    into its snapshot, so comparing those against ``sha256(current netlist)``
    stands in for the byte-containment test ``freshness()`` applies to a
    snapshot file. Nothing is fetched and no ``klt`` call is made.

    The designated-DUT rule is ``freshness()``'s, unchanged: a record whose
    Links section designates some *other* netlist as its DUT is unknown even
    if it lists the expected one as a supporting cell, and a record that
    designates no DUT at all (the ``error_amp`` benches, which instantiate it
    as an included design cell) is graded on its ``Included design netlist``
    line for the expected path. The ``Manifest sha256`` line is deliberately
    not consulted -- it hashes the bench's ``tb.json``, not any netlist.
    """
    if dut is None or dut not in DUT_CANDIDATES:
        return "unknown", None, "no expected DUT is mapped for this experiment"
    expected_path = _repo_rel(DUT_CANDIDATES[dut])
    text = record.read_text()

    designated = set(RECORD_DUT_PATH_RE.findall(text))
    if len(designated) > 1:
        return "unknown", None, "record designates more than one DUT netlist"
    shas: list[str] = []
    if designated:
        only = designated.pop()
        if only != expected_path:
            return (
                "unknown",
                None,
                f"record designates `{only}` as its DUT, not the expected "
                f"`{expected_path}`",
            )
        shas += RECORD_DUT_SHA_RE.findall(text)
    shas += [
        sha for path, sha in RECORD_INCLUDED_SHA_RE.findall(text)
        if path == expected_path
    ]
    if not shas:
        return (
            "unknown",
            None,
            f"record states no sha256 for the expected DUT `{expected_path}` "
            "and its netlist snapshot is stored, not committed",
        )
    current = hashlib.sha256(DUT_CANDIDATES[dut].read_bytes()).hexdigest()
    return ("fresh", dut, None) if current in shas else ("stale", None, None)


def record_freshness(
    record: pathlib.Path | None, snapshot: pathlib.Path | None, dut: str | None
) -> tuple[str, str | None, str | None]:
    """Freshness of ``record``, whichever shape its netlist snapshot takes.

    The one grading entry point selection and rendering share, so they cannot
    disagree (issue #597): a committed snapshot is graded by ``freshness()``,
    a store-backed record by ``stored_freshness()``, and a record that is
    neither -- a metadata-only correction record -- keeps reporting the
    no-snapshot unknown it always did.
    """
    if snapshot is not None and snapshot.is_file():
        return freshness(snapshot, dut)
    if record is not None and stored_snapshot_manifest(record) is not None:
        return stored_freshness(record, dut)
    return freshness(None, dut)


def dut_current_shas() -> dict[str, str]:
    return {
        label: hashlib.sha256(path.read_bytes()).hexdigest()
        for label, path in DUT_CANDIDATES.items()
    }
