#!/usr/bin/env python3
"""Unit tests for ``sim/harness/cli.py`` and ``sim/harness/klt_grid.py``: the
shared retry grid, the local-grid CLI block with its #366 ``-j`` cap, and
``cli.run``'s per-record staged-scratch cleanup. No PDK and no ngspice
required; the PDK is ``test_harness.fake_pdk`` and the store is
``test_evidence_store.fake_klt``.

    python3 -m unittest sim/tests/test_cli.py -v
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from harness import cli, klt_grid, report, runner  # noqa: E402
from harness import evidence_store as store_mod  # noqa: E402
from harness import klt_record as kr  # noqa: E402
from harness import tb_adapter as ta  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_evidence_store import fake_klt  # noqa: E402
from test_harness import fake_pdk  # noqa: E402


class KltGridTests(unittest.TestCase):
    """Retry policy shared by the loop-sweep klt drivers (issue #492)."""

    MISS = "no DC branch"

    def drive(self, outcomes, retry_outcomes, bad=(), void_on_miss=False):
        events, retried = [], []

        def parse(key, results, suffix):
            table = retry_outcomes if suffix else outcomes
            err = table[key]
            return ([] if err else [f"row-{key}{suffix}"]), err

        def run_retry(key):
            retried.append(key)
            return None, ["boom"] if key in retry_problem_keys else []

        retry_problem_keys = {k for k, v in retry_outcomes.items() if v == "PROB"}
        out = klt_grid.run_retry_grid(
            list(outcomes), None, set(bad), parse=parse, run_retry=run_retry,
            miss_marker=self.MISS, name=str, bad_key=lambda k: k, bad_message="bad",
            retry_problem=lambda err, probs: err or "; ".join(probs),
            say=lambda k, ev, d: events.append((k, ev, d)),
            report=lambda k, rows, note: events.append((k, "ok", note)),
            void_on_miss=void_on_miss)
        return out, events, retried

    def test_clean_miss_error_bad_and_seeded_paths(self):
        (rows, failures, seeded, voided), events, retried = self.drive(
            {"a": None, "b": self.MISS, "c": "other", "d": None},
            {"b": None}, bad={"d"})
        self.assertEqual(rows, ["row-a", "row-b_dcseed"])
        self.assertEqual(failures, ["c: other", "d: bad"])
        self.assertEqual(seeded, ["b"])
        self.assertEqual(voided, [])
        self.assertEqual(retried, ["b"])
        self.assertEqual(events, [
            ("a", "ok", ""), ("b", "retry", ""), ("c", "error", "other"),
            ("d", "error", "bad"), ("b", "ok", "  [DC seed]")])

    def test_bad_unit_is_never_retried_even_on_a_miss_message(self):
        (_, failures, _, _), _, retried = self.drive({"a": self.MISS}, {}, bad={"a"})
        self.assertEqual(failures, ["a: bad"])
        self.assertEqual(retried, [])

    def test_seeded_miss_is_voided_only_when_enabled(self):
        outs, retry = {"a": self.MISS}, {"a": self.MISS}
        (_, failures, _, voided), _, _ = self.drive(outs, retry, void_on_miss=True)
        self.assertEqual((failures, voided), ([], [f"a: {self.MISS}"]))
        (_, failures, _, voided), _, _ = self.drive(outs, retry)
        self.assertEqual((failures, voided), ([f"a (with DC seed): {self.MISS}"], []))

    def test_retry_problem_overrides_a_clean_parse(self):
        (rows, failures, seeded, _), _, _ = self.drive(
            {"a": self.MISS}, {"a": "PROB"})
        self.assertEqual((rows, seeded), ([], []))
        self.assertEqual(failures, ["a (with DC seed): PROB"])

    def test_select_backend(self):
        self.assertEqual(klt_grid.select_backend(None, 1), ("local", False))
        self.assertEqual(klt_grid.select_backend(None, 4), ("batch", True))
        self.assertEqual(klt_grid.select_backend("klt-local", 1), ("klt-local", True))
        self.assertEqual(klt_grid.select_backend("local", 4), ("local", False))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(klt_grid.select_backend("klt-local", 4))
        self.assertIn("FATAL: --backend klt-local", err.getvalue())


class LocalGridCliTests(unittest.TestCase):
    """One definition of the local-grid CLI block and the #366 cap (issue #621).

    ``--backend``/``--in-flight``/``-j``/``--no-write``/``--subset-reason``/
    ``--supersedes`` were registered in both loop sweeps, and their help text
    had drifted apart in four places; ``DEFAULT_JOBS`` was a per-file constant,
    so #366's cap reached two of the five drivers that fan ngspice out locally
    and left the other three at 4 and 8. These assertions are what keeps both
    halves single-definition: a sixth driver (or a re-copied block) fails here
    rather than quietly running wide on a shared dispatch worker.
    """

    #: Every driver that fans ngspice out on this host itself, or passes ``-j``
    #: straight through to one that does. ``harness/cli.py`` is
    #: ``run_corners.py`` (issue #626): its effective default used to live at
    #: the resolution site rather than the registration site, so it also
    #: needs the resolution-site assertions below.
    LOCAL_DRIVERS = (
        "loop-stability/testbench/sweep.py",
        "soft-start-loop-gain/testbench/sweep.py",
        "soft-start/testbench/handover_t15.py",
        "soft-start/testbench/ramp_ab.py",
        "toolchain-portability/testbench/ab_loop_stability.py",
        "harness/cli.py",
    )

    #: A ``-j`` registration ends where the driver's next argument begins:
    #: the testbench drivers add theirs on ``ap``, ``run_corners.py`` on
    #: ``parser`` (issue #626). Accept both followers, or the guard goes
    #: vacuous for ``harness/cli.py`` again.
    JOBS_RE = re.compile(
        r"""add_argument\(\s*["']-j["']\s*,\s*["']--jobs["'](.*?)\n\s*(?:ap|parser)\.""",
        re.S)

    GRID_FLAGS = ("--backend", "--in-flight", "--jobs", "--no-write",
                  "--subset-reason", "--supersedes")

    def test_default_jobs_is_capped_for_shared_dispatch_workers(self):
        self.assertEqual(klt_grid.DEFAULT_JOBS, min(2, os.cpu_count() or 2))
        self.assertLessEqual(klt_grid.DEFAULT_JOBS, 2)
        # ``or 2`` guards a None cpu_count and a 1-core host caps at its own
        # count: the default is never below 1 (issue #626 edge case).
        self.assertGreaterEqual(klt_grid.DEFAULT_JOBS, 1)

    def test_add_grid_args_registers_the_whole_shared_block(self):
        ap = argparse.ArgumentParser()
        klt_grid.add_grid_args(ap, batch_unit="(load, C_eff, ESR) configuration")
        args = ap.parse_args([])
        self.assertEqual(
            (args.backend, args.in_flight, args.jobs, args.no_write,
             args.subset_reason, args.supersedes),
            (None, 6, klt_grid.DEFAULT_JOBS, False, "", ""))
        for flag in self.GRID_FLAGS:
            self.assertIn(flag, ap.format_help())
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                ap.parse_args(["--backend", "nonesuch"])

    def test_the_four_drifted_help_strings_have_one_wording(self):
        ap = argparse.ArgumentParser()
        klt_grid.add_grid_args(ap, batch_unit="(load, C_eff, ESR) configuration")
        text = " ".join(ap.format_help().split())
        # --backend keeps the superset attribution, not either file's half.
        self.assertIn("where the grid runs (issues #366, #451)", text)
        self.assertIn("how many configuration requests are submitted at once", text)
        self.assertIn("if the PVT grid is narrower than the CLAUDE.md-mandated "
                      "matrix", text)
        # --supersedes was a bare `default=""` with no help in one copy.
        self.assertIn("record-id this run supersedes", text)

    def test_batch_unit_and_extra_are_the_only_per_bench_clauses(self):
        ap = argparse.ArgumentParser()
        klt_grid.add_grid_args(
            ap, batch_unit="(variant, phase, C_eff, ESR) configuration",
            batch_extra=", and the DC hand-over transfer is one `op` request "
                        "per variant")
        text = " ".join(ap.format_help().split())
        self.assertIn("each (variant, phase, C_eff, ESR) configuration is a "
                      "`klt sim` request", text)
        self.assertIn("(klt_run.py), and the DC hand-over transfer is one `op` "
                      "request per variant -- the default", text)

    def test_the_loop_sweeps_register_the_block_through_the_harness(self):
        for rel in self.LOCAL_DRIVERS[:2]:
            with self.subTest(driver=rel):
                src = (SIM_DIR / rel).read_text()
                self.assertIn("klt_grid.add_grid_args(", src)
                for flag in self.GRID_FLAGS:
                    self.assertNotIn(f'ap.add_argument("{flag}"', src)

    def test_every_local_driver_takes_its_jobs_default_from_klt_grid(self):
        for rel in self.LOCAL_DRIVERS:
            with self.subTest(driver=rel):
                src = (SIM_DIR / rel).read_text()
                self.assertNotRegex(src, r"(?m)^DEFAULT_JOBS\s*=")
                if "klt_grid.add_grid_args(" in src:
                    # Registers the whole shared block through the harness;
                    # its ``-j`` default is asserted behaviorally in
                    # test_add_grid_args_registers_the_whole_shared_block.
                    continue
                # Issue #626: a self-registering driver whose registration
                # JOBS_RE cannot see would pass this guard vacuously -- and
                # it did, for harness/cli.py. Require the match.
                registrations = self.JOBS_RE.findall(src)
                self.assertTrue(
                    registrations, f"JOBS_RE matched no -j registration in {rel}")
                for registration in registrations:
                    self.assertIn("default=klt_grid.DEFAULT_JOBS", registration)
                    self.assertIn("type=int", registration)

    def test_run_corners_default_lives_at_registration_not_resolution(self):
        """``harness/cli.py`` registered ``-j`` with a ``default=0`` sentinel
        and picked the effective value at the resolution site
        (``args.jobs or min(8, ...)``, issue #626) -- invisible to a
        registration-only guard. Both halves must stay gone."""
        src = (SIM_DIR / "harness/cli.py").read_text()
        self.assertNotRegex(src, r"min\(8,")
        self.assertNotIn("args.jobs or", src)

    def test_run_corners_jobs_semantics_after_the_cap(self):
        """``-j 0`` was the pre-#626 "unset" sentinel (``default=0`` plus an
        ``or`` fallback made it mean 8-wide). It now reaches
        ``runner.run_grid``, which runs serially for ``jobs <= 1`` -- a safe
        landing, asserted deliberately rather than left incidental."""
        ap = cli.build_parser()
        self.assertEqual(
            ap.parse_args(["smoke-bias"]).jobs, klt_grid.DEFAULT_JOBS)
        self.assertEqual(ap.parse_args(["smoke-bias", "-j", "8"]).jobs, 8)
        self.assertEqual(ap.parse_args(["smoke-bias", "-j", "0"]).jobs, 0)


class LocalCliRecordScratchCleanupTests(unittest.TestCase):
    """Issue #802: a stored record consumes only its own staged scratch.

    ``sim/.work/.stage/<slug>/`` is shared by every record id of a bench.
    ``cli.run`` used to rmtree the whole bench tree after storing one record,
    which erased a sibling staged run's only copy -- including a batch run
    left pending for a later mint. End to end over ``cli.run`` with the grid
    stubbed and the store faked, per this file's no-PDK/no-ngspice contract.
    """

    SLUG = "line-regulation"
    SIB = "20261121-zz-sibl-0bedeca"

    #: Stubbed measurements, one per ``tb.json`` measure name and inside every
    #: check bound, so the record passes and ``run`` reaches the store and
    #: cleanup path with ``EXIT_OK``.
    MEAS = {
        "vout_1ma_lo": 1.8, "vout_1ma_hi": 1.8, "vout_50ma_lo": 1.8,
        "vout_50ma_hi": 1.8, "line_reg_1ma_mvpv": 1.0, "line_reg_50ma_mvpv": 1.0,
        "iload_err_max_ua": 0.1,
    }

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        # Cleanups run in reverse order: the caller's cwd is restored before
        # the temp repo is deleted, including on failure. Entering the fixture
        # keeps the bare-slug argument resolving against this repo instead of
        # a real bench that happens to sit under the process cwd (#805).
        self.addCleanup(os.chdir, Path.cwd())
        self.repo = Path(td.name).resolve()
        os.chdir(self.repo)
        shutil.copytree(SIM_DIR / self.SLUG / "testbench",
                        self.repo / "sim" / self.SLUG / "testbench")
        self.exp = self.repo / "sim" / self.SLUG
        self.put_objects: dict = {}
        self._patch(cli, "REPO_ROOT", self.repo)
        self._patch(cli, "SIM_DIR", self.repo / "sim")
        self._patch(cli, "WORK_DIR", self.repo / "sim" / ".work")
        self._patch(cli, "STAGE_DIR", self.repo / "sim" / ".work" / ".stage")
        self._patch(cli, "find_pdk", lambda: fake_pdk(self.repo / "pdk"))
        self._patch(runner, "ngspice_version", lambda: "ngspice-46 (stubbed)")
        self._patch(runner, "ngspice_binary_sha256", lambda: "a" * 64)
        self._patch(store_mod, "preflight", lambda *_a, **_k: None)
        self._real_put = store_mod.put_files
        self._patch(store_mod, "put_files", self._fake_store_put)
        self._patch(kr, "REPO", self.repo)
        self._stage_sibling()

    def _patch(self, obj, name, value):
        old = getattr(obj, name)
        setattr(obj, name, value)
        self.addCleanup(lambda: setattr(obj, name, old))

    def _fake_store_put(self, files, root, **_kw):
        return self._real_put(files, root, run=fake_klt(self.put_objects))

    def _stage_sibling(self):
        """A second, batch-run record id staged for the same bench, in the
        layout ``klt_run.py`` leaves behind (same bytes as
        ``test_klt_record.StoreRun._stage``)."""
        corner = ta.stage_corner_dir(self.repo, self.SLUG, self.SIB)
        (corner / "new").mkdir(parents=True, exist_ok=True)
        (corner / "new" / "klt-report.json").write_text(json.dumps(
            {"corner_count": 1, "environment": {"remote": {
                "job_id": "klt-sim-1", "instance_type": "c7i.8xlarge", "state": "done",
                "worker_environment": {"pdk": {"models_staged": True,
                                               "stamp_text": "open_pdks c6d73a3"}}}}}))
        (corner / "new" / "tt_27c_3.30v.log").write_text("ngspice log bytes\n")
        (corner / "summary.csv").write_text(
            "dut,corner,line_reg_pct_per_v,status,diagnostics,pass\n"
            "new,tt_27c_3.30v,0.01,pass,,True\n")

    def _stub_grid(self):
        def grid(tb, pdk, points, workdir, jobs=1, timeout_s=None,
                 on_result=None, log_dir=None):
            log_dir.mkdir(parents=True, exist_ok=True)
            results = []
            for point in points:
                (log_dir / f"{point.corner_id}.log").write_text("stubbed ngspice log\n")
                result = runner.PointResult(
                    point=point, status="ok", measurements=dict(self.MEAS))
                results.append(result)
                if on_result is not None:
                    on_result(result)
            return results
        return grid

    def test_a_stored_record_consumes_only_its_own_scratch(self):
        args = cli.build_parser().parse_args(
            [self.SLUG, "--subset-reason", "two-record staging-cleanup test",
             "-j", "1"])
        with unittest.mock.patch.object(runner, "run_grid", self._stub_grid()), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.run(args), cli.EXIT_OK)
        (rid_md,) = (self.exp / "records").glob("*.md")
        rid = rid_md.stem
        self.assertTrue(
            (self.repo / "manifests/artifacts" / f"{self.SLUG}-{rid}.manifest.json").is_file(),
            "the run never reached the store: the cleanup path was not exercised")
        stage_exp = ta.stage_experiment_dir(self.repo, self.SLUG)
        # The stored record's own scratch is consumed: its corner logs, its
        # netlist snapshot and its staged Markdown record.
        self.assertFalse((stage_exp / report.CORNERS_DIR / rid).exists())
        self.assertFalse((stage_exp / report.SNAPSHOT_DIR / f"{rid}.spice").exists())
        self.assertFalse((stage_exp / report.RECORDS_DIR / f"{rid}.md").exists())
        # The sibling staged batch run survived, and still mints.
        sibling = ta.stage_corner_dir(self.repo, self.SLUG, self.SIB)
        self.assertTrue((sibling / "summary.csv").is_file())
        self.assertTrue((sibling / "new" / "tt_27c_3.30v.log").is_file())
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(kr.main([self.SLUG, "--record-id", self.SIB]), 0)
        self.assertTrue((self.exp / "records" / f"{self.SIB}.md").is_file())


if __name__ == "__main__":
    unittest.main()
