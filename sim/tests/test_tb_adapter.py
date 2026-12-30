#!/usr/bin/env python3
"""Unit tests for sim/harness/tb_adapter.py. No PDK, ngspice or klt required.

Issue #975 moved the record staging / refusal suites out of here into
``test_record_staging.py``, with the ``record_staging.py`` sibling they
cover; this file keeps the ``tb.json`` -> request translation.

    python3 -m unittest sim/tests/test_tb_adapter.py -v
"""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from harness import klt_batch as kb  # noqa: E402
from harness import tb_adapter as ta  # noqa: E402
from harness import testbench  # noqa: E402

REPO = SIM_DIR.parent
DUT = SIM_DIR.parent / "design" / "netlist" / "ldo_core.spice"


def _tb(slug: str) -> testbench.Testbench:
    return testbench.load(SIM_DIR / slug / "testbench")


def _grid(job) -> int:
    return len(job.process) * len(job.temps) * len(job.supplies)


def _no_pdk(variant=None):
    """A `pdk.find_pdk` that fails the test if a cheap refusal consults it."""
    raise AssertionError("a PDK-free refusal must not resolve the PDK")


def _check_split_dispatch(test, run, builder: str, tb, job_opts: dict) -> None:
    """Drive a split dispatch path with ``run_ab`` stubbed out.

    ``builder`` (``supply_jobs`` or ``jobs``) must compile once, and every job
    a factory returns must equal a fresh build for that tag and DUT with
    ``job_opts`` applied over it.
    """
    from harness import klt_ab

    real = getattr(ta, builder)
    duts = {"new": DUT, "baseline": Path("baseline-dut.spice")}
    seen = []

    def fake_run_ab(job_factory, dut, baseline_ref, dest, repo, **kw):
        seen.extend((dest.name, tag, job_factory(tag, path)) for tag, path in duts.items())
        return {}

    args = types.SimpleNamespace(dut=str(DUT), only=None, baseline_ref="HEAD", backend="local")
    with mock.patch.object(klt_ab, "run_ab", fake_run_ab), \
            mock.patch.object(ta, builder, wraps=real) as compiled:
        run(tb, args, Path("dest"), REPO, "design/netlist/ldo_core.spice", job_opts)
    test.assertEqual(compiled.call_count, 1)

    expected = []
    for key in real(tb, "new", DUT):
        leaf = f"klt-{key[0]}-{key[1]:.2f}v" if isinstance(key, tuple) else f"klt-{key:.2f}v"
        expected += [(leaf, tag, dataclasses.replace(real(tb, tag, path)[key], **job_opts))
                     for tag, path in duts.items()]
    test.assertEqual(seen, expected)


class SupplyWaveform(unittest.TestCase):
    """A supply written as a ``{vdd_val}`` PWL cannot be ``alter``ed by klt (#469)."""

    def test_detects_the_waveform_benches_only(self):
        self.assertTrue(ta.supply_in_waveform(_tb("load-transient")))
        self.assertTrue(ta.supply_in_waveform(_tb("startup")))
        self.assertFalse(ta.supply_in_waveform(_tb("line-regulation")))

    def test_one_request_per_supply_with_vdd_val_in_the_body(self):
        jobs = ta.supply_jobs(_tb("load-transient"), "new", DUT)
        self.assertEqual(sorted(jobs), [2.97, 3.30, 3.63])
        for vin, job in jobs.items():
            self.assertTrue(job.supply_in_body)
            self.assertEqual(job.supplies, (vin,))
            self.assertIn(f".param vdd_val={vin!r}", job.body)
            self.assertNotIn("supply_v", job.request()["corners"])
            self.assertEqual(len(job.process), 9)       # the full 81-point grid, 27 per request

    def test_dispatch_compiles_once_and_binds_each_variant(self):
        _check_split_dispatch(self, ta._run_supplies, "supply_jobs", _tb("startup"),
                              {"timeout_s": 1700, "batch": {"max_units_per_job": 2}})

    def test_job_opts_reach_the_request(self):
        job = dataclasses.replace(next(iter(ta.supply_jobs(_tb("startup"), "new", DUT).values())),
                                  timeout_s=1700, batch={"max_units_per_job": 2})
        req = job.request()
        self.assertEqual(req["options"]["timeout_s"], 1700)
        # A shard-only batch mapping still inherits the harness's 600 s
        # capacity-wait default (issue #610).
        self.assertEqual(req["batch"], {"max_units_per_job": 2, "capacity_wait_s": 600})


