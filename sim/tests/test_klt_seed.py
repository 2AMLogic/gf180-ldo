#!/usr/bin/env python3
"""Unit tests for sim/harness/klt_seed.py. No PDK, ngspice or klt required.

    python3 -m unittest sim/tests/test_klt_seed.py -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from harness import klt_seed as ks  # noqa: E402

RAW = """Title: probe
Date: irrelevant
Plotname: DC transfer characteristic
Flags: real
No. Variables: 4
No. Points: 2
Variables:
\t0\tv(v-sweep)\tvoltage
\t1\tv(vout)\tvoltage
\t2\ti(vlmeas)\tcurrent
\t3\tv(xdut.fb)\tvoltage
Values:
0\t0.000000000000000e+00
\t1.100000000000000e+00
\t0.000000000000000e+00
\t1.100000000000000e+00
1\t5.000000000000000e-02
\t1.799481473000000e+00
\t5.000000000000000e-02
\t1.199660000000000e+00
"""


class Numbers(unittest.TestCase):
    def test_spice_scale_suffixes(self):
        self.assertEqual(ks.spice_number("50m"), 0.05)
        self.assertEqual(ks.spice_number("1k"), 1000.0)
        self.assertEqual(ks.spice_number("2.97"), 2.97)
        self.assertEqual(ks.spice_number("1e-3"), 1e-3)
        self.assertEqual(ks.spice_number("1MEG"), 1e6)
        for bad in ("50x", "vout", "", "1 2"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                ks.spice_number(bad)


class Deck(unittest.TestCase):
    def test_the_bench_body_runs_under_the_corner_with_the_sweep(self):
        deck = ks.continuation_deck(Path("/pdk/sm141064.ngspice"), ("ss", "res_ss"), -40, "vsup", 2.97,
                                    ["vilc", "0", "50m", "1m"])
        self.assertIn('.lib "/pdk/sm141064.ngspice" ss\n.lib "/pdk/sm141064.ngspice" res_ss\n', deck)
        self.assertIn('.include "body.spice"\n.temp -40\n.control\n', deck)
        self.assertIn("alter vsup=2.97\ndc vilc 0 50m 1m\n", deck)
        self.assertTrue(deck.rstrip().endswith("quit\n.endc\n.end"))


class Raw(unittest.TestCase):
    def test_the_last_point_is_read_and_every_point_must_be_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "seed.raw"
            raw.write_text(RAW)
            last, n = ks.last_point(raw)
            self.assertEqual(n, 2)
            self.assertEqual(last, {"v(v-sweep)": 0.05, "v(vout)": 1.799481473, "i(vlmeas)": 0.05,
                                    "v(xdut.fb)": 1.19966})
            raw.write_text(RAW.rstrip("\n").rsplit("\n", 1)[0] + "\n")     # the last point truncated
            with self.assertRaises(SystemExit):
                ks.last_point(raw)

    def test_only_node_voltages_become_pairs_six_to_a_card(self):
        volts = {"v(v-sweep)": 0.05, **{f"v(n{k})": float(k) for k in range(7)}, "i(vlmeas)": 0.05}
        text = ks.seed_text(volts, ["header line"])
        lines = text.splitlines()
        self.assertEqual(lines[0], "* header line")
        self.assertEqual(lines[1], "v(n0)=0 v(n1)=1 v(n2)=2 v(n3)=3 v(n4)=4 v(n5)=5")
        self.assertEqual(lines[2], "v(n6)=6")
        self.assertTrue(text.endswith("\n"))


class Cli(unittest.TestCase):
    def test_everything_but_one_point_is_refused_before_anything_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "body.spice"
            body.write_text(".include \"dut.spice\"\n")
            (Path(tmp) / "dut.spice").write_text(".end\n")
            out = Path(tmp) / "seed.txt"
            common = ["--body", str(body), "--sweep", "vilc", "0", "50m", "1m", "--out", str(out)]
            with self.assertRaises(SystemExit):
                ks.main([*common, "--only", "nope,-40,2.97"])
            with self.assertRaises(SystemExit) as cm:
                ks.main(["--only", "ss,-40,2.97", "--body", f"{tmp}/nowhere.spice", "--sweep", "vilc",
                         "0", "50m", "1m", "--out", str(out)])
            self.assertIn("not a staged klt request", str(cm.exception))
            out.write_text("v(vout)=1.8\n")
            with self.assertRaises(SystemExit) as cm:
                ks.main([*common, "--only", "ss,-40,2.97"])
            self.assertIn("refusing to overwrite", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
