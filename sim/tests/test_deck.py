#!/usr/bin/env python3
"""Unit tests for ``sim/harness/deck.py``: deck composition, template
rendering, and the netlist-freshness preflight. No PDK and no ngspice
required; the PDK is ``test_harness.fake_pdk``.

    python3 -m unittest sim/tests/test_deck.py -v
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from harness import corners, deck, report, runner, testbench  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_harness import fake_pdk  # noqa: E402

class DeckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "tb").mkdir()
        (root / "tb" / "x.spice").write_text("v1 out 0 dc {vdd_val}\n")
        (root / "tb" / "tb.json").write_text(
            json.dumps(
                {
                    "name": "x",
                    "netlist": "x.spice",
                    "measure": {"vout": "v(out)", "iq": "-i(v1)"},
                    "params": {"cload": "1p"},
                    "options": ["reltol=1e-5"],
                }
            )
        )
        self.tb = testbench.load(root / "tb")
        self.pdk = fake_pdk(root / "gf180mcuD")
        self.point = corners.build_grid(corners.resolve_corners(["ss"]), (125,), [3.63])[0]
        self.deck = runner.compose_deck(self.tb, self.pdk, self.point)

    def test_deck_sets_the_pvt_point(self):
        self.assertIn(".param vdd_val=3.63", self.deck)
        self.assertIn(".param vdd_nom=3.3", self.deck)
        self.assertIn(".temp 125", self.deck)

    def test_deck_includes_design_switches_before_model_sections(self):
        design_at = self.deck.index("design.ngspice")
        lib_at = self.deck.index("sm141064.ngspice")
        self.assertLess(design_at, lib_at)

    def test_deck_selects_every_section_of_the_corner(self):
        for section in self.point.corner.sections:
            self.assertIn(f'sm141064.ngspice" {section}', self.deck)

    def test_deck_carries_manifest_params_and_options(self):
        self.assertIn(".param cload=1p", self.deck)
        self.assertIn(".options reltol=1e-5", self.deck)

    def test_deck_pins_model_bin_selection(self):
        """#214 / DR-0025: bin selection must not be a host property.

        gf180mcu bins on the per-finger width; the pass device (`W=2800u
        nf=40`) resolves to a declared bin only when ngspice divides W by NF,
        which is `wnflag`, which is off by default. Without the card in the
        deck the setting comes from whichever host's `~/.spiceinit` is in
        play -- and a host that does not have it cannot run any deck in this
        repo that instantiates the pass device at all.
        """
        self.assertIn(".options wnflag=1", self.deck)

    def test_model_bin_pin_precedes_every_design_include(self):
        """The card has to be parsed before the devices it governs."""
        self.assertLess(
            self.deck.index(".options wnflag=1"), self.deck.index("x.spice")
        )

    def test_model_bin_pin_is_the_first_options_card(self):
        """Earliest-wins: the pin has to precede every manifest `.options`.

        ngspice keeps the FIRST card for a duplicate `.options` key and
        silently discards later ones (measured on ngspice-46 -- pinned by
        `sim/tests/test_ngspice_options_precedence.py`). Emitting the
        harness pin first is therefore what makes it authoritative, not a
        cosmetic choice: this ordering is load-bearing.
        """
        pin_at = self.deck.index(f".options {runner.MODEL_BINNING_OPTION}")
        for option in self.tb.options:
            self.assertLess(pin_at, self.deck.index(f".options {option}"))

    def test_manifest_cannot_silently_redefine_the_model_bin_pin(self):
        """A manifest `wnflag=` card is rejected, not silently ignored.

        Because ngspice keeps the first card, a manifest `.options wnflag=0`
        placed after the harness pin would have no effect at all and print no
        warning -- the "silently wrong" outcome DR-0025 exists to remove. The
        harness fails loud at deck composition instead.
        """
        for bad in ("wnflag=0", "WNFLAG = 0", "wnflag=1"):
            with self.subTest(option=bad):
                tb = dataclasses.replace(self.tb, options=(bad, "reltol=1e-5"))
                with self.assertRaises(ValueError) as ctx:
                    runner.compose_deck(tb, self.pdk, self.point)
                self.assertIn("wnflag", str(ctx.exception))
                self.assertIn(".spiceinit", str(ctx.exception))

    def test_deck_emits_one_measurement_vector_per_measure_entry(self):
        self.assertIn("let m_vout = v(out)", self.deck)
        self.assertIn("let m_iq = -i(v1)", self.deck)
        self.assertIn("print m_vout", self.deck)
        self.assertTrue(self.deck.rstrip().endswith(".end"))

    def test_deck_omits_nodeset_when_manifest_has_none(self):
        self.assertNotIn(".nodeset", self.deck)


class DeckNodesetTests(unittest.TestCase):
    """#40: ``.nodeset`` bias hints for a closed-loop DUT's initial guess."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "tb").mkdir()
        (root / "tb" / "x.spice").write_text("v1 out 0 dc {vdd_val}\n")
        (root / "tb" / "tb.json").write_text(
            json.dumps(
                {
                    "name": "x",
                    "netlist": "x.spice",
                    "measure": {"vout": "v(out)"},
                    "nodeset": {"vout": "1.8", "loop": "0.7"},
                }
            )
        )
        tb = testbench.load(root / "tb")
        pdk = fake_pdk(root / "gf180mcuD")
        point = corners.build_grid(corners.resolve_corners(["tt"]), (27,), [3.3])[0]
        self.deck = runner.compose_deck(tb, pdk, point)

    def test_deck_renders_one_nodeset_directive_with_every_hint(self):
        self.assertIn(".nodeset v(vout)=1.8 v(loop)=0.7", self.deck)

    def test_nodeset_precedes_the_design_includes(self):
        nodeset_at = self.deck.index(".nodeset")
        fragment_at = self.deck.index("x.spice")
        self.assertLess(nodeset_at, fragment_at)