class ParamOverride(unittest.TestCase):
    """``--param NAME=VALUE`` replaces a tb.json ``params`` entry for one run (#519)."""

    def test_defaults_are_the_ratified_output_network(self):
        tb = _tb("load-transient")
        self.assertEqual(tb.params, {"esr_val": 0.1, "cout_val": "0.33u"})
        body = ta.body(tb)
        self.assertIn(".param esr_val=0.1", body)
        self.assertIn(".param cout_val=0.33u", body)
        self.assertIn("Resr VOUT n_esr {esr_val}", body)

    def test_override_reaches_the_request_body_and_leaves_other_params(self):
        from harness.klt_ab import parse_params

        tb = _tb("load-transient")
        tb = dataclasses.replace(tb, params={**tb.params, **parse_params(["esr_val=0.5", "cout_val=1u"])})
        job = next(iter(ta.supply_jobs(tb, "new", DUT).values()))
        self.assertIn(".param esr_val=0.5", job.body)
        self.assertIn(".param cout_val=1u", job.body)
        self.assertNotIn("esr_val=0.1", job.body)

    def test_malformed_pairs_are_refused(self):
        from harness.klt_ab import driver_args, parse_params

        for bad in ("esr_val", "=1", "esr_val=", "1x=2"):
            with self.assertRaises(SystemExit):
                parse_params([bad])
        self.assertEqual(driver_args(parse_params(["a=1", "b=2u"])), " --param a=1 --param b=2u")

    def test_shared_flag_block_does_not_offer_param(self):
        import argparse

        from harness.klt_ab import add_ab_args

        ap = argparse.ArgumentParser()
        add_ab_args(ap, SIM_DIR.parent)
        with self.assertRaises(SystemExit):
            ap.parse_args(["--record-id", "X", "--param", "esr_val=0.2"])

    def test_recovery_measures_are_requested_and_graded(self):
        tb = _tb("load-transient")
        _, specs = ta.measurements(tb)
        names = {s["name"] for s in specs}
        self.assertLessEqual({"recovery_us", "recovery18_us"}, names)
        self.assertEqual(tb.checks["recovery_us"]["max"], 20.0)
        self.assertEqual(tb.checks["recovery18_us"]["max"], 20.0)


class MapExpr(unittest.TestCase):
    def test_m_reference_to_a_measurement_is_bare(self):
        self.assertEqual(
            ta.map_expr("abs(m_a - m_b)*1e3", "dc", {"a": "v(x)[0]", "b": "v(x)[1]"}),
            "abs(a - b)*1e3")

    def test_m_prefix_on_a_non_measurement_is_left_alone(self):
        self.assertEqual(ta.map_expr("m_other + 1", "dc", {"a": "1"}), "m_other + 1")

    def test_own_plot_qualifier_is_dropped(self):
        self.assertEqual(ta.map_expr("-op1.i(vsup1)*1e6", "op", {}), "-i(vsup1)*1e6")
        self.assertEqual(ta.map_expr("180 + ac1.ph_ugbw", "ac", {}), "180 + ph_ugbw")

    def test_foreign_plot_qualifier_is_refused(self):
        with self.assertRaises(ta.UnsupportedTb):
            ta.map_expr("op1.v(a) - ac1.v(b)", "ac", {})


