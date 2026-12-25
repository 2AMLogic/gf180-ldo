#!/usr/bin/env python3
"""Unit tests for ``sim/harness/record_writer.py``: the Markdown record
renderers and the append-only writers. No PDK and no ngspice required; the
PDK is ``test_harness.fake_pdk``.

Issue #934 moved the renderers and the writers out of ``report.py`` into the
sibling ``sim/harness/record_writer.py``; issue #941 moved their suites here
out of ``test_report.py``, which keeps the grading, provenance and
conformance suites. These tests still reach every public symbol through
``report.<name>``, which is the surface the split promised to keep;
``RecordWriterBoundaryTests`` holds the structure that makes it a split
rather than a copy. The writers resolve ``_publish_exclusive`` and
``render_record`` in the sibling's globals, so the mocks in
``ExclusiveRecordWriteTests`` patch them there.

    python3 -m unittest sim/tests/test_record_writer.py -v
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from harness import corners, paths, record_writer, report, runner, testbench  # noqa: E402
from harness.pdk import Pdk  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_harness import fake_pdk  # noqa: E402
from test_ngspice_provenance import top_level_names  # noqa: E402
from test_report import _write_minimal_testbench  # noqa: E402


@dataclasses.dataclass(frozen=True)
class _SmokeBiasRun:
    """One built ``smoke-bias`` record and the inputs that built it."""

    tb: testbench.Testbench
    pdk: Pdk
    points: list[corners.PvtPoint]
    results: list[runner.PointResult]
    record: dict


def _smoke_bias_run(root: Path) -> _SmokeBiasRun:
    """The record ``RecordRenderingTests`` renders: the minimal smoke-bias
    testbench, the fake PDK, and one synthetic ``vout`` per point of the full
    mandated matrix."""
    tb = _write_minimal_testbench(root, "smoke-bias", {"checks": {"vout": {"min": 0.0, "max": 10.0}}})
    pdk = fake_pdk(root / "gf180mcuD")
    points = corners.build_grid(
        corners.resolve_corners(["mos"]), (-40, 27, 125), corners.supply_points(3.3, 0.10)
    )
    results = [
        runner.PointResult(point=p, status="ok", measurements={"vout": 1.0 + i * 0.01})
        for i, p in enumerate(points)
    ]
    record = report.build_record(
        tb=tb,
        pdk=pdk,
        points=points,
        results=results,
        ngspice="ngspice-46",
        repo_root=SIM_DIR,
        record_id="20260729-153000-1a7ef75",
        started_utc="2026-07-29T15:30:00+00:00",
        wall_seconds=9.5,
        claim="spec/ldo.md#example",
    )
    return _SmokeBiasRun(tb, pdk, points, results, record)


class RecordRenderingTests(unittest.TestCase):
    """The rendered record carries exactly the fields sim/README.md lists."""

    RATIFIED_FIELDS = (
        "Record ID",
        "Claim",
        "Netlist provenance",
        "Corner matrix run",
        "Operating conditions",
        "Statistical convention",
        "Result",
        "Links",
        "Timestamp / author",
        "Supersedes",
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        run = _smoke_bias_run(Path(self.tmp.name))
        self.tb, self.pdk = run.tb, run.pdk
        self.points, self.results, self.record = run.points, run.results, run.record

    def test_every_ratified_field_is_present_and_in_order(self):
        text = report.render_record(self.record, "smoke-bias")
        positions = []
        for field in self.RATIFIED_FIELDS:
            marker = f"**{field}**"
            self.assertIn(marker, text, f"missing ratified field {field!r}")
            positions.append(text.index(marker))
        self.assertEqual(positions, sorted(positions), "fields are out of ratified order")

    def test_links_point_at_the_ratified_paths(self):
        text = report.render_record(self.record, "smoke-bias")
        self.assertIn("sim/smoke-bias/testbench/x.spice", text)
        self.assertIn("sim/smoke-bias/netlist-snapshots/20260729-153000-1a7ef75.spice", text)
        self.assertIn("sim/smoke-bias/corners/20260729-153000-1a7ef75/", text)

    def test_result_table_uses_corner_ids_and_reports_overall_verdict(self):
        text = report.render_record(self.record, "smoke-bias")
        self.assertIn("`tt_-40c_2.97v`", text)
        self.assertIn("`ff_125c_3.63v`", text)
        self.assertIn("**Overall: PASS**", text)

    def test_a_full_matrix_run_says_so(self):
        text = report.render_record(self.record, "smoke-bias")
        self.assertIn("Full PVT matrix per CLAUDE.md", text)

    def test_environment_section_names_the_real_pdk_provenance(self):
        text = report.render_record(self.record, "smoke-bias")
        provenance = self.pdk.provenance()
        self.assertIn(str(provenance["open_pdks_version"]), text)
        self.assertIn(provenance["variant"], text)
        self.assertNotIn("open_pdks `None`", text)

    def test_git_state_is_taken_from_the_caller_not_resampled(self):
        """The harness dirties the tree by writing logs; provenance is pre-run."""
        pre_run = {"commit": "f" * 40, "short": "fffffff", "branch": "main", "dirty": False}
        env = report.environment(self.pdk, "ngspice-46", SIM_DIR, pre_run)
        self.assertEqual(env["git"], pre_run)

    def test_a_dirty_tree_is_called_out_in_netlist_provenance(self):
        dirty = dict(self.record)
        dirty["environment"] = dict(self.record["environment"])
        dirty["environment"]["git"] = {
            "commit": "f" * 40, "short": "fffffff", "branch": "main", "dirty": True,
        }
        text = report.render_record(dirty, "smoke-bias")
        self.assertIn("dirty working tree", text)

    def test_netlist_snapshot_is_frozen_and_append_only(self):
        experiment = self.tb.experiment_dir
        path = report.write_netlist_snapshot(self.tb, experiment, "20260729-153000-1a7ef75")
        self.assertEqual(path.parent.name, report.SNAPSHOT_DIR)
        self.assertIn("v1 out 0 dc {vdd_val}", path.read_text())
        self.assertIn(self.tb.netlist_sha256, path.read_text())
        with self.assertRaises(report.RecordExists):
            report.write_netlist_snapshot(self.tb, experiment, "20260729-153000-1a7ef75")

    def test_operating_conditions_default_to_an_explicit_not_stated_line(self):
        """sim/README.md: omission is only OK for load-independent claims, and
        the record must say so -- this testbench (no operating_conditions in
        its manifest) exercises the harness default, not smoke-bias's own
        explicit N/A note."""
        text = report.render_record(self.record, "smoke-bias")
        self.assertIn("**Operating conditions**", text)
        self.assertIn("Not stated by the testbench manifest", text)

    def test_operating_conditions_are_rendered_when_present(self):
        record = report.build_record(
            tb=self.tb,
            pdk=self.pdk,
            points=self.points,
            results=self.results,
            ngspice="ngspice-46",
            repo_root=SIM_DIR,
            record_id="20260729-153001-1a7ef75",
            started_utc="2026-07-29T15:30:01+00:00",
            wall_seconds=9.5,
            operating_conditions={
                "load_current": "50mA",
                "output_cap": "1.0uF, ESR=100mOhm",
                "enable_state": "enabled (EN = VIN)",
            },
        )
        text = report.render_record(record, "smoke-bias")
        self.assertIn("Load current: 50mA", text)
        self.assertIn("Output cap: 1.0uF, ESR=100mOhm", text)
        self.assertIn("Enable state: enabled (EN = VIN)", text)

    def test_a_full_grid_record_waives_nothing_and_renders_no_waiver_note(self):
        """Regression guard for issue #253: the full-matrix path is untouched."""
        self.assertEqual(self.record["checks"]["waived"], [])
        self.assertNotIn(
            "NOT evaluated", report.render_record(self.record, "smoke-bias")
        )

    def _one_point_record_with_a_spread_check(self):
        self.tb.checks = {"vout": {"min": 0.0, "max": 10.0, "min_spread_pct": 20.0}}
        points = corners.build_grid(corners.resolve_corners(["tt"]), (27,), (3.3,))
        results = [
            runner.PointResult(point=p, status="ok", measurements={"vout": 1.0})
            for p in points
        ]
        self.assertEqual(len(points), 1)
        return report.build_record(
            tb=self.tb,
            pdk=self.pdk,
            points=points,
            results=results,
            ngspice="ngspice-46",
            repo_root=SIM_DIR,
            record_id="20260729-153002-1a7ef75",
            started_utc="2026-07-29T15:30:02+00:00",
            wall_seconds=0.1,
            subset_reason="single-point harness smoke test, not a spec claim",
        )

    def test_a_one_point_record_passes_instead_of_failing_an_undecidable_spread(self):
        record = self._one_point_record_with_a_spread_check()
        self.assertEqual(record["checks"]["failures"], [])
        self.assertEqual(record["status"], "pass")

    def test_a_one_point_record_states_which_checks_it_could_not_evaluate(self):
        """Not silently passed: the evidence names the ungraded checks."""
        record = self._one_point_record_with_a_spread_check()
        self.assertEqual(
            [(w["measurement"], w["kind"]) for w in record["checks"]["waived"]],
            [("vout", "min_spread_pct")],
        )
        text = report.render_record(record, "smoke-bias")
        self.assertIn("NOT evaluated", text)
        self.assertIn("min_spread_pct", text)
        self.assertIn("not evidence about PVT sensitivity", text)