class DeckIncludeTests(unittest.TestCase):
    """`dut_netlist` (#12) + `includes` (#35) in one deck.

    The manifest here names both: a DUT (the cell under test) and a
    supporting design cell it instantiates. Both must reach the deck as
    harness-owned ``.include`` lines ahead of the stimulus fragment, and both
    must be frozen into the record's single netlist snapshot.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "design").mkdir()
        self.cell = (root / "design" / "cell.spice").resolve()
        self.cell.write_text(".subckt cell a b\nr1 a b 1k\n.ends\n")
        self.dut = (root / "dut.spice").resolve()
        self.dut.write_text(".subckt dut_sub a b\nXc a b cell\n.ends\n")
        (root / "tb").mkdir()
        (root / "tb" / "stim.spice").write_text(
            "Vin vin 0 dc {vdd_val}\nXdut vin out dut_sub\n"
        )
        (root / "tb" / "tb.json").write_text(
            json.dumps(
                {
                    "name": "x",
                    "netlist": "stim.spice",
                    "includes": ["../design/cell.spice"],
                    "dut_netlist": str(self.dut),
                    "measure": {"vout": "v(out)"},
                }
            )
        )
        self.root = root
        self.tb = testbench.load(root / "tb")
        self.pdk = fake_pdk(root / "gf180mcuD")
        self.point = corners.build_grid(corners.resolve_corners(["tt"]), (27,), [3.3])[0]

    def test_dut_and_design_cell_are_both_included_before_the_fragment(self):
        deck = runner.compose_deck(self.tb, self.pdk, self.point)
        self.assertIn(f'.include "{self.dut}"', deck)
        self.assertIn(f'.include "{self.cell}"', deck)
        frag_at = deck.index("stim.spice")
        self.assertLess(deck.index(str(self.dut)), frag_at)
        self.assertLess(deck.index(str(self.cell)), frag_at)
        # DUT first, then the supporting design cells, in include order.
        self.assertLess(deck.index(str(self.dut)), deck.index(str(self.cell)))

    def test_snapshot_freezes_the_dut_the_design_cell_and_the_fragment(self):
        experiment_dir = self.root / "tb"  # stands in for sim/<slug>/
        path = report.write_netlist_snapshot(self.tb, experiment_dir, "20260731-000000-abc1234")
        text = path.read_text()
        self.assertIn(".subckt dut_sub", text)     # the DUT
        self.assertIn("r1 a b 1k", text)           # the design cell
        self.assertIn("Xdut vin out dut_sub", text)  # the testbench fragment
        self.assertLess(text.index(".subckt dut_sub"), text.index("r1 a b 1k"))
        self.assertLess(text.index("r1 a b 1k"), text.index("Xdut vin out dut_sub"))
        self.assertIn("DUT netlist", text)
        self.assertIn("included design cell", text)
        self.assertIn(self.tb.dut_netlist_sha256, text)
        self.assertIn(self.tb.netlist_sha256, text)

    def _fragment_chunk(self, text):
        marker = "* testbench fragment   :"
        rule = "* " + "=" * 70 + "\n"
        start = text.index(marker)
        body_at = text.index(rule, start) + len(rule)
        return text[start:body_at], text[body_at:]

    def _check_snapshot_hashes(self, stim):
        import hashlib
        (self.root / "tb" / "stim.spice").write_text(stim)
        tb = testbench.load(self.root / "tb")
        path = report.write_netlist_snapshot(tb, self.root / "tb", "20260731-000001-abc1234")
        header, body = self._fragment_chunk(path.read_text())
        self.assertIn(f"* sha256 (committed)   : {tb.netlist_sha256}", header)
        rendered = re.search(r"\* sha256 \(rendered\)    : (\w+)", header).group(1)
        self.assertEqual(rendered, hashlib.sha256(body.encode()).hexdigest())
        self.assertNotIn("verbatim", path.read_text())
        return tb.netlist_sha256, rendered

    def test_snapshot_rendered_sha_matches_body_with_sink_token(self):
        committed, rendered = self._check_snapshot_hashes(
            "Vin vin 0 dc {vdd_val}\n@BLOAD@\nXdut vin out dut_sub\n"
        )
        self.assertNotEqual(committed, rendered)

    def test_snapshot_rendered_sha_equals_committed_without_token(self):
        committed, rendered = self._check_snapshot_hashes(
            "Vin vin 0 dc {vdd_val}\nXdut vin out dut_sub\n"
        )
        self.assertEqual(committed, rendered)


class TokenGuardTests(unittest.TestCase):
    """#827: every simulator boundary rejects a surviving @TOKEN@."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_compose_deck_rejects_unrendered_fragment(self):
        (self.root / "tb").mkdir()
        (self.root / "tb" / "stim.spice").write_text("Bload out 0 @BLOAD@\n")
        (self.root / "tb" / "tb.json").write_text(
            json.dumps({"name": "x", "netlist": "stim.spice", "measure": {"v": "v(out)"}})
        )
        tb = testbench.load(self.root / "tb")
        pdk = fake_pdk(self.root / "gf180mcuD")
        point = corners.build_grid(corners.resolve_corners(["tt"]), (27,), [3.3])[0]
        raw = tb.netlist.read_text()
        with unittest.mock.patch.object(testbench.Testbench, "fragment_text", return_value=raw):
            with self.assertRaises(SystemExit) as cm:
                runner.compose_deck(tb, pdk, point)
        self.assertIn("BLOAD", str(cm.exception))

    def test_run_ngspice_deck_rejects_before_spawning(self):
        deck_path = self.root / "d.spice"
        deck_path.write_text("Bload out 0 @BLOAD@\n.end\n")
        with unittest.mock.patch("subprocess.run") as run:
            with self.assertRaises(SystemExit):
                runner.run_ngspice_deck(deck_path, self.root / "d.log", self.root)
        run.assert_not_called()

    def test_print_curve_log_rejects_before_writing_or_spawning(self):
        from harness import loop_margin
        deck_path = self.root / "c.spice"
        with unittest.mock.patch("subprocess.run") as run:
            with self.assertRaises(SystemExit):
                loop_margin.print_curve_log("Bload out 0 @BLOAD@\n", "h", self.root / "c.log", deck_path)
        run.assert_not_called()
        self.assertFalse(deck_path.exists())

    def test_bare_at_syntax_passes_print_curve_log(self):
        from harness import loop_margin
        proc = unittest.mock.Mock(returncode=0, stdout="", stderr="")
        with unittest.mock.patch("subprocess.run", return_value=proc):
            loop_margin.print_curve_log("alter @Vinj[acmag] = 1\n", "h", self.root / "c.log",
                                        self.root / "c.spice")
        self.assertTrue((self.root / "c.spice").exists())


