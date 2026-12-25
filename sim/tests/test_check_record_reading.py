#!/usr/bin/env python3
"""Tests for sim/check_record_reading.py (issue #606).

The gate-level contract -- which records are scanned, the merge-queue
``--base`` refusals -- is ``RecordGateContract`` in
sim/tests/test_record_selection.py, shared with
sim/tests/test_check_record_host_paths.py (#939); what stays here is this
gate's own rules and its placeholder constant. Synthetic records only; no
ngspice, KLayout, or PDK.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "sim"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness.loader import load_script  # noqa: E402
from test_record_selection import RecordGateContract  # noqa: E402

crr = load_script(
    "check_record_reading", REPO / "sim" / "check_record_reading.py")

HEAD = "# Run 20261113-223722\n\n## Results\n\n| corner | V |\n|---|---|\n"
# The placeholder as sim/harness/klt_record.py:219 actually mints it, built
# from the module constant so the two can never drift apart.
MINTED = HEAD + f"\n## Reading\n\n{crr.PLACEHOLDERS[0]}\n"
EMPTY = HEAD + "\n## Reading\n\n\n   \n"
EMPTY_THEN_HEADING = HEAD + "\n## Reading\n\n## Not done\n\nnothing\n"
WRITTEN = HEAD + "\n## Reading\n\nDropout is 180 mV at 150 mA, within DR-0006.\n"
# sim/soft-start/records/20261105-ss-351-peak-pvt.md's shape: a complete
# hand-written record with no `## Reading` section at all. Must pass.
NO_SECTION = HEAD + "\n## Verdict\n\nPASS\n\n## Coverage\n\nAll 9 PVT corners.\n"


class ReadingSectionGuardTests(RecordGateContract, unittest.TestCase):
    GATE_MODULE = crr
    BAD_RECORD = MINTED
    GOOD_RECORD = WRITTEN

    # --- the placeholder rule -------------------------------------------
    def test_minted_placeholder_fails(self):
        self.assertEqual(self.run_gate({self.SIM: MINTED}), 1)
        self.assertIn(f"{self.SIM}:10:", self.out.getvalue())
        self.assertIn("::error::", self.out.getvalue())

    def test_placeholder_reported_even_without_reading_heading(self):
        self.assertEqual(
            self.run_gate({self.SIM: HEAD + "\n(to be written)\n"}), 1)

    # --- the empty-section rule -----------------------------------------
    def test_blank_reading_body_fails(self):
        self.assertEqual(self.run_gate({self.SIM: EMPTY}), 1)
        self.assertIn("empty body", self.out.getvalue())

    def test_reading_body_that_is_only_the_next_heading_fails(self):
        self.assertEqual(self.run_gate({self.SIM: EMPTY_THEN_HEADING}), 1)

    def test_written_reading_section_passes(self):
        self.assertEqual(self.run_gate({self.SIM: WRITTEN}), 0)

    def test_reading_body_of_only_a_code_fence_passes(self):
        body = HEAD + "\n## Reading\n\n```\nvout = 1.80 V\n```\n"
        self.assertEqual(self.run_gate({self.SIM: body}), 0)

    # --- the asymmetry: no section at all is fine (regression, #606) -----
    def test_record_with_no_reading_section_passes(self):
        self.assertEqual(self.run_gate({self.SIM: NO_SECTION}), 0)

    def test_reading_heading_inside_code_fence_is_not_a_heading(self):
        fenced = HEAD + "\n## Verdict\n\nPASS\n\n```\n## Reading\n```\n"
        self.assertEqual(self.run_gate({self.SIM: fenced}), 0)

    # --- edge cases ------------------------------------------------------
    def test_prose_on_the_heading_line_passes(self):
        inline = HEAD + "\n## Reading: dropout is 180 mV\n\n## Not done\n\nx\n"
        self.assertEqual(self.run_gate({self.SIM: inline}), 0)

    def test_similar_heading_is_not_the_reading_heading(self):
        self.assertEqual(
            self.run_gate({self.SIM: HEAD + "\n## Readings\n\n"}), 0)

    def test_crlf_record_with_placeholder_fails(self):
        self.assertEqual(
            self.run_gate({self.SIM: MINTED.replace("\n", "\r\n")}), 1)

    def test_crlf_record_with_written_reading_passes(self):
        self.assertEqual(
            self.run_gate({self.SIM: WRITTEN.replace("\n", "\r\n")}), 0)

    def test_empty_reading_at_end_of_file_fails(self):
        self.assertEqual(
            self.run_gate({self.SIM: HEAD + "\n## Reading\n"}), 1)


class PlaceholderConstantTests(unittest.TestCase):
    def test_constant_matches_what_klt_record_actually_mints(self):
        """PLACEHOLDERS must track sim/harness/klt_record.py's minting line."""
        minted = (REPO / "sim" / "harness" / "klt_record.py").read_text()
        self.assertIn('"## Reading"', minted)
        self.assertTrue(
            any(f'"{ph}"' in minted for ph in crr.PLACEHOLDERS),
            f"klt_record.py mints a placeholder absent from PLACEHOLDERS "
            f"({crr.PLACEHOLDERS}) -- add it there, the gate's single source "
            f"of truth.")


if __name__ == "__main__":
    unittest.main()