class Measurements(unittest.TestCase):
    def _single(self, analyses):
        """``dropout-vs-load`` re-declared with ``analyses``: nothing measured, no spec rows."""
        return dataclasses.replace(_tb("dropout-vs-load"), analyses=tuple(analyses), measure={}, spec_rows={})

    def test_single_supply_sweep_and_meas_cards(self):
        analysis, specs = ta.measurements(
            self._single(["dc Vsup 2.20 1.75 -0.005", "meas dc vin_knee_v WHEN v(vout)=1.764 FALL=1"]))
        self.assertEqual(analysis, {"kind": "dc", "args": "Vsup 2.20 1.75 -0.005"})
        self.assertEqual(specs, [{"name": "vin_knee_v",
                                  "spice": ".meas dc vin_knee_v WHEN v(vout)=1.764 FALL=1"}])

    def test_nested_sweep_keeps_both_source_triples(self):
        analysis, specs = ta.measurements(self._single(["dc Vsup 2.97 3.63 0.66 Vilc 1m 50m 49m"]))
        self.assertEqual(analysis["args"], "Vsup 2.97 3.63 0.66 Vilc 1m 50m 49m")
        self.assertEqual(specs, [])

    def test_chained_analyses_are_refused(self):
        with self.assertRaises(ta.UnsupportedTb):
            ta.measurements(self._single(["op", "ac dec 10 1 1e6"]))

    def test_two_analyses_are_refused_when_only_one_is_measured(self):
        tb = dataclasses.replace(_tb("amp-openloop"), analyses=("op", "ac dec 40 0.1 1e9"),
                                 measure={"gain": "ac1.v(vg1)"})
        (state,), _ = ta.states(tb)
        self.assertEqual(state.name, "ac1")
        with self.assertRaises(ta.UnsupportedTb):
            ta.measurements(tb)

    def test_no_analysis_is_refused(self):
        with self.assertRaises(ta.UnsupportedTb):
            ta.measurements(self._single([]))

    def test_a_set_line_is_refused(self):
        with self.assertRaises(ta.UnsupportedTb):
            ta.measurements(self._single(["set units=degrees", "ac dec 10 1 1e6"]))

    def test_a_card_without_its_own_analysis_is_refused(self):
        for analyses in (["meas dc x FIND v(a) AT=1"], ["ac dec 10 1 1e6", "meas dc x FIND v(a) AT=1"]):
            with self.subTest(analyses=analyses):
                with self.assertRaises(ta.UnsupportedTb) as cm:
                    ta.measurements(self._single(analyses))
                self.assertIn("precedes any", str(cm.exception))

    def test_dropout_derives_from_meas_cards_via_param(self):
        _, specs = ta.measurements(_tb("dropout-vs-load"))
        by = {s["name"]: s for s in specs}
        self.assertEqual(by["vdrop_mv"]["spice"],
                         ".meas dc vdrop_mv param='(vin_knee_v - 1.764)*1e3'")
        self.assertNotIn("expr", by["vdrop_mv"])
        # a later param may read an earlier one
        self.assertIn("vin_knee_last_v", by["knee_uniqueness_mv"]["spice"])

    def test_spec_row_measurements_declare_ratified_limits(self):
        for slug, name, row, lim in (
            ("dropout-vs-load", "vdrop_mv", "Dropout @ 50 mA", {"max": 300.0}),
            ("load-regulation", "load_reg_mv", "Load reg (0\u201350 mA)", {"max": 18.0}),
        ):
            _, specs = ta.measurements(_tb(slug))
            by = {s["name"]: s for s in specs}
            self.assertEqual(by[name]["spec_row"], row)
            self.assertEqual(by[name]["limits"], lim)
        # harness-integrity checks are not spec rows: no tag, no limits
        self.assertNotIn("spec_row", by["vout_1ma"])
        self.assertNotIn("limits", by["vout_1ma"])

    def test_vector_measure_stays_an_expr(self):
        _, specs = ta.measurements(_tb("line-regulation"))
        by = {s["name"]: s for s in specs}
        self.assertEqual(by["vout_1ma_lo"], {"name": "vout_1ma_lo", "expr": "v(vout)[0]"})
        self.assertEqual(by["line_reg_1ma_mvpv"]["expr"],
                         "abs(vout_1ma_hi - vout_1ma_lo)/0.66*1e3")

    def test_mixing_card_results_with_vector_reads_is_refused(self):
        tb = dataclasses.replace(
            _tb("dropout-vs-load"),
            measure={"bad": "vin_knee_v + v(vout)"},
        )
        with self.assertRaises(ta.UnsupportedTb):
            ta.measurements(tb)

    def test_every_manifest_measure_is_requested(self):
        for slug in ("dropout-vs-load", "line-regulation", "load-regulation"):
            tb = _tb(slug)
            _, specs = ta.measurements(tb)
            self.assertTrue(set(tb.measure) <= {s["name"] for s in specs}, slug)

    def _gain_card(self, expr: str) -> testbench.Testbench:
        """The amplifier bench reduced to its ``ac`` gain card and one ``measure`` entry."""
        return dataclasses.replace(
            _tb("amp-openloop"),
            analyses=("ac dec 40 0.1 1e9", "meas ac a0_db find vdb(vg1) at=0.1"),
            measure={"a0_db": expr},
        )

    def test_a_card_referenced_under_its_own_name_is_emitted_once(self):
        card = {"name": "a0_db", "spice": ".meas ac a0_db find vdb(vg1) at=0.1"}
        for expr in ("a0_db", "ac1.a0_db"):
            with self.subTest(expr=expr):
                tb = self._gain_card(expr)
                _, specs = ta.measurements(tb)
                (state,), _ = ta.states(tb)
                self.assertEqual(specs, [card])
                self.assertEqual(state.specs, [card])

    def test_a_self_reference_is_refused_even_when_a_card_has_the_same_name(self):
        for expr in ("m_a0_db", "ac1.m_a0_db"):
            tb = self._gain_card(expr)
            for adapter in (ta.measurements, ta.states):
                with self.subTest(expr=expr, adapter=adapter.__name__), self.assertRaises(ta.UnsupportedTb):
                    adapter(tb)

    def test_a_card_name_reused_for_another_expression_is_refused(self):
        for expr in ("ac1.a0_db + 1", "ac1.g1k_db"):
            with self.assertRaises(ta.UnsupportedTb) as cm:
                ta.measurements(self._gain_card(expr))
            self.assertIn("measure 'a0_db' reuses the name of a .meas card in ac1", str(cm.exception), expr)

