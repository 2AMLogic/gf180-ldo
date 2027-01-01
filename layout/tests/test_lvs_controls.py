#!/usr/bin/env python3
"""Unit tests for layout/lvs_controls.py: the LVS negative controls.

    python3 -m unittest discover -s layout/tests -v

Issue #837 moved the controls out of ``layout/drclvs.py`` into the sibling
``layout/lvs_controls.py``; issue #950 moved their suites here out of
``test_drclvs.py``, which keeps the ``--cell`` registry, the record-writing
guard and the stage-switch suites. These tests still reach every moved
symbol through ``drclvs.<name>``, which is the surface the split promised to
keep; ``test_drclvs_modules.py`` holds the structure that makes it a split
rather than a copy.

No PDK, klayout, or xschem required: a control is a pure transformation of
netlist text, and these tests run it on the committed netlists and on the
LVS-form fixture below -- a registered control that cannot corrupt its own
cell's netlist must be a hard error, never a silently skipped stage.
"""

from __future__ import annotations

import dataclasses
import re
import sys
import unittest
from pathlib import Path

LAYOUT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAYOUT_DIR))

import drclvs  # noqa: E402


def committed_netlist(spec: drclvs.CellSpec) -> str:
    return (spec.netlist_dir / f"{spec.cell}.spice").read_text()


class ControlRegistryTests(unittest.TestCase):
    """The LVS evidence contract, as a check rather than a convention.

    `layout/README.md` is explicit that an LVS ``MATCH`` is not evidence
    unless a known-wrong netlist demonstrably fails. Before PR #283's
    ``--cell`` registry grew a second cell, both negative controls were
    module-global and keyed off the netlist's first MOS (``M*``) element
    line -- so the first all-passive cell registered would have had **two
    controls that could not fire**, and a run that reported a clean
    ``MATCH`` on the strength of two stages that did nothing.

    These tests hold the fix: controls are per-``CellSpec``, every cell must
    register one of each required kind, and a control that cannot corrupt
    the netlist it is pointed at raises rather than being skipped.
    """

    def test_every_registered_cell_carries_both_kinds_of_control(self):
        for key, spec in drclvs.CELLS.items():
            with self.subTest(cell=key):
                drclvs.require_control_pair(spec)
                self.assertEqual(
                    sorted(c.tag for c in spec.controls),
                    sorted(drclvs.REQUIRED_CONTROL_TAGS),
                )

    def test_a_missing_control_kind_is_rejected(self):
        spec = dataclasses.replace(
            drclvs.TESTCELL_SPEC, controls=drclvs.MOS_CONTROLS[:1]
        )
        with self.assertRaises(drclvs.StageError) as caught:
            drclvs.require_control_pair(spec)
        self.assertIn("parameter", str(caught.exception))

    def test_a_duplicated_control_kind_is_rejected(self):
        spec = dataclasses.replace(
            drclvs.TESTCELL_SPEC,
            controls=drclvs.MOS_CONTROLS + drclvs.MOS_CONTROLS[:1],
        )
        with self.assertRaises(drclvs.StageError) as caught:
            drclvs.require_control_pair(spec)
        self.assertIn("duplicated", str(caught.exception))

    def test_each_cells_own_controls_apply_to_its_own_netlist(self):
        for key, spec in drclvs.CELLS.items():
            with self.subTest(cell=key):
                text = committed_netlist(spec)
                drclvs.check_controls_apply(spec, text)
                for control in spec.controls:
                    self.assertNotEqual(
                        drclvs.apply_control(spec, control, text), text
                    )

    def test_mos_controls_do_not_silently_pass_on_an_all_passive_cell(self):
        """The gap this issue closes: `M*`-keyed mutations on a resistor cell.

        Both MOS controls key off the netlist's first ``M*`` element line. A
        resistor-only netlist has none, so without this check the two stages
        would have had nothing to mutate.
        """
        passive = committed_netlist(drclvs.DIVIDER_SPEC)
        mis_registered = dataclasses.replace(
            drclvs.DIVIDER_SPEC, controls=drclvs.MOS_CONTROLS
        )
        with self.assertRaises(drclvs.ControlNotApplicable) as caught:
            drclvs.check_controls_apply(mis_registered, passive)
        message = str(caught.exception)
        self.assertIn("divider", message)
        self.assertIn("does not apply", message)
        self.assertIn("M*", message)

    def test_passive_controls_do_not_silently_pass_on_a_mos_cell(self):
        """And the converse, so the check is not one-directional."""
        mos = committed_netlist(drclvs.TESTCELL_SPEC)
        mis_registered = dataclasses.replace(
            drclvs.TESTCELL_SPEC, controls=drclvs.PASSIVE_CONTROLS
        )
        with self.assertRaises(drclvs.ControlNotApplicable) as caught:
            drclvs.check_controls_apply(mis_registered, mos)
        self.assertIn("R*", str(caught.exception))

    def test_a_control_that_mutates_nothing_is_a_hard_error(self):
        """A no-op 'corruption' compares MATCH and would prove nothing."""
        inert = (
            drclvs.Control(
                tag="topology",
                mutate=lambda text: text,
                what="nothing at all",
                implication="the control never fired",
            ),
            drclvs.MOS_CONTROLS[1],
        )
        spec = dataclasses.replace(drclvs.TESTCELL_SPEC, controls=inert)
        with self.assertRaises(drclvs.ControlNotApplicable) as caught:
            drclvs.check_controls_apply(spec, committed_netlist(spec))
        self.assertIn("identical to the original", str(caught.exception))

    def test_control_not_applicable_is_a_stage_error(self):
        """So `main()` turns it into a nonzero exit, not an unhandled crash."""
        self.assertTrue(issubclass(drclvs.ControlNotApplicable, drclvs.StageError))


