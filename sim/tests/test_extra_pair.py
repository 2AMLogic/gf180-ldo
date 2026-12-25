#!/usr/bin/env python3
"""Unit tests for sim/soft-start/testbench/extra_pair.py. No PDK, ngspice or klt required.

    python3 -m unittest sim/tests/test_extra_pair.py -v
"""

from __future__ import annotations

import csv
import io
import sys
import tempfile
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
REPO = SIM_DIR.parent
DRIVER = SIM_DIR / "soft-start" / "testbench" / "extra_pair.py"
sys.path.insert(0, str(SIM_DIR))
from harness.loader import load_script  # noqa: E402

ep = load_script("ss_extra_pair", DRIVER)

HEADER = ["dut", "corner", "cout", "esr", "rload", "slope_vpms", "t_startup_ms", "status", "diagnostics"]
CFG = ("4.7u", "0.5", "36")


def _csv(rows: list[tuple]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(HEADER)
    w.writerows(rows)
    return buf.getvalue()


class Verdicts(unittest.TestCase):
    def _rows(self, text: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary.csv"
            path.write_text(text)
            return ep.load(str(path))

    def test_faster_than_the_ideal_source_is_the_worse_direction(self):
        rows = self._rows(_csv([
            ("new", "ss_-40c_2.97v", *CFG, 1.2814, 1.2940, "pass", ""),
            ("baseline", "ss_-40c_2.97v", *CFG, 1.2810, 1.2938, "pass", ""),   # +3e-4: no worse
            ("new", "ff_125c_2.97v", *CFG, 2.0021, 0.9000, "pass", ""),
            ("baseline", "ff_125c_2.97v", *CFG, 2.0000, 0.9001, "pass", ""),   # +1.05e-3: worse
            ("new", "tt_27c_3.63v", *CFG, 1.5000, 1.0000, "pass", ""),
            ("baseline", "tt_27c_3.63v", *CFG, 1.6000, 1.0000, "pass", ""),   # slower: no worse
        ]))
        by = {p["point"][0]: p["verdict"] for p in ep.verdicts(rows, 1e-3)}
        self.assertEqual(by, {"ss_-40c_2.97v": "no worse", "ff_125c_2.97v": "worse", "tt_27c_3.63v": "no worse"})

    def test_a_point_either_dut_did_not_solve_is_listed_not_dropped(self):
        rows = self._rows(_csv([
            ("new", "tt_-40c_3.63v", *CFG, None, None, "error", "batch_job_timeout"),
            ("baseline", "ss_125c_2.97v", *CFG, 1.3000, 1.0000, "pass", ""),
        ]))
        points = ep.verdicts(rows, 1e-3)
        self.assertEqual([p["point"][0] for p in points], ["ss_125c_2.97v", "tt_-40c_3.63v"])
        self.assertEqual({p["verdict"] for p in points}, {"unsolved"})

    def test_the_table_counts_both_readings_and_names_the_tolerance(self):
        rows = self._rows(_csv([
            ("new", "ss_-40c_2.97v", *CFG, 1.2813, 1.2940, "pass", ""),
            ("baseline", "ss_-40c_2.97v", *CFG, 1.2810, 1.2938, "pass", ""),
            ("new", "ff_125c_2.97v", *CFG, 2.0021, 0.9000, "pass", ""),
            ("baseline", "ff_125c_2.97v", *CFG, 2.0000, 0.9001, "pass", ""),
            ("new", "tt_-40c_3.63v", *CFG, None, None, "error", ""),
            ("baseline", "tt_-40c_3.63v", *CFG, 1.1000, 1.2000, "pass", ""),
        ]))
        text = ep.render(ep.verdicts(rows, 1e-3), 1e-3)
        self.assertIn("| `ss_-40c_2.97v` | 4.7u | 0.5 | 36 | 1.2813 | 1.2810 | +0.00030 | no worse |", text)
        self.assertIn("| `tt_-40c_3.63v` | 4.7u | 0.5 | 36 | — | 1.1000 | — | unsolved |", text)
        self.assertIn("3 points: 1 no worse at a tolerance of 0.001 relative, 1 worse, 1 unsolved.", text)
        self.assertIn("0 solved points have the servo at or below the ideal source exactly", text)
        self.assertIn("largest |delta t_startup| is 0.00020 ms.", text)

    def test_main_prints_the_table_and_refuses_an_empty_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary.csv"
            path.write_text(_csv([
                ("new", "ss_-40c_2.97v", *CFG, 1.2810, 1.2940, "pass", ""),
                ("baseline", "ss_-40c_2.97v", *CFG, 1.2810, 1.2940, "pass", ""),
            ]))
            out, err = io.StringIO(), io.StringIO()
            sys.stdout, sys.stderr, held = out, err, sys.stdout
            try:
                self.assertEqual(ep.main([str(path)]), 0)
                path.write_text(_csv([]))
                self.assertEqual(ep.main([str(path)]), 1)
            finally:
                sys.stdout, sys.stderr = held, sys.__stderr__
        self.assertIn("| `ss_-40c_2.97v` |", out.getvalue())


if __name__ == "__main__":
    unittest.main()