class JobGrid(unittest.TestCase):
    def test_grid_sizes_match_the_local_records(self):
        # 9 process x 3 T x {1, 1, 3} supplies, as in the run_corners.py records.
        for slug, n in (("dropout-vs-load", 27), ("line-regulation", 27),
                        ("load-regulation", 81)):
            self.assertEqual(_grid(ta.job(_tb(slug), "new", DUT)), n, slug)

    def test_only_collapses_to_one_point(self):
        self.assertEqual(_grid(ta.job(_tb("load-regulation"), "new", DUT, "tt,27,3.30")), 1)

    def test_body_has_dut_include_nodeset_and_no_pdk_lib_or_temp(self):
        body = ta.job(_tb("dropout-vs-load"), "new", DUT).body
        self.assertIn('.include "dut.spice"', body)
        self.assertIn(".nodeset v(vout)=1.8 v(loop)=0.7", body)
        self.assertIn(".options wnflag=1", body)
        self.assertNotIn(".lib", body)
        self.assertNotIn(".temp", body)
        self.assertNotIn(".control", body)

    def test_request_carries_numdgt(self):
        req = ta.job(_tb("line-regulation"), "new", DUT).request()
        self.assertIn("set numdgt=10", req["options"]["ngspice_init"])
        self.assertEqual(req["analysis"]["kind"], "dc")
        self.assertEqual(req["corners"]["supply_v"], {"vsup": [3.3]})

    def test_request_stages_the_submitters_models(self):
        # Without this the batch image's own PDK revision runs, not the pinned one.
        req = ta.job(_tb("load-regulation"), "new", DUT).request()
        self.assertIs(req["options"]["stage_model_inputs"], True)


class ParamExpr(unittest.TestCase):
    def test_db_becomes_log10(self):
        self.assertEqual(ta.param_expr("a + db(2.0/3.0)"), "a + (20*log10(abs(2.0/3.0)))")

    def test_nested_and_vdb_untouched(self):
        self.assertEqual(ta.param_expr("db(abs(x)) - db(y)"),
                         "(20*log10(abs(abs(x)))) - (20*log10(abs(y)))")
        self.assertEqual(ta.param_expr("vdb(vg1)"), "vdb(vg1)")