class PassiveControlTests(unittest.TestCase):
    """What the all-passive mutation pair actually does to a netlist."""

    def setUp(self):
        self.text = committed_netlist(drclvs.DIVIDER_SPEC)

    def test_topology_control_shorts_two_adjacent_taps(self):
        mutated = drclvs.control_short_adjacent_taps(self.text)
        first = next(
            line for line in mutated.splitlines() if line.startswith("Rb1 ")
        )
        tokens = first.split()
        self.assertEqual(tokens[1], tokens[2], "the unit must be shorted out")
        # One internal net has disappeared -- a change no relabelling undoes.
        def nets(text):
            return {
                token
                for line in text.splitlines()
                if line[:1] == "R"
                for token in line.split()[1:4]
            }
        self.assertEqual(len(nets(self.text)) - len(nets(mutated)), 1)

    def test_topology_control_leaves_the_pin_list_alone(self):
        """Renaming a *port* would be a weaker, different corruption."""
        mutated = drclvs.control_short_adjacent_taps(self.text)
        for line in self.text.splitlines():
            if line.startswith(".subckt") or line.startswith("*.PININFO"):
                self.assertIn(line, mutated)

    def test_parameter_control_doubles_one_unit_width_and_nothing_else(self):
        mutated = drclvs.control_unit_width(self.text)
        widths = re.findall(r"\bW=(\S+)", mutated)
        self.assertEqual(widths.count("4u"), 1)
        self.assertEqual(widths.count("2u"), len(widths) - 1)
        # Topologically untouched: that is what isolates the parameter compare.
        def topology(text):
            return [
                line.split()[:4] for line in text.splitlines() if line[:1] == "R"
            ]
        self.assertEqual(topology(mutated), topology(self.text))

    def test_parameter_control_does_not_reach_for_the_resistance_value(self):
        """`R` is disabled in the deck's BResistor, so scaling it never fires."""
        mutated = drclvs.control_unit_width(self.text)
        self.assertNotIn("R=", mutated)

    def test_parameter_control_doubles_every_significant_digit(self):
        """Six-significant-digit formatting would round away the corruption."""
        mutated = drclvs.control_unit_width(
            "R1 A B VSS ppolyf_u_1k l=10u W=1.2345678u m=1\n"
        )
        self.assertIn("W=2.4691356u", mutated)

    def test_parameter_control_accepts_a_trailing_dot_width(self):
        """`2.u` is a number spelling the shared grammar already accepts."""
        mutated = drclvs.control_unit_width(
            "R1 A B VSS ppolyf_u_1k l=10u W=2.u m=1\n"
        )
        self.assertIn("W=4u", mutated)


