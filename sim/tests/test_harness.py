#!/usr/bin/env python3
"""Unit tests for the PVT harness. No PDK and no ngspice required.

    python3 -m unittest discover -s sim/tests -v
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from harness import corners, report, testbench  # noqa: E402
from harness.pdk import Pdk  # noqa: E402


def fake_pdk(root: Path) -> Pdk:
    (root / "libs.tech" / "ngspice").mkdir(parents=True, exist_ok=True)
    (root / "libs.tech" / "ngspice" / "sm141064.ngspice").write_text("* fake\n")
    (root / "libs.tech" / "ngspice" / "design.ngspice").write_text("* fake\n")
    (root / "SOURCES").write_text("open_pdks deadbeef\n")
    return Pdk(path=root, variant=root.name, source="test")


class CornerTests(unittest.TestCase):
    def test_pvt_axes_match_the_mandated_grid(self):
        self.assertEqual(corners.DEFAULT_TEMPERATURES_C, (-40.0, 27.0, 125.0))
        self.assertAlmostEqual(corners.DEFAULT_SUPPLY_TOLERANCE, 0.10)

    def test_nominal_supply_matches_dr_0002(self):
        """spec/decision-records/DR-0002-input-flavor.md: 3.3 V +/-10% (2.97-3.63 V)."""
        self.assertAlmostEqual(corners.DEFAULT_NOMINAL_SUPPLY_V, 3.3)

    def test_supply_points_are_nominal_plus_minus_ten_percent(self):
        self.assertEqual(corners.supply_points(3.3, 0.10), [2.97, 3.3, 3.63])

    def test_zero_tolerance_collapses_the_voltage_axis(self):
        self.assertEqual(corners.supply_points(3.3, 0.0), [3.3])

    def test_every_corner_names_one_section_per_device_family(self):
        for name, corner in corners.CORNERS.items():
            with self.subTest(corner=name):
                self.assertEqual(len(corner.sections), 6, corner.sections)
                self.assertEqual(len(set(corner.sections)), 6, corner.sections)

    def test_corner_sets_expand_and_deduplicate(self):
        resolved = corners.resolve_corners(["mos", "tt"])
        self.assertEqual([c.name for c in resolved], ["tt", "ff", "ss", "fs", "sf"])

    def test_unknown_corner_is_rejected(self):
        with self.assertRaises(KeyError):
            corners.resolve_corners(["nope"])

    def test_grid_is_full_factorial_and_ordered(self):
        grid = corners.build_grid(corners.resolve_corners(["mos"]), (-40, 27, 125), [2.97, 3.3, 3.63])
        self.assertEqual(len(grid), 5 * 3 * 3)
        self.assertEqual(len({p.corner_id for p in grid}), 45)

    def test_corner_id_matches_the_ratified_naming(self):
        """sim/README.md: <corner-id> is <process>_<temp>c_<supply>v."""
        grid = corners.build_grid(
            corners.resolve_corners(["tt", "ss", "ff"]), (-40, 27, 125), [2.97, 3.3, 3.63]
        )
        ids = {p.corner_id for p in grid}
        self.assertIn("tt_27c_3.30v", ids)
        self.assertIn("ss_-40c_2.97v", ids)
        self.assertIn("ff_125c_3.63v", ids)

    def test_corner_id_preserves_fractional_temperature_precision(self):
        """issue #780: six significant digits truncated ``27.123456`` to
        ``27.1235`` on the grid side while the klt report reader kept the full
        value, so the join that matches a report row to its grid point found
        nothing. One formatter means one spelling."""
        p = corners.PvtPoint(corner=corners.CORNERS["tt"], temp_c=27.123456, vdd=3.3)
        self.assertEqual(p.corner_id, "tt_27.123456c_3.30v")

    def test_corner_id_normalizes_signed_zero(self):
        """issue #780: ``:g`` spelled ``-0.0`` as ``-0c`` while the report
        reader's integer conversion produced ``0c`` -- a third silent miss."""
        p = corners.PvtPoint(corner=corners.CORNERS["tt"], temp_c=-0.0, vdd=3.3)
        self.assertEqual(p.corner_id, "tt_0c_3.30v")


class TestbenchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def _write(self, netlist: str, manifest: dict | None = None) -> Path:
        """Lay out sim/<slug>/testbench/ the way sim/README.md specifies."""
        tb_dir = self.dir / "an-experiment" / "testbench"
        tb_dir.mkdir(parents=True, exist_ok=True)
        (tb_dir / "x.spice").write_text(netlist)
        base = {"name": "x", "netlist": "x.spice", "measure": {"vout": "v(out)"}}
        base.update(manifest or {})
        (tb_dir / "tb.json").write_text(json.dumps(base))
        return tb_dir

    def test_loads_a_valid_manifest(self):
        tb = testbench.load(self._write("v1 out 0 dc {vdd_val}\n"))
        self.assertEqual(tb.name, "x")
        self.assertEqual(tb.measure, {"vout": "v(out)"})
        self.assertEqual(tb.temperatures_c, (-40.0, 27.0, 125.0))
        self.assertEqual(tb.operating_conditions, {})

    def test_operating_conditions_are_loaded_from_the_manifest(self):
        """LDO-specific extension to sim/README.md's record (bandgap has none)."""
        tb = testbench.load(
            self._write(
                "v1 out 0 dc {vdd_val}\n",
                {
                    "operating_conditions": {
                        "load_current": "50mA",
                        "output_cap": "1.0uF, ESR=100mOhm",
                        "enable_state": "enabled (EN = VIN)",
                    }
                },
            )
        )
        self.assertEqual(
            tb.operating_conditions,
            {
                "load_current": "50mA",
                "output_cap": "1.0uF, ESR=100mOhm",
                "enable_state": "enabled (EN = VIN)",
            },
        )

    def test_nodeset_is_loaded_from_the_manifest(self):
        """#40: bias hints for a closed-loop DUT's initial op-point guess."""
        tb = testbench.load(
            self._write(
                "v1 out 0 dc {vdd_val}\n",
                {"nodeset": {"vout": "1.8", "loop": "0.7"}},
            )
        )
        self.assertEqual(tb.nodeset, {"vout": "1.8", "loop": "0.7"})

    def test_nodeset_defaults_to_empty(self):
        tb = testbench.load(self._write("v1 out 0 dc {vdd_val}\n"))
        self.assertEqual(tb.nodeset, {})

    def test_experiment_slug_comes_from_the_directory_layout(self):
        tb_dir = self._write("v1 out 0 dc {vdd_val}\n")
        # Loadable by testbench dir *and* by experiment dir.
        for target in (tb_dir, tb_dir.parent):
            with self.subTest(target=target.name):
                tb = testbench.load(target)
                self.assertEqual(tb.experiment, "an-experiment")
                self.assertEqual(tb.experiment_dir.name, "an-experiment")

    def test_discover_finds_experiments_not_bare_manifest_dirs(self):
        self._write("v1 out 0 dc {vdd_val}\n")
        found = testbench.discover(self.dir)
        self.assertEqual([p.name for p in found], ["an-experiment"])

    def test_rejects_netlists_that_pin_the_temperature(self):
        with self.assertRaises(ValueError) as ctx:
            testbench.load(self._write("v1 out 0 dc 3.3\n.temp 27\n"))
        self.assertIn(".temp", str(ctx.exception))

    def test_rejects_netlists_that_include_models_themselves(self):
        with self.assertRaises(ValueError):
            testbench.load(self._write('.lib "models" typical\nv1 out 0 dc 3.3\n'))

    def test_rejects_a_manifest_without_measurements(self):
        with self.assertRaises(ValueError):
            testbench.load(self._write("v1 out 0 dc 3.3\n", {"measure": {}}))

    def _write_design(self, text: str, name: str = "cell.spice") -> Path:
        design = self.dir / "design"
        design.mkdir(parents=True, exist_ok=True)
        (design / name).write_text(text)
        return design / name

    def test_includes_are_resolved_relative_to_the_testbench_directory(self):
        self._write_design(".subckt cell a b\nr1 a b 1k\n.ends\n")
        tb = testbench.load(
            self._write(
                "x1 in out cell\n",
                {"includes": ["../../design/cell.spice"]},
            )
        )
        self.assertEqual([p.name for p in tb.includes], ["cell.spice"])
        self.assertTrue(tb.includes[0].is_file())

    def test_a_missing_include_is_rejected_with_the_resolved_path(self):
        with self.assertRaises(FileNotFoundError) as ctx:
            testbench.load(self._write("x1 in out cell\n", {"includes": ["../../design/nope.spice"]}))
        self.assertIn("nope.spice", str(ctx.exception))

    def test_an_included_design_netlist_may_not_carry_end(self):
        """A trailing `.end` inside an include truncates the whole deck."""
        self._write_design(".subckt cell a b\nr1 a b 1k\n.ends\n.end\n")
        with self.assertRaises(ValueError) as ctx:
            testbench.load(self._write("x1 in out cell\n", {"includes": ["../../design/cell.spice"]}))
        self.assertIn("included design netlist", str(ctx.exception))

    def test_include_provenance_carries_a_sha256_per_file(self):
        self._write_design(".subckt cell a b\nr1 a b 1k\n.ends\n")
        tb = testbench.load(
            self._write("x1 in out cell\n", {"includes": ["../../design/cell.spice"]})
        )
        entries = tb.include_provenance(self.dir.resolve())
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["path"], "design/cell.spice")
        self.assertEqual(len(entries[0]["sha256"]), 64)

    def test_dut_netlist_is_absent_by_default(self):
        tb = testbench.load(self._write("v1 out 0 dc {vdd_val}\n"))
        self.assertIsNone(tb.dut_netlist)
        self.assertEqual(tb.dut_netlist_rel, "")
        self.assertIsNone(tb.dut_netlist_sha256)
        self.assertIsNone(tb.provenance()["dut_netlist"])

    def test_dut_netlist_resolves_repo_relative_paths(self):
        """#12: parameterizes a testbench over its DUT netlist source."""
        tb = testbench.load(
            self._write(
                "v1 vin 0 dc {vdd_val}\n",
                {"dut_netlist": "sim/smoke-bias/testbench/smoke_bias.spice"},
            )
        )
        self.assertIsNotNone(tb.dut_netlist)
        self.assertTrue(tb.dut_netlist.is_file())
        self.assertEqual(tb.dut_netlist_rel, "sim/smoke-bias/testbench/smoke_bias.spice")
        self.assertIsNotNone(tb.dut_netlist_sha256)
        self.assertEqual(tb.provenance()["dut_netlist"], tb.dut_netlist_rel)

    def test_missing_dut_netlist_is_rejected(self):
        with self.assertRaises(FileNotFoundError):
            testbench.load(
                self._write(
                    "v1 vin 0 dc {vdd_val}\n", {"dut_netlist": "design/does-not-exist.spice"}
                )
            )

    def test_dut_netlist_and_includes_coexist_as_one_ordered_list(self):
        """#12's DUT designation rides on #35's include mechanism, DUT first."""
        self._write_design(".subckt cell a b\nr1 a b 1k\n.ends\n")
        tb = testbench.load(
            self._write(
                "x1 in out cell\n",
                {
                    "includes": ["../../design/cell.spice"],
                    "dut_netlist": "sim/smoke-bias/testbench/smoke_bias.spice",
                },
            )
        )
        self.assertEqual(
            [p.name for p in tb.design_netlists], ["smoke_bias.spice", "cell.spice"]
        )
        entries = tb.include_provenance(self.dir.resolve())
        self.assertEqual(
            [e["path"] for e in entries],
            ["sim/smoke-bias/testbench/smoke_bias.spice", "design/cell.spice"],
        )
        prov = tb.provenance(self.dir.resolve())
        # The record can still tell which of the includes is the DUT, and the
        # DUT's own entry is the first of the include list (not a duplicate).
        self.assertEqual(prov["dut_netlist"], "sim/smoke-bias/testbench/smoke_bias.spice")
        self.assertEqual(prov["includes"][0]["path"], prov["dut_netlist"])
        self.assertEqual(prov["includes"][0]["sha256"], tb.dut_netlist_sha256)
        self.assertEqual(len(prov["includes"]), 2)

    def test_a_file_named_as_both_dut_and_include_is_included_once(self):
        tb = testbench.load(
            self._write(
                "x1 in out cell\n",
                {
                    "includes": [str(SIM_DIR / "smoke-bias" / "testbench" / "smoke_bias.spice")],
                    "dut_netlist": "sim/smoke-bias/testbench/smoke_bias.spice",
                },
            )
        )
        self.assertEqual(len(tb.design_netlists), 1)
        self.assertEqual(tb.design_netlists[0], tb.dut_netlist)

    def test_a_dut_netlist_carrying_end_is_rejected_like_any_include(self):
        """#35's forbidden-directive check applies to the DUT too."""
        design = self.dir / "design"
        design.mkdir(parents=True, exist_ok=True)
        (design / "bad_dut.spice").write_text(".subckt dut a b\nr1 a b 1k\n.ends\n.end\n")
        with self.assertRaises(ValueError) as ctx:
            testbench.load(
                self._write(
                    "x1 in out dut\n",
                    {"dut_netlist": str((design / "bad_dut.spice").resolve())},
                )
            )
        self.assertIn("included design netlist", str(ctx.exception))

    def _rejects(self, checks, *needles):
        tb_dir = self._write("v1 out 0 dc {vdd_val}\n", {"checks": checks})
        with self.assertRaises(ValueError) as ctx:
            testbench.load(tb_dir)
        msg = str(ctx.exception)
        self.assertIn("tb.json", msg)
        for needle in needles:
            self.assertIn(needle, msg)

    def test_check_with_unknown_target_is_rejected(self):
        self._rejects({"typo": {"max": 1}}, "typo")

    def test_check_with_unknown_operator_is_rejected(self):
        self._rejects({"vout": {"maximum": 1}}, "vout", "maximum")

    def test_check_with_malformed_definition_is_rejected(self):
        self._rejects({"vout": 1.0}, "vout")
        self._rejects({"vout": [1.0]}, "vout")

    def test_check_with_no_bound_is_rejected(self):
        self._rejects({"vout": {}}, "vout")
        self._rejects({"vout": {"description": "only prose"}}, "vout")

    def test_check_with_non_finite_or_non_numeric_limit_is_rejected(self):
        for bad in (float("nan"), float("inf"), "1.0", None, True):
            with self.subTest(bad=bad):
                self._rejects({"vout": {"max": bad}}, "vout", "max")

    def test_valid_checks_load_unchanged(self):
        checks = {
            "vout": {
                "min": 1.0,
                "max": 2,
                "max_spread_pct": 5.0,
                "min_spread_pct": 0.0,
                "description": "note",
            }
        }
        tb = testbench.load(self._write("v1 out 0 dc {vdd_val}\n", {"checks": checks}))
        self.assertEqual(tb.checks, checks)
        tb = testbench.load(self._write("v1 out 0 dc {vdd_val}\n", {"checks": {}}))
        self.assertEqual(tb.checks, {})

    def test_every_repo_manifest_loads(self):
        for exp in testbench.discover(SIM_DIR):
            with self.subTest(exp=exp.name):
                testbench.load(exp)

    def test_evaluate_checks_rejects_unknown_keys_on_direct_testbenches(self):
        with self.assertRaises(ValueError):
            report.evaluate_checks({"v": {"maximum": 1}}, [], {})

    def test_the_repo_smoke_testbench_is_valid(self):
        tb = testbench.load(SIM_DIR / "smoke-bias")
        self.assertEqual(tb.nominal_supply_v, 3.3)
        self.assertEqual(tb.experiment, "smoke-bias")
        self.assertIn("vbe", tb.measure)
        self.assertIn("vbe", tb.checks)
        # The smoke test is harness self-verification, not a load-dependent
        # claim -- sim/README.md requires it to say so, not just omit the field.
        self.assertIn("note", tb.operating_conditions)
        self.assertIn("N/A", tb.operating_conditions["note"])