class States(unittest.TestCase):
    """Benches that chain ``op`` / ``ac`` in one ``.control`` block (#468)."""

    def _by_state(self, slug):
        sts, init = ta.states(_tb(slug))
        return {s.name: s for s in sts}, init

    def test_amp_openloop_splits_into_op_and_ac(self):
        sts, init = self._by_state("amp-openloop")
        self.assertEqual(list(sts), ["op1", "ac1"])   # the trailing `ac lin 1 1k 1k` measures nothing
        self.assertEqual(init, ["set units=degrees"])
        self.assertEqual(sts["ac1"].analysis, {"kind": "ac", "args": "dec 40 0.1 1e9"})
        by = {m["name"]: m for m in sts["op1"].specs}
        self.assertEqual(by["iq_ua"], {"name": "iq_ua", "expr": "-i(vsup1)*1e6"})
        by = {m["name"]: m for m in sts["ac1"].specs}
        self.assertEqual(by["pm_deg"]["spice"], ".meas ac pm_deg param='180 + ph_ugbw'")
        # `a0_db: ac1.a0_db` is the card itself, not a second measurement of that name
        self.assertEqual([m["name"] for m in sts["ac1"].specs].count("a0_db"), 1)

    def test_psrr_dc_unqualified_vector_reads_go_to_the_last_analysis(self):
        sts, _ = self._by_state("psrr-dc")
        self.assertEqual(list(sts), ["ac1", "ac2"])
        self.assertEqual(sts["ac2"].names, ["gpsr_1k_vv", "psrr_ldo_1k_tracking_db"])
        self.assertEqual(sts["ac2"].analysis["args"], "lin 1 1k 1k")
        by = {m["name"]: m for m in sts["ac1"].specs}
        self.assertEqual(by["psrr_ldo_1k_db"]["spice"],
                         ".meas ac psrr_ldo_1k_db param='adiff1k_db + (20*log10(abs(2.0/3.0)))'")

    def test_psrr_vs_freq_card_results_follow_their_analysis(self):
        for slug in ("psrr-vs-freq", "psrr-vs-freq-50ma"):
            sts, _ = self._by_state(slug)
            self.assertEqual(sts["op1"].names, ["dc_vout_v", "dc_iload_ma"], slug)
            self.assertEqual(sts["ac1"].names, ["psrr_1k_db", "psrr_100k_db"], slug)

    def test_every_manifest_measure_lands_in_exactly_one_state(self):
        for slug in ("amp-openloop", "psrr-dc", "psrr-vs-freq", "psrr-vs-freq-50ma"):
            tb = _tb(slug)
            sts, _ = ta.states(tb)
            got = sorted(n for s in sts for n in s.names)
            self.assertEqual(got, sorted(tb.measure), slug)
            for s in sts:
                self.assertTrue(set(s.names) <= {m["name"] for m in s.specs}, (slug, s.name))

    def test_an_entry_reading_two_analyses_is_refused(self):
        tb = dataclasses.replace(_tb("amp-openloop"), measure={"bad": "op1.v(a) - ac1.a0_db"})
        with self.assertRaises(ta.UnsupportedTb):
            ta.states(tb)

    def test_a_plot_the_deck_never_runs_is_refused(self):
        tb = dataclasses.replace(_tb("amp-openloop"), measure={"bad": "tran1.v(a)"})
        with self.assertRaises(ta.UnsupportedTb):
            ta.states(tb)


class MultiStateJobs(unittest.TestCase):
    def test_one_job_per_state_and_supply_over_the_manifests_corner_set(self):
        # full = 9 process, mos = 5; x 3 T per request; 3 supplies; 2 states
        for slug, n in (("amp-openloop", 27), ("psrr-dc", 27),
                        ("psrr-vs-freq", 15), ("psrr-vs-freq-50ma", 15)):
            tb = _tb(slug)
            js = ta.jobs(tb, "new", tb.design_netlists[0])
            self.assertEqual(len(js), 6, slug)
            self.assertEqual({v for _, v in js}, {2.97, 3.3, 3.63}, slug)
            for j in js.values():
                self.assertEqual(len(j.process) * len(j.temps), n, slug)

    def test_dispatch_compiles_once_and_binds_each_variant(self):
        # A job option overrides a bound field, as it does a built one.
        for job_opts in ({"timeout_s": 1700}, {"name": "override"}):
            _check_split_dispatch(self, ta._run_states, "jobs", _tb("amp-openloop"), job_opts)

    def test_the_supply_is_in_the_body_not_an_axis(self):
        # The fleet worker rejects a swept corners.params axis (params_unsupported_worker).
        tb = _tb("amp-openloop")
        j = ta.jobs(tb, "new", tb.design_netlists[0])[("ac1", 2.97)]
        req = j.request()
        self.assertNotIn("params", req["corners"])
        self.assertNotIn("supply_v", req["corners"])
        self.assertIn(".param vdd_val=2.97\n", j.body)
        self.assertEqual(req["analysis"]["kind"], "ac")
        self.assertIs(req["options"]["stage_model_inputs"], True)
        self.assertEqual(req["options"]["ngspice_init"][0], "set units=degrees")

    def test_corner_ids_carry_the_bodys_supply(self):
        tb = _tb("psrr-vs-freq")
        j = ta.jobs(tb, "new", tb.design_netlists[0])[("op1", 3.63)]
        report = {"corners": [{"process": "ff", "temperature_c": -40.0, "status": "pass",
                               "measurements": [{"name": "dc_vout_v", "value": 1.8}]}]}
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            vals = kb.collect(report, j, Path(tmp))
        self.assertEqual(list(vals), ["ff_-40c_3.63v"])

    def test_only_collapses_every_state_to_one_point(self):
        tb = _tb("psrr-dc")
        js = ta.jobs(tb, "new", tb.design_netlists[0], "tt,27,3.30")
        self.assertEqual(sorted(js), [("ac1", 3.3), ("ac2", 3.3)])
        for j in js.values():
            self.assertEqual(len(j.process) * len(j.temps), 1)


