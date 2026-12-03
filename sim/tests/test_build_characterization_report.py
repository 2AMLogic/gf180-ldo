#!/usr/bin/env python3
"""Unit tests for sim/build_characterization_report.py's verdict extraction.

    python3 -m unittest discover -s sim/tests -v

``sim/CHARACTERIZATION.md`` is regenerated from the committed records and
diffed in CI, but that diff cannot catch a *faithfulness* defect: the
generator is deterministic, so its output always matches whatever it last
produced regardless of whether the extracted verdict actually reflects the
record's own prose. These tests cover exactly that gap (issue #251): a
record that states one verdict as several bold runs separated by unbolded
prose must render every one of those clauses, not just the first.

Issue #945 moved the record-selection and netlist-snapshot / artifact-store
freshness suites here to the sibling ``test_characterization_freshness.py``,
which imports ``bcr`` and the matrix helpers from this module so both files
grade the one loaded ``build_characterization_report`` module object.

No PDK, no ngspice, no network -- these read committed text only.
"""

from __future__ import annotations

import csv
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))
from harness.loader import load_script  # noqa: E402

_REPORT_PATH = SIM_DIR / "build_characterization_report.py"
bcr = load_script("build_characterization_report", _REPORT_PATH)

# The pre-#251 extractor: one bold run per `**Overall...**`, terminated by
# the next `*`. Kept here as the regression oracle -- every verdict it finds
# must still be found, and must still be the *prefix* of what the current
# extractor renders for the same verdict, so no landed record's rendering is
# silently rewritten or dropped by a change to the grouping rules.
LEGACY_OVERALL_RE = re.compile(r"\*\*Overall[^*]*\*\*")

RECORDS = sorted((SIM_DIR).glob("*/records/*.md"))

# The record that surfaced #251 (soft-start, DR-0023 cascode, PR #250): its
# section 7 states four verdicts, each as several bold runs separated by
# unbolded prose.
MULTI_RUN_RECORD = SIM_DIR / "soft-start" / "records" / "20260918-190207-8a59d23.md"
# Its superseded predecessor states each verdict as one contiguous bold run.
SINGLE_RUN_RECORD = SIM_DIR / "soft-start" / "records" / "20260915-103035-18f664f.md"


class TestMultiBoldRunVerdicts(unittest.TestCase):
    """A verdict split across several bold runs renders every clause."""

    FIXTURE = """## 7. Overall verdicts

**Overall (Startup, ratified row, DR-0006): FAIL on ramp rate** (163/163
points exceed the bound) **and FAIL on inrush and current-limit clearance**
(0/83 and 2/83 at C_eff = 1 uF).
**PASS on the ratified <= 6 ms settling clause at 163/163** (worst 1.28 ms).

**Overall (DR-0024 proposed bounds, not yet ratified): PASS on ramp
rate** and **FAIL on inrush, current-limit clearance, monotonicity**, all
for the reason section 3 measures.

## 8. Next
"""

    def test_every_bold_clause_of_a_split_verdict_is_captured(self):
        snippets = bcr.extract_verdict_snippets(self.FIXTURE, None)
        self.assertEqual(len(snippets), 2, snippets)
        self.assertIn("FAIL on ramp rate", snippets[0])
        self.assertIn("and FAIL on inrush and current-limit clearance", snippets[0])
        self.assertIn("PASS on the ratified <= 6 ms settling clause", snippets[0])
        self.assertIn("PASS on ramp rate", snippets[1])
        self.assertIn(
            "FAIL on inrush, current-limit clearance, monotonicity", snippets[1]
        )

    def test_unbolded_prose_between_clauses_is_not_rendered_as_verdict(self):
        snippets = bcr.extract_verdict_snippets(self.FIXTURE, None)
        self.assertNotIn("points exceed the bound", snippets[0])
        self.assertNotIn("worst 1.28 ms", snippets[0])

    def test_split_verdict_classifies_as_mixed(self):
        snippets = bcr.extract_verdict_snippets(self.FIXTURE, None)
        self.assertEqual(bcr.classify(snippets), "MIXED")

    def test_a_blank_line_ends_a_verdict_statement(self):
        text = "**Overall: PASS** on everything.\n\n**Note**: unrelated bold run.\n"
        snippets = bcr.extract_verdict_snippets(text, None)
        self.assertEqual(snippets, ["Overall: PASS"])

    def test_a_sibling_list_item_ends_a_verdict_statement(self):
        text = (
            "- **Overall (current limit, ratified window): FAIL** - 36/63\n"
            "  corners outside the window, **and FAIL at 125 C**.\n"
            "- **Links**:\n"
            "  - Testbench: `sim/current-limit/testbench/tb.json`\n"
        )
        snippets = bcr.extract_verdict_snippets(text, None)
        self.assertEqual(len(snippets), 1, snippets)
        self.assertIn("Overall (current limit, ratified window): FAIL", snippets[0])
        self.assertIn("and FAIL at 125 C", snippets[0])
        self.assertNotIn("Links", snippets[0])

    def test_prose_emphasis_after_the_opener_is_not_a_verdict_clause(self):
        text = (
            "**Overall (the §4 experiment): conclusive.** The A/B moves the "
            "peak by -9.0%, ruling the ramp node **out** as the mechanism.\n"
        )
        self.assertEqual(
            bcr.extract_verdict_snippets(text, None),
            ["Overall (the §4 experiment): conclusive."],
        )

    def test_a_second_overall_opener_starts_a_new_verdict(self):
        text = (
            "**Overall (a): PASS** because of x, **and PASS on y**. "
            "**Overall (b): FAIL** because of z.\n"
        )
        snippets = bcr.extract_verdict_snippets(text, None)
        self.assertEqual(len(snippets), 2, snippets)
        self.assertIn("and PASS on y", snippets[0])
        self.assertNotIn("Overall (b)", snippets[0])
        self.assertIn("Overall (b): FAIL", snippets[1])