class TestDropoutMeasuresTheRegulationKnee(unittest.TestCase):
    """#138 / DR-0020: dropout is the headroom at the regulation knee.

    The original manifest measured ``vdrop_mv = (v(vin) - v(vout))*1e3`` at a
    single fixed supply, Vin = 2.10 V. Because 2.10 V *is* 1.800 V + 300 mV,
    that expression is identically ``300 mV + (1.800 V - Vout)`` whenever the
    regulator is still in regulation -- so it reports the DC regulation error
    offset by exactly the bound, never the dropout voltage, and it can only
    read below 300 mV if Vout sits *above* its own setpoint. A negative
    feedback loop with finite DC gain cannot do that, which is why the metric
    FAILed 27/27 corners by 0.476-1.014 mV and why no pass-device resize can
    fix it (widening XMpass 4x moves the reading to a 300.574 mV asymptote --
    still above the bound; see DR-0020 for the numbers).

    These assertions pin the corrected methodology so a future edit cannot
    silently regress to a fixed-headroom subtraction -- and, just as
    importantly, they pin the ratified < 300 mV bound itself so the metric
    cannot be "fixed" by relaxing the number instead (CLAUDE.md: agents do not
    relax the ratified spec to make results pass).
    """

    MANIFEST = SIM_DIR / "dropout-vs-load" / "testbench" / "tb.json"

    #: README.md "Output" row: 1.8 V +/-2%. The -2% edge, 1.764 V, is the
    #: out-of-regulation threshold the knee search keys on.
    VOUT_NOM_V = 1.8
    VOUT_MINUS_2PCT_V = 1.764

    def setUp(self):
        self.tb = json.loads(self.MANIFEST.read_text())

    def test_supply_is_swept_rather_than_pinned_at_the_test_point(self):
        analyses = " ".join(self.tb["analyses"]).lower()
        self.assertRegex(
            analyses,
            r"\bdc\s+vsup\b",
            "dropout must be found by sweeping the supply through the "
            "regulation knee, not solved at one pinned headroom",
        )

    def test_vdrop_is_not_a_fixed_headroom_subtraction(self):
        expr = self.tb["measure"]["vdrop_mv"].lower().replace(" ", "")
        self.assertNotIn(
            "v(vin)-v(vout)",
            expr,
            "vdrop_mv = v(vin)-v(vout) at a pinned Vin measures regulation "
            "error offset by the bound, not dropout (#138)",
        )

    def test_knee_threshold_is_the_ratified_minus_two_percent_edge(self):
        analyses = " ".join(self.tb["analyses"]).lower().replace(" ", "")
        self.assertIn(
            f"v(vout)={self.VOUT_MINUS_2PCT_V}",
            analyses,
            "the knee search must key on the ratified -2% accuracy edge "
            f"({self.VOUT_NOM_V} V - 2% = {self.VOUT_MINUS_2PCT_V} V)",
        )
        self.assertAlmostEqual(
            self.VOUT_MINUS_2PCT_V, self.VOUT_NOM_V * 0.98, places=6
        )

    def test_the_ratified_300_mv_bound_is_unchanged(self):
        """The measurement is corrected; the spec number is NOT relaxed."""
        self.assertEqual(300.0, self.tb["checks"]["vdrop_mv"]["max"])

    def test_regulation_at_the_ratified_binding_test_point_is_still_gated(self):
        """DR-0004 note 4's Vin = 2.10 V point survives as its own check.

        Dropout <= 300 mV *means* the part still regulates with 300 mV of
        headroom, so the corrected deck keeps a direct check of that at the
        ratified binding test point rather than dropping it.
        """
        name = "vout_at_210_mv"
        self.assertIn(name, self.tb["measure"])
        self.assertIn("at=2.10", self.tb["measure"][name].lower() + " ".join(
            self.tb["analyses"]
        ).lower().replace(" ", ""))
        check = self.tb["checks"][name]
        self.assertAlmostEqual(1764.0, check["min"], places=3)
        self.assertAlmostEqual(1836.0, check["max"], places=3)

    def test_the_knee_crossing_is_gated_as_unique(self):
        """#138: a swept knee is only as good as the sweep is well-behaved.

        A single sweep point that lands on the #40 non-physical fixed point
        (pass device off, Vout collapsed) inserts a spurious pair of 1.764 V
        crossings above the real knee, and ``FALL=1`` then interpolates a
        knee at the artifact instead of at the regulation knee. Measured:
        widening ``XMpass`` to ``W=8000u nf=160`` makes exactly one point
        (Vin = 2.09 V, tt / 27 C) do this, and the reading becomes
        330.901 mV instead of the true 49.1 mV.

        So the deck locates the crossing twice -- first and last -- and gates
        the difference at zero. Every corner of the shipped netlist crosses
        exactly once (knee_uniqueness_mv = 0.000 at 27/27), and the guard
        reads 281.84 mV on the 4x netlist above.
        """
        analyses = " ".join(self.tb["analyses"]).lower().replace(" ", "")
        # The sweep direction is #472's: rising from deep dropout, so the
        # knee is the RISE crossing; FALL is accepted for a falling sweep.
        direction = "rise" if "rise=1" in analyses else "fall"
        self.assertIn(
            f"{direction}=1",
            analyses,
            "the knee must be located at the FIRST crossing",
        )
        self.assertIn(
            f"{direction}=last",
            analyses,
            "the knee must ALSO be located at the LAST crossing, so "
            "a spurious crossing pair is detectable (#138)",
        )

        name = "knee_uniqueness_mv"
        self.assertIn(
            name,
            self.tb["measure"],
            "the first-vs-last knee difference must be a reported "
            "measurement, not an unrecorded internal",
        )
        check = self.tb["checks"][name]
        # Zero-width window: any second crossing at all is a failure. The
        # sweep step is 5 mV, so a real artifact shows up as tens or
        # hundreds of mV, never as float noise.
        self.assertLessEqual(check["max"], 0.001)
        self.assertGreaterEqual(check["min"], -0.001)

    def test_the_recorded_evidence_passes_the_uniqueness_guard(self):
        """The live record must actually exercise the guard, not just declare it.

        Guards that never appear in a record are guards nobody has run. Parse
        the newest dropout record and require a ``knee_uniqueness_mv`` column
        in which every corner either reads zero or is graded FAIL -- otherwise
        the recorded dropout numbers could be artifact interpolations and no
        test would notice. (A corner that trips the guard is evidence the
        guard works, as long as the record does not let it pass; #467.)
        """
        records = sorted((SIM_DIR / "dropout-vs-load" / "records").glob("*.md"))
        self.assertTrue(records, "no dropout-vs-load records committed")
        text = records[-1].read_text()

        header = next(
            (ln for ln in text.splitlines() if ln.strip().startswith("| corner-id |")),
            None,
        )
        self.assertIsNotNone(header, f"no result table in {records[-1].name}")
        cols = [c.strip() for c in header.strip().strip("|").split("|")]
        self.assertIn(
            "knee_uniqueness_mv",
            cols,
            f"{records[-1].name} predates the #138 uniqueness guard",
        )
        idx = cols.index("knee_uniqueness_mv")
        self.assertIn("pass/fail", cols, f"{records[-1].name} has no pass/fail column")
        verdict_idx = cols.index("pass/fail")

        # Only the per-corner rows of the result table: the spread table that
        # follows has the same column count and also quotes corner-ids, so key
        # on the first cell being nothing but a corner-id.
        corner_id = re.compile(r"^`[a-z0-9_]+_-?\d+c_[\d.]+v`$")
        rows = 0
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("| `"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) != len(cols) or not corner_id.match(cells[0]):
                continue
            rows += 1
            if float(cells[idx]) != 0.0:
                self.assertTrue(
                    cells[verdict_idx].startswith("FAIL"),
                    f"{records[-1].name}: {cells[0]} crossed the -2% edge more "
                    "than once -- its dropout number may be an artifact, and "
                    f"the record grades it {cells[verdict_idx]!r}, not FAIL",
                )
        self.assertGreaterEqual(rows, 27, "expected the 27-point PVT grid")


class TestStartupDeckStaysResistivelyLoaded(unittest.TestCase):
    """#46: sim/startup/ is immune to the artifact because it loads
    resistively and starts genuinely disabled. Guard both properties."""

    def test_startup_loads_are_resistors_not_current_sinks(self):
        text = (SIM_DIR / "startup" / "testbench" / "tb_startup.spice").read_text()
        body = [ln for ln in text.splitlines() if ln and not ln.startswith("*")]
        self.assertTrue([ln for ln in body if ln.startswith("Rload_")])
        self.assertEqual([], [ln for ln in body if ln[:1].upper() == "I"])

    def test_startup_enable_ramps_from_a_disabled_state(self):
        text = (SIM_DIR / "startup" / "testbench" / "tb_startup.spice").read_text()
        self.assertRegex(text, r"(?m)^Ven EN 0 PULSE\(0 ")


if __name__ == "__main__":
    unittest.main()