# One FET and one of each passive, in the LVS form stage 2 produces -- the
# MIM cap carries the device class the deck's extraction registers
# (rule_decks/mimcap_extraction.lvs), which lvs_form.py maps the exported
# symbol-name token to, and each passive carries its family's own geometry
# spelling (`l=`/`w=` for the resistor, the PDK's `c_length=`/`c_width=`
# for the capacitor): the same device lines as the committed
# layout/passives/netlist/drclvs_passives.spice.
NETLIST = """\
.subckt cell D G S VSS RP RM CT CB
M1 D G S VSS nfet_03v3 L=0.28u W=6u nf=2 m=1
R1 RM RP VSS ppolyf_u_1k l=10u w=1u m=1
C1 CT CB cap_mim_2f0fF c_length=20u c_width=20u m=1
.ends
"""


class ControlParameterTests(unittest.TestCase):
    """control_parameter() must work on any cell's first MOS line.

    Regression test for the gap #313 closes: it used to substitute the literal
    token `W=2u` -> `W=4u` and raise StageError otherwise, so it worked on the
    one-transistor bring-up cell and died on every other cell.
    """

    def test_doubles_an_integer_width(self):
        out = drclvs.control_parameter(NETLIST)
        self.assertIn("M1 D G S VSS nfet_03v3 L=0.28u W=12u nf=2 m=1", out)

    def test_still_doubles_the_original_testcell_width(self):
        out = drclvs.control_parameter(
            "M1 D G S VSS nfet_03v3 L=0.28u W=2u nf=1 m=1\n"
        )
        self.assertIn("W=4u", out)

    def test_doubles_a_fractional_width_without_float_noise(self):
        out = drclvs.control_parameter(
            "M1 D G S VSS nfet_03v3 L=0.28u W=0.22u nf=1 m=1\n"
        )
        self.assertIn("W=0.44u", out)

    def test_carries_the_unit_suffix_through(self):
        out = drclvs.control_parameter(
            "MB1 D G S VSS nfet_03v3 L=6u W=360U nf=6 m=1\n"
        )
        self.assertIn("W=720U", out)

    def test_leaves_every_other_parameter_alone(self):
        out = drclvs.control_parameter(NETLIST)
        self.assertIn("L=0.28u", out)
        self.assertIn("nf=2", out)
        # and the passives are untouched by the MOS control
        self.assertIn("R1 RM RP VSS ppolyf_u_1k l=10u w=1u m=1", out)

    def test_a_mos_line_with_no_width_is_still_a_loud_error(self):
        with self.assertRaises(drclvs.StageError):
            drclvs.control_parameter("M1 D G S VSS nfet_03v3 L=0.28u nf=1 m=1\n")

    def test_a_netlist_with_no_mos_line_is_still_a_loud_error(self):
        with self.assertRaises(drclvs.StageError):
            drclvs.control_parameter("R1 A B VSS ppolyf_u_1k l=10u w=1u m=1\n")