class TestLandedRecordRendering(unittest.TestCase):
    """Against the real, append-only records committed under sim/."""

    def test_the_record_that_surfaced_251_renders_its_dropped_clauses(self):
        text = MULTI_RUN_RECORD.read_text()
        rendered = " / ".join(bcr.extract_verdict_snippets(text, None))
        for clause in (
            "FAIL on inrush and current-limit clearance",
            "FAIL on inrush, current-limit clearance, monotonicity and peak",
            "T1, T2, T3 and T4 FAIL",
            "PASS on the ratified",
        ):
            self.assertIn(clause, rendered)
        # ... and its §4 verdict does not pick up the "ruling the ramp node
        # **out**" emphasis run that follows it in the same paragraph.
        self.assertTrue(
            rendered.endswith("§4 experiment): conclusive."), rendered
        )

    def test_superseded_single_run_record_renders_byte_identically(self):
        text = SINGLE_RUN_RECORD.read_text()
        legacy = [
            bcr._clean(m) for m in LEGACY_OVERALL_RE.findall(text)
        ]
        self.assertTrue(legacy, "oracle found no verdicts in the fixture record")
        self.assertEqual(bcr.extract_verdict_snippets(text, None), legacy)

    def test_no_landed_record_loses_or_rewrites_a_verdict(self):
        """Corpus-wide invariant against every committed record.

        For each record: the same number of `**Overall...**` verdicts as the
        pre-#251 extractor found, each rendered snippet starting with exactly
        the text that extractor produced. Records that stated a verdict as a
        single bold run therefore render byte-identically; the only permitted
        change is extra clauses appended to a verdict that was split.
        """
        self.assertGreater(len(RECORDS), 50, "record corpus not found")
        for record in RECORDS:
            text = record.read_text()
            legacy = [bcr._clean(m) for m in LEGACY_OVERALL_RE.findall(text)]
            if not legacy:
                continue
            with self.subTest(record=str(record.relative_to(SIM_DIR.parent))):
                current = bcr.extract_verdict_snippets(text, None)
                self.assertEqual(len(current), len(legacy))
                for now, before in zip(current, legacy):
                    self.assertTrue(
                        now.startswith(before),
                        f"verdict rewritten:\n  was: {before!r}\n  now: {now!r}",
                    )


class TestKeywordFilterAndFallback(unittest.TestCase):
    def test_keyword_still_selects_one_sub_claim(self):
        text = (
            "- **Overall (current limit, ratified 65-80 mA window): FAIL** - 36/63\n"
            "  corners outside the window.\n"
            "- **Overall (thermal, ratified <= 290 mW into a short): FAIL** -\n"
            "  worst-case 345.2 mW.\n"
        )
        cl = bcr.extract_verdict_snippets(text, "current limit")
        th = bcr.extract_verdict_snippets(text, "thermal")
        self.assertEqual(len(cl), 1, cl)
        self.assertEqual(len(th), 1, th)
        self.assertIn("current limit", cl[0])
        self.assertIn("thermal", th[0])
        self.assertNotIn("thermal", cl[0])
        self.assertNotIn("65-80 mA", th[0])

    def test_result_heading_fallback_for_records_without_an_overall_span(self):
        text = "# Record\n\n## Result: PASS\n\nSome prose.\n"
        self.assertEqual(bcr.extract_verdict_snippets(text, None), ["Result: PASS"])
        self.assertEqual(
            bcr.extract_verdict_snippets(text, "thermal"), ["Result: PASS"]
        )

    def test_a_record_with_no_verdict_at_all_is_unknown(self):
        self.assertEqual(bcr.extract_verdict_snippets("nothing here\n", None), [])
        self.assertEqual(bcr.classify([]), "UNKNOWN")


