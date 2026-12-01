#!/usr/bin/env python3
"""Tests for sim/check_record_host_paths.py (issue #413).

The gate-level contract -- which records are scanned, the merge-queue
``--base`` refusals -- is ``RecordGateContract`` in
sim/tests/test_record_selection.py, shared with
sim/tests/test_check_record_reading.py (#939); what stays here is this
gate's own rule. Synthetic paths only; no ngspice, KLayout, or PDK.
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

crhp = load_script(
    "check_record_host_paths", REPO / "sim" / "check_record_host_paths.py")

BAD = "log at /home/alice/work/run.log\n"
GOOD = "log at sim/psrr-dc/run.log\n"


class HostPathGuardTests(RecordGateContract, unittest.TestCase):
    GATE_MODULE = crhp
    BAD_RECORD = BAD
    GOOD_RECORD = GOOD

    def test_macos_style_path_fails(self):
        self.assertEqual(self.run_gate({self.LAYOUT: "/Users/bob/x\n"}), 1)


if __name__ == "__main__":
    unittest.main()
