#!/usr/bin/env python3
"""Unit tests for the record staging, append-only output guard and fail-closed
driver preamble behind every ``klt sim`` driver. No PDK, no ngspice and no
fleet required: every store probe is injected, and no driver here gets past
its guard.

Issue #975 moved that subsystem out of ``sim/harness/tb_adapter.py`` into the
leaf sibling ``sim/harness/record_staging.py``. These tests still reach every
moved symbol through ``tb_adapter.<name>``, which is the surface the split
promised to keep; ``RecordStagingBoundaryTests`` holds the structure that
makes it a split rather than a copy.

    python3 -m unittest sim/tests/test_record_staging.py -v
"""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from harness import cli, klt_record as kr, record_staging  # noqa: E402
from harness import report  # noqa: E402
from harness import tb_adapter as ta  # noqa: E402
from harness.loader import load_script  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ngspice_provenance import top_level_names  # noqa: E402

REPO = SIM_DIR.parent

#: The staging / refusal surface issue #975 moved out of ``tb_adapter``.
MOVED_SYMBOLS = {
    "EXIT_NOT_STORED",
    "stage_experiment_dir",
    "stage_corner_dir",
    "consume_staged_record",
    "PROTECTED_OUT",
    "refuse_protected_out",
    "refuse_unstorable_run",
    "refuse_committed_record",
    "begin_run",
    "print_staged",
}

#: Top-level imports that served only the moved definitions.
MOVED_TB_ADAPTER_IMPORTS = {"fnmatch", "shutil", "check_append_only"}


class RefuseProtectedOut(unittest.TestCase):
    """Issue #686: the shared append-only output guard beside
    ``stage_corner_dir``. Every driver that accepts a caller-chosen output
    path refuses one resolving inside the protected trees -- including a
    tree that does not exist yet and a ``..`` route that lands inside one --
    while scratch (the staging default or a path outside the repo) is still
    honoured."""

    def test_protected_prefixes_are_derived_not_hand_copied(self):
        import check_append_only as cao
        expected = tuple(p[:-2] for p in cao.PROTECTED if p.endswith("/*"))
        self.assertEqual(ta.PROTECTED_OUT, expected)
        self.assertIn("layout/records", expected, "layout/records is never scratch either")

    def test_each_protected_tree_refuses_even_before_it_exists(self):
        for pat in ta.PROTECTED_OUT:
            with self.assertRaises(SystemExit) as cm:
                ta.refuse_protected_out(REPO, REPO / pat.replace("*", "20261117-zz-guard"))
            msg = str(cm.exception)
            self.assertIn("append-only tree", msg)
            self.assertIn("stage_corner_dir", msg)
            self.assertIn("run_store_evidence.py", msg)

    def test_a_dotdot_path_that_resolves_inside_is_refused(self):
        with self.assertRaises(SystemExit):
            ta.refuse_protected_out(REPO, REPO / "sim/soft-start/testbench/../corners/20261117-zz")

    def test_the_tree_itself_is_refused_like_a_path_under_it(self):
        with self.assertRaises(SystemExit):
            ta.refuse_protected_out(REPO, REPO / "sim/soft-start/corners")

    def test_scratch_is_accepted(self):
        stage = ta.stage_corner_dir(REPO, "soft-start", "zz-guard")
        ta.refuse_protected_out(REPO, stage)
        ta.refuse_protected_out(REPO, REPO / "sim/.work/scratch/zz-guard")
        with tempfile.TemporaryDirectory() as td:
            ta.refuse_protected_out(REPO, Path(td) / "outside-repo")

    def test_flag_and_slug_shape_the_refusal_message(self):
        with self.assertRaises(SystemExit) as cm:
            ta.refuse_protected_out(REPO, REPO / "sim/soft-start/corners/zz",
                                    flag="--dest", slug="soft-start")
        msg = str(cm.exception)
        self.assertIn("--dest", msg)
        self.assertIn("'soft-start'", msg)
        self.assertIn("run_store_evidence.py soft-start", msg)