class TestUnmappedSlugCoverage(unittest.TestCase):
    """Every sim/<slug>/records/ directory reaches the rollup (issue #257).

    The rollup is only "the single file tying every row to its evidence" if
    an experiment cannot exist under sim/ without appearing in it. Before
    #257 an unmapped slug produced a stderr-only warning and exit 0, so
    `sim/soft-start-loop-gain/` -- real committed evidence -- appeared in
    neither the row table nor the appendix and CI (which diffs stdout only)
    stayed green.
    """

    def test_the_committed_tree_has_no_unmapped_slug(self):
        self.assertEqual(
            bcr.unmapped_slugs(),
            [],
            "a sim/<slug>/records/ directory reaches neither a ROWS entry "
            "nor SUPPORTING_SLUGS_NOTE -- map it before committing",
        )

    def test_soft_start_loop_gain_reaches_the_rendered_appendix(self):
        self.assertIn("soft-start-loop-gain", bcr.SUPPORTING_SLUGS_NOTE)
        self.assertIn("| `soft-start-loop-gain` |", bcr.render())

    def _run_generator(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(_REPORT_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_an_unmapped_slug_makes_the_generator_exit_non_zero(self):
        """End-to-end against the real script, via a synthetic slug.

        Asserted through a subprocess rather than by calling main() so the
        exit status CI actually observes is the thing under test.
        """
        scratch = Path(
            tempfile.mkdtemp(prefix="zz-unmapped-selftest-", dir=SIM_DIR)
        )
        try:
            (scratch / "records").mkdir()
            (scratch / "records" / "20260101-000000-0000000.md").write_text(
                "# synthetic record\n\n**Overall: PASS**\n"
            )
            self.assertIn(scratch.name, bcr.unmapped_slugs())

            done = self._run_generator()
            self.assertNotEqual(
                done.returncode, 0, "unmapped slug did not fail the generator"
            )
            self.assertIn(scratch.name, done.stderr)
            # The report is still emitted, so regenerating into the committed
            # file does not truncate it -- the failure is the exit status.
            self.assertTrue(
                done.stdout.startswith("# Characterization report"), done.stdout[:200]
            )
        finally:
            shutil.rmtree(scratch)

    def test_the_generator_exits_zero_on_the_committed_tree(self):
        done = self._run_generator()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, "")


class TestClassify(unittest.TestCase):
    def test_pass_fail_mixed_unknown(self):
        self.assertEqual(bcr.classify(["Overall: PASS"]), "PASS")
        self.assertEqual(bcr.classify(["Overall: FAIL"]), "FAIL")
        self.assertEqual(bcr.classify(["Overall: PASS", "Overall: FAIL"]), "MIXED")
        self.assertEqual(bcr.classify(["Overall: PASS … and FAIL on x"]), "MIXED")
        self.assertEqual(bcr.classify(["Overall: conclusive"]), "UNKNOWN")


_MATRIX_FIELDS = [
    "corner_id",
    "process",
    "temp_c",
    "vin_v",
    "iload_ma",
    "ceff_uf",
    "esr_ohm",
    "vout_v",
    "dc_loop_gain_db",
    "f_crossover_hz",
    "phase_margin_deg",
    "f_180_hz",
    "gain_margin_db",
    "result",
    "resurgence_db",
    "resurgence_result",
]


def _matrix_row(
    iload_ma,
    ceff_uf,
    esr_ohm,
    result,
    pm=60.0,
    gm=20.0,
    resurgence_result="PASS",
    process="tt",
    temp_c="27",
    vin_v="3.30",
):
    return {
        "corner_id": f"{process}_{temp_c}c_{vin_v}v",
        "process": process,
        "temp_c": str(temp_c),
        "vin_v": str(vin_v),
        "iload_ma": str(iload_ma),
        "ceff_uf": str(ceff_uf),
        "esr_ohm": str(esr_ohm),
        "vout_v": "1.8",
        "dc_loop_gain_db": "80",
        "f_crossover_hz": "1000",
        "phase_margin_deg": str(pm),
        "f_180_hz": "2000",
        "gain_margin_db": str(gm),
        "result": result,
        "resurgence_db": "-1.0",
        "resurgence_result": resurgence_result,
    }


def _full_envelope_rows(result="PASS") -> list[dict]:
    """One row per required DR-0018 coordinate (630), straight from the axes."""
    return [
        _matrix_row(i, c, e, result, process=p, temp_c=f"{t:g}", vin_v=f"{v:g}")
        for p in bcr.DR0018_PROCESSES
        for t in bcr.DR0018_TEMPS_C
        for v in bcr.DR0018_SUPPLIES_V
        for i in bcr.DR0018_LOADS_MA
        for c in bcr.DR0018_CEFF_UF
        for e in bcr.DR0018_ESRS_OHM
    ]


class _EnvelopeFixture:
    """A scratch record + companion ``-matrix.csv`` under a tempdir, in the
    exact layout ``envelope_verdict()`` reads: ``<stem>.md`` next to
    ``<stem>-matrix.csv`` under a single ``records/`` directory.
    """

    def __init__(self, tmpdir: Path, rows: list[dict], overall: str = "PASS"):
        self.dir = tmpdir / "records"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.record = self.dir / "20260101-000000-0000000.md"
        self.record.write_text(f"# Fixture record\n\n**Overall: {overall}**\n")
        csv_path = self.dir / "20260101-000000-0000000-matrix.csv"
        with csv_path.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=_MATRIX_FIELDS)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)


