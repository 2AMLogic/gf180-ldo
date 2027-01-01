#!/usr/bin/env python3
"""Unit tests for layout/drclvs.py's host-independent parts.

    python3 -m unittest discover -s layout/tests -v

No PDK, klayout, or xschem required: these tests exercise ``write_record()``'s
append-only guard, the ``--cell`` registry, the switch contracts the pinned
DRC deck reads, the netlist-dir guard, and ``check_env()``'s PDK requirements
-- not the DRC/LVS stages themselves.

Issue #950 moved the LVS negative-control suites into ``test_lvs_controls.py``
and the ``klt erc`` supply-stage suites into ``test_erc_stage.py``, both still
reaching every moved symbol through ``drclvs.<name>``. ``test_erc_stage.py``
takes its ``fake_pdk`` / ``fake_summary`` fixtures from here -- helper
functions only, never a ``TestCase``.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

LAYOUT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAYOUT_DIR))

import drclvs  # noqa: E402

sys.path.insert(0, str(LAYOUT_DIR.parent / "sim"))
from harness.pdk import Pdk  # noqa: E402
from harness.report import RecordExists  # noqa: E402


def fake_pdk(root: Path) -> Pdk:
    return Pdk(path=root, variant="gf180mcuD", source="test")


def fake_summary(record_id: str) -> dict:
    return {
        "record_id": record_id,
        "netlist_devices": 1,
        "klt_drc": {
            "status": "clean",
            "violations": 0,
            "dbu_um": 0.001,
            "rule_counts": {},
            "report": None,
            "coverage": {
                "layers_in_stream_without_rules": ["34/10"],
                "rules_skipped": [],
                "deck_scope": ["7.4 Nwell"],
            },
        },
        "pdk_drc": {
            "violations": 0,
            "rule_categories": 1,
            "deck": "gf180mcu.drc",
            "decks_selection": "all,-antenna,-density",
            "engine": "klt drc --engine klayout",
            "asserted_categories": 1,
            "report": None,
            "coverage": {
                "layers_in_stream_without_rules": [],
                "rules_skipped": [],
                "deck_scope": [],
            },
        },
        "lvs": {
            "match": True,
            "warnings": [],
            "engine": "klt lvs (klayout)",
            "report": None,
        },
        "lvs_negative_controls": {
            "topology": {"match": False, "mutation": "gate shorted to drain"},
            "parameter": {"match": False, "mutation": "device width doubled"},
        },
    }


class WriteRecordTests(unittest.TestCase):
    """write_record() must go through harness.report's append-only guard.

    Regression test for the gap #142 closes: write_record() used to write
    unconditionally via a hand-rolled mkdir/write_text, silently overwriting
    a record a concurrent --record run already spent for the same id.
    """

    def test_refuses_to_overwrite_an_existing_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            records_dir = Path(tmp) / "records"
            pdk = fake_pdk(Path(tmp) / "pdk")
            rid = "20260821-000000-abc1234"
            summary = fake_summary(rid)

            original_records_dir = drclvs.RECORDS_DIR
            drclvs.RECORDS_DIR = records_dir
            spec = drclvs.TESTCELL_SPEC
            try:
                path = drclvs.write_record(rid, summary, pdk, spec)
                self.assertEqual(path, records_dir / f"{rid}.md")
                first_text = path.read_text()
                self.assertIn(rid, first_text)

                with self.assertRaises(RecordExists):
                    drclvs.write_record(rid, summary, pdk, spec)

                # the first record must not have been clobbered
                self.assertEqual(path.read_text(), first_text)
            finally:
                drclvs.RECORDS_DIR = original_records_dir


class CheckEnvTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pdk = fake_pdk(Path(tmp.name))
        tech = self.pdk.klayout_dir
        (tech / "drc" / "rule_decks").mkdir(parents=True)
        (tech / "pymacros").mkdir()
        (tech / "lvs").mkdir()
        self.drc = tech / "drc" / "gf180mcu.drc"
        self.lvs = tech / "lvs" / "gf180mcu.lvs"
        self.drc.touch()
        self.lvs.touch()

    def check_cell(self, cell, expected_status):
        with (
            patch.object(drclvs, "find_pdk", return_value=self.pdk),
            patch.object(drclvs, "tool_path", side_effect=lambda name: f"/bin/{name}"),
            redirect_stdout(io.StringIO()) as output,
        ):
            status = drclvs.main(["--cell", cell, "--check-env"])
        self.assertEqual(status, expected_status, output.getvalue())
        return output.getvalue()

    def test_no_registered_cell_requires_the_lvs_runset(self):
        """`klt lvs` drives the curated deck, so the PDK's own runset is no
        flow input: its absence must not fail any cell's --check-env."""
        self.lvs.unlink()
        for cell in drclvs.CELLS:
            with self.subTest(cell=cell):
                self.assertNotIn("LVS deck", self.check_cell(cell, 0))

    def test_every_registered_cell_requires_the_drc_deck_driver(self):
        self.drc.unlink()
        for cell in drclvs.CELLS:
            with self.subTest(cell=cell):
                self.assertIn(
                    f"MISSING DRC deck driver: {self.drc}", self.check_cell(cell, 2)
                )