class PsrrSpreadWaiverRenderingTests(unittest.TestCase):
    """Issue #860's fixture through the local writer.

    The real ``sim/psrr-dc/testbench/tb.json`` checks over synthetic
    completed points -- every measurement 1, ``adiff_1k_db`` 60 and
    ``psrr_ldo_1k_db`` 56, so every per-point bound holds and only the
    ``adiff_1k_db`` minimum-spread floor distinguishes the verdicts. The
    same fixture ``sim/tests/test_klt_record.py`` runs through the batch
    writer; the two record formats must not disagree about what a
    degenerate grid waived. A rendering fixture -- no claim about silicon.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.pdk = fake_pdk(root / "gf180mcuD")
        self.tb = testbench.load(SIM_DIR / "psrr-dc" / "testbench")

    def _record(self, adiff_by_corner):
        """One completed 27 C / 3.30 V point per named process corner."""
        points = corners.build_grid(
            corners.resolve_corners(list(adiff_by_corner)), (27,), (3.3,)
        )
        results = []
        for point in points:
            measurements = dict.fromkeys(self.tb.measure, 1.0)
            measurements["adiff_1k_db"] = adiff_by_corner[point.corner.name]
            measurements["psrr_ldo_1k_db"] = 56.0
            results.append(
                runner.PointResult(point=point, status="ok", measurements=measurements)
            )
        return report.build_record(
            tb=self.tb,
            pdk=self.pdk,
            points=points,
            results=results,
            ngspice="ngspice-47",
            repo_root=SIM_DIR,
            record_id="20260101-090000-860fix0",
            started_utc="2026-01-01T09:00:00+00:00",
            wall_seconds=1.0,
            subset_reason="rendering fixture for issue #860, not a spec claim",
        )

    def test_a_one_point_psrr_grid_names_the_waived_spread_check(self):
        text = report.render_record(self._record({"tt": 60.0}), "psrr-dc")
        self.assertIn("Grid-level checks NOT evaluated", text)
        self.assertIn(
            "adiff_1k_db min_spread_pct=5 (spread is undefined over "
            "1 completed point; needs at least 2)",
            text,
        )
        self.assertIn("not evidence about PVT sensitivity", text)

    def test_a_second_equal_point_grades_the_floor_instead_of_waiving_it(self):
        text = report.render_record(self._record({"tt": 60.0, "ff": 60.0}), "psrr-dc")
        self.assertIn(
            "Grid-level check failures: adiff_1k_db min_spread_pct=5 (got 0).", text
        )
        self.assertIn("- **Overall: FAIL**", text)
        self.assertNotIn("NOT evaluated", text)

    def test_a_grid_that_spreads_renders_no_waiver_note(self):
        text = report.render_record(self._record({"tt": 60.0, "ff": 64.0}), "psrr-dc")
        self.assertNotIn("NOT evaluated", text)
        self.assertNotIn("Grid-level check failures", text)
        self.assertIn("- **Overall: PASS**", text)


class DutNetlistProvenanceTests(unittest.TestCase):
    """#12: Netlist provenance reads schematic/extracted from dut_netlist."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "tb").mkdir()
        (self.root / "tb" / "stim.spice").write_text("Vin vin 0 dc {vdd_val}\n")
        self.pdk = fake_pdk(self.root / "gf180mcuD")
        self.points = corners.build_grid(
            corners.resolve_corners(["mos"]), (-40, 27, 125), corners.supply_points(3.3, 0.10)
        )
        self.results = [
            runner.PointResult(point=p, status="ok", measurements={"vout": 1.0})
            for p in self.points
        ]

    def _build(self, dut_netlist_path: Path, dut_rel: str, includes: list[str] | None = None) -> str:
        (self.root / "tb" / "tb.json").write_text(
            json.dumps(
                {
                    "name": "x",
                    "netlist": "stim.spice",
                    "measure": {"vout": "v(out)"},
                    "dut_netlist": str(dut_netlist_path.resolve()),
                    "includes": includes or [],
                }
            )
        )
        tb = testbench.load(self.root / "tb")
        # Swap in the human-facing relative label a real repo-relative
        # manifest value would carry (the test DUT lives outside REPO_ROOT).
        tb.dut_netlist_rel = dut_rel
        record = report.build_record(
            tb=tb,
            pdk=self.pdk,
            points=self.points,
            results=self.results,
            ngspice="ngspice-46",
            repo_root=SIM_DIR,
            record_id="20260801-000000-1234567",
            started_utc="2026-08-01T00:00:00+00:00",
            wall_seconds=1.0,
        )
        return report.render_record(record, "x-experiment")

    def test_a_design_path_reports_schematic(self):
        dut = self.root / "design_dut.spice"
        dut.write_text(".subckt d a b\nRx a b 1k\n.ends\n")
        text = self._build(dut, "design/netlist/ldo_core.spice")
        self.assertIn("schematic (`design/netlist/ldo_core.spice`)", text)
        self.assertIn("DUT netlist: `design/netlist/ldo_core.spice`", text)

    def test_a_layout_path_reports_extracted(self):
        dut = self.root / "layout_dut.spice"
        dut.write_text(".subckt d a b\nRx a b 1k\n.ends\n")
        text = self._build(dut, "layout/extracted/ldo_core.spice")
        self.assertIn("extracted (`layout/extracted/ldo_core.spice`)", text)

    def test_the_dut_and_the_other_design_cells_are_reported_separately(self):
        """#12's DUT line and #35's design-cell lines coexist without dupes."""
        dut = self.root / "design_dut.spice"
        dut.write_text(".subckt d a b\nRx a b 1k\n.ends\n")
        cell = self.root / "cell.spice"
        cell.write_text(".subckt cell a b\nRy a b 2k\n.ends\n")
        text = self._build(dut, "design/netlist/ldo_core.spice", includes=[str(cell)])
        # Provenance names every design netlist frozen into the record ...
        self.assertIn("design/netlist/ldo_core.spice", text)
        self.assertIn("cell.spice", text)
        # ... the Links section calls out which one is the DUT ...
        self.assertIn("DUT netlist: `design/netlist/ldo_core.spice`", text)
        self.assertIn("Design cells: ", text)
        # ... and the DUT is not also listed as a supporting design cell.
        design_cells_line = next(ln for ln in text.splitlines() if "Design cells: " in ln)
        self.assertNotIn("ldo_core.spice", design_cells_line)
        self.assertEqual(text.count("DUT netlist sha256"), 1)
        self.assertEqual(
            len([ln for ln in text.splitlines() if ln.startswith("- Included design netlist")]), 1
        )


