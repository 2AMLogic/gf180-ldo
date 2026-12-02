#!/usr/bin/env python3
"""Unit tests for sim/build_characterization_report.py's record selection
and netlist-snapshot / artifact-store freshness.

    python3 -m unittest discover -s sim/tests -v

Issue #945 moved these suites here out of
``test_build_characterization_report.py``, which keeps the verdict-extraction,
envelope and spec-table suites (issue #251). These cover the selection rule
(issue #311), the designated-DUT rule (issue #393) and store-backed records
(issue #597). ``_SyntheticCharacterizationTreeMixin`` is the one synthetic
``design/netlist`` tree all three suites repoint ``bcr`` and
``characterization_freshness`` at -- the fixture each of them used to
hand-copy -- so they assert the *rule*, never whichever records happen to be
committed today.

Issue #949 moved the production half of #945's seam: the discovery and
freshness functions these suites exercise now live in the stdlib-only
sibling ``sim/characterization_freshness.py``, re-exported by identity from
``build_characterization_report``. ``CharacterizationFreshnessBoundaryTests``
holds that split.

No PDK, no ngspice, no network -- synthetic trees plus committed text only.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))
import characterization_freshness as cf  # noqa: E402  -- needs sim/ on sys.path
from harness import report as harness_report  # noqa: E402
from harness import testbench as harness_testbench  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_build_characterization_report import (  # noqa: E402
    _MATRIX_FIELDS,
    _REPORT_PATH,
    _full_envelope_rows,
    _matrix_row,
    bcr,
)
from test_ngspice_provenance import top_level_names  # noqa: E402

_FRESHNESS_PATH = SIM_DIR / "characterization_freshness.py"

# The public symbols issue #949 moves out of the report builder, per its own
# list: the DUT mapping, the snapshot/manifest constants, the discovery,
# freshness and digest functions, and the two repo-path anchors they read.
MOVED_SYMBOLS = {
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
}
# Moved too, but private: not re-exported, and nothing outside the sibling
# may reach for it.
MOVED_PRIVATE_NAMES = {"_repo_rel"}


def _imported_roots(source: str) -> set[str]:
    """Top-level package names ``source`` imports, AST-walked."""
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    return imported


class _SyntheticCharacterizationTreeMixin:
    """A throwaway ``design/netlist`` tree with ``bcr`` repointed at it.

    A plain mixin (not a TestCase) so unittest discovery never collects the
    abstract base; the synthetic-tree suites below inherit it and set
    ``SLUG``, the one experiment the tree has records for. Every suite maps
    its slug to ``ldo_core``; the current ``error_amp`` is a candidate too so
    a snapshot may include it as a supporting cell.

    Both modules are repointed (issue #949): the functions run from
    ``characterization_freshness``, so they read *its* globals, while the
    suites keep patching through ``bcr``. The two share one
    ``dut_candidates`` / ``dut_by_slug`` object, so an in-place mutation
    through either module -- ``bcr.DUT_BY_SLUG[...] = ...`` -- reaches both.

    ``CORE`` is the current ``ldo_core`` source and ``STALE_CORE`` the
    superseded one (the pre-DR-0033 swap #311 is about); ``AMP`` and
    ``STALE_AMP`` are the same pair for ``error_amp``.
    """

    CORE = ".subckt ldo_core vin vout\nRz n1 n2 1k ppolyf_u_3k\n.ends\n"
    STALE_CORE = ".subckt ldo_core vin vout\nRz n1 n2 1k ppolyf_u_1k\n.ends\n"
    AMP = ".subckt error_amp inp inn out\nRa a b 1k\n.ends\n"
    STALE_AMP = ".subckt error_amp inp inn out\nRa a b 2k\n.ends\n"
    CORE_REL = "design/netlist/ldo_core.spice"
    AMP_REL = "design/netlist/error_amp.spice"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        netlists = self.root / "design" / "netlist"
        netlists.mkdir(parents=True)
        self.core = netlists / "ldo_core.spice"
        self.amp = netlists / "error_amp.spice"
        self.core.write_text(self.CORE)
        self.amp.write_text(self.AMP)

        self.records_dir = self.root / "sim" / self.SLUG / "records"
        self.snapshots_dir = self.root / "sim" / self.SLUG / "netlist-snapshots"
        self.manifests_dir = self.root / "manifests" / "artifacts"
        for directory in (self.records_dir, self.snapshots_dir, self.manifests_dir):
            directory.mkdir(parents=True)

        dut_candidates = {"ldo_core": self.core, "error_amp": self.amp}
        dut_by_slug = {self.SLUG: "ldo_core"}
        for module in (cf, bcr):
            for name, value in (
                ("REPO_ROOT", self.root),
                ("SIM_DIR", self.root / "sim"),
                ("DUT_CANDIDATES", dut_candidates),
                ("DUT_BY_SLUG", dut_by_slug),
            ):
                original = getattr(module, name)
                setattr(module, name, value)
                self.addCleanup(setattr, module, name, original)


class TestLatestSubstantiveRecordPrefersCurrentDut(
    _SyntheticCharacterizationTreeMixin, unittest.TestCase
):
    """Record selection is freshness-first, not recency-only (issue #311).

    Record ids are minted when a branch *runs* its bench, not when it
    merges, so a branch that measures against the DUT it started from can
    land a record that is simultaneously the newest by id and a measurement
    of a DUT `main` has since replaced. Selected on recency alone that
    record downgrades its row from fresh to stale even though a record
    matching the current DUT is sitting in the same directory -- what
    #308's `20260923-093349-7674ddf` (pre-DR-0033) would have done to
    `20260923-005938-b62ac83` (post-swap) on the Iq row.

    Synthetic trees only: `bcr.REPO_ROOT`, `bcr.SIM_DIR`, `bcr.DUT_CANDIDATES`
    and `bcr.DUT_BY_SLUG` are repointed at a tempdir so these assert the
    selection *rule*, not whichever records happen to be committed today.
    """

    SLUG = "zz-selection-fixture"

    def _add_record(self, record_id: str, snapshot_of: str | None = None) -> None:
        """A record, plus (optionally) its frozen netlist snapshot.

        `snapshot_of=None` is the metadata-only correction record case: a
        record with no snapshot of its own, which is not a measurement and
        must never be selected over one that is.
        """
        (self.records_dir / f"{record_id}.md").write_text(
            f"# {record_id}\n\n**Overall: PASS**\n"
        )
        if snapshot_of is not None:
            (self.snapshots_dir / f"{record_id}.spice").write_text(
                f"* frozen DUT snapshot for {record_id}\n{snapshot_of}"
            )

    def _selected_id(self) -> str | None:
        record, _snapshot = bcr.latest_substantive_record(self.SLUG)
        return None if record is None else record.stem

    def test_a_newer_stale_record_does_not_outrank_an_older_fresh_one(self):
        """The #311 regression: stale-latest vs. fresh-earlier."""
        self._add_record("20260923-005938-b62ac83", self.CORE)
        self._add_record("20260923-093349-7674ddf", self.STALE_CORE)

        record, snapshot = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(record.stem, "20260923-005938-b62ac83")
        # ...and the row therefore reports fresh, which is the whole point:
        # the false downgrade was the observable defect.
        self.assertEqual(bcr.freshness(snapshot, "ldo_core"), ("fresh", "ldo_core", None))

    def test_the_newest_record_still_wins_when_it_matches_the_current_dut(self):
        """Recency is still the tiebreak among records that do match."""
        self._add_record("20260923-005938-b62ac83", self.CORE)
        self._add_record("20260923-125526-8225d5d", self.CORE)
        self.assertEqual(self._selected_id(), "20260923-125526-8225d5d")

    def test_a_newer_snapshotless_record_is_still_skipped(self):
        """Unchanged: a correction record is not a measurement."""
        self._add_record("20260923-005938-b62ac83", self.CORE)
        self._add_record("20260923-201500-deadbee", snapshot_of=None)
        self.assertEqual(self._selected_id(), "20260923-005938-b62ac83")

    def test_no_matching_snapshot_falls_back_to_the_newest_snapshotted_record(self):
        """Edge case: a genuinely stale row still reports as stale, citing
        its newest evidence -- the pre-#311 behaviour, unchanged.
        """
        self._add_record("20260801-003015-b64d60e", self.STALE_CORE)
        self._add_record("20260923-093349-7674ddf", self.STALE_CORE)

        record, snapshot = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(record.stem, "20260923-093349-7674ddf")
        self.assertEqual(bcr.freshness(snapshot, "ldo_core"), ("stale", None, None))

    def test_no_snapshots_at_all_falls_back_to_the_newest_record(self):
        self._add_record("20260801-003015-b64d60e", snapshot_of=None)
        self._add_record("20260923-093349-7674ddf", snapshot_of=None)

        record, snapshot = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(record.stem, "20260923-093349-7674ddf")
        self.assertIsNone(snapshot)

    def _write_matrix(self, record_id: str, rows: list[dict]) -> None:
        with (self.records_dir / f"{record_id}-matrix.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=_MATRIX_FIELDS)
            writer.writeheader()
            writer.writerows(rows)

    def test_a_newly_selected_partial_record_cannot_render_a_current_full_row_pass(self):
        """Issue #410: freshness-first selection keeps choosing the newest
        record that matches the current DUT, even when it is a diagnostic
        subset. The older complete record must not be silently substituted,
        and the subset must not read as a whole-row PASS.
        """
        full_id, partial_id = "20260923-005938-b62ac83", "20260924-010101-abcdef0"
        self._add_record(full_id, self.CORE)
        self._write_matrix(full_id, _full_envelope_rows())
        self._add_record(partial_id, self.CORE)
        self._write_matrix(partial_id, [_matrix_row(1, 1.0, 0.5, "PASS")])

        record, snapshot = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(record.stem, partial_id)
        self.assertEqual(bcr.freshness(snapshot, "ldo_core")[0], "fresh")
        env = bcr.envelope_verdict(record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "UNKNOWN")
        self.assertEqual(env["coverage"]["n_covered"], 1)
        self.assertEqual(env["coverage"]["n_required"], 630)

        # The older complete record, graded on its own, is still a PASS --
        # the downgrade comes from the selected record, not from the grader.
        older = bcr.envelope_verdict(self.records_dir / f"{full_id}.md",
                                     bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(older["verdict"], "PASS")

    def test_an_empty_or_missing_records_directory_is_still_none_none(self):
        self.assertEqual(bcr.latest_substantive_record(self.SLUG), (None, None))
        self.assertEqual(
            bcr.latest_substantive_record("zz-no-such-slug"), (None, None)
        )


class TestCommittedTreeSelection(unittest.TestCase):
    """The same rule against the real, committed records under `sim/`.

    Stated as the invariant rather than as "today's answer": for every slug
    the report cites, if *any* of that slug's records matches the current
    DUT then the selected record must be the newest such record. A future
    branch that legitimately lands an out-of-order record (the #311
    scenario) therefore exercises this test rather than breaking it.
    """

    def _fresh_record_ids(self, slug: str) -> list[str]:
        records_dir = bcr.SIM_DIR / slug / "records"
        snapshots_dir = bcr.SIM_DIR / slug / "netlist-snapshots"
        return [
            record.stem
            for record in sorted(records_dir.glob("*.md"))
            if bcr.freshness(
                snapshots_dir / f"{record.stem}.spice", bcr.expected_dut(slug)
            )[0]
            == "fresh"
        ]

    def test_no_cited_slug_is_reported_stale_while_a_matching_record_exists(self):
        slugs = sorted({source.slug for row in bcr.ROWS for source in row.sources})
        self.assertGreater(len(slugs), 5, "row->slug mapping not found")
        checked = 0
        for slug in slugs:
            fresh_ids = self._fresh_record_ids(slug)
            if not fresh_ids:
                continue  # every record predates the current DUT: row is stale
            checked += 1
            with self.subTest(slug=slug):
                record, snapshot = bcr.latest_substantive_record(slug)
                self.assertEqual(bcr.freshness(snapshot, bcr.expected_dut(slug))[0], "fresh")
                self.assertEqual(record.stem, fresh_ids[-1])
        self.assertGreater(checked, 0, "no committed slug has a fresh record")


class TestFreshnessBindsToDesignatedDut(
    _SyntheticCharacterizationTreeMixin, unittest.TestCase
):
    """Freshness identifies the circuit actually measured (issue #393).

    A snapshot that merely *contains* the current standalone amplifier as an
    included supporting cell must not be fresh for a core source. Synthetic
    trees only; the committed evidence is not consulted.
    """

    SLUG = "zz-bind-fixture"

    @staticmethod
    def _section(label: str, path: str, body: str) -> str:
        bar = "* " + "=" * 70
        return f"{bar}\n* {label:<21}: {path}\n* sha256               : 00\n{bar}\n{body}"

    def _snap(self, name: str, text: str) -> Path:
        path = self.root / f"{name}.spice"
        path.write_text(text)
        return path

    def _harness(self, dut_rel: str, dut_body: str, cells=()) -> str:
        parts = ["* Frozen netlist snapshot\n\n"]
        parts.append(self._section("DUT netlist", dut_rel, dut_body))
        for rel, body in cells:
            parts.append(self._section("included design cell", rel, body))
        parts.append(self._section("testbench fragment", "sim/x/tb.spice", ".end\n"))
        return "\n".join(parts)

    def _write_real_snapshot(self, name: str, manifest_extra: dict) -> Path:
        """Freeze a snapshot with the harness's own writer (no hand-built header)."""
        tb_dir = self.root / "sim" / name / "testbench"
        tb_dir.mkdir(parents=True)
        (tb_dir / "stim.spice").write_text("Vin vin 0 dc 1\n")
        manifest = {"name": name, "netlist": "stim.spice", "measure": {"v": "v(vin)"}}
        manifest.update(manifest_extra)
        (tb_dir / "tb.json").write_text(json.dumps(manifest))
        tb = harness_testbench.load(tb_dir)
        return harness_report.write_netlist_snapshot(
            tb, tb_dir.parent, "20260101-000000-abc1234", repo_root=self.root
        )

    def test_parser_sees_every_section_of_the_writers_real_output(self):
        snap = self._write_real_snapshot("zz-real", {"dut_netlist": "design/netlist/ldo_core.spice"})
        kinds = [
            (m.group(1), m.group(2).strip())
            for m in bcr.SECTION_HEADER_RE.finditer(snap.read_bytes())
        ]
        self.assertEqual(
            [k for k, _ in kinds], [b"DUT netlist", b"testbench fragment"]
        )

    def test_header_regex_accepts_unlabelled_and_labelled_sha_lines(self):
        bar = b"* " + b"=" * 70 + b"\n"
        for kind in (b"DUT netlist", b"included design cell", b"testbench fragment"):
            for shas in (
                b"* sha256               : 00\n",
                b"* sha256 (committed)   : 00\n* sha256 (rendered)    : 11\n",
            ):
                data = bar + b"* " + kind.ljust(21) + b": p\n" + shas + bar
                m = bcr.SECTION_HEADER_RE.search(data)
                self.assertIsNotNone(m, (kind, shas))
                self.assertEqual((m.group(1), m.group(2)), (kind, b"p"))

    def test_fragment_only_snapshot_of_a_dut_mapped_experiment_is_unknown(self):
        snap = self._write_real_snapshot("zz-frag", {})
        status, label, reason = bcr.freshness(snap, "ldo_core")
        self.assertEqual((status, label), ("unknown", None))
        self.assertIn("no section for the expected DUT", reason)

    def test_stale_core_with_current_included_amp_is_stale_for_a_core_source(self):
        snap = self._snap(
            "a",
            self._harness(self.CORE_REL, self.STALE_CORE, [(self.AMP_REL, self.AMP)]),
        )
        self.assertEqual(bcr.freshness(snap, "ldo_core"), ("stale", None, None))

    def test_current_core_dut_is_fresh_for_core(self):
        snap = self._snap(
            "b",
            self._harness(self.CORE_REL, self.CORE, [(self.AMP_REL, self.STALE_AMP)]),
        )
        self.assertEqual(bcr.freshness(snap, "ldo_core"), ("fresh", "ldo_core", None))

    def test_current_core_with_stale_supporting_amp_is_not_an_amp_measurement(self):
        snap = self._snap(
            "c",
            self._harness(self.CORE_REL, self.CORE, [(self.AMP_REL, self.STALE_AMP)]),
        )
        status, label, reason = bcr.freshness(snap, "error_amp")
        self.assertEqual(status, "unknown")
        self.assertIsNone(label)
        self.assertIn(self.CORE_REL, reason)

    def test_current_core_with_current_included_amp_is_not_fresh_for_an_amp_source(self):
        snap = self._snap(
            "d",
            self._harness(self.CORE_REL, self.CORE, [(self.AMP_REL, self.AMP)]),
        )
        self.assertEqual(bcr.freshness(snap, "error_amp")[0], "unknown")

    def test_standalone_amp_with_current_content_is_fresh_for_amp(self):
        bar = self._section("included design cell", self.AMP_REL, self.AMP)
        snap = self._snap("e", "* hdr\n" + bar + self._section("testbench fragment", "t", "x\n"))
        self.assertEqual(bcr.freshness(snap, "error_amp"), ("fresh", "error_amp", None))

    def test_standalone_stale_amp_is_stale_for_amp(self):
        snap = self._snap("f", "* hdr\n" + self._section("DUT netlist", self.AMP_REL, self.STALE_AMP))
        self.assertEqual(bcr.freshness(snap, "error_amp"), ("stale", None, None))

    def test_legacy_headerless_snapshots_are_compared_to_the_expected_netlist_only(self):
        core_only = self._snap("g", "* legacy\n" + self.CORE)
        amp_only = self._snap("h", "* legacy\n" + self.AMP)
        self.assertEqual(bcr.freshness(core_only, "ldo_core")[0], "fresh")
        self.assertEqual(bcr.freshness(core_only, "error_amp")[0], "stale")
        self.assertEqual(bcr.freshness(amp_only, "error_amp")[0], "fresh")
        # The demonstrated defect: stale core + current amp, headerless.
        mixed = self._snap("i", "* legacy\n" + self.STALE_CORE + self.AMP)
        self.assertEqual(bcr.freshness(mixed, "ldo_core"), ("stale", None, None))

    def test_legacy_source_header_naming_another_netlist_is_unknown(self):
        snap = self._snap("j", f"* source     : {self.AMP_REL}\n" + self.AMP)
        status, _label, reason = bcr.freshness(snap, "ldo_core")
        self.assertEqual(status, "unknown")
        self.assertIn(self.AMP_REL, reason)

    def test_missing_snapshot_unmapped_dut_and_ambiguous_dut_are_unknown_with_reason(self):
        self.assertEqual(bcr.freshness(None, "ldo_core")[0], "unknown")
        snap = self._snap("k", "* legacy\n" + self.CORE)
        status, _l, reason = bcr.freshness(snap, None)
        self.assertEqual((status, bool(reason)), ("unknown", True))
        two = self._snap(
            "l",
            "* h\n"
            + self._section("DUT netlist", self.CORE_REL, self.CORE)
            + self._section("DUT netlist", self.CORE_REL, self.CORE),
        )
        status, _l, reason = bcr.freshness(two, "ldo_core")
        self.assertEqual(status, "unknown")
        self.assertIn("more than one", reason)

    def test_selection_rejects_incidental_amp_match_but_keeps_genuine_earlier_fresh(self):
        for rid in ("20260901-000000-aaaaaaa", "20260902-000000-bbbbbbb"):
            (self.records_dir / f"{rid}.md").write_text("**Overall: PASS**\n")
        # Older: genuinely current core. Newer: stale core + current amp.
        (self.snapshots_dir / "20260901-000000-aaaaaaa.spice").write_text(
            self._harness(self.CORE_REL, self.CORE)
        )
        (self.snapshots_dir / "20260902-000000-bbbbbbb.spice").write_text(
            self._harness(self.CORE_REL, self.STALE_CORE, [(self.AMP_REL, self.AMP)])
        )
        record, _snap = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(record.stem, "20260901-000000-aaaaaaa")
        # With only the incidental match available the row stays stale and
        # cites the newest evidence.
        (self.snapshots_dir / "20260901-000000-aaaaaaa.spice").write_text(
            self._harness(self.CORE_REL, self.STALE_CORE)
        )
        record, snap = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(record.stem, "20260902-000000-bbbbbbb")
        self.assertEqual(bcr.freshness(snap, "ldo_core")[0], "stale")


class TestStoreBackedRecordFreshness(
    _SyntheticCharacterizationTreeMixin, unittest.TestCase
):
    """A record whose snapshot is in the artifact store is still evidence.

    Since DR-0041 (issue #511) `python3 sim/run_corners.py <bench>` puts the
    frozen netlist snapshot in the fleet artifact store and commits only the
    run's manifest and its Markdown record, so
    `sim/<slug>/netlist-snapshots/<record-id>.spice` is not a file. Requiring
    that file made `latest_substantive_record()` skip every such record
    (issue #597): the row kept citing an older, snapshotted record, or
    reported `unknown` when no record of the bench had a committed snapshot.

    These assert the rule, not the committed tree -- no store-backed record
    exists under `sim/` yet, which is exactly why the committed-output diff
    in CI cannot catch this. Synthetic trees only: `bcr.REPO_ROOT`,
    `bcr.SIM_DIR`, `bcr.DUT_CANDIDATES` and `bcr.DUT_BY_SLUG` are repointed
    at a tempdir.
    """

    SLUG = "zz-store-backed-fixture"

    # -- fixture builders ------------------------------------------------

    @staticmethod
    def _sha(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    def _record(
        self,
        record_id: str,
        *,
        dut_rel: str | None = _SyntheticCharacterizationTreeMixin.CORE_REL,
        dut_sha: str | None = None,
        includes: tuple[tuple[str, str], ...] = (),
        manifest_sha: str | None = None,
    ) -> Path:
        """A Markdown record shaped as `sim/harness/report.py` renders one.

        `dut_rel=None` is the `error_amp` bench shape: the testbench names no
        DUT, so the record has no `DUT netlist:` Links bullet and no
        `DUT netlist sha256:` line -- the netlist appears only as an
        `Included design netlist` entry.
        """
        lines = [
            f"# Record {record_id}",
            "",
            f"- **Record ID**: {record_id}",
            "- **Links**:",
            f"  - Testbench: `sim/{self.SLUG}/testbench/tb.spice`",
        ]
        if dut_rel is not None:
            lines.append(f"  - DUT netlist: `{dut_rel}`")
        lines += [
            f"  - Netlist snapshot: `sim/{self.SLUG}/netlist-snapshots/{record_id}.spice`",
            "",
            "**Overall: PASS**",
            "",
            "## Environment",
            "",
            f"- Testbench netlist sha256: `{self._sha('tb')}`",
        ]
        if dut_sha is not None:
            lines.append(f"- DUT netlist sha256: `{dut_sha}`")
        # The decoy: `Manifest sha256` hashes the bench's tb.json, never a
        # netlist, so it must never satisfy a DUT comparison.
        lines.append(f"- Manifest sha256: `{manifest_sha or self._sha('tb.json')}`")
        for path, sha in includes:
            lines.append(f"- Included design netlist `{path}` sha256: `{sha}`")
        lines.append("")
        path = self.records_dir / f"{record_id}.md"
        path.write_text("\n".join(lines))
        return path

    def _manifest(self, record_id: str, *, entry_name: str | None = None) -> Path:
        """The committed artifact manifest `store_files()` installs.

        `entry_name` overrides the snapshot entry's name, for the case of a
        manifest that stores a run's logs but not its netlist snapshot.
        """
        if entry_name is None:
            entry_name = f"sim/{self.SLUG}/netlist-snapshots/{record_id}.spice"
        path = self.manifests_dir / f"{self.SLUG}-{record_id}.manifest.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "entries": [
                        {"name": entry_name, "sha256": "ab" * 32, "size": 4096},
                        {
                            "name": f"sim/{self.SLUG}/corners/{record_id}/tt.log",
                            "sha256": "cd" * 32,
                            "size": 128,
                        },
                    ],
                },
                indent=2,
            )
            + "\n"
        )
        return path

    def _committed_snapshot(self, record_id: str, body: str) -> None:
        bar = "* " + "=" * 70
        (self.snapshots_dir / f"{record_id}.spice").write_text(
            f"* Frozen netlist snapshot\n\n{bar}\n"
            f"* {'DUT netlist':<21}: {self.CORE_REL}\n"
            f"* {'sha256':<21}: 00\n{bar}\n{body}"
        )

    def _store_backed(self, record_id: str, dut_sha: str) -> Path:
        record = self._record(record_id, dut_sha=dut_sha)
        self._manifest(record_id)
        return record

    # -- acceptance criteria --------------------------------------------

    def test_store_backed_record_is_cited_fresh_over_an_older_stale_snapshot(self):
        """The #597 defect: the newest record is store-backed and current,
        an older one has a committed snapshot of a superseded DUT. The row
        must cite the newest and report it fresh.
        """
        self._record("20261101-000000-0ld0ld0", dut_sha=self._sha(self.STALE_CORE))
        self._committed_snapshot("20261101-000000-0ld0ld0", self.STALE_CORE)
        newest = self._store_backed("20261110-120000-abcdef0", self._sha(self.CORE))

        record, snapshot = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(record, newest)
        self.assertIsNone(snapshot, "a store-backed record has no snapshot file")
        self.assertEqual(
            bcr.record_freshness(record, snapshot, "ldo_core"),
            ("fresh", "ldo_core", None),
        )

    def test_store_backed_record_with_a_superseded_dut_sha_is_stale(self):
        record = self._store_backed("20261110-120000-abcdef0", self._sha(self.STALE_CORE))
        self.assertEqual(
            bcr.record_freshness(record, None, "ldo_core"), ("stale", None, None)
        )
        # ...and it is still the cited record: a stale row cites its newest
        # evidence rather than silently reaching back past it.
        selected, snapshot = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(selected, record)
        self.assertIsNone(snapshot)

    def test_a_record_with_neither_snapshot_nor_manifest_is_still_skipped(self):
        """Unchanged: a metadata-only correction record is not a measurement,
        and must not outrank the older measurement it points back at.
        """
        self._record("20261101-000000-0ld0ld0", dut_sha=self._sha(self.CORE))
        self._committed_snapshot("20261101-000000-0ld0ld0", self.CORE)
        self._record("20261110-120000-abcdef0", dut_sha=self._sha(self.CORE))

        record, snapshot = bcr.latest_substantive_record(self.SLUG)
        self.assertEqual(record.stem, "20261101-000000-0ld0ld0")
        self.assertIsNotNone(snapshot)

    def test_a_store_backed_record_with_no_sha_for_the_expected_dut_is_unknown(self):
        """No sha256 line for the expected netlist is `unknown` with a
        reason -- never matched against another hash the record happens to
        state. The fixture's `Manifest sha256` is deliberately set to the
        current DUT's hash: reading it would report a false `fresh`.
        """
        record = self._record(
            "20261110-120000-abcdef0",
            dut_sha=None,
            manifest_sha=self._sha(self.CORE),
        )
        self._manifest("20261110-120000-abcdef0")

        status, label, reason = bcr.record_freshness(record, None, "ldo_core")
        self.assertEqual(status, "unknown")
        self.assertIsNone(label)
        self.assertIn(self.CORE_REL, reason)
        self.assertIn("stored, not committed", reason)

    def test_the_regenerated_report_is_unchanged_on_the_committed_tree(self):
        """AC: `python3 sim/build_characterization_report.py` still matches
        the committed `sim/CHARACTERIZATION.md` byte for byte -- the same
        check CI's diff step performs, asserted here against the real tree.
        """
        proc = subprocess.run(
            [sys.executable, str(_REPORT_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout,
            (SIM_DIR / "CHARACTERIZATION.md").read_text(),
            "regenerated report differs from the committed one",
        )

    def test_the_report_builder_makes_no_network_or_store_call(self):
        """AC: grading a store-backed record reads committed bytes only.

        Asserted structurally rather than by mocking: neither the report
        builder nor the freshness sibling it grades through imports any
        transport or subprocess machinery at all, so there is no code path
        that could reach the broker. Both files are checked (issue #949) so
        moving the store-backed grading into the sibling cannot smuggle a
        forbidden import in there.
        """
        for path in (_REPORT_PATH, _FRESHNESS_PATH):
            with self.subTest(module=path.name):
                source = path.read_text()
                self.assertEqual(
                    _imported_roots(source)
                    & {"subprocess", "socket", "http", "urllib", "requests", "os"},
                    set(),
                    f"{path.name} imports a transport/subprocess module",
                )
                self.assertNotIn("klt artifact", source)

    # -- edge cases ------------------------------------------------------

    def test_expected_dut_listed_only_as_an_included_design_cell_is_graded(self):
        """The `error_amp` bench shape: the testbench designates no DUT, so
        the netlist appears only as an `Included design netlist` line.
        """
        bcr.DUT_BY_SLUG[self.SLUG] = "error_amp"
        record = self._record(
            "20261110-120000-abcdef0",
            dut_rel=None,
            includes=((self.AMP_REL, self._sha(self.AMP)),),
        )
        self._manifest("20261110-120000-abcdef0")
        self.assertEqual(
            bcr.record_freshness(record, None, "error_amp"),
            ("fresh", "error_amp", None),
        )
        self.assertEqual(bcr.latest_substantive_record(self.SLUG)[0], record)

    def test_an_in_place_mapping_patch_through_bcr_reaches_the_sibling(self):
        """The functions run in ``characterization_freshness``, so the
        synthetic tree repoints both modules at the *same* mapping objects
        (issue #949): an in-place patch through ``bcr`` -- the idiom above --
        is what the sibling's ``expected_dut()`` then reads. Repointing the
        two at equal-but-separate dicts would leave the sibling's view stale
        while every assertion above still passed, since selection falls back
        to the newest measurement either way.
        """
        self.assertIs(bcr.DUT_BY_SLUG, cf.DUT_BY_SLUG)
        self.assertIs(bcr.DUT_CANDIDATES, cf.DUT_CANDIDATES)
        bcr.DUT_BY_SLUG[self.SLUG] = "error_amp"
        self.assertEqual(cf.expected_dut(self.SLUG), "error_amp")

    def test_a_record_designating_another_dut_is_unknown_not_matched(self):
        """Issue #393's rule, carried over: a record that measured the core
        is not an `error_amp` measurement even when it froze the current amp
        alongside it.
        """
        record = self._record(
            "20261110-120000-abcdef0",
            dut_rel=self.CORE_REL,
            dut_sha=self._sha(self.CORE),
            includes=((self.AMP_REL, self._sha(self.AMP)),),
        )
        self._manifest("20261110-120000-abcdef0")
        status, label, reason = bcr.record_freshness(record, None, "error_amp")
        self.assertEqual(status, "unknown")
        self.assertIsNone(label)
        self.assertIn(self.CORE_REL, reason)

    def test_an_unmapped_slug_is_unknown_for_a_store_backed_record(self):
        record = self._store_backed("20261110-120000-abcdef0", self._sha(self.CORE))
        status, label, reason = bcr.record_freshness(record, None, None)
        self.assertEqual((status, label), ("unknown", None))
        self.assertIn("no expected DUT", reason)

    def test_a_manifest_without_the_snapshot_entry_counts_as_no_manifest(self):
        record_id = "20261110-120000-abcdef0"
        self._record(record_id, dut_sha=self._sha(self.CORE))
        self._manifest(record_id, entry_name=f"sim/{self.SLUG}/corners/{record_id}/tt.log")
        self.assertIsNone(
            bcr.stored_snapshot_manifest(self.records_dir / f"{record_id}.md")
        )
        # ...so it is skipped like a correction record, and the older
        # snapshotted measurement is cited instead.
        self._record("20261101-000000-0ld0ld0", dut_sha=self._sha(self.CORE))
        self._committed_snapshot("20261101-000000-0ld0ld0", self.CORE)
        self.assertEqual(
            bcr.latest_substantive_record(self.SLUG)[0].stem, "20261101-000000-0ld0ld0"
        )

    def test_a_malformed_manifest_counts_as_no_manifest_rather_than_raising(self):
        record_id = "20261110-120000-abcdef0"
        self._record(record_id, dut_sha=self._sha(self.CORE))
        (self.manifests_dir / f"{self.SLUG}-{record_id}.manifest.json").write_text(
            "{not json"
        )
        self.assertIsNone(
            bcr.stored_snapshot_manifest(self.records_dir / f"{record_id}.md")
        )
        self.assertEqual(bcr.latest_substantive_record(self.SLUG), (
            self.records_dir / f"{record_id}.md", None
        ))

    def test_a_committed_snapshot_still_outranks_the_records_own_hashes(self):
        """Where both exist the snapshot file is what is graded, so no
        landed row's verdict changes: the record below states the current
        DUT's sha but its committed snapshot froze the superseded netlist.
        """
        record_id = "20261110-120000-abcdef0"
        record = self._record(record_id, dut_sha=self._sha(self.CORE))
        self._committed_snapshot(record_id, self.STALE_CORE)
        self._manifest(record_id)
        snapshot = self.snapshots_dir / f"{record_id}.spice"
        self.assertEqual(
            bcr.record_freshness(record, snapshot, "ldo_core"), ("stale", None, None)
        )
        self.assertEqual(
            bcr.latest_substantive_record(self.SLUG), (record, snapshot)
        )


class CharacterizationFreshnessBoundaryTests(unittest.TestCase):
    """Issue #949: record discovery and freshness are a stdlib-only sibling
    the report builder re-exports by identity, not a subsystem still mixed
    into the builder next to verdict extraction and rendering. Same shape as
    ``ProvenanceBoundaryTests`` (issue #930)."""

    def test_the_sibling_declares_exactly_the_symbols_moved_out_of_the_builder(self):
        self.assertEqual(set(cf.__all__), MOVED_SYMBOLS)

    def test_the_sibling_defines_every_moved_symbol_itself(self):
        """What it declares, it owns: nothing in ``__all__`` is itself a
        re-export from somewhere else."""
        self.assertEqual(set(cf.__all__) - top_level_names(cf), set())

    def test_every_moved_symbol_is_reachable_through_the_builder(self):
        """``bcr.<name>`` still reaches each moved symbol: the same object,
        which is the surface ``render()`` and the synthetic-tree suites use."""
        for name in sorted(MOVED_SYMBOLS):
            with self.subTest(symbol=name):
                self.assertIs(getattr(bcr, name), getattr(cf, name))

    def test_the_builder_re_exports_exactly_the_siblings_public_surface(self):
        """The builder's ``from characterization_freshness import ...`` block
        names every entry of ``__all__`` and nothing else, so a symbol added
        to the sibling's surface cannot quietly go un-re-exported."""
        re_exported = set()
        for node in ast.parse(_REPORT_PATH.read_text()).body:
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "characterization_freshness"
            ):
                re_exported.update(alias.name for alias in node.names)
        self.assertEqual(re_exported, MOVED_SYMBOLS)

    def test_the_builder_no_longer_defines_any_moved_symbol(self):
        """A split moves code; a copy would leave the originals behind."""
        still_defined = top_level_names(bcr) & (
            MOVED_SYMBOLS | MOVED_PRIVATE_NAMES
        )
        self.assertEqual(still_defined, set())

    def test_the_private_helper_stays_encapsulated_in_the_sibling(self):
        self.assertIn("_repo_rel", top_level_names(cf))
        self.assertFalse(hasattr(bcr, "_repo_rel"))

    def test_the_sibling_is_a_stdlib_only_leaf(self):
        self.assertLessEqual(
            _imported_roots(_FRESHNESS_PATH.read_text()),
            {"__future__", "hashlib", "json", "pathlib", "re"},
        )

    def test_the_builder_no_longer_imports_the_freshness_only_stdlib_modules(self):
        """``hashlib`` and ``json`` existed in the builder solely for the
        moved functions; they move with them."""
        self.assertEqual(
            _imported_roots(_REPORT_PATH.read_text()) & {"hashlib", "json"},
            set(),
        )

    def test_importing_the_sibling_loads_neither_the_builder_nor_the_harness(self):
        """A stdlib-only leaf, in a fresh interpreter: importing it must not
        drag the report builder (and through it the spec-table parser) or
        any harness module along."""
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, characterization_freshness; "
                "loaded = sorted(m for m in sys.modules "
                "if m.startswith('harness') or m in "
                "{'build_characterization_report', 'check_spec_table'}); "
                "assert not loaded, loaded",
            ],
            capture_output=True,
            text=True,
            cwd=str(SIM_DIR),
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            "import characterization_freshness reached another module:\n"
            + result.stderr,
        )


if __name__ == "__main__":
    unittest.main()