class RunPdkDrcKltTests(unittest.TestCase):
    """Stage 4 must drive the PDK's own deck through klt, with the deck's
    declared rule-category set asserted.

    The driver (`tech/drc/gf180mcu.drc`) SILENTLY IGNORES unknown ``-rd``
    switches -- it exits 0 and writes a valid report regardless -- so a stale
    ``--deck-var`` would change nothing while the code claimed an intent the
    deck never carries out (issue #784 kept the raw route's switch contract;
    these tests hold the klt route to the same one). The category-set
    assertion is what keeps a zero-category (or swapped-category) deck run a
    hard error rather than a clean pass.
    """

    STALE_SWITCHES = (
        # the pre-bump invocation's switch set: none of these exist in the
        # driver's contract, and every one of them would be silently ignored
        "feol", "beol", "conn_drc", "offgrid",
        "split_deep", "table_name", "thr",
    )

    def run_stage4(
        self,
        report: dict | None = None,
        categories: tuple[str, ...] = ("cat.a", "cat.b"),
    ):
        """Run run_pdk_drc() with the klt subprocess stubbed.

        ``--list-rule-categories`` and the deck run are both ``klt drc``
        invocations; the stub answers the listing from ``categories`` and
        writes ``report`` (default: clean, all categories declared, the
        assertion satisfied) to the run's ``-o`` path.
        """
        captured: dict = {}

        def fake_run(cmd, **kwargs):
            captured.setdefault("cmds", []).append(list(cmd))
            captured["kwargs"] = kwargs
            if "--list-rule-categories" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, "\n".join(categories) + "\n", ""
                )
            out = Path(cmd[cmd.index("-o") + 1])
            payload = report if report is not None else {
                "status": "clean",
                "violation_count": 0,
                "coverage": {"rule_categories": list(categories)},
                "coverage_assertion": {"satisfied": True},
            }
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        original = drclvs.subprocess.run
        drclvs.subprocess.run = fake_run
        try:
            with tempfile.TemporaryDirectory() as tmp:
                run_dir = Path(tmp)
                spec = drclvs.CELLS["testcell"]
                result = drclvs.run_pdk_drc(
                    fake_pdk(run_dir / "pdk"),
                    spec, run_dir / "in.gds", run_dir, run_dir / "pdk-drc.log",
                    run_dir / "out.json",
                )
        finally:
            drclvs.subprocess.run = original
        return captured, result

    @staticmethod
    def deck_vars_of(cmd: list[str]) -> dict[str, str]:
        switches = {}
        for index, arg in enumerate(cmd):
            if arg == "--deck-var":
                key, _, value = cmd[index + 1].partition("=")
                switches[key] = value
        return switches

    @staticmethod
    def deck_args_of(cmd: list[str]) -> list[tuple[str, str]]:
        """The deck a ``klt drc`` command names -- engine, deck path and
        every ``--deck-var`` -- as ``(flag, value)`` pairs in emitted order.

        A list, where ``deck_vars_of`` is a dict: a repeated flag or a
        reordered switch is a different deck configuration here.
        """
        return [
            (arg, cmd[index + 1])
            for index, arg in enumerate(cmd)
            if arg in ("--engine", "--deck-file", "--deck-var")
        ]

    def test_drives_the_pdk_deck_through_klt(self):
        captured, result = self.run_stage4()
        deck_run = captured["cmds"][-1]
        self.assertEqual(deck_run[:2], ["klt", "drc"])
        self.assertIn("--engine", deck_run)
        self.assertEqual(
            deck_run[deck_run.index("--engine") + 1], "klayout"
        )
        deck_file = deck_run[deck_run.index("--deck-file") + 1]
        self.assertTrue(deck_file.endswith("/drc/gf180mcu.drc"), deck_file)
        self.assertEqual(result["deck"], "gf180mcu.drc")

    def test_the_listing_and_the_run_name_the_same_deck_and_switches(self):
        # The category assertion compares the run against a listing of the
        # same deck under the same switches, so the two `klt drc` commands
        # must agree on the engine, the deck path and the ordered deck vars.
        captured, _ = self.run_stage4()
        listing, deck_run = captured["cmds"]
        self.assertIn("--list-rule-categories", listing)
        self.assertIn("--expect-rule-categories-file", deck_run)

        deck_args = self.deck_args_of(deck_run)
        self.assertEqual(self.deck_args_of(listing), deck_args)

        # ...and that shared configuration is the whole one: one engine, one
        # deck path, then exactly stage 4's deck vars, rendered in order.
        (engine, engine_value), (deck_file, deck_path), *switches = deck_args
        self.assertEqual((engine, engine_value), ("--engine", "klayout"))
        self.assertEqual(deck_file, "--deck-file")
        self.assertTrue(deck_path.endswith("/drc/gf180mcu.drc"), deck_path)
        expected = drclvs.native_drc_deck_vars(fake_pdk(Path("unused")))
        self.assertEqual(
            switches,
            [("--deck-var", f"{key}={value}") for key, value in expected.items()],
        )

    def test_the_run_selects_the_top_cell_and_writes_the_report(self):
        captured, result = self.run_stage4()
        deck_run = captured["cmds"][-1]
        spec = drclvs.CELLS["testcell"]
        self.assertEqual(
            deck_run[deck_run.index("--top") + 1], spec.top_cell
        )
        self.assertIn("--expect-rule-categories-file", deck_run)
        self.assertEqual(result["status"], "clean")
        self.assertEqual(result["violations"], 0)

    def test_no_stale_switch_from_the_old_deck_contract_is_emitted(self):
        captured, _ = self.run_stage4()
        for cmd in captured["cmds"]:
            deck_vars = self.deck_vars_of(cmd)
            for stale in self.STALE_SWITCHES:
                self.assertNotIn(stale, deck_vars, f"stale deck var {stale!r}")

    def test_every_emitted_deck_var_is_in_the_driver_contract(self):
        captured, _ = self.run_stage4()
        known = {
            "input", "report", "topcell", "run_mode", "verbose", "workers",
            "threads", "variant", "metal_level", "metal_top", "mim_option",
            "decks", "help",
        }
        for cmd in captured["cmds"]:
            unknown = set(self.deck_vars_of(cmd)) - known
            self.assertEqual(unknown, set(), "deck vars the driver would ignore")

    def test_decks_selection_excludes_exactly_antenna_and_density(self):
        captured, result = self.run_stage4()
        deck_run = captured["cmds"][-1]
        self.assertEqual(result["decks_selection"], "all,-antenna,-density")
        self.assertEqual(
            self.deck_vars_of(deck_run)["decks"], "all,-antenna,-density"
        )

    def test_run_mode_is_deep_and_threads_replaces_thr(self):
        captured, _ = self.run_stage4()
        deck_vars = self.deck_vars_of(captured["cmds"][-1])
        self.assertEqual(deck_vars["run_mode"], "deep")
        self.assertIn("threads", deck_vars)

    def test_variant_switches_carry_the_metal_stack(self):
        captured, _ = self.run_stage4()
        deck_vars = self.deck_vars_of(captured["cmds"][-1])
        self.assertEqual(deck_vars["metal_top"], "11K")
        self.assertEqual(deck_vars["mim_option"], "B")
        self.assertEqual(deck_vars["metal_level"], "5LM")

    def test_a_zero_category_listing_is_a_hard_error(self):
        with self.assertRaises(drclvs.StageError) as ctx:
            self.run_stage4(categories=())
        self.assertIn("ZERO rule categories", str(ctx.exception))

    def test_an_unsatisfied_category_assertion_is_a_hard_error(self):
        report = {
            "status": "coverage_unknown",
            "violation_count": 0,
            "coverage": {"rule_categories": ["cat.a"]},
            "coverage_assertion": {"satisfied": False},
        }
        with self.assertRaises(drclvs.StageError) as ctx:
            self.run_stage4(report=report)
        self.assertIn("assertion", str(ctx.exception))

    def test_the_coverage_triple_is_carried_for_the_record(self):
        _, result = self.run_stage4()
        self.assertEqual(
            sorted(result["coverage"]),
            [
                "deck_scope",
                "layers_in_stream_without_rules",
                "rules_skipped",
            ],
        )

    def test_the_result_contract_is_exactly_the_fields_the_driver_reads(self):
        _, result = self.run_stage4()
        self.assertEqual(
            sorted(result),
            [
                "asserted_categories",
                "coverage",
                "deck",
                "decks_selection",
                "engine",
                "report",
                "rule_categories",
                "status",
                "violations",
            ],
        )

    def test_both_category_counts_are_carried_from_their_own_sources(self):
        report = {
            "status": "clean",
            "violation_count": 0,
            "coverage": {"rule_categories": ["cat.a"]},
            "coverage_assertion": {"satisfied": True},
        }
        _, result = self.run_stage4(report=report, categories=("cat.a", "cat.b"))
        self.assertEqual(result["rule_categories"], 1)
        self.assertEqual(result["asserted_categories"], 2)


