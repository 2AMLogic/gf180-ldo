#!/usr/bin/env python3
"""Unit tests for the loop-stability sweep driver. No PDK, no ngspice.

    python3 -m unittest discover -s sim/tests -v

These cover the parts of ``sim/loop-stability/testbench/sweep.py`` -- and,
since #999, of the ``record.py`` renderer sibling it loads -- that decide
whether a number becomes a PASS or a FAIL in an evidence record -- the margin
semantics, the DR-0001 matrix definition, the record it publishes and the
deck template's substitution -- because a bug there would silently mis-state
a spec claim.
The simulation itself is validated separately and against a closed-form
answer by ``sim/loop-stability/testbench/selftest.py``.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

SIM_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SIM_DIR.parent
sys.path.insert(0, str(SIM_DIR))

from harness import report  # noqa: E402
from harness.deck import TOKEN_RE  # noqa: E402
from harness.loader import load_script  # noqa: E402
from harness.pdk import Pdk  # noqa: E402

# sweep.py is a script under a hyphenated directory, so it is not importable
# by name.
_SWEEP_PATH = SIM_DIR / "loop-stability" / "testbench" / "sweep.py"
sweep = load_script("loop_stability_sweep", _SWEEP_PATH)


def row(**kw) -> "sweep.Row":
    base = dict(
        corner_id="tt_27c_3.30v", corner="tt", temp_c=27.0, vin_v=3.3,
        iload_a=1e-3, ceff_f=1e-6, esr_ohm=0.05, vout_v=1.8,
        dcgain_db=90.0, f0_hz=1e5, phase_at_f0_deg=-120.0,
        f180_hz=None, gain_at_f180_db=None, f0_rising_hz=None,
        resurgence_db=None,
    )
    base.update(kw)
    return sweep.Row(**base)


class TestMarginSemantics(unittest.TestCase):
    def test_phase_margin_is_180_plus_phase_at_crossover(self):
        self.assertAlmostEqual(row(phase_at_f0_deg=-120.0).pm_deg, 60.0)
        self.assertAlmostEqual(row(phase_at_f0_deg=-178.0).pm_deg, 2.0)
        self.assertAlmostEqual(row(phase_at_f0_deg=-190.0).pm_deg, -10.0)

    def test_gain_margin_is_negated_gain_at_the_180_crossing(self):
        self.assertAlmostEqual(
            row(f180_hz=2e6, gain_at_f180_db=-25.0).gm_db, 25.0
        )

    def test_no_180_crossing_means_infinite_gain_margin_not_a_failure(self):
        # A loop whose phase approaches -180 deg from above never inverts, so
        # no finite gain multiplier drives T to -1. Reporting this as a
        # missing measurement (and hence a FAIL) would be wrong.
        r = row(f180_hz=None, gain_at_f180_db=None)
        self.assertTrue(math.isinf(r.gm_db))
        self.assertEqual(sweep.gm_str(r), "inf")

    def test_pass_requires_both_dr0001_bars(self):
        self.assertEqual(sweep.PM_MIN_DEG, 45.0)
        self.assertEqual(sweep.GM_MIN_DB, 10.0)
        self.assertTrue(row(phase_at_f0_deg=-134.0).passes)          # PM 46
        self.assertFalse(row(phase_at_f0_deg=-136.0).passes)         # PM 44
        self.assertFalse(
            row(phase_at_f0_deg=-100.0, f180_hz=2e6, gain_at_f180_db=-9.0).passes
        )
        self.assertTrue(
            row(phase_at_f0_deg=-100.0, f180_hz=2e6, gain_at_f180_db=-11.0).passes
        )

    def test_a_point_with_no_crossover_is_never_silently_a_pass(self):
        r = row(f0_hz=None, phase_at_f0_deg=None)
        self.assertIsNone(r.pm_deg)
        self.assertFalse(r.passes)
        self.assertEqual(sweep.pm_str(r), "n/a")

    def test_worst_of_picks_the_lowest_phase_margin(self):
        rows = [
            row(phase_at_f0_deg=-120.0),                  # PM 60
            row(phase_at_f0_deg=-178.0, iload_a=50e-3),   # PM 2
            row(phase_at_f0_deg=-140.0),                  # PM 40
        ]
        self.assertAlmostEqual(sweep.worst_of(rows).pm_deg, 2.0)
        self.assertEqual(sweep.worst_of(rows).iload_a, 50e-3)

    def test_worst_of_prefers_an_unmeasurable_point_over_a_measured_one(self):
        rows = [row(phase_at_f0_deg=-179.0), row(f0_hz=None, phase_at_f0_deg=None)]
        self.assertIsNone(sweep.worst_of(rows).pm_deg)


class TestResurgenceBar(unittest.TestCase):
    """DR-0008's precondition check (issue #59), a bar of its own.

    A phase/gain margin is only a stability test when T(s) has no
    right-half-plane poles. |T| climbing back above 0 dB above its first 0 dB
    crossing is necessary (not sufficient) for that precondition to be broken,
    and it is cheap to read off the sweep this bench already runs.
    """

    def test_the_bar_has_no_slack_in_it(self):
        # For a loop that rolls off monotonically through crossover every
        # point above the crossing is below unity, so anything above 0 dB is
        # a resurgence. There is no engineering margin to allow here.
        self.assertEqual(sweep.RESURGENCE_MAX_DB, 0.0)

    def test_a_positive_resurgence_is_flagged(self):
        self.assertTrue(row(resurgence_db=24.4).resurges)
        self.assertTrue(row(resurgence_db=0.01).resurges)

    def test_a_gain_that_stays_below_unity_is_not_flagged(self):
        self.assertFalse(row(resurgence_db=-4.2).resurges)
        self.assertFalse(row(resurgence_db=0.0).resurges)

    def test_an_unmeasurable_resurgence_is_not_a_resurgence(self):
        # No 0 dB crossing => no region above one. Such a point already fails
        # the phase-margin bar on its own account, so it is not a silent pass.
        r = row(f0_hz=None, phase_at_f0_deg=None, resurgence_db=None)
        self.assertFalse(r.resurges)
        self.assertFalse(r.passes)
        self.assertEqual(sweep.res_str(r), "n/a")

    def test_the_resurgence_bar_is_orthogonal_to_the_dr0001_verdict(self):
        # The whole point of keeping it out of `passes`: a point can clear
        # DR-0001's two bars and still be a point whose margins are not a
        # legitimate reading (DR-0008's finding), and vice versa.
        r = row(phase_at_f0_deg=-100.0, resurgence_db=52.5)
        self.assertTrue(r.passes)
        self.assertTrue(r.resurges)
        r = row(phase_at_f0_deg=-170.0, resurgence_db=-30.0)
        self.assertFalse(r.passes)
        self.assertFalse(r.resurges)

    def test_worst_resurgence_picks_the_largest_and_survives_unmeasured_points(self):
        rows = [row(resurgence_db=-4.0), row(resurgence_db=15.3, iload_a=50e-3),
                row(resurgence_db=None)]
        self.assertAlmostEqual(sweep.worst_resurgence_of(rows).resurgence_db, 15.3)
        self.assertEqual(sweep.worst_resurgence_of(rows).iload_a, 50e-3)
        self.assertIsNone(sweep.worst_resurgence_of([row(resurgence_db=None)])
                          .resurgence_db)


class TestRowParsing(unittest.TestCase):
    """The deck writes key=value, and the driver refuses anything else.

    A failed ``meas`` leaves its value empty. With bare positional fields an
    empty one vanishes into the whitespace and every later field is read as
    the wrong quantity -- which is exactly what happened to 387 rows of
    record 20260801-191742-84f67b8, whose f0_rising_hz was recorded as
    f_180_hz and whose multiple-crossing self-check therefore reported 14
    points instead of 401.
    """

    FULL = ("ROW iload_a=0.0001 ceff_f=3.3e-07 esr_ohm=0.5 vout_v=1.7994 "
            "dcgain_db=147.821 f0_hz=300220 phase_at_f0_deg=-92.307 "
            "f180_hz=811035 gain_at_f180_db=16.7196 f0_rising_hz=622210 "
            "resurgence_db=24.4")

    def test_all_fields_present(self):
        f = sweep.parse_row_fields(self.FULL)
        self.assertEqual(f["f0_hz"], "300220")
        self.assertEqual(f["gain_at_f180_db"], "16.7196")
        self.assertEqual(f["resurgence_db"], "24.4")

    def test_an_empty_middle_field_does_not_shift_the_later_ones(self):
        line = self.FULL.replace("f180_hz=811035", "f180_hz=").replace(
            "gain_at_f180_db=16.7196", "gain_at_f180_db=")
        f = sweep.parse_row_fields(line)
        self.assertEqual(f["f180_hz"], "")
        self.assertEqual(f["gain_at_f180_db"], "")
        # the two fields AFTER the empty ones must still be themselves
        self.assertEqual(f["f0_rising_hz"], "622210")
        self.assertEqual(f["resurgence_db"], "24.4")

    def test_a_missing_field_is_an_error_not_a_default(self):
        line = self.FULL.replace(" resurgence_db=24.4", "")
        with self.assertRaises(ValueError):
            sweep.parse_row_fields(line)

    def test_a_positional_field_is_rejected(self):
        # i.e. an old-format ROW line is refused rather than misread.
        with self.assertRaises(ValueError):
            sweep.parse_row_fields(
                "ROW 0.0001 3.3e-07 0.5 1.7994 147.821 300220 -92.307"
            )

    def test_every_rejection_still_names_the_ROW_line(self):
        """`harness.report.parse_row_fields()` takes a `tag` naming the line
        kind (the soft-start deck's hand-over lines are `HOV`). This deck does
        not pass one, so every message it raises must still *begin* with
        `ROW`. Assert on the prefix, not containment: every message ends with
        the echoed line, which itself starts with `ROW`, so `assertIn` would
        hold for any tag at all and could not catch the default being
        changed or dropped."""
        for bad in ("ROW 0.0001 3.3e-07 0.5",                    # positional
                    self.FULL.replace(" resurgence_db=24.4", ""),  # missing
                    self.FULL + " nonsense=1",                   # unknown
                    self.FULL + " f0_hz=1"):                     # repeated
            with self.subTest(line=bad):
                with self.assertRaises(ValueError) as cm:
                    sweep.parse_row_fields(bad)
                msg = str(cm.exception)
                self.assertTrue(msg.startswith("ROW "), msg)

    def test_a_zero_vout_or_dcgain_is_kept_not_turned_into_nan(self):
        # `_f(tok) or nan` treated a legitimate 0.0 as missing.
        line = self.FULL.replace("vout_v=1.7994", "vout_v=0").replace(
            "dcgain_db=147.821", "dcgain_db=0.0")
        kw = sweep.base_row_kwargs(sweep.parse_row_fields(line))
        self.assertEqual(kw["vout_v"], 0.0)
        self.assertEqual(kw["dcgain_db"], 0.0)

    def test_an_unparsable_vout_or_dcgain_is_nan(self):
        line = self.FULL.replace("vout_v=1.7994", "vout_v=").replace(
            "dcgain_db=147.821", "dcgain_db=")
        kw = sweep.base_row_kwargs(sweep.parse_row_fields(line))
        self.assertTrue(math.isnan(kw["vout_v"]))
        self.assertTrue(math.isnan(kw["dcgain_db"]))

    def test_the_field_list_matches_the_decks_own_echo(self):
        text = (REPO_ROOT / "sim" / "loop-stability" / "testbench"
                / "tb_loop_stability.spice.in").read_text()
        echo = re.search(r'^\s*echo "ROW (.*)"$', text, re.M).group(1)
        keys = [tok.split("=")[0] for tok in echo.split()]
        self.assertEqual(list(sweep.ROW_FIELDS), keys)


class TestRatifiedMatrix(unittest.TestCase):
    """The matrix is a ratified spec artefact, not a tuning knob."""

    def test_matches_dr0001(self):
        self.assertEqual(sweep.ILOADS_A, (0.0, 0.1e-3, 1e-3, 10e-3, 25e-3, 50e-3))
        self.assertEqual(sweep.CEFFS_F, (0.33e-6, 1.0e-6, 4.7e-6))
        self.assertEqual(sweep.ESRS_OHM, (0.001, 0.05, 0.2, 0.5))
        # tt/ff/ss/fs/sf is DR-0001's original MOS-only process axis; issue #54
        # added res_ff/res_ss because #51/#56's Type-II gain-shelf compensation
        # made Rz (a ppolyf_u_1k resistor) a first-order parameter of the
        # result, not a second-order one.
        self.assertEqual(
            sweep.PROCESS_CORNERS,
            ("tt", "ff", "ss", "fs", "sf", "res_ff", "res_ss"),
        )
        self.assertEqual(sweep.TEMPS_C, (-40.0, 27.0, 125.0))

    def test_default_grid_is_the_4536_points_dr0001_plus_issue54_enumerates(self):
        n = (
            len(sweep.PROCESS_CORNERS) * len(sweep.TEMPS_C) * 3  # 3 supply points
            * len(sweep.ILOADS_A) * len(sweep.CEFFS_F) * len(sweep.ESRS_OHM)
        )
        self.assertEqual(n, 4536)

    def test_the_zero_esr_stand_in_is_present(self):
        # DR-0001 makes the "ESR -> 0" point required, not optional: it is
        # where the ESR zero provides no phase help at all.
        self.assertIn(0.001, sweep.ESRS_OHM)

    def test_no_capless_point_is_swept(self):
        # DR-0001 scopes capless out of the primary design; a 0 F entry here
        # would silently make a claim the spec does not authorise.
        self.assertTrue(all(c > 0 for c in sweep.CEFFS_F))
        self.assertGreaterEqual(min(sweep.CEFFS_F), 0.33e-6)


class TestRecordRendererSplit(unittest.TestCase):
    """The Markdown renderers live in a sibling the driver loads by path (#999).

    `render_record` / `render_analysis` / `axis_table` moved to
    `testbench/record.py`, so a change to the published margin tables and a
    change to the sweep are read in different files. Two things make that a
    move rather than a fork, and both are asserted as identity, not equality:
    the driver reaches the renderer as ONE module object under its own
    `sys.modules` name (a bare `import record` would collide with
    `sim/soft-start-loop-gain/testbench/record.py`, issue #700), and the
    ratified matrix is defined once, where the renderer reads it, and
    re-exported to the driver -- a second definition would let the grid the
    sweep runs and the grid the record describes drift apart silently.
    """

    RENDERERS = ("render_record", "render_analysis", "axis_table")
    MATRIX = ("DR0001", "ILOADS_A", "CEFFS_F", "ESRS_OHM")

    def test_the_renderer_is_one_module_loaded_under_its_own_name(self):
        record = sweep.record
        self.assertEqual(record.__name__, "loop_stability_record")
        self.assertIs(sys.modules["loop_stability_record"], record)
        self.assertEqual(Path(record.__file__).resolve(),
                         _SWEEP_PATH.with_name("record.py"))
        for name in self.RENDERERS:
            self.assertIs(getattr(sweep, name), getattr(record, name), name)

    def test_the_driver_no_longer_defines_the_renderers_itself(self):
        src = _SWEEP_PATH.read_text()
        for name in self.RENDERERS:
            self.assertNotIn(f"def {name}(", src,
                             f"{name} is defined in sweep.py again; it lives in "
                             "record.py since #999 -- re-export, do not restate")

    def test_the_ratified_matrix_is_defined_once_for_both_sides(self):
        for name in self.MATRIX:
            with self.subTest(name=name):
                self.assertIs(getattr(sweep, name), getattr(sweep.record, name))


class TestDeckTemplate(unittest.TestCase):
    def test_template_has_no_unsubstituted_placeholders_after_render(self):
        from harness.corners import CORNERS, PvtPoint

        class FakePdk:
            design_include = "/pdk/design.ngspice"
            model_lib = "/pdk/sm141064.ngspice"

        pvt = PvtPoint(corner=CORNERS["ss"], temp_c=-40.0, vdd=2.97)
        deck = sweep.render_deck(
            pvt, FakePdk(), [0.0, 50e-3], [0.33e-6], [0.001, 0.5],
            int(sweep.AC_DEC),
        )
        # Bare '@' survives legitimately (ngspice's `alter @Vinj[acmag]`);
        # what must not survive is an unsubstituted @PLACEHOLDER@.
        self.assertEqual([], TOKEN_RE.findall(deck))
        self.assertIn(".temp -40", deck)
        self.assertIn('.lib "/pdk/sm141064.ngspice" ss', deck)
        self.assertIn("Vin VIN 0 DC 2.97", deck)
        self.assertIn("foreach il 0 0.05", deck)
        self.assertIn("foreach es 0.001 0.5", deck)
        # The AC resolution is threaded through, not hard-coded in the deck:
        # issue #58 made it a parameter of the measurement. The resurgence
        # scan's start offset is deliberately NOT a function of AC_DEC
        # (issue #69, so resurgence_db stays comparable across records taken
        # at different resolutions) -- a fixed fraction of f0 instead.
        self.assertIn(f"ac dec {sweep.AC_DEC} 0.01 1e9", deck)
        self.assertIn("let fres = f0*1.05", deck)

    def test_template_pins_model_bin_selection_before_the_dut_include(self):
        """DR-0025 (issue #214): the deck, not the host's ngspice startup
        files, must decide gf180mcu's model-bin selection.

        The models are binned and the widest declared bin stops at
        ``wmax=100.001u``; ``XMpass`` is ``W=2800u nf=40`` (70 um per
        finger), so it resolves to a bin only when ngspice divides ``W``
        by ``NF`` -- its ``wnflag``, default 0 outside HSPICE/Spectre
        compatibility mode. Without the card the deck dies at parse time
        (``could not find a valid modelname``) on any host that does not
        already set the flag, which is what the ``--backend local`` path
        did (issue #634). The card must also stay the deck's FIRST
        ``.options`` card: DR-0025's measured rule is that duplicate
        ``.options`` cards resolve earliest-wins, silently.
        """
        from harness.corners import CORNERS, PvtPoint

        class FakePdk:
            design_include = "/pdk/design.ngspice"
            model_lib = "/pdk/sm141064.ngspice"

        pvt = PvtPoint(corner=CORNERS["tt"], temp_c=27.0, vdd=3.3)
        deck = sweep.render_deck(
            pvt, FakePdk(), [0.0, 50e-3], [0.33e-6], [0.001, 0.5],
            int(sweep.AC_DEC),
        )
        card = f".options {sweep.MODEL_BINNING_OPTION}"
        self.assertIn(card, deck)
        # Ahead of the DUT include that instantiates the pass device.
        self.assertLess(deck.index(card), deck.index(str(sweep.LDO_NETLIST)))
        # Earliest-wins: a later duplicate .options card would not take
        # effect, so this must be the deck's first one.
        options_cards = [ln for ln in deck.splitlines()
                         if ln.strip().lower().startswith(".options")]
        self.assertEqual(card, options_cards[0])

    def test_ac_resolution_resolves_the_q_the_policy_claims(self):
        """`AC_DEC` must deliver the bound issue #58's policy states.

        The worst case for sampling a resonance of quality factor Q on a log
        grid is the peak landing midway between two samples, a relative
        detuning of d = 10^(1/(2*dec)) - 1, which reads
        20*log10(sqrt((2*Q*d)^2 + 1)) dB low. The policy is "worst-case miss
        under 1 dB out to Q ~ 88" -- a tenth of DR-0001's 10 dB gain-margin
        bar. This test is the arithmetic half of that claim; selftest.py's
        third reference loop is the measured half.
        """
        import math

        dec = int(sweep.AC_DEC)
        d = 10 ** (1 / (2 * dec)) - 1
        miss = lambda q: 20 * math.log10(math.sqrt((2 * q * d) ** 2 + 1))  # noqa: E731
        self.assertLess(miss(88.0), 1.0)
        # ... and the resolution the repository ran before #58 did not.
        d50 = 10 ** (1 / 100.0) - 1
        self.assertGreater(20 * math.log10(math.sqrt((2 * 88.0 * d50) ** 2 + 1)),
                           1.0)

    def test_template_breaks_the_loop_at_the_ports_ldo_core_exposes(self):
        text = (REPO_ROOT / "sim" / "loop-stability" / "testbench"
                / "tb_loop_stability.spice.in").read_text()
        # ldo_core's port order; the last two ports must land on DIFFERENT
        # nodes or there is no loop break at all and every margin is garbage.
        self.assertIn("Xdut VIN VOUT EN 0 AINJ BINJ VREF ldo_core", text)
        self.assertIn("Vinj AINJ BINJ DC 0", text)
        self.assertIn("Iinj 0 BINJ DC 0", text)
        # and the DUT must be the committed export of the schematic
        netlist = (REPO_ROOT / "design" / "netlist" / "ldo_core.spice").read_text()
        self.assertIn(
            ".subckt ldo_core VIN VOUT EN VSS ERRAMP_OUT PASS_GATE VREF",
            netlist)

    def test_template_removes_the_non_physical_dc_branch(self):
        # An ideal current-source load leaves VOUT unbounded below, which opens
        # a second (current-limit latch) DC solution the solver lands on at
        # about a third of the PVT points. The clamp denies it its escape.
        text = (REPO_ROOT / "sim" / "loop-stability" / "testbench"
                / "tb_loop_stability.spice.in").read_text()
        self.assertIn("Dclamp 0 VOUT dclamp", text)
        model = re.search(r"^\.model dclamp d\((.*)\)$", text, re.M).group(1)
        # It must be AC-inert: any junction capacitance would load the output
        # node and quietly move the very phase margin this bench reports.
        self.assertIn("cjo=0", model)
        self.assertIn("tt=0", model)

    def test_the_regulation_target_matches_the_designs_own_divider(self):
        # If the divider or the reference moves, the regulation check goes
        # stale silently -- so derive the target from the netlist and the
        # deck. Since issue #174 / DR-0021 the reference is no longer inside
        # ldo_core (it was `Vref1 VREF VSS 1.2` there); VREF is a top-level
        # port and this deck drives it, so the reference half of the target
        # is now derived from the deck that actually supplies it.
        netlist = (REPO_ROOT / "design" / "netlist" / "ldo_core.spice").read_text()
        rtop = float(re.search(r"^Rtop VOUT FB (\S+)k", netlist, re.M).group(1))
        rbot = float(re.search(r"^Rbot FB VSS (\S+)k", netlist, re.M).group(1))
        self.assertNotIn("Vref1", netlist,
                         "ldo_core must not generate its own reference")
        deck = (REPO_ROOT / "sim" / "loop-stability" / "testbench"
                / "tb_loop_stability.spice.in").read_text()
        vref = float(re.search(r"^Vref VREF 0 DC (\S+)", deck, re.M).group(1))
        self.assertAlmostEqual(sweep.VOUT_NOM_V, vref * (rtop + rbot) / rbot,
                               places=6)


class TestDcSeed(unittest.TestCase):
    """Issue #307: the retry seed must name only nodes the netlist has."""

    class P:
        vdd = 2.97

    CORE = (REPO_ROOT / "design" / "netlist" / "ldo_core.spice").read_text()

    def _block(self, name):
        m = re.search(rf"(?ims)^\.subckt\s+{name}\b.*?^\.ends", self.CORE)
        self.assertIsNotNone(m, name)
        return m.group(0)

    def test_the_seed_does_not_reference_the_node_issue_189_deleted(self):
        seed = sweep.dc_seed_lines(self.P())
        self.assertNotIn("Xsoftstart.CLG", seed)
        self.assertNotIn("CLG", self._block("ldo_softstart"))

    def test_the_seed_does_not_seed_softstart_at_all(self):
        # HG is tied to the fixed EN source through a resistor at DC, so it
        # has only one DC value; see dc_seed_lines()'s docstring.
        self.assertNotIn("Xsoftstart", sweep.dc_seed_lines(self.P()))

    def test_the_ilimit_clamp_gate_is_still_seeded_and_still_exists(self):
        seed = sweep.dc_seed_lines(self.P())
        self.assertIn("v(XDUT.Xilimit.CLG)=2.97", seed)
        self.assertIn("CLG", self._block("ldo_ilimit"))

    def test_the_output_targets_are_seeded(self):
        seed = sweep.dc_seed_lines(self.P())
        self.assertIn("v(VOUT)=1.8", seed)
        self.assertIn("v(XDUT.FB)=1.2", seed)


class TestRegulatingBranchGuard(unittest.TestCase):
    """A margin is only meaningful about the regulating operating point."""

    def test_the_regulating_point_is_accepted(self):
        self.assertEqual([], sweep.nonregulating([row(vout_v=1.8),
                                                  row(vout_v=1.79945)]))

    def test_the_current_limit_latch_branch_is_rejected(self):
        # The exact shape seen before the deck seeded the regulating branch:
        # VOUT ~ -29 V with a nonsense "DC loop gain" that still parses fine.
        bad = row(vout_v=-29.1482, dcgain_db=-131.5)
        self.assertEqual([bad], sweep.nonregulating([row(vout_v=1.8), bad]))

    def test_an_unparsable_vout_is_rejected_not_trusted(self):
        self.assertEqual(1, len(sweep.nonregulating([row(vout_v=float("nan"))])))

    def test_the_window_is_a_branch_check_not_an_accuracy_check(self):
        # Regulation accuracy is sim/load-regulation's claim, not this one:
        # a few mV of droop must not void a stability run.
        self.assertEqual([], sweep.nonregulating([row(vout_v=1.78),
                                                  row(vout_v=1.82)]))


class TestRecordWriteIsAppendOnly(unittest.TestCase):
    """CLAUDE.md: ``sim/`` results are append-only evidence.

    sweep.py mints its record-id before a ~63-point ngspice sweep and only
    spends it at the end, so ``allocate_record_id()``'s at-allocation-time
    check is not enough: two runs racing on the same commit would both see
    the id as free. The write itself has to refuse a collision.
    """

    def test_the_sweep_writes_through_the_guarded_helper(self):
        self.assertIs(sweep.write_markdown_record, report.write_markdown_record)

    def test_a_second_write_of_the_same_record_id_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = Path(tmp) / "records"
            path = sweep.write_markdown_record(
                "20260729-153000-abc1234", "# first\n", records
            )
            self.assertEqual(path, records / "20260729-153000-abc1234.md")
            self.assertEqual("# first\n", path.read_text())
            with self.assertRaises(report.RecordExists):
                sweep.write_markdown_record(
                    "20260729-153000-abc1234", "# second\n", records
                )
            # the first run's evidence survived intact
            self.assertEqual("# first\n", path.read_text())


class TestAcceptedRowsExposure(unittest.TestCase):
    """The sweep exposes the rows it ACCEPTED, before any verdict on them (#974).

    `sim/soft-start-loop-gain/`'s anchor cross-check re-runs this sweep as a
    subprocess and joins its anchor rows against the result. Only this sweep
    knows which attempt at a corner counted: one that missed the regulating
    DC branch keeps its rejected first attempt at ``<corner>.log`` beside its
    seeded retry at ``<corner>_dcseed.log``, so by filename the rejected rows
    answer to the real corner id and the accepted retry answers to none. The
    accepted set is therefore written to the scratch directory after the
    retry and BEFORE the failure exit -- the ordering under test: a partial
    run still exposes every other corner and nothing from the failed one.
    Drives ``main()`` itself with ``run_point`` stubbed; no PDK, no ngspice,
    nothing written outside a tempdir.
    """

    PLAIN = "tt_27c_3.30v"
    MISSED = "ff_27c_3.30v"
    MISS = ("10/1 points did not settle on the regulating DC solution "
            "(|VOUT - 1.8 V| > 10%); first is 50mA_1uF_50mohm at VOUT = 1.56863 V.")

    def setUp(self):
        # Chosen so that no record-format rounding reproduces them: the
        # matrix CSV stores PM/GM to two decimals and frequencies to six
        # significant digits, and the cross-check judges movements of a few
        # 0.01 deg / dB against these very values.
        self.plain = row(phase_at_f0_deg=-134.673456789123,
                         gain_at_f180_db=-13.934956789123,
                         f0_hz=310015.123456789)
        self.rejected = row(corner_id=self.MISSED, corner="ff", vout_v=1.56863,
                            phase_at_f0_deg=-110.5, gain_at_f180_db=-7.25,
                            f0_hz=250000.5)
        self.seeded = row(corner_id=self.MISSED, corner="ff",
                          phase_at_f0_deg=-129.543210987654,
                          gain_at_f180_db=-20.751234567891,
                          f0_hz=410000.25)

    @staticmethod
    def _raw_log(r: "sweep.Row") -> str:
        """One corner's raw log: the ``ROW`` line its deck echoes."""
        def opt(v):
            return "" if v is None else repr(v)
        return ("ROW "
                f"iload_a={r.iload_a:g} ceff_f={r.ceff_f:g} esr_ohm={r.esr_ohm:g} "
                f"vout_v={r.vout_v:g} dcgain_db={r.dcgain_db:g} f0_hz={opt(r.f0_hz)} "
                f"phase_at_f0_deg={opt(r.phase_at_f0_deg)} f180_hz={opt(r.f180_hz)} "
                f"gain_at_f180_db={opt(r.gain_at_f180_db)} "
                f"f0_rising_hz={opt(r.f0_rising_hz)} resurgence_db={opt(r.resurgence_db)}\n")

    def _sweep(self, tmp: Path, *, retry_lands: bool):
        """Drive ``main()`` (``--no-write --backend local``) over tt+ff at 27 C.

        ``ff_27c_3.30v`` misses the regulating branch on its first attempt, as
        the archived record's ``ff_125c_3.63v`` did; ``retry_lands`` decides
        whether its seeded retry settles. Every attempt leaves the raw log the
        real ``run_point`` would, so the scratch directory holds what a real
        partial run leaves. Returns ``(exit code, the sweep's work directory)``.
        """
        seen = {}

        def fake_run_point(pvt, pdk, iloads, ceffs, esrs, ac_dec, workdir, logdir,
                           dc_seed=""):
            seen["workdir"] = workdir
            suffix = "_dcseed" if dc_seed else ""
            if pvt.corner_id == self.PLAIN:
                logged, kept, err = [self.plain], [self.plain], None
            elif dc_seed and retry_lands:
                logged, kept, err = [self.seeded], [self.seeded], None
            else:
                # the first attempt, or a retry that missed again: logged, void
                logged, kept, err = [self.rejected], [], self.MISS
            (logdir / f"{pvt.corner_id}{suffix}.log").write_text(
                "".join(self._raw_log(r) for r in logged))
            return pvt, kept, err

        pdk = Pdk(path=tmp / "root" / "gf180mcuD", variant="gf180mcuD", source="test")
        argv = ["sweep.py", "--corners", "tt", "ff", "--temps", "27", "--supply-tol", "0",
                "--loads-ma", "50", "--caps-uf", "1", "--esrs", "0.05",
                "--no-write", "--backend", "local", "-j", "1"]
        with unittest.mock.patch.object(sweep.sys, "argv", argv), \
                unittest.mock.patch.object(sweep, "REPO_ROOT", tmp), \
                unittest.mock.patch.object(sweep, "find_pdk", lambda: pdk), \
                unittest.mock.patch.object(sweep.deck, "require_fresh_netlists", lambda: ""), \
                unittest.mock.patch.object(sweep.shutil, "which", lambda _: "/usr/bin/ngspice"), \
                unittest.mock.patch.object(sweep, "git_provenance",
                                           lambda _: {"dirty": False, "short": "abc1234"}), \
                unittest.mock.patch.object(sweep, "print_provenance_banner",
                                           lambda *a, **k: None), \
                unittest.mock.patch.object(sweep, "run_point", fake_run_point), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            code = sweep.main()
        return code, seen["workdir"]

    def _exposed(self, workdir: Path) -> list[dict]:
        path = workdir / sweep.ACCEPTED_ROWS_FILENAME
        self.assertTrue(path.is_file(), f"{path.name} was not written")
        with path.open() as fh:
            return json.load(fh)

    def test_a_partial_run_exposes_its_accepted_corners_before_the_failure_exit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            code, workdir = self._sweep(Path(tmpdir), retry_lands=False)
            exposed = self._exposed(workdir)
            kept = sorted(p.name for p in workdir.glob("*.log"))
        self.assertEqual(code, 2)
        self.assertEqual([e["corner_id"] for e in exposed], [self.PLAIN])
        self.assertEqual((exposed[0]["pm_deg"], exposed[0]["gm_db"], exposed[0]["f0_hz"]),
                         (self.plain.pm_deg, self.plain.gm_db, self.plain.f0_hz))
        # Both attempts' raw logs are still there as evidence; neither is a
        # reference.
        self.assertEqual(kept, [f"{self.MISSED}.log", f"{self.MISSED}_dcseed.log",
                                f"{self.PLAIN}.log"])

    def test_a_successful_retry_is_exposed_under_the_real_corner_id(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            code, workdir = self._sweep(Path(tmpdir), retry_lands=True)
            by_corner = {e["corner_id"]: e for e in self._exposed(workdir)}
        self.assertEqual(code, 0)
        self.assertEqual(sorted(by_corner), sorted([self.PLAIN, self.MISSED]))
        self.assertEqual((by_corner[self.MISSED]["pm_deg"], by_corner[self.MISSED]["gm_db"]),
                         (self.seeded.pm_deg, self.seeded.gm_db))
        self.assertNotEqual(by_corner[self.MISSED]["pm_deg"], self.rejected.pm_deg)

    def test_the_exposed_values_are_full_precision_not_record_format(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / sweep.ACCEPTED_ROWS_FILENAME
            sweep.write_accepted_rows(path, [self.plain, row(f0_hz=None, phase_at_f0_deg=None)])
            with path.open() as fh:
                exposed = json.load(fh)
        pm, gm, f0 = exposed[0]["pm_deg"], exposed[0]["gm_db"], exposed[0]["f0_hz"]
        # Exactly the Row's own values -- not the matrix CSV's two-decimal /
        # six-significant-digit spellings of them.
        self.assertEqual((pm, gm, f0), (self.plain.pm_deg, self.plain.gm_db, self.plain.f0_hz))
        self.assertNotEqual(pm, float(sweep.pm_str(self.plain)))
        self.assertNotEqual(gm, float(sweep.gm_str(self.plain)))
        self.assertNotEqual(f0, float(f"{self.plain.f0_hz:.6g}"))
        # An absent crossover stays absent; an absent -180 deg crossing stays
        # an infinite gain margin, which is a value and not a missing one.
        self.assertEqual((exposed[1]["f0_hz"], exposed[1]["pm_deg"], exposed[1]["gm_db"]),
                         (None, None, math.inf))


class TestKltRequestShape(unittest.TestCase):
    """The ``klt sim`` request the batch grid submits (issue #615).

    Two defects made a batch grid unable to produce a record that claims the
    PDK pin, and these are the offline guards against their return:

    * the request did not set ``options.stage_model_inputs``, so a fleet worker
      simulated whatever open_pdks revision its image carried;
    * it submitted all 63 PVT units as one job, which klt rates above the
      fleet's 3600 s whole-job ceiling -- and a job that reaches that ceiling
      reports EVERY unit of itself ``batch_job_timeout``.

    Everything here builds request dictionaries. No simulator, no ``klt``
    client, no network, no PDK install.
    """

    #: One (I_load, C_eff, ESR) configuration; the request shape does not
    #: depend on which, so any point of the DR-0001 matrix will do.
    CFG = (1e-3, 1.0e-6, 0.05)

    def _request(self, axes: dict, dc_seed: str = "") -> dict:
        """The request ``klt_run.py`` would submit for one configuration."""
        return sweep.klt_run.job(
            "test", self.CFG, sweep.LDO_NETLIST, int(sweep.AC_DEC),
            sweep.F_START, sweep.F_STOP, axes, dc_seed=dc_seed,
        ).request()

    def _grid_axes(self) -> dict:
        """The axes ``run_grid_klt`` builds for the full ratified matrix."""
        corners = sweep.resolve_corners(list(sweep.PROCESS_CORNERS))
        supplies = sweep.supply_points(sweep.NOMINAL_SUPPLY_V, sweep.SUPPLY_TOL)
        grid = sweep.build_grid(corners, list(sweep.TEMPS_C), list(supplies))
        return sweep.klt_axes((c.name for c in corners), sweep.TEMPS_C,
                              sorted({p.vdd for p in grid}))

    @staticmethod
    def _units(req: dict) -> int:
        """The unit count klt derives from the request's own corner axes."""
        corners = req["corners"]
        supplies = corners["params"][sweep.klt_run.SUPPLY_PARAM]
        return len(corners["process"]) * len(supplies) * len(corners["temperature_c"])

    def test_the_grid_request_stages_the_submitters_model_files(self):
        req = self._request(self._grid_axes())
        self.assertIs(req["options"]["stage_model_inputs"], True)

    def test_the_grid_request_is_the_63_unit_ratified_matrix(self):
        # The split below is sized against this count, so a change to the
        # matrix must be read together with KLT_MAX_UNITS_PER_JOB.
        self.assertEqual(63, self._units(self._request(self._grid_axes())))

    def test_the_grid_request_is_split_into_jobs_the_fleet_can_finish(self):
        batch = self._request(self._grid_axes())["batch"]
        self.assertEqual(sweep.KLT_MAX_UNITS_PER_JOB, batch["max_units_per_job"])
        # Once a request is split, these two stop being optional: shards the
        # fleet's instance cap refuses come back `lost_shard` and are not
        # retried, and `capacity_wait_s` is the request-level form of the
        # `--wait-for-capacity 600` the dispatch hosts require.
        self.assertEqual(sweep.KLT_MAX_CONCURRENT_JOBS, batch["max_concurrent_jobs"])
        self.assertEqual(sweep.KLT_CAPACITY_WAIT_S, batch["capacity_wait_s"])

    def test_the_split_keeps_every_job_under_the_whole_job_ceiling(self):
        """klt's own bound, read off the request rather than restated as literals.

        ``timeout_s`` is set by ``klt_run.job()``, not by ``sweep.py``, so a
        bump there raises the per-job bound with nothing in ``sweep.py``
        changing. And klt *honors* an explicit cap whose bound exceeds the
        ceiling (klayout-tools#4982: the bound is a serial upper bound, so it
        only warns) -- the fleet then kills the job for real and reports every
        unit of it ``batch_job_timeout``. Nothing else fails loudly, so this is
        the assertion that has to, and it reads both sides from the built
        request to do it.
        """
        req = self._request(self._grid_axes())
        timeout_s = req["options"]["timeout_s"]
        units = req["batch"]["max_units_per_job"]
        bound = timeout_s * units + sweep.KLT_JOB_OVERHEAD_S
        self.assertLessEqual(
            bound, sweep.KLT_JOB_CEILING_S,
            f"a fleet job of {units} units at timeout_s={timeout_s} is bounded at "
            f"{bound}s, past the {sweep.KLT_JOB_CEILING_S}s whole-job ceiling: the fleet "
            f"would kill such a job and report EVERY unit of it batch_job_timeout, the "
            f"finished ones included. Lower KLT_MAX_UNITS_PER_JOB to "
            f"{(sweep.KLT_JOB_CEILING_S - sweep.KLT_JOB_OVERHEAD_S) // timeout_s}, or "
            f"lower timeout_s in klt_run.job()",
        )

    def test_the_cap_is_the_largest_klts_own_auto_sizing_would_pick(self):
        """N is derived, not chosen: it is `job_ceiling_check: "split"`'s formula.

        Asserted as `==` rather than `<=` so that lowering `timeout_s` without
        revisiting the cap shows up as a test to update (the grid would then be
        split into more, smaller jobs than it needs -- 1512 fleet jobs is
        already the capacity problem issue #465 is parked on).
        """
        req = self._request(self._grid_axes())
        largest = ((sweep.KLT_JOB_CEILING_S - sweep.KLT_JOB_OVERHEAD_S)
                   // req["options"]["timeout_s"])
        self.assertEqual(largest, req["batch"]["max_units_per_job"])

    def test_the_dc_seed_retry_request_stages_its_models_too(self):
        """The retry mints rows for the same record, so it must claim the same pin."""
        one = self._request(sweep.klt_axes(("tt",), (27.0,), (3.3,), split=False),
                            dc_seed="* seed\n")
        self.assertIs(one["options"]["stage_model_inputs"], True)

    def test_the_single_point_retry_request_has_nothing_to_split(self):
        one = self._request(sweep.klt_axes(("tt",), (27.0,), (3.3,), split=False))
        self.assertEqual(1, self._units(one))
        # One unit is one job: a unit cap and a concurrency bound would both be
        # noise, but a capacity refusal can still happen to any submit.
        self.assertEqual({"capacity_wait_s": sweep.KLT_CAPACITY_WAIT_S}, one["batch"])


class TestRunGridKltWiring(unittest.TestCase):
    """``run_grid_klt`` actually submits the staged, split, pinned request.

    ``TestKltRequestShape`` above tests the request ``klt_axes`` builds, and
    ``sim/tests/test_pdk_pin.py`` the pin helper; this tests that the sweep
    uses them, which is the regression that would otherwise pass unnoticed.

    Two things are stubbed, and both must stay stubbed for this to be the
    offline test it claims to be: ``klt_run.run_configs`` (so nothing is
    submitted anywhere) and ``klt_run.klt_version`` (which ``run_grid_klt``
    calls for the record's provenance, and which shells out to ``klt
    --version`` -- absent on a CI runner, and present on a dispatch host, so
    leaving it live passes locally and fails in CI).
    """

    def _capture(self, tmp: Path) -> dict:
        seen: dict = {}

        def fake_run_configs(configs, dut, ac_dec, f_start, f_stop, axes, workdir,
                             outdir, backend, in_flight, dc_seed="", log=print):
            seen["axes"] = axes
            seen["backend"] = backend
            seen["configs"] = list(configs)
            # Read at submit time: the pin must already be in place by now.
            seen["pdk_root"] = os.environ.get("PDK_ROOT")
            return {}, [], set()

        corners = sweep.resolve_corners(["tt"])
        grid = sweep.build_grid(corners, [27.0], [3.3])
        args = unittest.mock.Mock(temps=[27.0], ac_dec=int(sweep.AC_DEC), in_flight=1)
        pdk = Pdk(path=tmp / "root" / "gf180mcuD", variant="gf180mcuD", source="test")
        logdir = tmp / "logs"
        logdir.mkdir()  # main() makes these; run_grid_klt only writes into them
        with unittest.mock.patch.dict(os.environ, {"PDK_ROOT": "/stale/root"}), \
                unittest.mock.patch.object(sweep.klt_run, "run_configs", fake_run_configs), \
                unittest.mock.patch.object(sweep.klt_run, "klt_version",
                                           lambda: "klt (stubbed)"), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            # The grid comes back empty, so every corner is reported as a
            # failure; only what was submitted is under test here.
            sweep.run_grid_klt(grid, corners, args, pdk, [1e-3], [1.0e-6], [0.05],
                               logdir, tmp / "work", "batch")
        seen["expected_pdk_root"] = str(pdk.path.parent)
        return seen

    def test_the_submitted_request_is_staged_split_and_pdk_pinned(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            seen = self._capture(Path(tmpdir))
        self.assertIs(seen["axes"]["stage_model_inputs"], True)
        self.assertEqual(sweep.KLT_MAX_UNITS_PER_JOB,
                         seen["axes"]["batch"]["max_units_per_job"])
        self.assertEqual(seen["expected_pdk_root"], seen["pdk_root"])


class TestKltReportJoin(unittest.TestCase):
    """A report row must be findable by the grid id that asked for it (#780).

    The grid point and the klt report row each constructed the corner id they
    join on, and the two spellings disagreed for fractional temperatures
    (``27.123456`` on the report side vs the grid's six-significant-digit
    ``27.1235``) and for signed zero (``0`` vs ``-0``): the sweep then reported
    ``expected 1 rows, parsed 0`` for a measurement the report contained. This
    is the issue's reproduction, end to end through the same three calls
    ``run_grid_klt`` makes: ``collect_values`` -> ``corner_log`` ->
    ``rows_from_log``. No PDK, no fleet job.
    """

    CFG = (1e-3, 1.0e-6, 0.05)

    def _report(self, temp_c: float) -> dict:
        """A synthetic ok tt report row at 3.30 V via the supply param axis."""
        return {"corners": [{
            "process": "tt", "temperature_c": temp_c, "status": "ok",
            "params": {sweep.klt_run.SUPPLY_PARAM: 3.3},
            "passes": [{"name": "inj_v", "status": "ok"},
                       {"name": "inj_i", "status": "ok"}],
            "measurements": [
                {"name": "vout_v", "value": 1.8},
                {"name": "dcgain_db", "value": 90.0},
                {"name": "f0_hz", "value": 1.0e5},
                {"name": "phase_at_f0_deg", "value": -120.0},
                {"name": "f180_hz", "value": 2.0e6},
                {"name": "gain_at_f180_db", "value": 25.0},
                {"name": "f0_rising_hz", "value": None},
                {"name": "resurgence_db", "value": -3.0},
            ],
            "diagnostics": [{"code": "measurement", "message":
                             "tian_metric_unavailable: measurement "
                             "'f0_rising_hz': no rising crossing in band"}],
        }]}

    def _rows_for(self, temp_c: float):
        values, problems = sweep.klt_run.collect_values(self._report(temp_c))
        self.assertEqual(problems, [])
        pvt = sweep.build_grid(sweep.resolve_corners(["tt"]), [temp_c], [3.3])[0]
        text = sweep.klt_run.corner_log(pvt.corner_id, [self.CFG], {self.CFG: values})
        return pvt, sweep.rows_from_log(pvt, text, 1, Path(f"{pvt.corner_id}.log"))

    def test_a_fractional_temperature_row_survives_the_lookup(self):
        pvt, (rows, err) = self._rows_for(27.123456)
        self.assertIsNone(err)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].corner_id, pvt.corner_id)
        self.assertAlmostEqual(rows[0].vout_v, 1.8)

    def test_a_signed_zero_temperature_row_survives_the_lookup(self):
        pvt, (rows, err) = self._rows_for(-0.0)
        self.assertIsNone(err)
        self.assertEqual(len(rows), 1)
        self.assertEqual(pvt.corner_id, "tt_0c_3.30v")
        self.assertAlmostEqual(rows[0].vout_v, 1.8)


class TestRenderRecordSmoke(unittest.TestCase):
    """`render_record` renders a whole record from fabricated inputs (#658).

    This driver mints its published evidence through `render_record`, and no
    test called it: a wrong key or a bad template splice in it raised only
    after the entire PVT grid had run, at record-write time -- the most
    expensive possible place to discover that, and invisible to a green
    `unittest` run before it. These smoke tests render fabricated matrices
    and check the measured analysis, the order of environment bullets and
    the no-klt / klt-local / klt-batch variants. Deliberately
    no golden file -- the record prose evolves (the #609 Champion ruling
    accepted exactly such a change), so pinning the full text would only
    make this test churn on every wording edit.

    Stubbed, and why: `ngspice_version` shells out to the host's ngspice and
    `ngspice_binary_sha256` hashes that binary. This module's contract is
    no-ngspice (see the stubbing note on `TestRunGridKltWiring` for the same
    reasoning about `klt`); a smoke render must not depend on what is (or is
    not) installed. Since the #999 split the renderers resolve those two
    probes in `record.py`'s globals, so the stubs patch `sweep.record` --
    patching `sweep` itself would no longer reach the code under test.
    `socket.gethostname()` is left live -- it is a plain stdlib call with no
    external dependency.
    """

    RECORD_ID = "unittest-000000-smoke"
    COMMAND_BULLET = "- Command: `./sim/loop-stability/testbench/run.sh`"
    PDK_BULLET = "- PDK: gf180mcuD @ open_pdks `unittest`"

    def _render(self, klt_info=None, *, rows=None) -> str:
        if rows is None:
            rows = [row(), row(iload_a=2e-3, phase_at_f0_deg=-100.0)]
        args = SimpleNamespace(ac_dec=int(sweep.AC_DEC), author="unittest",
                               subset_reason="", supersedes=None)
        pdk = SimpleNamespace(
            variant="gf180mcuD", version="unittest",
            provenance=lambda: {
                "path": "",
                "variant": "gf180mcuD",
                "open_pdks_version": "unittest",
                "discovered_via": "",
            })
        with \
                unittest.mock.patch.object(sweep.record, "ngspice_version",
                                           lambda: "ngspice-46 (stubbed)"), \
                unittest.mock.patch.object(sweep.record, "ngspice_binary_sha256",
                                           lambda: "0" * 64):
            return sweep.record.render_record(
                record_id=self.RECORD_ID, rows=rows,
                worst=sweep.worst_of(rows), failing=[r for r in rows if not r.passes],
                multi_cross=[], resurging=[], grid=sorted({r.corner_id for r in rows}),
                iloads=sorted({r.iload_a for r in rows}), ceffs=sorted({r.ceff_f for r in rows}),
                esrs=sorted({r.esr_ohm for r in rows}), pdk=pdk, dirty=False, args=args,
                curve_log=sweep.REPO_ROOT / "sim" / "loop-stability" / "testbench" / "sweep.py",
                prov={"commit": "abc1234", "short": "abc1234",
                      "branch": "unittest", "dirty": False},
                klt_info=klt_info)

    def test_all_pass_subset_reports_only_measured_margins(self):
        md = self._render()
        self.assertIn("2/2 points pass, 0 fail", md)
        analysis = md.split("## Structure of the result")[1].split("## Environment")[0]
        self.assertNotIn("1 mOhm", analysis)
        self.assertNotIn("heaviest-load column", analysis)
        self.assertNotIn("healthiest", analysis)
        for label, pm in [("1mA", "60.00"), ("2mA", "80.00"),
                          ("1uF", "60.00"), ("0.05 ohm", "60.00")]:
            self.assertIn(f"| {label} | {pm} | 1e+05 | `tt_27c_3.30v` |", analysis)
        self.assertIn("1mA / 1uF / 0.05 ohm", analysis)
        self.assertIn("**PASS** (1/1 corners pass)", analysis)

    def test_only_the_light_load_point_fails(self):
        rows = [row(iload_a=iload, ceff_f=ceff, esr_ohm=esr)
                for iload in (2e-3, 1e-3) for ceff in (1e-6, 0.33e-6)
                for esr in (0.1, 0.02)]
        rows[-1].phase_at_f0_deg = -150.0  # 30 deg at the three minima
        md = self._render(rows=rows)
        self.assertIn("7/8 points pass, 1 fail", md)
        analysis = md.split("## Structure of the result")[1].split("## Environment")[0]
        self.assertNotIn("first measurement", analysis)
        self.assertNotIn("heaviest-load column", analysis)
        self.assertIn("1mA / 0.33uF / 0.02 ohm", analysis)
        self.assertIn("**FAIL** (0/1 corners pass)", analysis)
        self.assertIn("30.00 deg at `tt_27c_3.30v`", analysis)
        self.assertIn("| 2mA | 60.00 |", analysis)

    def test_light_load_gain_margin_failure_at_a_different_corner_from_worst_pm(self):
        analysis = sweep.record.render_analysis([
            row(),  # Lower PM (60 deg), passing GM.
            row(corner="ss", corner_id="ss_27c_3.30v", phase_at_f0_deg=-100.0,
                f180_hz=2e6, gain_at_f180_db=-8.0),
        ])
        self.assertIn("**FAIL** (1/2 corners pass)", analysis)
        self.assertIn("60.00 deg at `tt_27c_3.30v`", analysis)

    def test_configuration_table_reports_each_margin_at_its_own_corner(self):
        md = self._render(rows=[
            row(),
            row(corner="ss", corner_id="ss_27c_3.30v", phase_at_f0_deg=-100.0,
                f180_hz=2e6, gain_at_f180_db=-8.0),
        ])
        self.assertIn(
            "| I_load | C_eff | ESR | worst PM (deg) | worst PM at PVT corner | "
            "worst GM (dB) | worst GM at PVT corner | result |\n"
            "|---|---|---|---|---|---|---|---|\n"
            "| 1mA | 1uF | 0.05 ohm | 60.00 | `tt_27c_3.30v` | 8.00 | "
            "`ss_27c_3.30v` | **FAIL** |",
            md)

    def test_per_corner_table_reports_each_margin_at_its_own_configuration(self):
        md = self._render(rows=[
            row(),
            row(iload_a=2e-3, phase_at_f0_deg=-100.0,
                f180_hz=2e6, gain_at_f180_db=-8.0),
        ])
        self.assertIn(
            "| corner-id | worst PM (deg) | worst PM at (I_load / C_eff / ESR) | "
            "f_crossover at worst PM (Hz) | worst GM (dB) | "
            "worst GM at (I_load / C_eff / ESR) | result |\n"
            "|---|---|---|---|---|---|---|\n"
            "| `tt_27c_3.30v` | 60.00 | 1mA / 1uF / 0.05 ohm | 1e+05 | 8.00 | "
            "2mA / 1uF / 0.05 ohm | **FAIL** |",
            md)

    def test_gain_only_failures_are_counted_against_the_gain_margin_bar_alone(self):
        md = self._render(rows=[
            row(),
            row(corner="ss", corner_id="ss_27c_3.30v", phase_at_f0_deg=-100.0,
                f180_hz=2e6, gain_at_f180_db=-8.0),
        ])
        self.assertIn(
            "0/2 points miss the >= 45 deg phase-margin bar and 1/2 miss the "
            ">= 10 dB gain-margin bar", md)
        self.assertIn(
            "1/2 points have no -180 deg crossing in 0.01 Hz - 1 GHz and so "
            "report an infinite gain margin", md)
        self.assertNotIn("**Both** of DR-0001's bars are broken", md)

    def test_all_pass_reports_zero_failures_against_each_margin(self):
        md = self._render()
        self.assertIn(
            "0/2 points miss the >= 45 deg phase-margin bar and 0/2 miss the "
            ">= 10 dB gain-margin bar", md)

    def test_a_point_missing_both_bars_is_counted_against_each(self):
        md = self._render(rows=[
            row(phase_at_f0_deg=-150.0, f180_hz=2e6, gain_at_f180_db=-5.0),
        ])
        self.assertIn("0/1 points pass, 1 fail", md)
        self.assertIn(
            "1/1 points miss the >= 45 deg phase-margin bar and 1/1 miss the "
            ">= 10 dB gain-margin bar", md)

    def test_no_klt_renders_the_environment_block_in_order(self):
        md = self._render()
        self.assertIn("## Environment", md)
        self.assertIn(self.COMMAND_BULLET, md)
        self.assertIn(self.PDK_BULLET, md)
        # Presence AND order: Environment header, then the provenance bullets
        # it introduces. Index comparisons, not byte comparison.
        self.assertLess(md.index("## Environment"),
                        md.index(self.PDK_BULLET))
        self.assertLess(md.index(self.PDK_BULLET),
                        md.index(self.COMMAND_BULLET))
        self.assertNotIn("- Backend:", md,
                         "a no-klt record must not claim a klt backend")

    def test_klt_local_renders_the_backend_bullet(self):
        md = self._render(klt_info={"backend": "local", "requests": 3,
                                    "klt": "klt (stubbed)"})
        self.assertIn("## Environment", md)
        self.assertIn("- Backend: `klt sim`", md)
        self.assertIn("--backend local", md)
        self.assertLess(md.index("## Environment"), md.index("- Backend:"))

    def test_klt_batch_renders_the_backend_bullet(self):
        md = self._render(klt_info={"backend": "batch", "requests": 3,
                                    "klt": "klt (stubbed)",
                                    "pdk_root": "/pinned/root",
                                    "units_per_job": 4})
        self.assertIn("## Environment", md)
        self.assertIn("- Backend: `klt sim`", md)
        self.assertIn("--backend batch", md)
        self.assertLess(md.index("## Environment"), md.index("- Backend:"))

    def test_environment_block_carries_the_dr0025_binning_line(self):
        # DR-0025, Consequences: "New records carry a model-binning line in
        # their Environment section." Presence, not wording -- the #609
        # refactor dropped this bullet from every loop-stability record while
        # the suite stayed green, because nothing asserted it (#648 review).
        md = self._render()
        self.assertIn("- Model binning:", md)
        self.assertIn(sweep.MODEL_BINNING_OPTION, md)


if __name__ == "__main__":
    unittest.main()


class TestRunConfigsResume(unittest.TestCase):
    """``klt_run.run_configs`` stages persistently and resumes (#465).

    The batch path stages its request under ``workdir`` (never a tempdir),
    submits with klt's ``--resume``, and skips a configuration whose report
    is already collected with a matching staged identity (request, deck body
    and DUT bytes, issue #796) -- so re-invoking the sweep with
    ``--resume-record`` continues a partial grid instead of repeating hours
    of fleet work.
    """

    CFGS = [(1e-3, 1.0e-6, 0.05)]

    @staticmethod
    def _report(vout=1.8):
        return {"corners": [{
            "process": "tt", "temperature_c": 27, "params": {"vsup": 3.3},
            "measurements": [{"name": "vout_v", "value": vout}],
            "status": "ok", "passes": [], "diagnostics": [],
        }]}

    @staticmethod
    def _load_klt_run():
        from harness.loader import load_script
        return load_script(
            "loop_stability_klt_run",
            SIM_DIR / "loop-stability" / "testbench" / "klt_run.py")

    def _run(self, tmp: Path, *, ac_dec=400, axes=None, dut_text="* dut\n"):
        """One run_configs call over the single config, kb.run faked."""
        klt_run = self._load_klt_run()
        calls = []

        def fake_run(req, outdir, backend=None, log=print, resume=False):
            calls.append({"req": req, "outdir": outdir,
                          "backend": backend, "resume": resume})
            return self._report()

        dut = tmp / "dut.spice"
        dut.write_text(dut_text)
        axes = axes or {"process": ("tt",), "temps": (27.0,), "supplies": (3.3,),
                        "stage_model_inputs": True, "batch": {"capacity_wait_s": 600}}
        with unittest.mock.patch.object(klt_run.kb, "run", fake_run), \
                contextlib.redirect_stdout(io.StringIO()):
            results, problems, bad = klt_run.run_configs(
                self.CFGS, dut, ac_dec, "10k", "10MEG", axes,
                tmp / "work", tmp / "logs", "batch", 2)
        return results, problems, bad, calls, klt_run

    def test_a_fresh_batch_run_resumes_and_persists_its_staging(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            results, problems, bad, calls, _ = self._run(tmp)
            self.assertEqual(1, len(calls))
            self.assertTrue(calls[0]["resume"])
            self.assertEqual("batch", calls[0]["backend"])
            self.assertTrue(calls[0]["req"].is_file())
            self.assertTrue(str(calls[0]["req"]).startswith(str(tmp / "work")))
            # the collected report, the request that produced it and the
            # identity marker vouching for both land next to each other, so
            # a resume can match the staged identity (issue #796)
            vals_dir = tmp / "logs" / "klt-reports"
            self.assertTrue((vals_dir / "il0.001_ce1e-06_es0.05.json").is_file())
            self.assertTrue((vals_dir / "il0.001_ce1e-06_es0.05.request.json").is_file())
        self.assertEqual({"tt_27c_3.30v": {"vout_v": 1.8}}, results[self.CFGS[0]])

    def test_a_collected_config_with_a_matching_request_is_not_resubmitted(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._run(tmp)
            results, problems, bad, calls, _ = self._run(tmp)
            self.assertEqual([], calls)
        self.assertEqual({"tt_27c_3.30v": {"vout_v": 1.8}}, results[self.CFGS[0]])

    def test_a_saved_report_from_a_different_request_is_rerun(self):
        """A report collected under other grid flags is not this run's
        result; the mismatched identity must send it back through klt."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._run(tmp, ac_dec=400)
            results, problems, bad, calls, _ = self._run(tmp, ac_dec=200)
            self.assertEqual(1, len(calls))
        self.assertEqual({"tt_27c_3.30v": {"vout_v": 1.8}}, results[self.CFGS[0]])

    def test_a_saved_report_from_a_dut_only_change_is_rerun(self):
        """The request JSON names the deck file only, so a DUT edit leaves
        it byte-identical; the resume guard must still refuse the old report
        (issue #796)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._run(tmp, dut_text="* dut r100\n")
            results, problems, bad, calls, _ = self._run(tmp, dut_text="* dut r200\n")
            self.assertEqual(1, len(calls))
        self.assertEqual({"tt_27c_3.30v": {"vout_v": 1.8}}, results[self.CFGS[0]])

    def test_a_saved_report_from_a_deck_only_change_is_rerun(self):
        """Same grid flags and DUT, a different circuit body (here: a
        different DESIGN_PARAMS header): only the staged identity can see it
        (issue #796)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            klt_run = self._load_klt_run()
            self._run(tmp)
            with unittest.mock.patch.object(klt_run.kb, "DESIGN_PARAMS",
                                            ".param patched=1"):
                results, problems, bad, calls, _ = self._run(tmp)
            self.assertEqual(1, len(calls))
        self.assertEqual({"tt_27c_3.30v": {"vout_v": 1.8}}, results[self.CFGS[0]])

    def test_a_saved_report_with_no_identity_sidecar_is_rerun(self):
        """A ``klt-reports/`` dir whose report has no ``.identity.json``
        beside it -- how pre-#796 code left every report dir, or a run
        interrupted before the marker was published -- is re-run, not read:
        missing identity evidence is a miss (issue #796)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._run(tmp)
            (tmp / "logs" / "klt-reports"
             / "il0.001_ce1e-06_es0.05.identity.json").unlink()
            results, problems, bad, calls, _ = self._run(tmp)
            self.assertEqual(1, len(calls))
        self.assertEqual({"tt_27c_3.30v": {"vout_v": 1.8}}, results[self.CFGS[0]])

    def test_the_identity_sidecar_is_written_after_the_report_it_vouches_for(self):
        """Torn-write ordering (PR #745 review 3): the sidecars that
        establish identity may only exist once the report beside it is
        fully written -- marker-first would let a crash between the two
        writes pair a NEW marker with an OLD report from a different
        circuit, which the resume guard would then trust."""
        from pathlib import Path as _Path
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = _Path(tmpdir)
            calls = []
            real_wt, real_wb = _Path.write_text, _Path.write_bytes

            def fake_wt(self, *a, **k):
                calls.append(("payload", self.name))
                return real_wt(self, *a, **k)

            def fake_wb(self, *a, **k):
                calls.append(("marker", self.name))
                return real_wb(self, *a, **k)

            with unittest.mock.patch.object(_Path, "write_text", fake_wt), \
                    unittest.mock.patch.object(_Path, "write_bytes", fake_wb):
                self._run(tmp)
        payload = [i for i, (kind, name) in enumerate(calls)
                   if kind == "payload" and name.endswith("es0.05.json")]
        markers = [i for i, (kind, name) in enumerate(calls)
                   if kind == "marker" and "es0.05.request.json" in name]
        markers += [i for i, (kind, name) in enumerate(calls)
                    if kind == "payload" and "es0.05.identity.json" in name]
        self.assertEqual(1, len(payload))
        self.assertEqual(2, len(markers))
        for m in markers:
            self.assertLess(payload[0], m)