class DeckTemplateTests(unittest.TestCase):
    """`harness.deck` -- the one @TOKEN@ renderer and its guard (issue #592)."""

    def test_every_token_is_substituted(self):
        text = "Vin VIN 0 DC @VIN_V@\n.temp @TEMP_C@\n"
        self.assertEqual(
            deck.render(text, {"VIN_V": "2.97", "TEMP_C": "-40"}),
            "Vin VIN 0 DC 2.97\n.temp -40\n",
        )

    def test_a_token_with_no_substitution_is_fatal(self):
        """The guard this module exists for.

        Eight hand-rolled copies had drifted to three strengths; the two
        narrowest (`@[A-Z_]+@`, `@[A-Z]+@`) would have let `@X1@` -- and in
        one case `@A_B@` -- through to ngspice as literal deck text. One
        pattern, at the strictest strength, catches both.
        """
        with self.assertRaises(SystemExit) as ctx:
            deck.render("Rload @A_B@ @X1@ @ESR@\n", {"ESR": "0.1"})
        self.assertIn("['A_B', 'X1']", str(ctx.exception))
        self.assertNotIn("ESR", str(ctx.exception))

    def test_the_failure_names_the_template_it_came_from(self):
        with self.assertRaisesRegex(SystemExit, "hand-over template has unsub"):
            deck.render("@NOPE@", {}, source="hand-over template")

    def test_it_raises_rather_than_asserts(self):
        """`assert` vanishes under `python -O`; a silently unguarded deck is
        exactly the evidence defect this guard is for."""
        src = Path(deck.__file__).read_text()
        self.assertNotIn("assert ", src)

    def test_a_bare_at_sign_survives(self):
        # ngspice's own syntax: `alter @Vinj[acmag] = 1` is not an @TOKEN@.
        text = "      alter @Vinj[acmag] = 1\n      alter @Iinj[acmag] = 0\n"
        self.assertEqual(deck.render(text, {}), text)
        self.assertEqual(deck.require_substituted(text), text)

    def test_substitution_is_single_pass(self):
        """A substituted *value* is emitted verbatim, never re-scanned --
        so a value cannot smuggle in a token the guard already cleared."""
        self.assertEqual(deck.render("@A@", {"A": "@B@", "B": "x"}), "@B@")

    def test_require_substituted_guards_text_the_driver_assembled(self):
        self.assertEqual(deck.require_substituted("* done\n"), "* done\n")
        with self.assertRaisesRegex(SystemExit, r"\['K'\]"):
            deck.require_substituted("Xi@K@ VOUT 0\n")

    def test_render_file_reads_the_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmpl = Path(tmp) / "tb.spice.in"
            tmpl.write_text(".temp @TEMP_C@\n")
            self.assertEqual(deck.render_file(tmpl, {"TEMP_C": "125"}), ".temp 125\n")

    def test_standalone_decks_preserve_their_title_and_active_statements(self):
        # Captured from 6a4f17ba at TT, 27 C, 3.3 V. Keep the title separate
        # because ngspice always consumes the first physical line as the title.
        baselines = {
            "loop-stability/testbench/tb_loop_stability.spice.in": (
                "* loop-stability -- Tian dual-injection loop-gain testbench for ldo_core (issue #10)",
                "d58c45b6d870b00101f931f2a0dbe223cb80836672354c01d3acf9b0ae22f8dc",
            ),
            "op-point-sanity/testbench/tb_op_point_sanity.spice.in": (
                "* op-point-sanity -- DC operating-point sanity testbench for ldo_core (issue #8)",
                "6a2ba69eebecbac18e9da86cb128be0ac4c5703f87d4ba7974e8043e41a9222d",
            ),
            "soft-start/testbench/tb_soft_start.spice.in": (
                "* soft-start -- controlled output ramp at enable, for ldo_core with",
                "c43cfa75c453fd8b11daee0ad5c73ce4a5174460bf389a6638127ee4f8ba1d81",
            ),
            "soft-start/testbench/tb_ss_ramp_ab.spice.in": (
                "* soft-start -- the ideal-ramp A/B named by design/softstart_injection_compensation.md",
                "e26e39784d6e92dbbec2c3f6c5582da55e8d0ce2bb81e30c7e580935ea187bc5",
            ),
            "soft-start-loop-gain/testbench/tb_ss_handover.spice.in": (
                "* soft-start-loop-gain -- the DC hand-over transfer of the FB-injection",
                "3c37eacd09a735b52bb0b50208a005f65b5d3e92b3d572d1a6384e2c55429a5b",
            ),
            "soft-start-loop-gain/testbench/tb_ss_loop_gain.spice.in": (
                "* soft-start-loop-gain -- Tian dual-injection loop-gain testbench for the LDO",
                "a012641cc1b76d024ff983cfbc6cabcda92fbbadfca8331210197757fff3e139",
            ),
        }
        pdk = SimpleNamespace(design_include="/pdk/design.ngspice", model_lib="/pdk/sm141064.ngspice")
        subs = {
            **deck.pvt_subs(pdk, corners.CORNERS["tt"], 27, 3.3, "/dut/ldo_core.spice"),
            "EN_V": "3.3", "COUT": "1u", "ESR_OHM": "0.1", "RLOAD_OHM": "36",
            "DC_SEED": ".nodeset v(VOUT)=1.8\n.nodeset v(XDUT.FB)=1.2",
            "AC_DEC": "400", "F_START": "1", "F_STOP": "1G", "ILOAD_LIST": "0 0.05",
            "CEFF_LIST": "1e-6", "ESR_LIST": "0.1", "ILOAD": "0.05", "RLOAD": "36",
            "PHASE": "ramp", "VARIANT": "device", "SSR_SOURCE": "Vssr SSRPIN 0 DC 0.05",
            "SSR_ALTER": "alter Vssr = $ss", "SSR_LIST": "0.05 1.15",
            "ARM": "internal", "SSR_DRIVE": "* internal SSR", "CORNER_ID": "tt_27c_3.30v",
            "CORNER_NAME": "tt",
        }
        for path, (original_title, original_hash) in baselines.items():
            with self.subTest(path=path):
                template = SIM_DIR / path
                self.assertEqual(template.read_text().splitlines().count("@MODEL_PREAMBLE@"), 1)
                rendered = deck.render_file(template, subs)
                self.assertFalse(deck.tokens(rendered))
                title, *body = rendered.splitlines()
                self.assertEqual(title, original_title)
                active = [line for line in body if line.strip() and not line.lstrip().startswith("*")]
                self.assertEqual(active.count(".options wnflag=1"), 1)
                self.assertEqual(active[active.index(".options wnflag=1") + 1],
                                 '.include "/dut/ldo_core.spice"')
                statements = "\n".join(active) + "\n"
                self.assertEqual(hashlib.sha256(statements.encode()).hexdigest(), original_hash)

    def test_pvt_subs_is_the_block_every_template_shares(self):
        class FakePdk:
            design_include = "/pdk/design.ngspice"
            model_lib = "/pdk/sm141064.ngspice"

        subs = deck.pvt_subs(FakePdk(), corners.CORNERS["ss"], -40.0, 2.97,
                             "design/netlist/ldo_core.spice")
        self.assertEqual(subs, {
            "DESIGN_INCLUDE": "/pdk/design.ngspice",
            "MODEL_LIB": "/pdk/sm141064.ngspice",
            "LDO_NETLIST": "design/netlist/ldo_core.spice",
            "MOS_CORNER": "ss", "RES_CORNER": "res_ss", "BJT_CORNER": "bjt_ss",
            "DIODE_CORNER": "diode_ss", "MOSCAP_CORNER": "moscap_ss",
            "MIMCAP_CORNER": "mimcap_ss",
            "TEMP_C": "-40", "VIN_V": "2.97",
        })
        # Section order is corners.Corner.sections' order, not alphabetical:
        # mixing the six up would silently simulate the wrong corner.
        self.assertEqual(
            tuple(subs[k] for k in ("MOS_CORNER", "RES_CORNER", "BJT_CORNER",
                                    "DIODE_CORNER", "MOSCAP_CORNER", "MIMCAP_CORNER")),
            corners.CORNERS["ss"].sections,
        )