class CellRegistryTests(unittest.TestCase):
    """The --cell registry this issue's generalization introduces."""

    def test_testcell_is_the_default_and_is_registered(self):
        self.assertIn("testcell", drclvs.CELLS)
        self.assertIs(drclvs.CELLS["testcell"], drclvs.TESTCELL_SPEC)
        self.assertEqual(drclvs.TESTCELL_SPEC.key, "testcell")

    def test_the_passive_vehicle_is_registered(self):
        self.assertIn("passives", drclvs.CELLS)
        self.assertIs(drclvs.CELLS["passives"], drclvs.PASSIVES_SPEC)

    def test_cell_spec_paths_exist_in_the_repo(self):
        for spec in drclvs.CELLS.values():
            self.assertTrue(spec.gen_gds.is_file(), spec.gen_gds)
            self.assertTrue(spec.schematic.is_file(), spec.schematic)
            # a .sym beside the .sch is what forces a real `.subckt` line
            self.assertTrue(
                spec.schematic.with_suffix(".sym").is_file(),
                spec.schematic.with_suffix(".sym"),
            )

    def test_unknown_cell_is_rejected_by_argument_parsing(self):
        with self.assertRaises(SystemExit):
            drclvs.main(["--cell", "not-a-registered-cell", "--check-env"])

    def test_every_registered_cell_is_driveable(self):
        for key, spec in drclvs.CELLS.items():
            with self.subTest(cell=key):
                self.assertEqual(spec.key, key)
                self.assertTrue(spec.gen_gds.is_file(), spec.gen_gds)
                self.assertTrue(spec.schematic.is_file(), spec.schematic)