class TestEnvelopeVerdict(unittest.TestCase):
    """``envelope_verdict()`` grades a record from its own ``-matrix.csv``
    subset, not from the record's top-level prose verdict (issue #276).
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = Path(self._tmp.name)

    def test_envelope_passes_when_every_required_point_is_present_and_passes(self):
        rows = _full_envelope_rows() + [
            # Outside the envelope (0.33 uF) and FAILing -- must not affect
            # the envelope verdict, only the full-matrix count below.
            _matrix_row(50, 0.33, 0.001, "FAIL"),
        ]
        fixture = _EnvelopeFixture(self.tmpdir, rows, overall="PASS")
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "PASS")
        self.assertEqual(env["n_pass"], 630)
        self.assertEqual(env["n_total"], 630)
        self.assertEqual(env["n_pass_full"], 630)
        self.assertEqual(env["n_total_full"], 631)
        self.assertEqual(env["coverage"]["n_covered"], 630)
        self.assertTrue(env["coverage"]["complete"])

    def test_two_passing_points_no_longer_establish_the_whole_row(self):
        """Issue #410: the former positive fixture (two passing points at
        tt / 27 C / 3.30 V) is a diagnostic subset, not the 630-point row."""
        rows = [
            _matrix_row(0.1, 1.0, 0.2, "PASS"),
            _matrix_row(50, 1.0, 0.5, "PASS"),
            _matrix_row(50, 0.33, 0.001, "FAIL"),
        ]
        fixture = _EnvelopeFixture(self.tmpdir, rows, overall="PASS")
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "UNKNOWN")
        self.assertEqual(env["n_pass"], 2)
        self.assertEqual(env["n_total"], 2)
        self.assertEqual(env["n_total_full"], 3)
        self.assertEqual(env["coverage"]["n_covered"], 2)
        self.assertEqual(env["coverage"]["n_required"], 630)
        snippet = bcr._render_envelope_snippet(env, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertIn("incomplete coverage", snippet)
        self.assertIn("2/630", snippet)
        self.assertIn("2/2 points passing", snippet)

    def test_single_passing_point_is_unknown(self):
        fixture = _EnvelopeFixture(self.tmpdir, [_matrix_row(1, 1.0, 0.5, "PASS")])
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "UNKNOWN")

    def test_one_point_repeated_630_times_cannot_fill_the_matrix(self):
        rows = [_matrix_row(1, 1.0, 0.5, "PASS") for _ in range(630)]
        fixture = _EnvelopeFixture(self.tmpdir, rows)
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "UNKNOWN")
        self.assertEqual(env["n_total"], 630)
        self.assertEqual(env["coverage"]["n_covered"], 1)
        self.assertEqual(env["coverage"]["n_duplicate_rows"], 629)
        snippet = bcr._render_envelope_snippet(env, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertIn("629 duplicate rows", snippet)

    def test_legacy_number_formatting_normalizes_to_the_same_slot(self):
        rows = _full_envelope_rows()
        for r in rows:
            r["vin_v"] = f"{float(r['vin_v']):.2f}"
            r["temp_c"] = f"{float(r['temp_c']):.1f}"
            r["esr_ohm"] = f"{float(r['esr_ohm']):.3f}"
            r["process"] = r["process"].upper()
        fixture = _EnvelopeFixture(self.tmpdir, rows)
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "PASS")

    def _assert_missing(self, predicate, n_missing):
        rows = [r for r in _full_envelope_rows() if not predicate(r)]
        fixture = _EnvelopeFixture(self.tmpdir, rows)
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "UNKNOWN")
        self.assertEqual(env["coverage"]["n_missing"], n_missing)
        self.assertEqual(env["coverage"]["n_covered"], 630 - n_missing)

    def test_missing_process_corner_prevents_pass(self):
        self._assert_missing(lambda r: r["process"] == "res_ss", 90)

    def test_missing_temperature_prevents_pass(self):
        self._assert_missing(lambda r: r["temp_c"] == "125", 210)

    def test_missing_supply_prevents_pass(self):
        self._assert_missing(lambda r: r["vin_v"] == "2.97", 210)

    def test_missing_load_prevents_pass(self):
        self._assert_missing(lambda r: r["iload_ma"] == "0.1", 126)

    def test_missing_esr_prevents_pass(self):
        self._assert_missing(lambda r: r["esr_ohm"] == "0.5", 315)

    def test_malformed_coordinates_never_fill_a_slot_or_pass(self):
        rows = _full_envelope_rows()
        victim = rows.pop()
        bad = dict(victim, vin_v="not-a-number")
        blank = dict(victim, process="")
        fixture = _EnvelopeFixture(self.tmpdir, rows + [bad, blank])
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "UNKNOWN")
        self.assertEqual(env["coverage"]["n_missing"], 1)
        self.assertGreaterEqual(env["coverage"]["n_malformed"], 2)

    def test_malformed_row_alongside_complete_coverage_blocks_pass(self):
        rows = _full_envelope_rows()
        rows.append(dict(rows[0], process=""))
        fixture = _EnvelopeFixture(self.tmpdir, rows)
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "UNKNOWN")
        self.assertEqual(env["coverage"]["n_missing"], 0)

    def test_partial_matrix_with_in_envelope_failure_is_fail_with_coverage(self):
        rows = [
            _matrix_row(1, 1.0, 0.5, "PASS"),
            _matrix_row(25, 1.0, 0.5, "FAIL", pm=10.0, gm=1.0),
        ]
        fixture = _EnvelopeFixture(self.tmpdir, rows)
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "FAIL")
        self.assertEqual(env["coverage"]["n_covered"], 2)
        snippet = bcr._render_envelope_snippet(env, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertIn("**FAIL**", snippet)
        self.assertIn("incomplete coverage", snippet)

    def test_complete_matrix_with_one_failure_or_resurgence_flag_still_fails(self):
        rows = _full_envelope_rows()
        rows[5]["resurgence_result"] = "FAIL"
        fixture = _EnvelopeFixture(self.tmpdir, rows)
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "FAIL")
        self.assertTrue(env["coverage"]["complete"])

    def test_out_of_envelope_failures_stay_disclosed_not_graded_on_a_complete_matrix(self):
        rows = _full_envelope_rows() + [_matrix_row(0, 0.33, 0.001, "FAIL")]
        fixture = _EnvelopeFixture(self.tmpdir, rows)
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "PASS")
        snippet = bcr._render_envelope_snippet(env, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertIn("630/631 passing", snippet)

    def test_required_axes_match_the_sweep_definitions_and_dr0018_accounting(self):
        # The PVT axes (PROCESS_CORNERS / TEMPS_C / NOMINAL_SUPPLY_V /
        # SUPPLY_TOL) live in harness/loop_margin.py since issue #630 -- the
        # one definition both loop-gain benches read -- so that is where the
        # single-source check reads them from; the swept (load, ESR) axes stay
        # this bench's own -- in its record.py since #999, which sweep.py
        # re-exports, so the literal tuple is read from there.
        src = (SIM_DIR / "loop-stability" / "testbench" / "record.py").read_text()
        shared = (SIM_DIR / "harness" / "loop_margin.py").read_text()

        def tup(name, text=src):
            m = re.search(rf"^{name}\s*=\s*\(([^)]*)\)", text, re.MULTILINE)
            return [eval(x.strip()) for x in m.group(1).split(",") if x.strip()]

        self.assertEqual(tuple(tup("PROCESS_CORNERS", shared)), bcr.DR0018_PROCESSES)
        self.assertEqual(tuple(tup("TEMPS_C", shared)), bcr.DR0018_TEMPS_C)
        loads = tuple(round(v * 1e3, 6) for v in tup("ILOADS_A") if v > 0)
        self.assertEqual(loads, bcr.DR0018_LOADS_MA)
        esrs = tuple(v for v in tup("ESRS_OHM") if v >= 0.2)
        self.assertEqual(esrs, bcr.DR0018_ESRS_OHM)
        nominal = float(re.search(r"^NOMINAL_SUPPLY_V\s*=\s*([\d.]+)", shared, re.M).group(1))
        tol = float(re.search(r"^SUPPLY_TOL\s*=\s*([\d.]+)", shared, re.M).group(1))
        self.assertEqual(
            tuple(round(nominal * k, 2) for k in (1 - tol, 1.0, 1 + tol)),
            bcr.DR0018_SUPPLIES_V,
        )
        self.assertEqual(len(bcr.DR0018_STABILITY_ENVELOPE.required_coords), 630)

    def test_a_failing_point_inside_the_envelope_fails_the_row_even_when_the_records_own_prose_says_pass(self):
        """The core case the issue's Acceptance Criteria calls out: a point
        *inside* the ratified envelope fails, so the row must go FAIL --
        proving the filter drives the outcome, not the record's own
        top-level prose verdict.
        """
        rows = [
            _matrix_row(0.1, 1.0, 0.2, "PASS"),
            # Inside the envelope (1 uF, 0.5 ohm, 25 mA) and FAILing.
            _matrix_row(25, 1.0, 0.5, "FAIL", pm=10.0, gm=1.0),
        ]
        fixture = _EnvelopeFixture(self.tmpdir, rows, overall="PASS")

        # The record's own prose verdict (what the old extractor used) says
        # PASS -- confirm that channel still reads PASS, to prove the two
        # disagree and it is the envelope filter, not the prose, that wins.
        prose_snippets = bcr.extract_verdict_snippets(fixture.record.read_text(), None)
        self.assertEqual(bcr.classify(prose_snippets), "PASS")

        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "FAIL")
        self.assertEqual(env["n_pass"], 1)
        self.assertEqual(env["n_total"], 2)

    def test_a_resurgence_flag_inside_the_envelope_fails_the_row_even_if_the_margin_result_column_passes(self):
        rows = [
            _matrix_row(10, 1.0, 0.2, "PASS", resurgence_result="FAIL"),
        ]
        fixture = _EnvelopeFixture(self.tmpdir, rows, overall="PASS")
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "FAIL")
        self.assertEqual(env["n_resurge_flagged"], 1)

    def test_no_matrix_csv_is_unknown_not_a_crash(self):
        records_dir = self.tmpdir / "records"
        records_dir.mkdir()
        record = records_dir / "20260101-000000-0000000.md"
        record.write_text("# Fixture record\n\n**Overall: PASS**\n")
        env = bcr.envelope_verdict(record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env, {"available": False, "verdict": "UNKNOWN"})

    def test_no_point_inside_the_envelope_is_unknown(self):
        rows = [_matrix_row(50, 0.33, 0.001, "FAIL")]  # all outside the envelope
        fixture = _EnvelopeFixture(self.tmpdir, rows, overall="FAIL")
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertEqual(env["verdict"], "UNKNOWN")
        self.assertEqual(env["n_total"], 0)
        self.assertEqual(env["n_total_full"], 1)

    def test_rendered_snippet_names_the_decision_record_and_shows_the_full_matrix_count(self):
        rows = _full_envelope_rows()
        rows[0]["phase_margin_deg"] = "55.0"
        rows[0]["gain_margin_db"] = "12.0"
        rows.append(_matrix_row(50, 0.33, 0.001, "FAIL"))
        fixture = _EnvelopeFixture(self.tmpdir, rows, overall="PASS")
        env = bcr.envelope_verdict(fixture.record, bcr.DR0018_STABILITY_ENVELOPE)
        snippet = bcr._render_envelope_snippet(env, bcr.DR0018_STABILITY_ENVELOPE)
        self.assertIn("DR-0018", snippet)
        self.assertIn("**PASS**", snippet)
        self.assertIn("630/630", snippet)
        # The wider-matrix result must stay visible alongside the envelope
        # verdict, not be dropped (issue #276 acceptance criteria).
        self.assertIn("630/631 passing", snippet)


class TestStabilityRowUsesEnvelopeVerdict(unittest.TestCase):
    """End-to-end against the real committed head record (issue #276): the
    rendered Stability row must grade against DR-0018's ratified envelope,
    not DR-0001's original full matrix, while still showing the full-matrix
    result.
    """

    def test_stability_row_is_defined_with_the_dr0018_envelope(self):
        stability = next(r for r in bcr.ROWS if r.name == "Stability")
        self.assertEqual(len(stability.sources), 1)
        self.assertIs(stability.sources[0].envelope, bcr.DR0018_STABILITY_ENVELOPE)

    def test_rendered_report_shows_the_ratified_envelope_verdict_and_the_full_matrix_count(self):
        report = bcr.render()
        # The verdict column is what issue #276 is about: graded against
        # DR-0018's envelope it must read PASS. The freshness column is a
        # separate fact -- whether the head loop-stability record's frozen
        # snapshot still contains the committed ldo_core netlist -- and is
        # checked here against that fact directly rather than pinned to
        # "fresh" (issue #320): pinning it made this rendering test fail on
        # every DUT change, and the only way to make it pass again without
        # a re-run would be to report a STALE record as fresh. When the DUT
        # has moved past the record the row must say STALE, never fresh.
        _record, snapshot = bcr.latest_substantive_record("loop-stability")
        self.assertIsNotNone(snapshot)
        dut = (bcr.REPO_ROOT / "design" / "netlist" / "ldo_core.spice").read_bytes()
        expected_fresh = "fresh" if dut in snapshot.read_bytes() else "STALE"
        self.assertIn(f"| Stability | PASS | {expected_fresh} |", report)
        stability_section = report.split("### Stability")[1].split("###")[0]
        self.assertIn("DR-0018", stability_section)
        self.assertIn("630/630", stability_section)
        # Tracks whichever loop-stability record is currently head, so it moves
        # with the design: 2974/4536 at the 2 mm pass device, 2790/4536 after
        # issue #294 / DR-0034 widened it to 2.8 mm, 2789/4536 at the pinned
        # open_pdks f6eeac7 re-qualification (record 20261119-155956-0076e52,
        # issue #465; the wider DR-0001 window is outside DR-0018's ratified
        # envelope and is not graded here).
        self.assertIn("2789/4536", stability_section)


class TestSpecTableParsedByTheRatifiedGate(unittest.TestCase):
    """The report reads README's spec table through the gate's own parser.

    Until issue #628 this script carried a second, independently-written
    regex parser of the same table. Both returned ``dict[str, tuple[str,
    str]]`` and neither imported the other, so they were free to drift --
    and had already diverged on whitespace normalization, escaped pipes, row
    arity and alignment-colon separators. CI's regenerate-and-diff check
    cannot catch any of that: both sides of that diff are produced by this
    same script, so a mis-parsed row simply reads the same wrong way twice.

    These tests pin the collapse. Each divergence the issue measured is
    asserted against the *report's* parse, so re-forking the parser (or
    loosening it) fails here rather than silently in `sim/CHARACTERIZATION.md`.
    """

    HEADER = "| Parameter | Target | Stretch |"

    def _table_text(self, body: str, separator: str = "|---|---|---|") -> str:
        return f"# Fixture\n\n{self.HEADER}\n{separator}\n{body}\n"

    def _parse(self, body: str, separator: str = "|---|---|---|"):
        """Parse a synthetic table through whatever parser the report uses."""
        return bcr.check_spec_table.parse_table(self._table_text(body, separator))

    def _legacy_parse(self, body: str, separator: str = "|---|---|---|"):
        """The pre-#628 forked parser, verbatim, as the divergence oracle.

        Each test below asserts both halves of the finding: what the gate's
        parser does with the input, *and* that this copy disagreed. Without
        the second half the tests would only restate `check_spec_table`'s
        own behaviour and would not document why the fork mattered. Same
        role `LEGACY_OVERALL_RE` plays above for issue #251.
        """
        text = self._table_text(body, separator)
        m = re.search(
            r"\| Parameter \| Target \| Stretch \|\n\|[-\s|]+\|\n((?:\|.*\|\n)+)",
            text,
        )
        if not m:
            raise RuntimeError("could not locate README.md's spec table")
        rows = re.findall(
            r"^\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|$",
            m.group(1),
            re.MULTILINE,
        )
        return {name: (target, stretch) for name, target, stretch in rows}

    def test_the_legacy_oracle_agrees_with_the_gate_on_todays_README(self):
        """The collapse is a no-op on the committed table -- which is why
        the regenerated `sim/CHARACTERIZATION.md` is byte-identical, and why
        the four divergences below are the whole behavioural delta.
        """
        readme = (bcr.REPO_ROOT / "README.md").read_text()
        m = re.search(
            r"\| Parameter \| Target \| Stretch \|\n\|[-\s|]+\|\n((?:\|.*\|\n)+)",
            readme,
        )
        legacy = {
            name: (target, stretch)
            for name, target, stretch in re.findall(
                r"^\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|$",
                m.group(1),
                re.MULTILINE,
            )
        }
        self.assertEqual(bcr.check_spec_table.parse_table(readme), legacy)

    def test_the_report_has_no_parser_of_its_own(self):
        """The forked `parse_spec_table` is gone, not merely unused."""
        self.assertFalse(
            hasattr(bcr, "parse_spec_table"),
            "build_characterization_report defines a spec-table parser again; "
            "it must read the table through check_spec_table.parse_table",
        )

    def test_the_parser_is_the_one_backing_the_ratified_lock(self):
        """Same module object the lock's own checker uses, not a copy."""
        oracle = load_script(
            "cst_oracle", bcr.REPO_ROOT / "spec" / "check_spec_table.py"
        )
        readme = (bcr.REPO_ROOT / "README.md").read_text()
        self.assertEqual(
            bcr.check_spec_table.parse_table(readme), oracle.parse_table(readme)
        )

    def test_every_ROWS_name_resolves_in_the_ratified_table(self):
        """The precondition that makes a loud lookup safe on the real tree."""
        table = bcr.check_spec_table.parse_table(
            (bcr.REPO_ROOT / "README.md").read_text()
        )
        self.assertEqual([row.name for row in bcr.ROWS if row.name not in table], [])

    # -- the four measured divergences (issue #628) ----------------------

    def test_alignment_colons_in_the_separator_parse(self):
        """A cosmetic `|:---|---:|---|` edit must not take the report down."""
        body, separator = "| Input | 3.3 V | none |", "|:---|---:|---|"
        self.assertEqual(self._parse(body, separator), {"Input": ("3.3 V", "none")})
        # The fork's header regex required `|[-\s|]+|`, so a colon was fatal.
        with self.assertRaises(RuntimeError):
            self._legacy_parse(body, separator)

    def test_an_escaped_pipe_stays_inside_its_cell(self):
        r"""The old regex split `200 mV @ 50 mA \| 25 C` across two cells."""
        body = r"| Dropout | 200 mV @ 50 mA \| 25 C | 150 mV |"
        self.assertEqual(
            self._parse(body), {"Dropout": (r"200 mV @ 50 mA \| 25 C", "150 mV")}
        )
        # The fork split on every pipe, truncating Target and mangling Stretch.
        self.assertEqual(
            self._legacy_parse(body),
            {"Dropout": ("200 mV @ 50 mA \\", r"25 C | 150 mV")},
        )

    def test_a_four_cell_row_is_rejected_not_absorbed(self):
        """The old regex folded the surplus cell into Stretch."""
        body = "| Input | 3.3 V | none | oops |"
        with self.assertRaises(bcr.check_spec_table.CheckError):
            self._parse(body)
        # The fork absorbed the surplus cell into Stretch and parsed happily.
        self.assertEqual(self._legacy_parse(body), {"Input": ("3.3 V", "none | oops")})

    def test_a_double_space_in_a_Parameter_normalizes(self):
        """`Line  regulation` and `Line regulation` are one row identity.

        This is the divergence that bit: the gate normalizes the key, the old
        parser did not, so a ROWS entry naming the normalized form missed and
        rendered a blank Target.
        """
        body = "| Line  regulation | < 5 mV/V | none |"
        self.assertEqual(
            self._parse(body), {"Line regulation": ("< 5 mV/V", "none")}
        )
        # The fork kept the double space, so a ROWS entry naming the
        # normalized form missed the row and rendered a blank Target.
        self.assertEqual(
            self._legacy_parse(body), {"Line  regulation": ("< 5 mV/V", "none")}
        )


