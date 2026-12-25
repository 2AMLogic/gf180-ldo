#!/usr/bin/env python3
"""Unit tests for sim/harness/load_sink.py (#637). No PDK, ngspice or klt required.

python3 -m unittest sim/tests/test_load_sink.py -v
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from harness import load_sink  # noqa: E402
from harness import testbench  # noqa: E402

#: The cards the ten decks carried by hand before #637, verbatim.
UNGATED = "Bload VOUT NLOAD I = 'v(ilc) * 0.5 * (1 + tanh((v(vout) - 0.2) / 0.05))'"
GATED = (
    "Bload VOUT NLOAD I = 'v(ilc) * 0.5 * (1 + tanh((v(vout) - 0.2) / 0.05)) "
    "* 0.5 * (1 + tanh((v(vin) - 2.0) / 0.05))'"
)
FULL = "Bload_full VOUT_FULL NLOAD_FULL I = 'v(ilc) * 0.5 * (1 + tanh((v(vout_full) - 0.2) / 0.05))'"

#: slug -> token its deck must use (the only gated bench is the 50 mA PSRR one, #478).
BENCH_TOKENS = {
    "dropout-vs-load": "BLOAD",
    "line-regulation": "BLOAD",
    "load-regulation": "BLOAD",
    "load-transient": "BLOAD",
    "psrr-vs-freq": "BLOAD",
    "vref-transfer": "BLOAD",
    "vref-transfer-50ma": "BLOAD",
    "psrr-vs-freq-50ma": "BLOAD_VIN_GATED",
    "quiescent-current": "BLOAD_FULL",
}


class LoadSinkCard(unittest.TestCase):
    def test_cards_match_the_pre_637_hand_copies(self):
        self.assertEqual(load_sink.TOKENS["BLOAD"], UNGATED)
        self.assertEqual(load_sink.TOKENS["BLOAD_VIN_GATED"], GATED)
        self.assertEqual(load_sink.TOKENS["BLOAD_FULL"], FULL)

    def test_render_fills_token_and_passes_plain_text_through(self):
        self.assertEqual(load_sink.render("a\n@BLOAD@\nb\n"), f"a\n{UNGATED}\nb\n")
        self.assertEqual(
            load_sink.render("alter @vinj[acmag] = 1\n"), "alter @vinj[acmag] = 1\n"
        )

    def test_unknown_token_is_refused(self):
        with self.assertRaises(SystemExit):
            load_sink.render("@BLOAD_TYPO@\n")


class DecksUseTheOneDefinition(unittest.TestCase):
    def test_no_deck_hand_types_a_bload_card(self):
        decks = list(SIM_DIR.glob("*/testbench/*.spice"))
        self.assertTrue(decks)
        for deck in decks:
            self.assertFalse(re.search(r"(?m)^Bload", deck.read_text()), deck)

    def test_each_bench_renders_its_expected_card(self):
        for slug, token in BENCH_TOKENS.items():
            tb = testbench.load(SIM_DIR / slug / "testbench")
            lines = tb.fragment_text().splitlines()
            self.assertIn(load_sink.TOKENS[token], lines, slug)
            self.assertEqual(sum(1 for ln in lines if ln.startswith("Bload")), 1, slug)

    def test_quiescent_klt_body_renders_the_full_card(self):
        text = (SIM_DIR / "quiescent-current/testbench/klt_body.spice").read_text()
        self.assertIn(FULL, load_sink.render(text).splitlines())

    def test_only_the_50ma_psrr_bench_is_supply_gated(self):
        gated = [
            s
            for s in BENCH_TOKENS
            if any(
                ln.startswith("Bload") and "v(vin)" in ln
                for ln in testbench.load(SIM_DIR / s / "testbench")
                .fragment_text()
                .splitlines()
            )
        ]
        self.assertEqual(gated, ["psrr-vs-freq-50ma"])


class TestComplianceLimitedLoadSinks(unittest.TestCase):
    """#46: every deck that replaced its ideal current sink with a
    compliance-limited behavioural sink must also *check* that the sink
    actually delivered the commanded current.

    The compliance bound is what deletes the unphysical sub-ground DC root
    (see sim/harness/README.md, "Compliance-limited load sinks"). It is only
    sound while the bound never engages on a real operating point -- and the
    only thing that turns "it never engages" from an assumption into evidence
    is a per-corner check on the delivered current. These assertions exist so
    a future edit cannot quietly drop that check and leave the records
    asserting an unverified property.
    """

    SIM = SIM_DIR

    # A behavioural current source (B-element) whose expression contains the
    # tanh() compliance factor -- i.e. the sink documented in
    # sim/harness/README.md, "Compliance-limited load sinks".
    COMPLIANCE_SINK = re.compile(r"(?mi)^B\w+\s+.*\bI\s*=.*tanh\(")

    def _decks_with_compliance_sinks(self):
        for manifest in sorted(self.SIM.glob("*/testbench/tb.json")):
            tb = json.loads(manifest.read_text())
            # The sink card is a rendered hole in the deck (#637), not typed text.
            text = load_sink.render((manifest.parent / tb["netlist"]).read_text())
            if self.COMPLIANCE_SINK.search(text):
                yield manifest, tb, text

    def test_at_least_the_five_known_decks_use_a_compliance_limited_sink(self):
        slugs = {m.parents[1].name for m, _, _ in self._decks_with_compliance_sinks()}
        self.assertLessEqual(
            {
                "load-regulation",
                "line-regulation",
                "load-transient",
                "psrr-vs-freq",
                "quiescent-current",
            },
            slugs,
        )

    def test_every_compliance_sink_deck_measures_the_delivered_current(self):
        for manifest, tb, _ in self._decks_with_compliance_sinks():
            with self.subTest(manifest.parents[1].name):
                measured = {
                    name
                    for name, expr in tb.get("measure", {}).items()
                    if "vlmeas" in expr.lower() or "iload_plateau" in expr.lower()
                }
                self.assertTrue(
                    measured,
                    "no measure reads the ammeter in series with the compliance-limited sink",
                )

    def test_every_compliance_sink_deck_checks_the_delivered_current(self):
        for manifest, tb, _ in self._decks_with_compliance_sinks():
            with self.subTest(manifest.parents[1].name):
                measure = tb.get("measure", {})
                checked = {
                    name
                    for name in tb.get("checks", {})
                    if "vlmeas" in measure.get(name, "").lower()
                    or "iload_plateau" in measure.get(name, "").lower()
                }
                self.assertTrue(
                    checked,
                    "the delivered load current is measured but never checked -- the "
                    "record would assert the sink stayed ideal without evidence",
                )

    def test_no_compliance_sink_deck_still_carries_an_ideal_sink(self):
        for manifest, _, text in self._decks_with_compliance_sinks():
            with self.subTest(manifest.parents[1].name):
                stray = [
                    line
                    for line in text.splitlines()
                    if line[:1].upper() == "I" and not line.startswith("*")
                ]
                self.assertEqual([], stray, "an ideal current-source load survived the fix")

    def test_dropout_vs_load_keeps_its_nodeset_hint(self):
        """#40's single-instance .op deck is deliberately NOT converted."""
        tb = json.loads((self.SIM / "dropout-vs-load" / "testbench" / "tb.json").read_text())
        self.assertIn("nodeset", tb)
        self.assertIn("vout", {k.lower() for k in tb["nodeset"]})


if __name__ == "__main__":
    unittest.main()