class NetlistDirGuardTests(unittest.TestCase):
    """A CellSpec must not be able to clobber a simulation netlist.

    Stage 2 writes `netlist_dir/<cell>.spice` unconditionally when --check is
    absent, so a spec pointing netlist_dir at design/netlist/ would silently
    overwrite the simulation netlist design/netlist.py generates and every
    sim/ testbench sources -- a corruption nothing re-checks until a sim run
    breaks (issue #313). The guard is in CellSpec.__post_init__, so the bad
    spec cannot be constructed at all.
    """

    def test_a_layout_owned_netlist_dir_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = dataclasses.replace(
                drclvs.TESTCELL_SPEC, netlist_dir=Path(tmp) / "netlist"
            )
            self.assertEqual(spec.netlist_dir, Path(tmp) / "netlist")

    def test_the_simulation_netlist_dir_itself_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            dataclasses.replace(
                drclvs.TESTCELL_SPEC, netlist_dir=drclvs.SIM_NETLIST_DIR
            )
        self.assertIn("design/netlist", str(caught.exception).replace(os.sep, "/"))

    def test_a_subdirectory_of_the_simulation_netlist_dir_is_refused(self):
        with self.assertRaises(ValueError):
            dataclasses.replace(
                drclvs.TESTCELL_SPEC,
                netlist_dir=drclvs.SIM_NETLIST_DIR / "lvs",
            )

    def test_an_unnormalized_path_to_it_is_refused_too(self):
        """`..`-walking into design/netlist/ is the same mistake spelled out."""
        with self.assertRaises(ValueError):
            dataclasses.replace(
                drclvs.TESTCELL_SPEC,
                netlist_dir=drclvs.LAYOUT_DIR / ".." / "design" / "netlist",
            )

    def test_every_registered_cell_writes_somewhere_layout_owns(self):
        for spec in drclvs.CELLS.values():
            self.assertTrue(
                drclvs.LAYOUT_DIR.resolve() in spec.netlist_dir.resolve().parents,
                f"{spec.key}: {spec.netlist_dir}",
            )