class ExclusiveRecordWriteTests(unittest.TestCase):
    """Append-only evidence is enforced by exclusive creation, not check-then-write.

    Deterministic: both writers are held at a barrier placed after their
    collision checks and immediately before publication, so both have
    observed "absent" before either creates the file (issue #422). The
    barrier is a mock on ``record_writer``, the module that owns the writers
    (issue #934): they resolve ``_publish_exclusive`` / ``render_record`` in
    their own globals, so a mock on ``report``'s re-export would not reach
    them.
    """

    ID = "20260729-153000-abc1234"

    def setUp(self):
        self.threading = threading
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _race(self, writers):
        """Run ``writers`` (callables) concurrently, all paused before publish."""
        barrier = self.threading.Barrier(len(writers), timeout=10)
        real = record_writer._publish_exclusive

        def gated(path, text):
            barrier.wait()  # every writer has passed its existence check
            return real(path, text)

        outcomes = [None] * len(writers)

        def run(i, fn):
            try:
                outcomes[i] = ("ok", fn())
            except report.RecordExists as exc:
                outcomes[i] = ("exists", exc)

        with unittest.mock.patch.object(record_writer, "_publish_exclusive", gated):
            threads = [
                self.threading.Thread(target=run, args=(i, fn))
                for i, fn in enumerate(writers)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        return outcomes

    def _assert_one_winner(self, outcomes, path, winners_text):
        kinds = sorted(o[0] for o in outcomes)
        self.assertEqual(kinds, ["exists", "ok"])
        self.assertIn(path.read_text(), winners_text)

    def test_markdown_record_concurrent_writers(self):
        records = self.root / "records"
        outcomes = self._race(
            [lambda t=t: report.write_markdown_record(self.ID, t, records) for t in ("A\n", "B\n")]
        )
        self._assert_one_winner(outcomes, records / f"{self.ID}.md", ("A\n", "B\n"))
        self.assertEqual(len(list(records.iterdir())), 1)

    def test_write_record_concurrent_writers(self):
        experiment = self.root / "exp"
        rec = {"record_id": self.ID}
        with unittest.mock.patch.object(
            record_writer, "render_record", side_effect=["A\n", "B\n"]
        ):
            outcomes = self._race(
                [lambda: report.write_record(rec, experiment) for _ in range(2)]
            )
        self._assert_one_winner(
            outcomes, experiment / report.RECORDS_DIR / f"{self.ID}.md", ("A\n", "B\n")
        )

    def test_netlist_snapshot_concurrent_writers(self):
        tb = _write_minimal_testbench(self.root, "smoke-bias", {"measure": {"v": "v(out)"}})
        outcomes = self._race(
            [lambda: report.write_netlist_snapshot(tb, tb.experiment_dir, self.ID) for _ in range(2)]
        )
        path = tb.experiment_dir / report.SNAPSHOT_DIR / f"{self.ID}.spice"
        self.assertEqual(sorted(o[0] for o in outcomes), ["exists", "ok"])
        self.assertIn("v1 out 0 dc {vdd_val}", path.read_text())

    def test_exclusive_publish_never_overwrites_or_deletes(self):
        path = self.root / "r.md"
        record_writer._publish_exclusive(path, "keep\n")
        with self.assertRaises(report.RecordExists):
            record_writer._publish_exclusive(path, "clobber\n")
        self.assertEqual("keep\n", path.read_text())

    def test_partial_file_is_left_alone_on_retry(self):
        path = self.root / "r.md"
        path.write_text("partial")
        with self.assertRaises(report.RecordExists):
            report.write_markdown_record("r", "full\n", self.root)
        self.assertEqual("partial", path.read_text())

    def test_render_failure_creates_no_destination(self):
        experiment = self.root / "exp"
        with self.assertRaises(KeyError):
            report.write_record({"record_id": self.ID}, experiment)
        self.assertEqual(list((experiment / report.RECORDS_DIR).glob("*")), [])


#: Issue #934: the public surface ``sim/harness/record_writer.py`` owns --
#: exactly its ``__all__``.
MOVED_RECORD_WRITER_SYMBOLS = {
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
}

#: Private helpers ``report`` keeps re-exporting because callers outside the
#: sibling reach them through it: ``_fmt`` (``cli.py``, ``klt_record.py``).
REEXPORTED_RECORD_WRITER_PRIVATE_NAMES = {
    "_fmt",
}

#: Private helpers with no caller outside the sibling: moved, not re-exported.
INTERNAL_RECORD_WRITER_PRIVATE_NAMES = {
    "_corner_matrix_lines",
    "_operating_conditions_lines",
    "_dc_path_lines",
    "_result_lines",
    "_ngspice_sha256_line",
    "_publish_exclusive",
    "_dc_path_cell",
}


class RecordWriterBoundaryTests(unittest.TestCase):
    """Issue #934: the Markdown record renderers and append-only writers are a
    sibling ``report`` re-exports, not a copy ``report`` still owns. Same
    shape as ``ProvenanceBoundaryTests`` (issue #930) and
    ``layout/tests/test_drclvs_modules.py`` (issue #837)."""

    def test_the_sibling_declares_exactly_the_symbols_moved_out_of_report(self):
        self.assertEqual(set(record_writer.__all__), MOVED_RECORD_WRITER_SYMBOLS)

    def test_the_sibling_defines_every_moved_symbol_itself(self):
        """What it declares, it owns: nothing in ``__all__`` is itself a
        re-export from somewhere else."""
        self.assertEqual(
            set(record_writer.__all__) - top_level_names(record_writer), set()
        )

    def test_every_moved_symbol_is_reachable_through_report(self):
        """``report.<name>`` still reaches each moved symbol: the same object,
        which is the surface ``cli.py``, ``klt_record.py``, ``tb_adapter.py``,
        ``layout/drclvs.py`` and the item-9 attested testbenches import."""
        for name in sorted(
            MOVED_RECORD_WRITER_SYMBOLS | REEXPORTED_RECORD_WRITER_PRIVATE_NAMES
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(report, name), getattr(record_writer, name))

    def test_report_no_longer_defines_any_moved_symbol(self):
        """A split moves code; a copy would leave the originals behind."""
        moved = (
            MOVED_RECORD_WRITER_SYMBOLS
            | REEXPORTED_RECORD_WRITER_PRIVATE_NAMES
            | INTERNAL_RECORD_WRITER_PRIVATE_NAMES
        )
        self.assertEqual(top_level_names(report) & moved, set())

    def test_report_exposes_no_internal_sibling_helper(self):
        """``top_level_names`` cannot see a re-export, so the helpers with no
        production caller outside ``record_writer`` are also checked off the
        live module: a test that needs one reaches into the sibling."""
        for name in sorted(INTERNAL_RECORD_WRITER_PRIVATE_NAMES):
            with self.subTest(symbol=name):
                self.assertFalse(hasattr(report, name))

    def test_importing_the_sibling_does_not_load_report(self):
        """``record_writer`` reads only the plain record dict ``report``
        assembles and never imports ``report`` back: in a fresh interpreter
        importing it must not drag ``report`` (and its provenance and grading
        stack) along, and the pair cannot become an import cycle."""
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, harness.record_writer; "
                "loaded = 'harness.report' in sys.modules; "
                "assert not loaded, sorted(m for m in sys.modules "
                "if m.startswith('harness.'))",
            ],
            capture_output=True,
            text=True,
            cwd=str(SIM_DIR),
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            "import harness.record_writer loaded harness.report:\n" + result.stderr,
        )