class BodyHooks(unittest.TestCase):
    def test_default_is_unchanged(self):
        tb = _tb("load-regulation")
        plain = ta.job(tb, "t", DUT)
        hooked = ta.job(tb, "t", DUT, body_override=None, extra_measurements=None)
        self.assertEqual(plain, hooked)
        self.assertEqual(plain.body, ta.body(tb))

    def test_body_override_replaces_generated_body(self):
        tb = _tb("quiescent-current")
        j = ta.job(tb, "t", DUT, body_override="* custom body\n")
        self.assertEqual(j.body, "* custom body\n")

    def test_extra_measurements_are_appended(self):
        tb = _tb("quiescent-current")
        extra = [{"name": "iref_en_na", "expr": "-i(vref_en)*1e9"}]
        base = ta.job(tb, "t", DUT).measurements
        j = ta.job(tb, "t", DUT, extra_measurements=extra)
        self.assertEqual(list(j.measurements), [*base, *extra])


class StagedOutput(unittest.TestCase):
    """DR-0044 (#594): a batch run lands in git-ignored staging, and refuses to
    start at all when its evidence could not be stored."""

    def setUp(self):
        import shutil
        import tempfile
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        # `main` resolves its repo from __file__, so a staged run lands in this
        # repo's own git-ignored sim/.work/. Clear it afterwards so the tests
        # leave no scratch behind.
        self.addCleanup(shutil.rmtree, SIM_DIR / ".work" / ".stage" / "line-regulation",
                        ignore_errors=True)

    def test_stage_dir_is_under_the_gitignored_work_tree(self):
        d = ta.stage_corner_dir(self.root, "line-regulation", "r1")
        self.assertEqual(d.relative_to(self.root).as_posix(),
                         "sim/.work/.stage/line-regulation/sim/line-regulation/corners/r1")
        # The path below the stage root repeats the repo-relative layout, so a
        # staged file's path under it is exactly its manifest `name`.
        stage_root = self.root / "sim/.work/.stage/line-regulation"
        self.assertEqual((d / "tt_27c_3.30v.log").relative_to(stage_root).as_posix(),
                         "sim/line-regulation/corners/r1/tt_27c_3.30v.log")

    def _run(self, argv, preflight, *, find_pdk=None):
        """``main`` for a flat bench, with the fleet call and the PDK stubbed.

        These tests run in the PDK-free lane, so ``pdk.find_pdk`` is always
        stubbed: a real lookup would raise ``PdkNotFound`` on a host with no
        install. ``find_pdk`` overrides the stub -- the refusal tests pass one
        that raises, asserting the gate never needs a PDK at all.
        """
        import os

        from harness import klt_ab
        from harness import pdk
        calls = {}

        def fake_run_ab(job_factory, dut, baseline_ref, dest, repo, **kw):
            calls["dest"] = dest
            calls["bodies"] = {tag: job_factory(tag, Path(dut)).body for tag in ("new", "baseline")}
            # Read at submit time: the pin must already be in place by now.
            calls["pdk_root"] = os.environ.get("PDK_ROOT")
            Path(dest).mkdir(parents=True, exist_ok=True)
            return {"new": {"tt_27c_3.30v": {"vout_v": 1.8, "_status": "pass", "_diagnostics": ""}}}

        real = klt_ab.run_ab
        klt_ab.run_ab = fake_run_ab
        self.addCleanup(lambda: setattr(klt_ab, "run_ab", real))

        def fake_find_pdk(variant=None):
            calls["pdk"] = True
            return types.SimpleNamespace(path=Path("/nonexistent/pdk-root/gf180mcuD"))

        real_find_pdk = pdk.find_pdk
        pdk.find_pdk = find_pdk or fake_find_pdk
        self.addCleanup(lambda: setattr(pdk, "find_pdk", real_find_pdk))
        # `main` pins $PDK_ROOT (assigned) via pdk.pin_klt_pdk_root(); keep
        # that out of the rest of the suite's environment.
        prior_root = os.environ.get("PDK_ROOT")

        def restore_root():
            if prior_root is None:
                os.environ.pop("PDK_ROOT", None)
            else:
                os.environ["PDK_ROOT"] = prior_root

        self.addCleanup(restore_root)

        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = ta.main(SIM_DIR / "line-regulation" / "testbench", "doc", argv,
                         preflight=preflight)
        return rc, calls

    def test_a_run_writes_into_staging_not_into_sim(self):
        seen = []
        rc, calls = self._run(["--record-id", "zz-stage-test"], lambda repo: seen.append(repo))
        self.assertEqual(rc, 0)
        self.assertEqual(len(seen), 1, "the store is probed once, before any fleet time")
        dest = Path(calls["dest"])
        self.assertIn("/sim/.work/.stage/", dest.as_posix())
        self.assertEqual(dest, ta.stage_corner_dir(SIM_DIR.parent, "line-regulation", "zz-stage-test"))
        self.assertFalse((SIM_DIR / "line-regulation" / "corners" / "zz-stage-test").exists())

    def test_an_unstorable_run_exits_10_before_simulating(self):
        from harness import evidence_store as es

        def refuse(repo):
            raise es.StoreError("no artifact broker configured ($KLT_ARTIFACT_BROKER is unset)")

        rc, calls = self._run(["--record-id", "zz-refused"], refuse, find_pdk=_no_pdk)
        self.assertEqual(rc, ta.EXIT_NOT_STORED)
        self.assertNotIn("pdk", calls, "refusing an unstorable run must not need a PDK")
        self.assertNotIn("dest", calls, "the fleet was never asked to run anything")
        self.assertFalse((SIM_DIR / "line-regulation" / "corners" / "zz-refused").exists())
        self.assertFalse(ta.stage_corner_dir(SIM_DIR.parent, "line-regulation", "zz-refused").exists())

    def test_an_only_debug_point_needs_no_store(self):
        def explode(repo):
            raise AssertionError("--only must not probe the store")

        rc, calls = self._run(["--record-id", "zz-only", "--only", "tt,27,3.30"], explode)
        self.assertEqual(rc, 0)
        self.assertIn("/sim/.work/.stage/", Path(calls["dest"]).as_posix())

    def test_the_submit_is_pdk_pinned_to_the_resolved_tree(self):
        # stage_model_inputs=True requests stage model files: klt stages from
        # whatever $PDK_ROOT names, so `main` must have assigned the
        # pin-checked tree's root before the first submit (issue #639).
        rc, calls = self._run(["--record-id", "zz-pin-wiring"], lambda repo: None)
        self.assertEqual(rc, 0)
        self.assertEqual("/nonexistent/pdk-root", calls["pdk_root"])

    def test_a_record_id_already_committed_is_refused(self):
        existing = sorted((SIM_DIR / "line-regulation" / "corners").iterdir())[0].name
        with self.assertRaises(SystemExit) as cm:
            self._run(["--record-id", existing], lambda repo: None, find_pdk=_no_pdk)
        self.assertIn("append-only", str(cm.exception))