class ControlSetTests(unittest.TestCase):
    """The control set is a property of the netlist, not a fixed list."""

    def test_a_fet_only_netlist_gets_exactly_the_two_mos_controls(self):
        controls = drclvs.build_controls(
            "M1 D G S VSS nfet_03v3 L=0.28u W=2u nf=1 m=1\n"
        )
        self.assertEqual(sorted(controls), ["parameter", "topology"])

    def test_a_passive_bearing_netlist_gets_one_control_per_element_class(self):
        controls = drclvs.build_controls(NETLIST)
        self.assertEqual(
            sorted(controls),
            ["parameter", "passive-c", "passive-r", "topology"],
        )

    def test_the_resistor_control_doubles_only_the_resistor_length(self):
        mutate = drclvs.build_controls(NETLIST)["passive-r"].mutate
        out = mutate(NETLIST)
        self.assertIn("R1 RM RP VSS ppolyf_u_1k l=20u w=1u m=1", out)
        # the capacitor and the FET are untouched
        self.assertIn("C1 CT CB cap_mim_2f0fF c_length=20u c_width=20u m=1", out)
        self.assertIn("M1 D G S VSS nfet_03v3 L=0.28u W=6u nf=2 m=1", out)

    def test_the_capacitor_control_doubles_only_the_capacitor_length(self):
        """On the ``c_length=`` card stage 2 writes for every capacitor.

        The control keys on the length token whichever spelling it wears
        (``L_TOKEN_RE``) and re-spells it as found: only the length doubles,
        the width is left alone, and the resistor's ``l=`` is not touched.
        """
        mutate = drclvs.build_controls(NETLIST)["passive-c"].mutate
        out = mutate(NETLIST)
        self.assertIn("C1 CT CB cap_mim_2f0fF c_length=40u c_width=20u m=1", out)
        self.assertNotIn("c_length=20u", out)
        self.assertNotIn("c_width=40u", out)
        self.assertIn("R1 RM RP VSS ppolyf_u_1k l=10u w=1u m=1", out)
        self.assertIn("M1 D G S VSS nfet_03v3 L=0.28u W=6u nf=2 m=1", out)

    def test_the_topology_control_still_shorts_gate_to_drain(self):
        out = drclvs.control_topology(NETLIST)
        self.assertIn("M1 D D S VSS nfet_03v3", out)

    def test_the_all_passive_divider_keeps_its_own_pair_plus_the_length_control(self):
        """The cell's registered pair is the base; the netlist adds to it.

        The divider registers PASSIVE_CONTROLS (the MOS pair cannot apply to
        it), and because its netlist carries `R` lines with a length, the
        resistor-length control is added on top -- three controls, all of
        which check_controls_apply() proves bite before any LVS runs.
        """
        spec = drclvs.DIVIDER_SPEC
        text = committed_netlist(spec)
        controls = drclvs.check_controls_apply(spec, text)
        self.assertEqual(sorted(controls), ["parameter", "passive-r", "topology"])
        self.assertIs(controls["topology"][0], drclvs.PASSIVE_CONTROLS[0])
        self.assertIs(controls["parameter"][0], drclvs.PASSIVE_CONTROLS[1])
        for control, mutated in controls.values():
            self.assertNotEqual(mutated, text)
            self.assertEqual(mutated, control.mutate(text))

    def test_check_controls_apply_returns_the_set_the_stages_run(self):
        for key, spec in drclvs.CELLS.items():
            with self.subTest(cell=key):
                text = committed_netlist(spec)
                checked = drclvs.check_controls_apply(spec, text)
                built = drclvs.build_controls(text, spec.controls)
                self.assertEqual(list(checked), list(built))
                for tag, (control, mutated) in checked.items():
                    self.assertEqual(control.tag, tag)
                    self.assertEqual(
                        mutated, drclvs.apply_control(spec, built[tag], text)
                    )

    def test_each_control_mutates_exactly_once(self):
        """The checked text is the compared text, not a second computation."""
        calls = []

        def counting(control):
            def mutate(text):
                calls.append(control.tag)
                return control.mutate(text)

            return dataclasses.replace(control, mutate=mutate)

        spec = dataclasses.replace(
            drclvs.TESTCELL_SPEC,
            controls=tuple(counting(c) for c in drclvs.MOS_CONTROLS),
        )
        drclvs.check_controls_apply(spec, committed_netlist(spec))
        self.assertEqual(calls, ["topology", "parameter"])


if __name__ == "__main__":
    unittest.main()