class NetlistFreshnessPreflightTests(unittest.TestCase):
    """`deck.require_fresh_netlists` -- one preflight for four drivers (#592)."""

    def _run(self, returncode, stdout="", stderr=""):
        proc = unittest.mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)
        with unittest.mock.patch("subprocess.run", return_value=proc) as run:
            return deck.require_fresh_netlists(), run

    def test_current_netlists_pass_silently(self):
        result, run = self._run(0)
        self.assertIsNone(result)
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(argv[1].endswith("design/netlist.py"))
        self.assertEqual(argv[2], "--check")

    def test_a_stale_netlist_returns_the_whole_diagnostic(self):
        result, _ = self._run(1, stdout="error_amp.spice differs\n", stderr="erc\n")
        self.assertIn("design/netlist.py --check failed", result)
        self.assertIn("error_amp.spice differs", result)
        self.assertIn("erc", result)

    def test_the_message_is_not_scoped_to_one_cell(self):
        """`design/netlist.py --check` verifies every `design/*.sch` cell, so
        naming `ldo_core` alone reported a stale sub-cell under the wrong
        file (the drift this consolidation fixes)."""
        result, _ = self._run(1, stdout="error_amp.spice differs\n")
        self.assertIn("design/netlist/*.spice", result)
        self.assertIn("design/*.sch", result)
        self.assertNotIn("design/ldo_core.sch", result)


if __name__ == "__main__":
    unittest.main()