class NodesetSeed(unittest.TestCase):
    """``--nodeset FILE`` appends ``.nodeset`` first guesses to an ``--only`` run (issue #783)."""

    def test_each_file_line_is_one_card_and_a_star_comment_is_free_text(self):
        class Args:
            nodeset = ["a.txt", "b.txt"]
            only = "ss,-40,2.97"
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.txt").write_text(
                "* where it came from\nv(vout)=1.8 v(xdut.fb)=1.2   * trailing note\n\n"
                "v(bg)=1.3\n")
            (Path(tmp) / "b.txt").write_text("v(clg)=2.97\n")
            Args.nodeset = [f"{tmp}/a.txt", f"{tmp}/b.txt"]
            self.assertEqual(ta.seeded(Args()), ["v(vout)=1.8 v(xdut.fb)=1.2", "v(bg)=1.3", "v(clg)=2.97"])

    def test_no_file_is_no_seed_and_a_grid_cannot_carry_one(self):
        class Args:
            nodeset = []
            only = None
        self.assertEqual(ta.seeded(Args()), [])
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / "s.txt"
            seed.write_text("v(vout)=1.8\n")
            Args.nodeset = [str(seed)]
            with self.assertRaises(SystemExit) as cm:
                ta.seeded(Args())
            self.assertIn("needs --only", str(cm.exception))

    def test_malformed_pairs_and_empty_files_are_refused(self):
        class Args:
            only = "ss,-40,2.97"
        for text in ("vout=1.8", "v(v-sweep)=0.05", "v(vout)=up", "v(1v)=2"):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                seed = Path(tmp) / "s.txt"
                seed.write_text(text + "\n")
                Args.nodeset = [str(seed)]
                with self.assertRaises(SystemExit) as cm:
                    ta.seeded(Args())
                self.assertIn("is not v(node)=volts", str(cm.exception))
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / "s.txt"
            seed.write_text("* only a comment\n")
            Args.nodeset = [str(seed)]
            with self.assertRaises(SystemExit) as cm:
                ta.seeded(Args())
            self.assertIn("no v(node)=volts pair", str(cm.exception))
            Args.nodeset = [f"{tmp}/missing.txt"]
            with self.assertRaises(SystemExit) as cm:
                ta.seeded(Args())
            self.assertIn("cannot read", str(cm.exception))

    def test_the_seed_lands_after_the_whole_bench_body_of_both_duts(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / "s.txt"
            seed.write_text("* issue #783\nv(vout_1ma)=1.8 v(vout_50ma)=1.8\n")
            rc, calls = StagedOutput._run(self, ["--record-id", "zz-nodeset", "--only", "tt,27,3.30",
                                   "--nodeset", str(seed), "--baseline-ref", "HEAD"], lambda repo: None)
            self.assertEqual(rc, 0)
            for tag in ("new", "baseline"):
                body = calls["bodies"][tag]
                self.assertTrue(body.endswith("\n.nodeset v(vout_1ma)=1.8 v(vout_50ma)=1.8"), tag)
                self.assertEqual(body.count("\n.nodeset "), 1, tag)
                self.assertLess(body.index('.include "dut.spice"'), body.index("\n.nodeset "), tag)
            rc, calls = StagedOutput._run(self, ["--record-id", "zz-noseed", "--only", "tt,27,3.30"], lambda repo: None)
            self.assertEqual(rc, 0)
            self.assertNotIn(".nodeset", calls["bodies"]["new"])

    def test_a_bench_whose_requests_take_no_body_of_their_own_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / "s.txt"
            seed.write_text("v(vout)=1.8\n")
            for slug in ("psrr-vs-freq", "load-transient"):
                with self.subTest(slug=slug), self.assertRaises(ta.UnsupportedTb) as cm:
                    ta.main(SIM_DIR / slug / "testbench", "doc",
                            ["--record-id", "zz-nodeset-shape", "--only", "tt,27,3.30",
                             "--nodeset", str(seed)], preflight=_no_pdk)
                self.assertIn("--nodeset", str(cm.exception))

    def test_a_seed_without_only_is_refused_before_the_store_is_probed(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / "s.txt"
            seed.write_text("v(vout)=1.8\n")
            with self.assertRaises(SystemExit) as cm:
                StagedOutput._run(self, ["--record-id", "zz-nodeset-grid", "--nodeset", str(seed)], _no_pdk,
                          find_pdk=_no_pdk)
            self.assertIn("needs --only", str(cm.exception))


class Grade(unittest.TestCase):
    def test_bounds_and_missing_values(self):
        tb = _tb("load-regulation")
        ok = {"load_reg_mv": 0.0018, "iload_1ma_ma": 1.0, "iload_50ma_ma": 50.0,
              "vout_1ma": 1.7993, "vout_50ma": 1.7993}
        self.assertTrue(ta.grade(tb, ok))
        self.assertFalse(ta.grade(tb, {**ok, "load_reg_mv": 18.5}))
        self.assertFalse(ta.grade(tb, {**ok, "iload_50ma_ma": 49.0}))
        self.assertFalse(ta.grade(tb, {**ok, "vout_1ma": None}))
        self.assertFalse(ta.grade(tb, {k: v for k, v in ok.items() if k != "vout_50ma"}))

    def test_nonfinite_values_fail_and_exact_bounds_pass(self):
        # Issue #798: staging shares the record evaluator's scalar rule, so the
        # NaN/infinity rows that passed the old comparisons (every comparison
        # against NaN is False; an infinity on the unbounded side of a
        # one-sided check passes) now fail. The control row sits exactly on
        # every bound of the mc bench's own checks: bounds are inclusive.
        tb = _tb("mc-output-accuracy")
        ok = {"n_samples": 1000, "n_bad_solves": 0, "sigma_mv": 0.05, "sigma3_mv": 3.49,
              "vos_in_sigma3_mv": 2.33, "worst_abs_mv": 18.0, "divider_exact_uv": 1.0,
              "mean_mv": 2.56}
        self.assertTrue(ta.grade(tb, ok))
        for key, bad in (("mean_mv", float("nan")),      # two-sided
                         ("sigma_mv", float("nan")),     # min-only
                         ("sigma_mv", float("inf")),     # min-only, passed before
                         ("sigma3_mv", float("-inf")),   # max-only, passed before
                         ("worst_abs_mv", float("inf")),
                         ("mean_mv", 3.0),               # max 2.56, as probed
                         ("mean_mv", 2.5600001)):        # just outside
            with self.subTest(key=key, bad=bad):
                self.assertFalse(ta.grade(tb, {**ok, key: bad}))
        self.assertFalse(ta.grade(tb, {k: v for k, v in ok.items() if k != "sigma_mv"}),
                         "a missing staging value fails")


if __name__ == "__main__":
    unittest.main()
