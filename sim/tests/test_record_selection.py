#!/usr/bin/env python3
"""Tests for sim/record_selection.py, the shared record selector and CLI runner (#854, #939).

sim/check_record_host_paths.py and sim/check_record_reading.py both ask
"which records did this diff add or modify?" and used to answer with two
copies of the same three pathspecs and the same git query -- the Reading
check's copy even carried a comment asking maintainers to keep it
identical. One copy drifting is how a record location silently falls out
of one gate while it stays green, the shape of #413's missed top-level
layout/records/. These tests pin the one shared definition and that both
gates bind *it*, not a private re-implementation.

The tests were hand-copied the same way: each gate suite built its own
throwaway git repo and its own copy of the gate-level contract (which
records are scanned, the merge-queue ``--base`` refusals), and two
resilience checks drifted into only one suite. ``TempRecordRepoMixin`` and
``RecordGateContract`` below are the one copy; both
``sim/tests/test_check_record_*.py`` inherit them. Synthetic records only;
no ngspice, KLayout, or PDK.
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "sim"))
from harness.loader import load_script  # noqa: E402

import record_selection as sel  # noqa: E402

crhp = load_script(
    "check_record_host_paths", REPO / "sim" / "check_record_host_paths.py")
crr = load_script(
    "check_record_reading", REPO / "sim" / "check_record_reading.py")


class TempRecordRepoMixin:
    """A throwaway git repo with one committed historical record ``HIST``.

    A plain mixin (not a TestCase) so unittest discovery never collects the
    abstract base; concrete suites list it before ``unittest.TestCase`` and
    set ``HIST_TEXT``, the content of the record committed as the base.
    """

    HIST = "layout/records/old.md"
    LAYOUT = "layout/records/new.md"
    SIM = "sim/psrr-dc/records/new.md"
    SIGNOFF = "signoff/records/new.md"
    HIST_TEXT = ""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.cwd)
        self.git("init", "-q")
        # No detached background gc/maintenance racing temp-dir cleanup.
        self.git("config", "gc.auto", "0")
        self.git("config", "maintenance.auto", "false")
        self.write(self.HIST, self.HIST_TEXT)
        self.git("add", "-A")
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *a):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
            check=True, capture_output=True, text=True).stdout

    def commit(self, msg):
        self.git("commit", "-q", "-m", msg)

    def write(self, rel, text, newline=None):
        p = Path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, newline=newline)

    def commit_pr(self, files, remove=()):
        """Stage ``files`` and the deletion of ``remove`` as the PR commit."""
        for rel, text in files.items():
            self.write(rel, text)
        for rel in remove:
            Path(rel).unlink()
        self.git("add", "-A")
        self.commit("pr")


class RecordGateContract(TempRecordRepoMixin):
    """The gate-level contract every record CI gate shares (#743, #854).

    A plain mixin (not a TestCase) so unittest discovery never collects the
    abstract base; concrete suites list it before ``unittest.TestCase`` and
    bind ``GATE_MODULE`` (the loaded gate script), ``BAD_RECORD`` (content
    the gate must reject) and ``GOOD_RECORD`` (content it must accept).
    """

    GATE_MODULE = None
    BAD_RECORD = ""
    GOOD_RECORD = ""

    def setUp(self):
        # The historical record carries the rejecting content, so the
        # modified-HIST test below only has to append a line to re-offend.
        self.HIST_TEXT = self.BAD_RECORD
        super().setUp()

    def call_gate(self, argv):
        """Run the gate's CLI, capturing stdout in ``self.out``."""
        self.out = io.StringIO()
        with contextlib.redirect_stdout(self.out):
            return self.GATE_MODULE.main(argv)

    def run_gate(self, files, remove=()):
        self.commit_pr(files, remove)
        return self.call_gate(["--base", self.base])

    # --- pathspec and diff-filter scoping --------------------------------
    def test_layout_record_fails(self):
        self.assertEqual(self.run_gate({self.LAYOUT: self.BAD_RECORD}), 1)

    def test_sim_record_fails(self):
        self.assertEqual(self.run_gate({self.SIM: self.BAD_RECORD}), 1)

    def test_signoff_record_fails(self):
        self.assertEqual(self.run_gate({self.SIGNOFF: self.BAD_RECORD}), 1)

    def test_failure_summary_names_the_offending_record(self):
        self.assertEqual(self.run_gate({self.LAYOUT: self.BAD_RECORD}), 1)
        # The per-line diagnostics name the path too; this pins the shared
        # runner's own "{files} -- <remedy>" summary.
        self.assertIn(f": {self.LAYOUT} -- ", self.out.getvalue())

    def test_unchanged_historical_record_ignored(self):
        self.assertEqual(self.run_gate({"README.md": "x\n"}), 0)

    def test_modified_historical_record_fails(self):
        self.assertEqual(
            self.run_gate({self.HIST: self.BAD_RECORD + "\nmore\n"}), 1)

    def test_file_outside_pathspecs_not_scanned(self):
        self.assertEqual(self.run_gate({"docs/x.md": self.BAD_RECORD}), 0)

    def test_deleted_record_not_scanned(self):
        # Deletions are append-only's problem (sim/check_append_only.py),
        # not these gates': --diff-filter=AM excludes them, HIST's bad
        # content notwithstanding.
        self.assertEqual(
            self.run_gate({"README.md": "x\n"}, remove=[self.HIST]), 0)

    def test_non_utf8_byte_does_not_crash(self):
        # The shared reader opens with errors="replace".
        Path(self.SIM).parent.mkdir(parents=True, exist_ok=True)
        Path(self.SIM).write_bytes(self.GOOD_RECORD.encode() + b"\xff\n")
        self.git("add", "-A")
        self.commit("pr")
        self.assertEqual(self.call_gate(["--base", self.base]), 0)

    # --- merge-queue bases (issue #743, sky130-comparator@8e33733d) -----
    def test_merge_group_shaped_base_passes(self):
        # ci.yml passes github.event.merge_group.base_sha on merge_group
        # runs: a bare SHA, the same shape self.base already is above.
        self.assertEqual(self.run_gate({self.LAYOUT: self.GOOD_RECORD}), 0)

    def test_merge_group_with_no_base_fails_explicitly(self):
        # github.event.merge_group.base_sha empty: fail closed, never skip.
        self.assertEqual(self.call_gate(["--base", ""]), 2)
        self.assertIn("::error::", self.out.getvalue())
        self.assertIn("merge_group", self.out.getvalue())

    def test_merge_group_with_unavailable_base_fails_explicitly(self):
        self.assertEqual(
            self.call_gate(["--base", "0123456789abcdef0123456789abcdef01234567"]),
            2)
        self.assertIn("git diff", self.out.getvalue())


class SharedSelectorTests(unittest.TestCase):
    def test_pathspecs_are_the_three_record_locations(self):
        # The canary for adding a fourth location: update it here and in
        # sim/record_selection.py only -- both gates follow (issue #854).
        self.assertEqual(
            sel.PATHSPECS,
            ("sim/*/records/*", "signoff/records/*", "layout/records/*"))

    def test_both_gates_bind_the_shared_selector(self):
        # Identity, not equality: a gate that re-defines its own reader or
        # CLI runner -- however equal -- has re-opened the drift these tests
        # exist to close. changed_files and PATHSPECS are bound only by
        # record_selection itself (the gates have no reason to name them
        # once main() delegates to run_record_check), but should one ever
        # re-export either, it must be the shared object, never a private copy.
        for mod in (crhp, crr):
            self.assertIs(mod.read_record_lines, sel.read_record_lines)
            self.assertIs(mod.run_record_check, sel.run_record_check)
            for name in ("changed_files", "PATHSPECS"):
                self.assertIs(getattr(mod, name, getattr(sel, name)),
                              getattr(sel, name))


class ChangedFilesTests(TempRecordRepoMixin, unittest.TestCase):
    HIST_TEXT = "historical evidence\n"

    def select(self, files, remove=()):
        self.commit_pr(files, remove)
        return sel.changed_files(self.base)

    def test_added_records_in_all_three_locations_listed(self):
        found = self.select({self.LAYOUT: "x\n", self.SIM: "x\n",
                             self.SIGNOFF: "x\n"})
        self.assertEqual(
            sorted(found), sorted([self.LAYOUT, self.SIM, self.SIGNOFF]))

    def test_modified_historical_record_listed(self):
        self.assertEqual(self.select({self.HIST: "x\nmore\n"}), [self.HIST])

    def test_unchanged_historical_record_not_listed(self):
        self.assertEqual(self.select({"README.md": "x\n"}), [])

    def test_deleted_record_not_listed(self):
        # Deletions are append-only's problem (sim/check_append_only.py),
        # not these gates': --diff-filter=AM excludes them.
        self.assertEqual(
            self.select({"README.md": "x\n"}, remove=[self.HIST]), [])

    def test_file_outside_pathspecs_not_listed(self):
        self.assertEqual(self.select({"docs/x.md": "x\n"}), [])

    def test_selector_covers_top_level_layout_records(self):
        # #413: a top-level layout/records/ file was once outside the
        # pathspecs, so the gates silently skipped it. Ask git itself
        # whether the shared pathspecs match one.
        self.write(self.LAYOUT, "x\n")
        self.git("add", "-A")
        listed = self.git("ls-files", "--", *sel.PATHSPECS).split()
        self.assertIn(self.LAYOUT, listed)

    def test_unavailable_base_raises(self):
        # The shared CLI runner maps this to the gates' exit-2 "base
        # unavailable" diagnostic; the selector itself must raise, never
        # return [].
        with self.assertRaises(subprocess.CalledProcessError):
            sel.changed_files("0123456789abcdef0123456789abcdef01234567")


if __name__ == "__main__":
    unittest.main()