class KltLvsRequestTests(unittest.TestCase):
    """build_klt_lvs_request(): the committed-report request shape (issue
    #784), mirroring the sibling precedent's keys and carrying the per-cell
    compare knobs."""

    def request_for(self, spec_key: str) -> dict:
        spec = drclvs.CELLS[spec_key]
        with tempfile.TemporaryDirectory() as tmp:
            return drclvs.build_klt_lvs_request(
                spec, fake_pdk(Path(tmp) / "pdk"), "layout.gds", "ref.spice"
            )

    def test_layout_side_selects_the_curated_deck_and_flavours(self):
        request = self.request_for("divider")
        self.assertEqual(request["layout"]["deck"], "gf180mcu")
        self.assertEqual(request["layout"]["top"], "FB_DIVIDER")
        options = request["layout"]["deck_options"]
        self.assertEqual(options["poly_res"], "3k")
        # the curated deck's own MIM class spelling (klayout-tools#7031),
        # transcribed in one place: lvs_form.MIMCAP_CURATED_OPTION
        self.assertEqual(options["mim_cap"], "cap_mim_2f0_m4m5_noshield")
        self.assertEqual(options["metal_top"], "11K")

    def test_passives_requests_the_same_name_net_join(self):
        self.assertTrue(
            self.request_for("passives")["layout"]["join_same_named_nets"]
        )
        for key in ("pass_array", "divider"):
            self.assertNotIn("join_same_named_nets", self.request_for(key)["layout"])

    def test_reference_side_uses_the_subckt_call_conversion(self):
        request = self.request_for("pass_array")
        self.assertEqual(request["reference"]["form"], "subckt-call")
        self.assertEqual(request["reference"]["deck"], "gf180mcu")
        self.assertEqual(request["reference"]["top"], "pass_array")

    def test_geometry_parameters_are_scoped_per_cell(self):
        request = self.request_for("divider")
        self.assertEqual(
            request["options"]["compare_parameters"],
            {"ppolyf_u_3k": ["L", "W"]},
        )
        self.assertFalse(request["options"]["combine_devices"])

    def test_parallel_folding_is_per_cell(self):
        request = self.request_for("pass_array")
        self.assertTrue(request["options"]["combine_devices"])
        self.assertNotIn("compare_parameters", request["options"])

    def test_a_cell_without_passives_scopes_nothing(self):
        request = self.request_for("testcell")
        self.assertEqual(request["options"], {"combine_devices": False})


class GdsPathRegistryTests(unittest.TestCase):
    """The committed-GDS registry (issue #784): which cells commit the GDS
    every klt report pins by content hash, and which stay scratch-only."""

    def test_the_three_committed_cells_have_a_committed_gds(self):
        for key in ("pass_array", "divider", "passives"):
            spec = drclvs.CELLS[key]
            self.assertIsNotNone(spec.gds_path, key)
            self.assertEqual(
                spec.gds_path, spec.gds_path.parent / f"{spec.cell}.gds", key
            )

    def test_the_scratch_flow_vehicles_commit_no_gds(self):
        self.assertIsNone(drclvs.CELLS["testcell"].gds_path)


class GdsEqualModuloTimestampsTests(unittest.TestCase):
    """gds_equal_modulo_timestamps(): the committed-GDS freshness check."""

    @staticmethod
    def gds_with_timestamps(stamp: bytes, geometry: bytes = b"\x00\x06\x0d\x02\x00\x01") -> bytes:
        # HEADER record (rectype 0x00, no payload) then a BGNSTR timestamp
        # record (rectype 0x05, 12-byte payload) then a geometry-ish record.
        header = b"\x00\x06\x00\x02\x00\x01"
        bgnstr = b"\x00\x10\x05\x02" + stamp
        return header + bgnstr + geometry

    def test_same_geometry_different_stamps_is_equal(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.gds"
            b = Path(tmp) / "b.gds"
            a.write_bytes(
                self.gds_with_timestamps(b"\x07\xe6\x00\x01" * 3)
            )
            b.write_bytes(
                self.gds_with_timestamps(b"\x07\xe6\x00\x02" * 3)
            )
            self.assertTrue(drclvs.gds_equal_modulo_timestamps(a, b))

    def test_different_geometry_is_not_equal(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.gds"
            b = Path(tmp) / "b.gds"
            a.write_bytes(
                self.gds_with_timestamps(b"\x07\xe6\x00\x01" * 3, b"\x00\x06\x0d\x02\x00\x01")
            )
            b.write_bytes(
                self.gds_with_timestamps(b"\x07\xe6\x00\x01" * 3, b"\x00\x06\x0d\x02\x00\x02")
            )
            self.assertFalse(drclvs.gds_equal_modulo_timestamps(a, b))

    def test_a_truncated_stream_is_an_error_not_a_false_equal(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.gds"
            b = Path(tmp) / "b.gds"
            a.write_bytes(self.gds_with_timestamps(b"\x00" * 12))
            b.write_bytes(b"\x00\x40")  # declares 64 bytes, has 2
            with self.assertRaises(ValueError):
                drclvs.gds_equal_modulo_timestamps(a, b)


if __name__ == "__main__":
    unittest.main()