class HostPathRedactionTests(unittest.TestCase):
    """Issue #365: published records must not embed absolute host paths."""

    FAKE_HOME = "/home/fakeuser"

    def test_rendered_record_has_no_absolute_home_path(self):
        pdk_dir = Path(self.FAKE_HOME) / ".local" / "share" / "pdk" / "gf180mcuD"
        pdk = Pdk(
            path=pdk_dir,
            variant="gf180mcuD",
            source="search_root:" + self.FAKE_HOME + "/.pdk",
        )
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rec = dict(_smoke_bias_run(Path(tmp.name)).record)
        rec["environment"] = dict(rec["environment"], pdk=pdk.provenance())
        rec["environment"]["pdk"]["path"] = str(pdk_dir)  # raw, as old records had it
        rec["environment"]["pdk"]["discovered_via"] = pdk.source
        text = report.render_record(rec, "smoke-bias")
        self.assertNotIn("/home/", text)
        self.assertNotIn("fakeuser", text)
        self.assertIn("gf180mcuD", text)
        self.assertIn("found via search_root:", text)

    def test_pdk_path_forms(self):
        with unittest.mock.patch.dict(os.environ, {"PDK_ROOT": "/opt/pdks"}):
            self.assertEqual(
                paths.display_pdk_path("/opt/pdks/gf180mcuD"), "$PDK_ROOT/gf180mcuD"
            )
        with unittest.mock.patch.dict(os.environ, {"HOME": self.FAKE_HOME}):
            os.environ.pop("PDK_ROOT", None)
            self.assertEqual(
                paths.display_pdk_path(self.FAKE_HOME + "/pdk/gf180mcuD"), "~/pdk/gf180mcuD"
            )
            self.assertEqual(paths.scrub_source("search_root:" + self.FAKE_HOME + "/.pdk"),
                             "search_root:~/.pdk")

    def test_diagnostic_paths_are_repo_relative_or_basename(self):
        inside = paths.REPO_ROOT / "sim" / "x" / "corners" / "r" / "tt.log"
        self.assertEqual(paths.display_path(inside), "sim/x/corners/r/tt.log")
        home = Path(self.FAKE_HOME)
        layouts = (
            ("standalone", home / "repo"),
            ("legacy worktree", home / "loom" / ".loom" / "worktrees" / "issue-1"),
            ("namespaced worktree",
             home / "loom" / ".loom" / "worktrees" / "gf180-ldo" / "pr-761"),
        )
        for layout, checkout in layouts:
            log = checkout / "sim" / "x" / "corners" / "r" / "tt.log"
            with self.subTest(layout=layout), \
                    unittest.mock.patch.object(paths, "REPO_ROOT", checkout):
                self.assertEqual(paths.display_path(log), "sim/x/corners/r/tt.log")
        wt = Path(self.FAKE_HOME) / "repo" / ".loom" / "worktrees" / "issue-1" / "sim" / "a.log"
        self.assertEqual(paths.display_path(wt), "sim/a.log")
        self.assertEqual(paths.display_path("sim/a.log"), "sim/a.log")
        self.assertEqual(paths.display_path(self.FAKE_HOME + "/elsewhere/b.log"), "<abs>/b.log")


if __name__ == "__main__":
    unittest.main()