class SharedDriverPreamble(unittest.TestCase):
    """Issue #927: the fail-closed preamble (stage -> committed-record guard ->
    store probe) and the staging banner every hand-rolled ``klt sim`` driver
    opened and closed with, defined once in ``tb_adapter`` instead of once per
    driver."""

    def setUp(self):
        import io
        self.out = io.StringIO()
        self.err = io.StringIO()

    def _begin(self, rid, preflight, only=None, slug="zz-preamble"):
        import contextlib
        import shutil
        self.addCleanup(shutil.rmtree, SIM_DIR / ".work" / ".stage" / slug, ignore_errors=True)
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            return ta.begin_run(REPO, slug, rid, only, preflight)

    def test_a_fresh_record_stages_then_probes_the_store_once(self):
        seen = []
        dest, refused = self._begin("zz-fresh", lambda repo: seen.append(repo))
        self.assertEqual(refused, None)
        self.assertEqual(dest, ta.stage_corner_dir(REPO, "zz-preamble", "zz-fresh"))
        self.assertEqual(seen, [REPO])

    def test_a_committed_record_is_refused_before_the_store_is_probed(self):
        def explode(repo):
            raise AssertionError("a committed record id must be refused before the store is probed")

        existing = sorted(p for p in (SIM_DIR / "soft-start" / "corners").iterdir() if p.is_dir())[0].name
        with self.assertRaises(SystemExit) as cm:
            ta.begin_run(REPO, "soft-start", existing, None, explode)
        self.assertEqual(str(cm.exception),
                         f"sim/soft-start/corners/{existing}/ already exists; append-only evidence "
                         "is never rewritten -- choose another --record-id")

    def test_the_committed_guard_reads_the_repo_it_is_given(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            self.assertIsNone(ta.refuse_committed_record(repo, "zz-slug", "r1"))
            (repo / "sim" / "zz-slug" / "corners" / "r1").mkdir(parents=True)
            with self.assertRaises(SystemExit) as cm:
                ta.refuse_committed_record(repo, "zz-slug", "r1")
            self.assertEqual(str(cm.exception),
                             "sim/zz-slug/corners/r1/ already exists; append-only evidence "
                             "is never rewritten -- choose another --record-id")

    def test_an_unstorable_run_returns_the_refusal_having_written_nothing(self):
        from harness import evidence_store as es

        def refuse(repo):
            raise es.StoreError("no artifact broker configured ($KLT_ARTIFACT_BROKER is unset)")

        dest, refused = self._begin("zz-refused", refuse)
        self.assertEqual(refused, ta.EXIT_NOT_STORED)
        self.assertFalse(dest.exists())
        self.assertIn("EVIDENCE STORE UNAVAILABLE", self.err.getvalue())

    def test_an_only_debug_point_needs_no_store(self):
        def explode(repo):
            raise AssertionError("--only must not probe the store")

        dest, refused = self._begin("zz-only", explode, only="tt,27,3.30")
        self.assertEqual(refused, None)
        self.assertEqual(dest, ta.stage_corner_dir(REPO, "zz-preamble", "zz-only"))

    def test_the_banner_names_the_stage_dir_and_the_mint_command(self):
        import contextlib
        dest = ta.stage_corner_dir(REPO, "current-limit", "zz-banner")
        with contextlib.redirect_stdout(self.out):
            ta.print_staged(dest, "current-limit", "zz-banner")
        self.assertEqual(self.out.getvalue().splitlines(),
                         [f"staged  : {dest} (not evidence yet)",
                          f"mint it : python3 sim/run_store_evidence.py current-limit zz-banner "
                          f"{dest} --summary <summary.md> --kind corners",
                          "         (<summary.md> is the run's hand-written Markdown record, not "
                          "summary.csv; the store commits it as "
                          "sim/current-limit/corners/zz-banner.md)"])

    def test_the_note_sits_between_the_stage_line_and_the_mint_line(self):
        import contextlib
        note = ("shards  : still to run for this record -- --part extra --process sf\n"
                "          mint only once, after the last shard")
        with contextlib.redirect_stdout(self.out):
            ta.print_staged(Path("/d"), "soft-start", "r1", note, csv="summary-tt.csv")
        lines = self.out.getvalue().splitlines()
        self.assertEqual(lines[0], "staged  : /d (not evidence yet)")
        self.assertEqual(lines[1:3], note.splitlines())
        self.assertTrue(lines[3].startswith("mint it : python3 sim/run_store_evidence.py soft-start r1 /d"))
        self.assertEqual(lines[4], "         (<summary.md> is the run's hand-written Markdown record, not "
                                   "summary-tt.csv; the store commits it as "
                                   "sim/soft-start/corners/r1.md)")

    def test_no_csv_clause_when_the_driver_writes_no_summary(self):
        import contextlib
        with contextlib.redirect_stdout(self.out):
            ta.print_staged(Path("/d"), "soft-start", "r1", csv=None)
        self.assertEqual(self.out.getvalue().splitlines()[-1],
                         "         (<summary.md> is the run's hand-written Markdown record; the store "
                         "commits it as sim/soft-start/corners/r1.md)")

    def test_no_driver_keeps_its_own_copy_of_the_guard(self):
        """The point of the hoist: the message has one owner, ``tb_adapter``."""
        offenders = [str(p) for p in SIM_DIR.glob("*/testbench/*.py")
                     if "append-only evidence is never rewritten" in p.read_text()]
        self.assertEqual(offenders, [])


class DriverRefusalBeforeMkdir(unittest.TestCase):
    """Issue #695: the three drivers that still took a caller-chosen output
    path refuse one resolving inside an append-only tree *before* their
    ``mkdir`` -- the #692 Judge pass measured ``peak_probe.py`` creating the
    directory and landing 14.1 MB of raw bytes under ``corners/``. The
    refusal fires before any PDK, ngspice or fleet resource is consulted, so
    these are hermetic: no driver gets past its guard."""

    def _driver(self, name, rel):
        return load_script(name, SIM_DIR / rel)

    def _assert_refused(self, cm, out, flag):
        msg = str(cm.exception)
        self.assertIn("append-only tree", msg)
        self.assertIn(flag, msg)
        self.assertIn("run_store_evidence.py", msg)
        self.assertFalse(out.exists(), "the refusal must precede the mkdir")

    def test_peak_probe_refuses_a_protected_out_before_mkdir(self):
        peak_probe = self._driver("peak_probe_695",
                                  "soft-start/testbench/peak_probe.py")
        out = REPO / "sim/soft-start/corners/20261117-zz-695-probe"
        with mock.patch.object(sys, "argv",
                               ["peak_probe.py", "--out", str(out)]):
            with self.assertRaises(SystemExit) as cm:
                peak_probe.main()
        self._assert_refused(cm, out, "--out")

    def test_peak_analyze_refuses_a_protected_out_before_mkdir(self):
        peak_analyze = self._driver("peak_analyze_695",
                                    "soft-start/testbench/peak_analyze.py")
        out = REPO / "sim/soft-start/corners/20261117-zz-695-analyze"
        with self.assertRaises(SystemExit) as cm:
            peak_analyze.main(["--dat-dir", "/tmp/p351", "--out", str(out)])
        self._assert_refused(cm, out, "--out")

    def test_ab_loop_stability_refuses_a_protected_out_dir_before_mkdir(self):
        ab = self._driver("ab_loop_stability_695",
                          "toolchain-portability/testbench/ab_loop_stability.py")
        out = REPO / "sim/toolchain-portability/corners/20261117-zz-695-ab"
        argv = ["ab_loop_stability.py", "--build", "t=/bin/true",
                "--out-dir", str(out)]
        with mock.patch.object(sys, "argv", argv):
            with self.assertRaises(SystemExit) as cm:
                ab.main()
        self._assert_refused(cm, out, "--out-dir")


class ConsumeStagedRecord(unittest.TestCase):
    """Issue #802: a publication removes its own record's scratch -- corner
    directory and netlist snapshot -- and nothing else in the bench's tree."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.repo = Path(td.name).resolve()

    def test_consumes_the_records_corner_dir_and_snapshot_and_leaves_a_sibling(self):
        for rid in ("zz-done", "zz-waiting"):
            corner = ta.stage_corner_dir(self.repo, "zz-consume", rid)
            corner.mkdir(parents=True)
            (corner / "tt_27c_3.30v.log").write_text("log\n")
            snap = (ta.stage_experiment_dir(self.repo, "zz-consume") / report.SNAPSHOT_DIR
                    / f"{rid}.spice")
            snap.parent.mkdir(parents=True, exist_ok=True)
            snap.write_text("* deck\n")
        ta.consume_staged_record(self.repo, "zz-consume", "zz-done")
        stage_exp = ta.stage_experiment_dir(self.repo, "zz-consume")
        self.assertFalse(ta.stage_corner_dir(self.repo, "zz-consume", "zz-done").exists())
        self.assertFalse((stage_exp / report.SNAPSHOT_DIR / "zz-done.spice").exists())
        self.assertTrue((ta.stage_corner_dir(self.repo, "zz-consume", "zz-waiting")
                         / "tt_27c_3.30v.log").is_file())
        self.assertTrue((stage_exp / report.SNAPSHOT_DIR / "zz-waiting.spice").is_file())

    def test_extra_scratch_the_caller_staged_is_consumed_too(self):
        extra = ta.stage_experiment_dir(self.repo, "zz-consume") / "records" / "zz-extra.md"
        extra.parent.mkdir(parents=True)
        extra.write_text("# staged record\n")
        ta.consume_staged_record(self.repo, "zz-consume", "zz-extra", extra_scratch=(extra,))
        self.assertFalse(extra.exists())


class RecordStagingBoundaryTests(unittest.TestCase):
    """Issue #975: the staging / refusal subsystem is a sibling the request
    compiler re-exports, not a copy the compiler still owns, and the local
    runner and the record publisher import the sibling directly. Same shape as
    ``ProvenanceBoundaryTests`` (issue #930) and ``RecordWriterBoundaryTests``
    (issue #934)."""

    def test_the_sibling_declares_exactly_the_symbols_moved_out_of_the_adapter(self):
        self.assertEqual(set(record_staging.__all__), MOVED_SYMBOLS)

    def test_the_sibling_defines_every_moved_symbol_itself(self):
        """What it declares, it owns: nothing in ``__all__`` is itself a
        re-export from somewhere else."""
        self.assertEqual(set(record_staging.__all__) - top_level_names(record_staging), set())

    def test_every_moved_symbol_is_reachable_through_the_adapter(self):
        """``tb_adapter.<name>`` still reaches each moved symbol: the same
        object, which is the surface the item-9 attested ``klt_run.py``
        drivers and the standalone ``testbench/*.py`` drivers import."""
        for name in sorted(MOVED_SYMBOLS):
            with self.subTest(symbol=name):
                self.assertIs(getattr(ta, name), getattr(record_staging, name))

    def test_the_adapter_no_longer_defines_any_moved_symbol(self):
        """A split moves code; a copy would leave the originals behind."""
        self.assertEqual(top_level_names(ta) & MOVED_SYMBOLS, set())

    def test_the_adapter_keeps_none_of_the_staging_only_imports(self):
        """``top_level_names`` cannot see an import, so the live module is
        checked: ``fnmatch`` / ``shutil`` / ``check_append_only`` served only
        the moved definitions."""
        for name in sorted(MOVED_TB_ADAPTER_IMPORTS):
            with self.subTest(import_=name):
                self.assertFalse(hasattr(ta, name))

    def test_the_not_stored_exit_code_has_one_owner(self):
        """``cli`` and ``klt_record`` bind ``record_staging.EXIT_NOT_STORED``
        rather than spelling ``10`` again. Identity alone cannot tell (CPython
        caches small ints), so each binding's source is read as well."""
        for module in (ta, cli, kr):
            with self.subTest(module=module.__name__):
                self.assertIs(module.EXIT_NOT_STORED, record_staging.EXIT_NOT_STORED)
        for module in (cli, kr):
            with self.subTest(module=module.__name__):
                bindings = [node.value for node in ast.parse(Path(module.__file__).read_text()).body
                            if isinstance(node, ast.Assign)
                            and any(isinstance(t, ast.Name) and t.id == "EXIT_NOT_STORED" for t in node.targets)]
                self.assertEqual([ast.unparse(b) for b in bindings], ["record_staging.EXIT_NOT_STORED"])

    def test_the_local_runner_and_the_publisher_reach_the_sibling_not_the_adapter(self):
        for module in (cli, kr):
            with self.subTest(module=module.__name__):
                self.assertTrue(hasattr(module, "record_staging"))
                self.assertFalse(hasattr(module, "tb_adapter"), "import the staging sibling directly")
        self.assertFalse(hasattr(cli, "STAGE_DIR"), "the stage paths come from the sibling")

    def _harness_modules_loaded_by(self, statement: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; " + statement + "; "
                "print('\\n'.join(sorted(m for m in sys.modules if m.startswith('harness.'))))",
            ],
            capture_output=True,
            text=True,
            cwd=str(SIM_DIR),
            check=False,
        )

    def test_importing_the_sibling_loads_no_other_harness_module(self):
        """A leaf, in a fresh interpreter: importing it must not drag the
        request compiler, ``report`` or the store along."""
        result = self._harness_modules_loaded_by("import harness.record_staging")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["harness.record_staging"])

    def test_importing_the_local_runner_does_not_load_the_request_compiler(self):
        """``cli.py`` is the local ``run_corners.py`` runner: it needs the
        staging paths, not ``klt_batch`` and the multi-state ``tb.json``
        compiler."""
        result = self._harness_modules_loaded_by("import harness.cli")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("harness.record_staging", result.stdout.split())
        self.assertNotIn("harness.tb_adapter", result.stdout.split())

    def test_importing_the_publisher_does_not_load_the_request_compiler(self):
        result = self._harness_modules_loaded_by("import harness.klt_record")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("harness.record_staging", result.stdout.split())
        self.assertNotIn("harness.tb_adapter", result.stdout.split())


if __name__ == "__main__":
    unittest.main()