class TestMissingRatifiedRowFailsLoudly(unittest.TestCase):
    """A ROWS name absent from the ratified table stops the build (#628).

    `spec_table.get(row.name, ("", ""))` used to default silently, so a
    renamed or removed ratified row rendered an empty Target column instead
    of failing -- and CI's regenerate-and-diff check passed, because the
    committed file and the regenerated one agree on the same wrong output.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.readme = self.root / "README.md"
        original = bcr.README
        bcr.README = self.readme
        self.addCleanup(setattr, bcr, "README", original)

    def _write_readme(self, *row_names: str) -> None:
        lines = ["# Fixture", "", "| Parameter | Target | Stretch |", "|---|---|---|"]
        lines += [f"| {name} | some target | none |" for name in row_names]
        self.readme.write_text("\n".join(lines) + "\n")

    def test_render_raises_when_a_ROWS_name_is_not_a_ratified_row(self):
        # A table that is well-formed but names none of the ROWS entries.
        self._write_readme("Some unrelated parameter")
        with self.assertRaises(bcr.check_spec_table.CheckError) as caught:
            bcr.render()
        message = str(caught.exception)
        self.assertIn("ratified spec table", message)
        # The gap is named, not merely counted.
        self.assertIn(bcr.ROWS[0].name, message)

    def test_the_failure_names_every_missing_row_not_just_the_first(self):
        self._write_readme(bcr.ROWS[0].name)
        with self.assertRaises(bcr.check_spec_table.CheckError) as caught:
            bcr.render()
        message = str(caught.exception)
        self.assertNotIn(repr(bcr.ROWS[0].name), message)
        for row in bcr.ROWS[1:]:
            self.assertIn(row.name, message)

    def test_a_table_naming_every_ROWS_entry_does_not_raise_for_absence(self):
        """The guard fires on drift only -- it is not a blanket failure."""
        self._write_readme(*[row.name for row in bcr.ROWS])
        try:
            bcr.render()
        except bcr.check_spec_table.CheckError as exc:  # pragma: no cover
            self.fail(f"guard fired with every ROWS name present: {exc}")


if __name__ == "__main__":
    unittest.main()
