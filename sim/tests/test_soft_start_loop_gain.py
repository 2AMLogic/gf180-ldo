#!/usr/bin/env python3
"""Unit tests for the soft-start loop-gain sweep driver. No PDK, no ngspice.

    python3 -m unittest discover -s sim/tests -v

Same contract and same shape as ``test_loop_stability.py``: these cover the
parts of ``sim/soft-start-loop-gain/testbench/`` that decide whether a number
becomes a claim in an evidence record -- the landing rule, the derived
injection current, the netlist transforms, the ``device``/``binj`` variant
A/B, the deck template's substitution, the hand-over metrics, the ``klt sim``
batch front end, the anchor cross-check's treatment of an infinite gain
margin, and the fact that the margin semantics are *imported* from
``sim/harness/loop_margin.py`` (the same single source
``sim/loop-stability/`` reads) rather than re-implemented.

**This module is the only copy of those assertions.** Since issue #593,
``sim/soft-start-loop-gain/testbench/selftest.py`` -- the pre-sweep gate
``run.sh`` runs -- delegates its whole second half to this file instead of
restating it, the same way its first half already delegates the extraction's
known-answer test to ``sim/loop-stability/testbench/selftest.py``. So a
property asserted here is enforced in two places at once: in CI (via
``sim/selftest.sh``) and before any sweep (via that selftest). Adding a check
here is the way to put it in front of a sweep; there is no second file to
keep in step, and there should not become one.

The simulation itself is validated against closed-form answers by that same
selftest, which needs ngspice. Nothing here does: no PDK, no simulator.
``TestDutVariantAB`` needs the pre-#195 commit, which is not an ancestor of
`main`, and skips with a named reason where it cannot be fetched.
"""

from __future__ import annotations

import contextlib
import csv
import difflib
import io
import math
import re
import sys
import tempfile
import unittest
import unittest.mock
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace

SIM_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SIM_DIR.parent
sys.path.insert(0, str(SIM_DIR))

_TB = SIM_DIR / "soft-start-loop-gain" / "testbench"
sys.path.insert(0, str(_TB))
import netlist_variants as nv  # noqa: E402
from harness import klt_grid  # noqa: E402
from harness import loop_margin  # noqa: E402
from harness import record_compare  # noqa: E402
from harness.deck import TOKEN_RE  # noqa: E402
from harness.loader import load_script  # noqa: E402

sweep = load_script("ss_loop_gain_sweep", _TB / "sweep.py")

# `sim/loop-stability/`'s own driver, loaded the same way its own test file
# loads it, so the identity assertions below can check BOTH benches read the
# same harness objects (the driver itself no longer reaches into this bench's
# process, so there is no shared module object to compare against any more).
_LS_SWEEP = SIM_DIR / "loop-stability" / "testbench" / "sweep.py"
_ls = load_script("loop_stability_sweep", _LS_SWEEP)

CORE = (REPO_ROOT / "design" / "netlist" / "ldo_core.spice").read_text()


def device_lines(text: str) -> list[str]:
    """The netlist's element lines, with `+` continuations folded in.

    A raw ``splitlines()`` comparison cannot tell "this instance kept every
    parameter it had" from "this instance was severed from its continuation
    lines", because both leave the line *count* alone. Folding first makes
    each element one string, so an equality over this list is a claim about
    whole devices rather than about text rows.
    """
    out: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.startswith("*"):
            continue
        if s.startswith("+") and out:
            out[-1] += " " + s[1:].strip()
        else:
            out.append(s)
    return out


def row(**kw) -> "sweep.Row":
    base = dict(
        corner_id="tt_27c_3.30v", corner="tt", temp_c=27.0, vin_v=3.3,
        iload_a=0.0, ceff_f=1e-6, esr_ohm=0.1, vout_v=0.9, dcgain_db=100.0,
        f0_hz=1e5, phase_at_f0_deg=-120.0, f180_hz=None, gain_at_f180_db=None,
        f0_rising_hz=None, resurgence_db=None, variant="device", phase="ramp",
        ssr_cmd="0.6", ssr_v=0.6, fb_v=1.2, isup_a=1e-3,
        load_model="resistive-36ohm", rload_ohm=36.0,
    )
    base.update(kw)
    return sweep.Row(**base)


def row_from_csv(
    d: Mapping[str, str],
    *,
    num: Callable[[str], float | None],
    allow_missing_gm: bool,
) -> "sweep.Row":
    """Reconstruct a `Row` from one matrix-CSV dict (`csv_row()` read back)."""
    pm, gm = num(d["phase_margin_deg"]), num(d["gain_margin_db"])
    if gm is None and not allow_missing_gm:
        raise ValueError("missing gain_margin_db")
    return row(
        corner_id=d["corner_id"], corner=d["process"],
        temp_c=float(d["temp_c"]), vin_v=float(d["vin_v"]),
        iload_a=float(d["iload_ma"]) * 1e-3,
        ceff_f=float(d["ceff_uf"]) * 1e-6, esr_ohm=float(d["esr_ohm"]),
        vout_v=float(d["vout_v"]), dcgain_db=float(d["dc_loop_gain_db"]),
        f0_hz=num(d["f_crossover_hz"]),
        phase_at_f0_deg=None if pm is None else pm - 180.0,
        f180_hz=num(d["f_180_hz"]),
        gain_at_f180_db=None if gm is None or math.isinf(gm) else -gm,
        resurgence_db=num(d["resurgence_db"]),
        variant=d["variant"], phase=d["phase"],
        ssr_cmd=d["ssr_cmd"], ssr_v=float(d["ssr_v"]),
        fb_v=float(d["fb_v"]), isup_a=float(d["isup_ma"]) * 1e-3,
        load_model=d["load_model"], rload_ohm=float(d["rload_ohm"]),
    )


def anchor_deltas(*pairs: tuple[float, float]) -> list[tuple]:
    """`compare_anchor` over (anchor gain margin, reference gain margin) pairs.

    `inf` on either side is that sweep's "no -180 deg crossing in band".
    Each pair gets its own corner so the points stay distinct.
    """
    rows = [row(corner_id=f"c{i}_27c_3.30v", phase="anchor", ssr_cmd="free",
                f180_hz=None if math.isinf(a) else 1e6,
                gain_at_f180_db=None if math.isinf(a) else -a)
            for i, (a, _) in enumerate(pairs)]
    other = {(r.corner_id, r.ceff_f, r.esr_ohm):
             {"vout_v": 1.8, "f0_hz": 1e5, "pm_deg": 60.0, "gm_db": g}
             for r, (_, g) in zip(rows, pairs)}
    return sweep.compare_anchor(rows, other)


class TestMarginSemanticsAreNotForked(unittest.TestCase):
    """The whole comparability claim of this experiment rests on this."""

    def test_both_benches_read_the_same_harness_bars(self):
        for mod in (sweep, _ls):
            self.assertIs(mod.PM_MIN_DEG, loop_margin.PM_MIN_DEG)
            self.assertIs(mod.GM_MIN_DB, loop_margin.GM_MIN_DB)
            self.assertIs(mod.RESURGENCE_MAX_DB, loop_margin.RESURGENCE_MAX_DB)

    def test_both_benches_read_the_same_harness_ac_band_and_resolution(self):
        for mod in (sweep, _ls):
            self.assertIs(mod.AC_DEC, loop_margin.AC_DEC)
            self.assertIs(mod.F_START, loop_margin.F_START)
            self.assertIs(mod.F_STOP, loop_margin.F_STOP)
        self.assertEqual(sweep.AC_DEC, "400")

    def test_row_inherits_rather_than_restates_the_margin_definitions(self):
        self.assertIs(_ls.Row, loop_margin.Row)
        self.assertTrue(issubclass(sweep.Row, loop_margin.Row))
        for name in ("pm_deg", "gm_db", "passes", "resurges"):
            self.assertIs(getattr(sweep.Row, name), getattr(loop_margin.Row, name),
                          f"{name} is redefined here instead of inherited")

    def test_both_benches_read_the_same_harness_pvt_grid(self):
        for mod in (sweep, _ls):
            self.assertIs(mod.PROCESS_CORNERS, loop_margin.PROCESS_CORNERS)
            self.assertIs(mod.TEMPS_C, loop_margin.TEMPS_C)
        self.assertEqual(sweep.SUPPLY_TOL, 0.10)


class TestLandingRule(unittest.TestCase):
    """A margin about the wrong DC branch is noise dressed up as a number."""

    def test_a_mid_ramp_point_with_fb_at_the_reference_is_accepted(self):
        self.assertEqual(row(vout_v=0.9, fb_v=1.2).landed, "")

    def test_vout_alone_cannot_discriminate_at_the_bottom_of_the_ramp(self):
        # Same VOUT; only FB says which branch this is.
        self.assertEqual(row(ssr_cmd="0", ssr_v=0.0, vout_v=2e-4, fb_v=1.2).landed, "")
        self.assertNotEqual(
            row(ssr_cmd="0", ssr_v=0.0, vout_v=2e-4, fb_v=1.3e-4).landed, "")

    def test_the_unbounded_vout_branch_is_refused(self):
        self.assertNotEqual(row(vout_v=-29.0).landed, "")

    def test_a_runaway_output_is_refused(self):
        self.assertNotEqual(row(vout_v=3.0, fb_v=2.0).landed, "")

    def test_an_unparsable_operating_point_is_refused_not_trusted(self):
        self.assertNotEqual(row(vout_v=float("nan")).landed, "")
        self.assertNotEqual(row(fb_v=float("nan")).landed, "")

    def test_the_anchor_phase_also_holds_loop_stabilitys_settled_rule(self):
        self.assertEqual(row(phase="ramp", vout_v=1.5, fb_v=1.2).landed, "")
        self.assertNotEqual(
            row(phase="anchor", ssr_cmd="free", vout_v=1.5, fb_v=1.2).landed, "")
        self.assertEqual(
            row(phase="anchor", ssr_cmd="free", vout_v=1.799, fb_v=1.2).landed, "")

    def test_the_fb_window_is_a_branch_check_not_an_accuracy_check(self):
        # 10 mV of feedback error is an accuracy question for other benches.
        self.assertEqual(row(fb_v=1.21).landed, "")


class TestDerivedInjectionCurrent(unittest.TestCase):
    def test_it_is_kcl_at_the_feedback_node(self):
        # The current is *derived* rather than measured, so the only tolerance
        # it is entitled to is floating-point noise on a ~3 uA quantity --
        # 1e-18 A, not a round number of decimal places. Anything looser would
        # let a genuinely different expression pass.
        r = row(vout_v=0.9, fb_v=1.2)
        self.assertAlmostEqual(r.iinj_a, 1.2 / 600e3 - (0.9 - 1.2) / 300e3,
                               delta=1e-18)

    def test_it_is_zero_when_the_divider_alone_balances(self):
        # VOUT = 1.5*FB is the no-injection condition of a 300k/600k divider.
        self.assertAlmostEqual(row(vout_v=1.8, fb_v=1.2).iinj_a, 0.0, places=15)

    def test_it_matches_the_designs_own_divider_values(self):
        self.assertIn("Rtop VOUT FB 300k", CORE)
        self.assertIn("Rbot FB VSS 600k", CORE)


class TestNetlistTransforms(unittest.TestCase):
    def test_ssr_promotion_adds_one_port_to_two_subckts_and_one_instance(self):
        out = nv.instrument_core(CORE)
        self.assertIn(nv.CORE_PORTS + " SSR", out)
        self.assertIn(nv.SS_PORTS + " SSR", out)
        self.assertIn(nv.SS_INSTANCE.replace(" ldo_softstart",
                                             " SSR ldo_softstart"), out)
        # ... and changes nothing else.
        self.assertEqual(len(out.splitlines()), len(CORE.splitlines()))

    def test_ssr_promotion_changes_exactly_three_lines_and_no_device(self):
        """The promotion is a *rename*, not a circuit change.

        The line count above is necessary but nowhere near sufficient: a
        transform that also retyped a device, moved a node or changed a
        parameter would keep it. This is the claim the record rests on --
        that every `device` row is a measurement of the committed circuit --
        so it is asserted as an equality over the whole folded element list,
        naming the only three lines allowed to differ. Two of them are port
        lists (not circuitry at all) and the third is the instance line that
        has to match the subckt's.
        """
        out = nv.instrument_core(CORE)
        base_lines, dev_lines = device_lines(CORE), device_lines(out)
        self.assertEqual(len(base_lines), len(dev_lines))
        changed = [(a, b) for a, b in zip(base_lines, dev_lines) if a != b]
        promoted_instance = nv.SS_INSTANCE.replace(" ldo_softstart",
                                                   " SSR ldo_softstart")
        self.assertEqual(
            set(changed),
            {(nv.CORE_PORTS, nv.CORE_PORTS + " SSR"),
             (nv.SS_PORTS, nv.SS_PORTS + " SSR"),
             (nv.SS_INSTANCE, promoted_instance)},
            "the promotion touched something other than the two port lists "
            "and the instance line that must track one of them")
        # Said the other way round, as the property rather than the fixture:
        # no element line changes except Xsoftstart's port list.
        for a, b in changed:
            if a[:1].upper() in ("X", "M", "R", "C", "L", "V", "I", "F", "B"):
                self.assertEqual((a, b), (nv.SS_INSTANCE, promoted_instance),
                                 f"element line {a!r} was modified")

    def test_ssr_promotion_is_refused_if_the_port_list_is_not_what_it_expects(self):
        with self.assertRaises(nv.TransformError):
            nv.instrument_core(CORE.replace(nv.CORE_PORTS, ".subckt ldo_core A B"))

    def test_a_missing_softstart_block_is_an_error_not_a_silent_passthrough(self):
        with self.assertRaises(nv.TransformError):
            nv.instrument_core(nv.SS_BLOCK_RE.sub("", CORE))

    def test_ac_open_moves_one_terminal_and_adds_one_inductor(self):
        # XMpre_b_ss is a real device-level FB coupling that survives #231's
        # revert. Binj_ss (the OTHER real FB coupling post-#231) is a
        # behavioural source and is covered by the B-prefix refusal test
        # below instead -- see issue #234.
        base = nv.instrument_core(CORE)
        out = nv.ac_open(base, "XMpre_b_ss", "FB", "t")
        self.assertIn("Lt FB_t FB " + nv.AC_OPEN_H, out)
        self.assertRegex(out, r"(?m)^XMpre_b_ss FB_t ")
        self.assertEqual(len(out.splitlines()), len(base.splitlines()) + 1)
        # "exactly one" as an equality, not as a line count: exactly one
        # inductor element, and exactly one *other* element differing from
        # the base. An inductor is a short at DC, so with nothing else
        # touched the operating point provably cannot move -- which is the
        # whole DC-inertness claim the attribution rows rest on.
        ol = device_lines(out)
        ind = [l for l in ol if l.lower().startswith("lt ")]
        rest = [l for l in ol if not l.lower().startswith("lt ")]
        self.assertEqual(len(ind), 1)
        base_lines = device_lines(base)
        self.assertEqual(len(rest), len(base_lines))
        diff = [(a, b) for a, b in zip(base_lines, rest) if a != b]
        self.assertEqual(len(diff), 1, f"{len(diff)} element lines moved")
        self.assertEqual(diff[0][0].split()[0], "XMpre_b_ss")
        self.assertEqual(diff[0][1].split()[1], "FB_t")

    def test_ac_open_refuses_a_behavioural_b_prefixed_instance(self):
        """Issue #234: this is the exact `acopen-fb-inj` mistake -- a series
        inductor in front of an ideal current source removes nothing (KCL
        forces the inductor current to equal the source's output at every
        frequency), so the old call applied without raising and measured a
        delta that was zero by construction, not by measurement."""
        base = nv.instrument_core(CORE)
        with self.assertRaises(nv.TransformError):
            nv.ac_open(base, "Binj_ss", "FB", "t")

    def test_ac_open_b_prefix_refusal_is_case_insensitive_and_instance_only(self):
        base = nv.instrument_core(CORE)
        with self.assertRaises(nv.TransformError):
            nv.ac_open(base, "binj_ss", "FB", "t")
        # A device whose NAME merely contains a 'b' is not behavioural --
        # only the type-letter prefix (first character) matters.
        nv.ac_open(base, "XMben_ss", "EN", "t")  # must not raise

    def test_ac_open_puts_the_inductor_after_the_continuation_lines(self):
        # Inserting it between an instance and its `+` continuation truncates
        # the instance's parameter list. This was a real bug. Binj_ss (used
        # above) is a single line with no continuation, so this needs an
        # instance that still has one -- XMpre_b_ss touches FB once and
        # survived the #231 revert.
        base = nv.instrument_core(CORE)
        out = nv.ac_open(base, "XMpre_b_ss", "FB", "t").splitlines()
        i = next(k for k, ln in enumerate(out) if ln.startswith("Lt "))
        self.assertFalse(out[i + 1].startswith("+"))
        self.assertTrue(out[i - 1].startswith("+"))
        # The placement above is the mechanism; this is the consequence it
        # exists to guarantee. A severed instance silently loses its whole
        # parameter tail (ngspice then says `Undefined parameter [nf]`), and
        # the line *count* is identical either way -- so the assertion has to
        # be over the folded element, comparing the parameters it kept.
        folded = device_lines(nv.ac_open(base, "XMpre_b_ss", "FB", "t"))
        rest = [l for l in folded if not l.lower().startswith("lt ")]
        diff = [(a, b) for a, b in zip(device_lines(base), rest) if a != b]
        self.assertEqual(len(diff), 1)
        self.assertEqual(diff[0][0].split()[2:], diff[0][1].split()[2:],
                         "the moved instance lost or gained a parameter")
        self.assertIn("sd=0", diff[0][1])

    def test_ac_open_refuses_an_ambiguous_terminal(self):
        base = nv.instrument_core(CORE)
        with self.assertRaises(nv.TransformError):
            nv.ac_open(base, "XMhold_ss", "VIN", "t")   # VIN appears twice

    def test_ac_open_refuses_an_absent_instance(self):
        with self.assertRaises(nv.TransformError):
            nv.ac_open(nv.instrument_core(CORE), "XNope", "FB", "t")

    def test_ac_short_adds_one_capacitor_inside_the_softstart_subckt(self):
        # HG is a real internal node (the soft-start hold network) and is
        # chosen because it is stable across this cell's injection-element
        # churn: GMSUM, which this test used pre-#234, was deleted by #231
        # and reinstated by #246, which is exactly why it is a bad fixture.
        base = nv.instrument_core(CORE)
        out = nv.ac_short(base, "HG", "VIN", "t")
        self.assertIn("Ct HG VIN " + nv.AC_SHORT_F, out)
        self.assertEqual(len(out.splitlines()), len(base.splitlines()) + 1)
        block = nv.SS_BLOCK_RE.search(out).group(0)
        self.assertIn("Ct HG VIN", block)
        # ... and changes nothing else at all: exactly one capacitor added,
        # every other element byte-identical. A capacitor is an open at DC,
        # so on that equality the operating point cannot move either.
        sl = device_lines(out)
        caps = [l for l in sl if l.lower().startswith("ct ")]
        self.assertEqual(len(caps), 1)
        self.assertEqual([l for l in sl if not l.lower().startswith("ct ")],
                         device_lines(base))

    def test_add_cap_refuses_a_node_absent_from_the_netlist(self):
        """Issue #234: this is the exact `acshort-gmsum` mistake -- GMSUM was
        removed from `ldo_softstart` by #231, and the old call hung a
        capacitor on it anyway: floating, no DC path to ground, coupled to
        nothing in AC, so it applied without raising and measured nothing.

        The absent node is named SYNTHETICALLY here rather than reusing
        GMSUM, because GMSUM came BACK in #246 (DR-0023's cascoded mirror
        re-instates the whole Mgm* chain, mirror node included) and this
        assertion then silently inverted: it started asserting that a node
        which exists is refused, and failed. A guard test must not depend on
        which nodes the design happens to have this month.
        """
        base = nv.instrument_core(CORE)
        absent = "NODE_THAT_IS_NOT_IN_THIS_NETLIST"
        self.assertNotIn(absent, base)
        with self.assertRaises(nv.TransformError):
            nv.add_cap(base, absent, "VIN", nv.AC_SHORT_F, "t")
        with self.assertRaises(nv.TransformError):
            nv.ac_short(base, absent, "VIN", "t")
        with self.assertRaises(nv.TransformError):
            nv.ac_load(base, absent, "VIN", 1e-12, "t")

    def test_add_cap_node_check_is_a_whole_token_match(self):
        """A node name that is merely a SUBSTRING of some other token must
        not satisfy the existence check -- that would defeat the guard the
        same way a regex without word boundaries would."""
        base = nv.instrument_core(CORE)
        self.assertIn("SSR", base)      # the substring really is present...
        self.assertNotIn(" SR ", base)  # ...but "SR" alone, as a node, is not
        with self.assertRaises(nv.TransformError):
            nv.add_cap(base, "SR", "VIN", nv.AC_SHORT_F, "t")

    def test_ac_load_adds_one_capacitor_of_the_asked_for_value(self):
        base = nv.instrument_core(CORE)
        out = nv.ac_load(base, "FB", "VSS", 1e-12, "fbcap")
        self.assertIn("Cfbcap FB VSS 1e-12", out)
        self.assertEqual(len(out.splitlines()), len(base.splitlines()) + 1)

    def test_ac_load_lands_inside_the_softstart_subckt(self):
        """FB is a port of ldo_softstart; putting the capacitor at the top
        level would hang it on ldo_core's FB, which is the same node but a
        different netlist edit, and the selftest's byte-comparison of the two
        variants would stop meaning what it says."""
        out = nv.ac_load(nv.instrument_core(CORE), "FB", "VSS", 1e-12, "fbcap")
        block = nv.SS_BLOCK_RE.search(out).group(0)
        self.assertIn("Cfbcap FB VSS 1e-12", block)

    def test_ac_load_and_ac_short_are_the_same_transform(self):
        """Both are 'a capacitor from a node to a rail', which is DC-inert at
        any value; keeping them one code path is what makes that guarantee
        one fact rather than two."""
        base = nv.instrument_core(CORE)
        self.assertEqual(nv.ac_short(base, "HG", "VIN", "t"),
                         nv.add_cap(base, "HG", "VIN", nv.AC_SHORT_F, "t"))

    def test_the_fb_capacitance_ladder_brackets_the_schematics_own_estimate(self):
        """The schematic's regression note says the chain adds 'tens of
        femtofarads'; a ladder that starts above that cannot say whether that
        amount matters, and one that stops below the bar cannot state a
        budget."""
        self.assertLessEqual(sweep.FB_CAP_LADDER_F[0], 20e-15)
        self.assertGreaterEqual(sweep.FB_CAP_LADDER_F[-1], 1e-9)
        for a, b in zip(sweep.FB_CAP_LADDER_F, sweep.FB_CAP_LADDER_F[1:]):
            self.assertGreater(b, a)

    def test_the_attribution_transforms_all_apply_to_the_real_netlist(self):
        base = nv.instrument_core(CORE)
        for tag, _desc, fn in sweep.ATTRIBUTIONS:
            with self.subTest(tag=tag):
                fn(base)   # must not raise


class TestDutVariantAB(unittest.TestCase):
    """What the `device`/`binj` A/B actually differs in.

    HISTORY, because this claim has now changed twice and a reader who only
    sees the current assertion will mis-date the records:

      pre-#231  `device` was #195's device-level Mgm* chain and `binj` the
                ideal `Binj_ss` source -- the A/B WAS an injection-element
                comparison (record 20260910-015601-2387ece).
      #231/#234 the chain was reverted, so BOTH variants carried `Binj_ss`
                and the A/B degenerated into a DR-0024 cap-resize before/
                after with no injection-element content at all.
      #246      DR-0023's cascoded mirror lands, so `device` carries the
                Mgm* chain again (now with Mgmrc_ss/Mgmc_ss) and `binj`
                still carries `Binj_ss`. The A/B is an injection-element
                comparison again -- but it is CONFOUNDED by the DR-0024
                cap resize, which `binj` (frozen at bfc4a0a) predates. That
                confound is named rather than removed, because removing it
                would mean re-freezing `binj` at a commit that does not
                exist. Any record minted from this bench must say so.

    See ``netlist_variants.py``'s module docstring and ``VARIANT_BLURB``.

    ``binj`` is built from ``bfc4a0a``, which is a real commit in the
    GitHub repository but **not** an ancestor of `main`, so it has to be
    fetched by hash. A checkout that cannot reach it (no network, or a
    shallow clone whose fetch is refused) SKIPS these: the A/B is a
    property of two netlists, and without the second one there is nothing
    to assert either way. It is never a silent pass -- `skipTest` names the
    reason, and the pre-sweep gate in `run.sh` still runs it where the
    commit is reachable.
    """

    @classmethod
    def setUpClass(cls):
        cls.dev = nv.instrument_core(CORE)
        try:
            cls.binj = nv.instrument_core(
                CORE, nv.fetch_pre195_softstart(REPO_ROOT))
        except nv.TransformError as exc:
            cls.binj = None
            cls.why = str(exc)

    def setUp(self):
        if self.binj is None:
            self.skipTest(
                f"the pre-#195 netlist at {nv.PRE195_SHORT} is unreachable "
                f"from this checkout, so there is no second variant to "
                f"compare: {self.why}")

    @staticmethod
    def _outside_softstart(text: str) -> list[str]:
        return device_lines(nv.SS_BLOCK_RE.sub("", text))

    def test_the_two_variants_are_identical_outside_ldo_softstart(self):
        """The A/B has to be about the soft-start cell and nothing else.

        Pass device, 300k/600k divider, Cff, error_amp and ldo_ilimit must
        be byte-identical, or a device-vs-binj delta is not attributable to
        the injection element at all.
        """
        self.assertEqual(self._outside_softstart(self.dev),
                         self._outside_softstart(self.binj))

    def test_device_carries_the_cascoded_mirror_and_binj_the_ideal_source(self):
        dev_ss = nv.SS_BLOCK_RE.search(self.dev).group(0)
        binj_ss = nv.SS_BLOCK_RE.search(self.binj).group(0)
        cascode = ("XMgmr_ss", "XMgmrc_ss", "XMgmo_ss", "XMgmc_ss")
        missing = [n for n in cascode if f"\n{n} " not in "\n" + dev_ss]
        self.assertEqual(missing, [],
                         "post-#246 `device` must carry all four of "
                         "DR-0023's mirror devices")
        self.assertNotIn("Binj_ss", dev_ss,
                         "`device` must have no behavioural injection source")
        self.assertIn("Binj_ss", binj_ss,
                      "`binj` must carry the ideal Binj_ss source")
        for n in cascode:
            self.assertNotIn(n, binj_ss,
                             f"`binj` must not carry the mirror device {n}")

    def test_the_dr0024_cap_resize_confound_is_still_present(self):
        """The A/B's OTHER difference, named rather than removed.

        `binj` is frozen at bfc4a0a, which predates DR-0024's 5x MIM-cap
        resize, so a device-vs-binj delta from this bench carries BOTH the
        injection element and the ramp-speed resize. There is no commit that
        has one without the other, so the confound is named in every record
        instead of being removed (issues #234, #246). This test fails if the
        confound ever silently disappears -- at which point the records'
        caveat is the thing that became wrong.
        """
        dev_ss = device_lines(nv.SS_BLOCK_RE.search(self.dev).group(0))
        binj_ss = device_lines(nv.SS_BLOCK_RE.search(self.binj).group(0))
        for n in ("XCss", "XCh_ss", "XCr_ss"):
            self.assertTrue(any(l.split()[0] == n for l in dev_ss),
                            f"{n} is absent from `device`")
            self.assertTrue(any(l.split()[0] == n for l in binj_ss),
                            f"{n} is absent from `binj`")
        self.assertNotEqual([l for l in dev_ss if l.split()[0] == "XCss"],
                            [l for l in binj_ss if l.split()[0] == "XCss"],
                            "the DR-0024 cap resize is no longer a difference "
                            "between the two variants -- the confound every "
                            "record of this bench names has gone, so those "
                            "records' caveat is now wrong")


def _classify_attribution_effect(base: str, out: str) -> tuple[str, str]:
    """What an ``ATTRIBUTIONS``-shaped transform actually did to ``base``,
    read back purely from its OWN output -- not from which function
    (``ac_open``/``ac_short``/``ac_load``) produced it.

    Uses a real line-level diff (not a positional ``zip``) so an insertion
    anywhere in the file does not make every following line look "changed"
    just because it shifted down by one.

    Returns ``("ac_open", instance)`` for a transform that removed exactly
    one instance line, re-added it (with one terminal renamed) and added one
    ``L*`` inductor line, or ``("add_cap", node)`` for a transform that added
    exactly one ``C*`` line and removed nothing (its second token is the
    node it landed on). Raises ``AssertionError`` -- a hard test failure,
    not a skip -- for anything else, because an attribution this classifier
    cannot recognise is one nothing here has validated.
    """
    base_lines, out_lines = base.splitlines(), out.splitlines()
    # autojunk=False (issue #320): difflib's default "popular line"
    # heuristic kicks in once a sequence reaches 200 lines and treats any
    # line occurring in >1% of it as junk. The PDK's per-device
    # `+ ps=... nrd=... m=1` continuation lines are byte-identical across
    # instances, so once the instrumented netlist grew past 200 lines (the
    # #320 bias servo) they were junked, the matcher could not anchor on
    # them, and an untouched continuation line was reported as removed and
    # re-added -- a mis-alignment, not a real edit. Disabling the heuristic
    # makes the diff exact; it does not loosen anything checked below.
    matcher = difflib.SequenceMatcher(None, base_lines, out_lines,
                                      autojunk=False)
    added: list[str] = []
    removed: list[str] = []
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op != "equal":
            removed.extend(base_lines[i1:i2])
            added.extend(out_lines[j1:j2])
    if len(removed) == 1:
        instance = removed[0].split()[0]
        l_added = [a for a in added if a.split()[0][:1].upper() == "L"]
        renamed = [a for a in added if a.split()[0] == instance]
        assert len(l_added) == 1 and len(renamed) == 1, (removed, added)
        return ("ac_open", instance)
    if len(removed) == 0:
        c_added = [a for a in added if a.split()[0][:1].upper() == "C"]
        assert len(added) == 1 and len(c_added) == 1, (removed, added)
        return ("add_cap", c_added[0].split()[1])
    raise AssertionError(
        f"unrecognised transform shape (-{removed} +{added}) -- this "
        "classifier does not know how to check it for a structurally-zero "
        "target")


class TestAttributionsCannotBeStructurallyZero(unittest.TestCase):
    """Issue #234: `acopen-fb-inj` (opened `Binj_ss`, an ideal current source
    with no AC contribution to remove) and `acshort-gmsum` (shorted `GMSUM`,
    a node no longer in the netlist) both ran without raising and reported a
    delta that was zero by construction, not by measurement. This class
    checks the property that would have caught both at review time --
    independent of `ac_open()`/`add_cap()`'s own internal guard rails, so it
    would still catch a future attribution built the same wrong way even if
    those guard rails were ever weakened or bypassed.
    """

    def test_every_current_attribution_targets_a_real_ac_coupling(self):
        base = nv.instrument_core(CORE)
        for tag, _desc, fn in sweep.ATTRIBUTIONS:
            with self.subTest(tag=tag):
                out = fn(base)
                self.assertNotEqual(out, base, f"{tag}: changed nothing")
                kind, target = _classify_attribution_effect(base, out)
                if kind == "ac_open":
                    self.assertNotEqual(
                        target[:1].upper(), "B",
                        f"{tag}: ac_open()'s target {target!r} is a "
                        "behavioural source -- an ideal source's current "
                        "does not depend on the terminal a series inductor "
                        "would isolate, so this row cannot move the AC "
                        "answer (the acopen-fb-inj mistake)")
                else:
                    self.assertIn(
                        target, base,
                        f"{tag}: add_cap()'s target node {target!r} does "
                        "not appear in the netlist before the transform -- "
                        "a capacitor onto it is floating and cannot move "
                        "the AC answer (the acshort-gmsum mistake)")

    def test_the_property_actually_flags_the_two_historical_mistakes(self):
        """The check above is only worth having if it rejects the two rows
        #234 removed -- reconstructed here exactly as the pre-#234 code
        would have built them, bypassing the now-fixed `ac_open()`/
        `add_cap()` so this test exercises the CLASSIFIER, not the guard
        rails already covered by `TestNetlistTransforms`.

        BOTH shapes are reconstructed against a SYNTHETIC fixture rather than
        against the live netlist (issue #246). The original version of this
        test reached into `CORE` for a real `Binj_ss ` line and a genuinely
        absent `GMSUM` node -- and both of those facts have since flipped:
        #246's cascoded mirror deleted `Binj_ss` and re-instated `GMSUM`, so
        the test errored on a `StopIteration` that said nothing about the
        classifier it exists to check. What is being tested here is a
        property of `_classify_attribution_effect`, not of this month's
        schematic, so the fixture should not be this month's schematic.
        """
        # A two-line stand-in with the same shape the classifier sees: one
        # behavioural source touching FB, inside an ldo_softstart block.
        base = (".subckt ldo_softstart VIN FB PASS_GATE EN VREF VSS BG\n"
                "Bfake_ss VIN FB I = '1e-6'\n"
                "XMfake_ss FB EN VIN VIN pfet_03v3 L=1u W=1u nf=1 m=1\n"
                ".ends\n")

        # acopen-fb-inj, reconstructed: move the B-source's FB terminal and
        # add the inductor -- exactly what ac_open() did before it refused
        # B-prefixed lines.
        lines = base.splitlines()
        i = next(k for k, ln in enumerate(lines) if ln.startswith("Bfake_ss "))
        lines[i] = lines[i].replace(" FB ", " FB_regress ", 1)
        lines.insert(i + 1, f"Lregress FB_regress FB {nv.AC_OPEN_H}")
        opened = "\n".join(lines) + "\n"
        kind, target = _classify_attribution_effect(base, opened)
        self.assertEqual((kind, target), ("ac_open", "Bfake_ss"))
        self.assertEqual(target[:1].upper(), "B")   # -> the check fails it

        # acshort-gmsum, reconstructed: hang a capacitor on a node that does
        # not exist in the netlist -- exactly what add_cap() did before it
        # refused an absent node.
        absent = "NODE_THAT_IS_NOT_IN_THIS_NETLIST"
        self.assertNotIn(absent, base)
        lines = base.splitlines()
        i = next(k for k, ln in enumerate(lines)
                 if ln.startswith(".subckt ldo_softstart"))
        lines.insert(i + 1, f"Cregress {absent} VIN 1.0")
        shorted = "\n".join(lines) + "\n"
        kind, target = _classify_attribution_effect(base, shorted)
        self.assertEqual((kind, target), ("add_cap", absent))
        self.assertNotIn(target, base)              # -> the check fails it


class TestDeckTemplate(unittest.TestCase):
    TEXT = (_TB / "tb_ss_loop_gain.spice.in").read_text()

    def test_the_template_breaks_the_loop_at_the_ports_ldo_core_exposes(self):
        self.assertIn("Xdut VIN VOUT EN 0 AINJ BINJ VREF SSRPIN ldo_core",
                      self.TEXT)
        self.assertIn("Vinj AINJ BINJ DC 0 AC 0", self.TEXT)
        self.assertIn("Iinj 0 BINJ DC 0 AC 0", self.TEXT)

    def test_the_template_uses_the_same_tian_arithmetic_as_loop_stability(self):
        ls_text = (SIM_DIR / "loop-stability" / "testbench"
                   / "tb_loop_stability.spice.in").read_text()
        for idiom in (
            "let tv = -v(ainj)/v(binj)",
            "let ti = -i(vinj)/(i(vinj)+1)",
            "let t = (tvv*ti - 1)/(tvv + ti + 2)",
            "let tdb = db(t)",
            "let tph = 180*cph(t)/pi",
            "meas ac f0 when tdb=0 fall=1",
            "meas ac phx find tph when tdb=0 fall=1",
            "meas ac f180 when tph=-180 fall=1",
            "meas ac gmx find tdb when tph=-180 fall=1",
            "let fres = f0*1.05",
        ):
            with self.subTest(idiom=idiom):
                self.assertIn(idiom, ls_text)
                self.assertIn(idiom, self.TEXT)

    def test_the_template_pins_the_model_binning_flag(self):
        # Without it the W=2800u pass device has no model bin on an ngspice
        # that is not in HSPICE compatibility mode, and no deck in this repo
        # parses. Recorded in the record's Environment section too.
        self.assertIn(".options wnflag=1", self.TEXT)

    def test_every_placeholder_is_substituted_by_the_driver(self):
        tokens = set(TOKEN_RE.findall(self.TEXT))
        # Mirror render_deck()'s substitution dict without running ngspice.
        provided = {
            "DESIGN_INCLUDE", "MODEL_LIB", "LDO_NETLIST", "MOS_CORNER",
            "RES_CORNER", "BJT_CORNER", "DIODE_CORNER", "MOSCAP_CORNER",
            "MIMCAP_CORNER", "TEMP_C", "VIN_V", "CORNER_ID", "CORNER_NAME",
            "AC_DEC", "F_START", "F_STOP", "CEFF_LIST", "ESR_LIST", "ILOAD",
            "RLOAD", "PHASE", "VARIANT", "SSR_SOURCE", "SSR_ALTER", "SSR_LIST",
            "DC_SEED",
        }
        self.assertEqual(tokens - provided, set())

    def test_the_row_field_list_matches_the_decks_own_echo(self):
        m = re.search(r'echo "ROW ([^"]+)"', self.TEXT)
        self.assertIsNotNone(m)
        keys = [tok.split("=")[0] for tok in m.group(1).split()]
        self.assertEqual(keys, list(sweep.ROW_FIELDS))


class TestRowParsing(unittest.TestCase):
    GOOD = ("ROW ssr_cmd=0.6 ssr_v=0.6 fb_v=1.2 vout_v=0.9 isup_a=1e-3 "
            "ceff_f=1e-06 esr_ohm=0.1 dcgain_db=100 f0_hz=1e5 "
            "phase_at_f0_deg=-120 f180_hz= gain_at_f180_db= f0_rising_hz= "
            "resurgence_db=-0.5")

    def test_all_fields_present(self):
        f = sweep.parse_row_fields(self.GOOD)
        self.assertEqual(f["vout_v"], "0.9")
        self.assertEqual(f["f180_hz"], "")

    def test_a_missing_field_is_an_error_not_a_default(self):
        with self.assertRaises(ValueError):
            sweep.parse_row_fields(self.GOOD.replace(" fb_v=1.2", ""))

    def test_a_positional_field_is_rejected(self):
        with self.assertRaises(ValueError):
            sweep.parse_row_fields(self.GOOD + " 1.234")

    def test_an_unknown_field_is_rejected(self):
        with self.assertRaises(ValueError):
            sweep.parse_row_fields(self.GOOD + " surprise=1")


class TestOperatingPoints(unittest.TestCase):
    def test_the_three_points_issue_196_names_are_all_run(self):
        ramp = sweep.PHASES["ramp"]["ssr"]
        self.assertIn(0.0, ramp)               # (a) ramp start
        self.assertIn(1.15, ramp)              # (b) VREF - 50 mV
        self.assertIn(1.25, ramp)              # (c) VREF + 50 mV
        self.assertAlmostEqual(sweep.VREF_V - 0.05, 1.15)
        self.assertAlmostEqual(sweep.VREF_V + 0.05, 1.25)

    def test_the_anchor_phase_leaves_ssr_unpinned(self):
        self.assertIsNone(sweep.PHASES["anchor"]["ssr"])

    def test_the_sink_phases_use_loop_stabilitys_own_load_model(self):
        for phase in ("sink", "anchor"):
            self.assertEqual(sweep.PHASES[phase]["iload_a"], 0.05)
            self.assertGreater(sweep.PHASES[phase]["rload_ohm"], 1e9)

    def test_the_ramp_phase_uses_a_resistive_load(self):
        self.assertEqual(sweep.PHASES["ramp"]["iload_a"], 0.0)
        self.assertAlmostEqual(sweep.PHASES["ramp"]["rload_ohm"], 36.0)
        # 36 ohm is 1.8 V / 50 mA, i.e. the rated load, not a round number.
        self.assertAlmostEqual(sweep.VOUT_NOM_V / 36.0, 0.05, places=3)

    def test_the_output_network_covers_soft_starts_own_points(self):
        # 1 uF / 100 mOhm main matrix, plus its two 4.7 uF groups.
        self.assertIn(1.0e-6, sweep.CEFFS_F)
        self.assertIn(4.7e-6, sweep.CEFFS_F)
        for esr in (0.1, 0.001, 0.5):
            self.assertIn(esr, sweep.ESRS_OHM)

    def test_all_but_one_config_is_also_a_loop_stability_grid_point(self):
        shared = [(c, e) for c in sweep.CEFFS_F for e in sweep.ESRS_OHM
                  if c in _ls.CEFFS_F and e in _ls.ESRS_OHM]
        total = len(sweep.CEFFS_F) * len(sweep.ESRS_OHM)
        self.assertEqual(len(shared), total - len(sweep.CEFFS_F))  # the 0.1 col


class TestDcSeed(unittest.TestCase):
    def test_the_seed_targets_the_ramp_state_not_the_settled_one(self):
        class P:
            vdd = 3.3
        self.assertIn("v(VOUT)=0.9", sweep.dc_seed_lines(P(), "0.6"))
        self.assertIn("v(VOUT)=1.8", sweep.dc_seed_lines(P(), "free"))
        self.assertIn("v(XDUT.FB)=1.2", sweep.dc_seed_lines(P(), "0.6"))

    def test_the_seed_does_not_reference_the_node_issue_189_deleted(self):
        class P:
            vdd = 3.3
        self.assertNotIn("Xsoftstart.CLG", sweep.dc_seed_lines(P(), "0.6"))
        self.assertNotIn("CLG", nv.SS_BLOCK_RE.search(CORE).group(0))


class TestCrossCheckTolerance(unittest.TestCase):
    def test_it_is_the_movement_class_issues_182_185_established(self):
        self.assertEqual(sweep.XCHECK_PM_TOL_DEG, 2.0)
        self.assertEqual(sweep.XCHECK_GM_TOL_DB, 1.0)

    def test_the_committed_loop_stability_matrix_it_compares_against_exists(self):
        self.assertTrue(sweep.LS_MATRIX_CSV.exists(), sweep.LS_MATRIX_CSV)

    def test_a_delta_inside_the_budget_agrees_and_outside_it_does_not(self):
        def d(pm):
            return (row(phase="anchor"), {"pm_deg": 0.0}, pm, 0.0, 0.0, False)
        self.assertTrue(sweep.xcheck_verdict([d(1.9)])[0])
        self.assertFalse(sweep.xcheck_verdict([d(2.1)])[0])
        self.assertFalse(sweep.xcheck_verdict([])[0])


class TestCrossCheckEmptyJoin(unittest.TestCase):
    """An attempted comparison that shares no point is reported, not crashed on or dropped (#905)."""

    HERE_LABEL = "Same host, same session, same ngspice binary"
    COMMITTED_LABEL = "Against the committed record `20260906-071437-fff0bf0`"
    COMMITTED_HEAD = "`20260906-071437-fff0bf0`, compared above"
    HERE_CLAIM = "is a stronger check than either"

    def anchor(self, ceff_f: float) -> "sweep.Row":
        return row(corner_id="ff_-40c_2.97v", corner="ff", temp_c=-40.0,
                   vin_v=2.97, iload_a=sweep.RATED_LOAD_A, ceff_f=ceff_f,
                   esr_ohm=0.001, f0_hz=1e5, phase_at_f0_deg=-121.0,
                   f180_hz=5e6, gain_at_f180_db=-10.0, phase="anchor",
                   ssr_cmd="free", load_model="ideal-sink-50mA",
                   rload_ohm=sweep.OPEN_LOAD_OHM)

    @staticmethod
    def reference() -> dict:
        return {("ff_-40c_2.97v", 1e-6, 0.001):
                {"vout_v": 1.8, "f0_hz": 1e5, "pm_deg": 60.0, "gm_db": 10.0}}

    def join(self, ceff_f: float) -> list:
        return sweep.compare_anchor([self.anchor(ceff_f)], self.reference())

    @staticmethod
    def console(label: str, deltas: list) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sweep.print_xcheck(label, sweep.xcheck_verdict(deltas))
        return out.getvalue()

    @staticmethod
    def section(**xcheck) -> str:
        for key in ("here", "committed"):
            if key in xcheck:
                xcheck[f"{key}_verdict"] = sweep.xcheck_verdict(xcheck[key])
        return sweep.record.xcheck_section(xcheck)

    def test_both_console_call_sites_go_through_the_one_formatter(self):
        src = (_TB / "sweep.py").read_text()
        self.assertIn('print_xcheck("same-host re-run", xcheck["here_verdict"])', src)
        self.assertIn('print_xcheck("committed record", xcheck["committed_verdict"])', src)
        self.assertEqual(src.count("{wpm:.3f}"), 1)

    def test_an_anchor_off_the_reference_grid_joins_nothing_and_one_on_it_joins_one(self):
        self.assertEqual(self.join(2.2e-6), [])
        self.assertEqual(len(self.join(1e-6)), 1)

    def test_two_empty_comparisons_each_say_so_on_the_console(self):
        for label in ("same-host re-run", "committed record"):
            with self.subTest(label=label):
                line = self.console(label, self.join(2.2e-6))
                self.assertIn(f"  {label} : 0 shared points", line)
                self.assertNotIn("AGREES", line)
                self.assertNotIn("worst |dPM|", line)

    def test_two_empty_comparisons_each_say_so_in_the_record(self):
        md = self.section(here=self.join(2.2e-6), committed=self.join(2.2e-6))
        self.assertEqual(md.count("0 shared points"), 2)
        self.assertIn("produced no shared points", md)
        for label in (self.HERE_LABEL, self.COMMITTED_LABEL):
            with self.subTest(label=label):
                self.assertIn(f"**{label}** -- **0 shared points**", md)
        self.assertNotIn("AGREES", md)
        self.assertNotIn("worst |dPM|", md)
        self.assertNotIn(self.COMMITTED_HEAD, md)
        self.assertNotIn(self.HERE_CLAIM, md)

    def test_one_matching_reference_keeps_its_count_deltas_and_verdict_on_the_console(self):
        line = self.console("committed record", self.join(1e-6))
        self.assertIn("  committed record : 1 shared points, worst |dPM| 1.000 deg, "
                      "|dGM| 0.000 dB, |df0| 0.000%, 0 GM crossing mismatches -> AGREES", line)
        other = self.console("same-host re-run", self.join(2.2e-6))
        self.assertIn("  same-host re-run : 0 shared points", other)
        self.assertNotIn("AGREES", other)

    def test_one_matching_reference_keeps_its_count_deltas_and_verdict_in_the_record(self):
        md = self.section(here=self.join(2.2e-6), committed=self.join(1e-6))
        self.assertIn(f"**{self.COMMITTED_LABEL}** -- 1 shared (corner, C_eff, "
                      "ESR) points at 50 mA:", md)
        self.assertIn("- worst |dPM| **1.000 deg**", md)
        self.assertIn("- **verdict: AGREES**", md)
        self.assertEqual(md.count("0 shared points"), 1)
        self.assertIn(f"**{self.HERE_LABEL}** -- **0 shared points**", md)
        self.assertIn(self.COMMITTED_HEAD, md)
        self.assertNotIn(self.HERE_CLAIM, md)

    def test_the_record_conclusion_claims_only_the_comparisons_that_yielded_evidence(self):
        empty, matched = self.join(2.2e-6), self.join(1e-6)
        both = self.section(here=matched, committed=matched)
        self.assertIn(self.COMMITTED_HEAD + "; and the same-host re-run", both)
        self.assertIn(self.HERE_CLAIM, both)
        only_committed = self.section(error="the re-run produced no ROW lines",
                                      committed=matched)
        self.assertIn(self.COMMITTED_HEAD + ".", only_committed)
        self.assertNotIn(self.HERE_CLAIM, only_committed)
        only_here = self.section(here=matched)
        self.assertNotIn("compared above", only_here)
        self.assertIn(self.HERE_CLAIM, only_here)
        neither = self.section(error="the re-run produced no ROW lines",
                               committed=empty)
        self.assertNotIn("compared above", neither)
        self.assertNotIn(self.HERE_CLAIM, neither)

    def test_a_same_host_error_beside_an_attempted_committed_comparison(self):
        md = self.section(error="the re-run produced no ROW lines",
                          committed=self.join(2.2e-6))
        self.assertIn("The same-host re-run could not be made: the re-run "
                      "produced no ROW lines.", md)
        self.assertNotIn(self.HERE_LABEL, md)
        self.assertEqual(md.count("0 shared points"), 1)
        self.assertIn(f"**{self.COMMITTED_LABEL}** -- **0 shared points**", md)

    def test_a_skipped_cross_check_still_says_not_run(self):
        md = self.section(skipped=True)
        self.assertIn("**Not run** (`--skip-crosscheck`, or no anchor phase in "
                      "this run)", md)
        self.assertNotIn("0 shared points", md)

    def test_a_missing_committed_matrix_still_says_nothing_about_it(self):
        for xcheck in ({"here": self.join(1e-6)},
                       {"error": "the re-run produced no ROW lines"}):
            with self.subTest(xcheck=list(xcheck)):
                md = self.section(**xcheck)
                self.assertNotIn(self.COMMITTED_LABEL, md)
                self.assertNotIn("0 shared points", md)
                self.assertNotIn("produced no shared points", md)
                self.assertNotIn(self.COMMITTED_HEAD, md)


class TestAnchorGainMarginDelta(unittest.TestCase):
    """The anchor's gain-margin comparison against a margin of `inf` (#900).

    `inf` means that sweep found no -180 deg crossing in band. Two of them
    agree; one against a finite margin is a different loop, with no dB delta
    at all. The comparison used to drop every pair containing `inf` and
    report the maximum of the rest as 0 dB -- so a 9 dB margin against
    `inf`, in either direction, came out AGREES.
    """

    def test_the_gain_margin_delta_is_the_shared_record_compare_delta(self):
        self.assertIs(sweep.delta, record_compare.delta)
        self.assertEqual(anchor_deltas((9.0, 12.0))[0][3], -3.0)
        self.assertEqual(anchor_deltas((12.0, 11.5))[0][3], 0.5)

    def test_ordinary_finite_pairs_are_judged_by_the_db_budget(self):
        self.assertFalse(sweep.xcheck_verdict(anchor_deltas((9.0, 12.0)))[0])
        self.assertTrue(sweep.xcheck_verdict(anchor_deltas((12.0, 11.5)))[0])

    def test_two_infinite_margins_are_zero_db_apart_and_agree(self):
        ok, _wpm, wgm, _wf0, n, mism = sweep.xcheck_verdict(
            anchor_deltas((math.inf, math.inf)))
        self.assertEqual((ok, wgm, n, mism), (True, 0.0, 1, []))

    def test_a_finite_margin_against_infinity_disagrees_in_either_direction(self):
        for anchor_gm, ref_gm in ((9.0, math.inf), (math.inf, 9.0)):
            with self.subTest(anchor=anchor_gm, ref=ref_gm):
                (d,) = anchor_deltas((anchor_gm, ref_gm))
                ok, _wpm, wgm, _wf0, n, mism = sweep.xcheck_verdict([d])
                self.assertIsNone(d[3])
                self.assertEqual((ok, wgm, n), (False, 0.0, 1))
                self.assertEqual(mism, [d])
                here, there = (("9.00", "inf") if math.isinf(ref_gm)
                               else ("inf", "9.00"))
                self.assertEqual(sweep.gm_mismatch_at(d[0], d[1]["gm_db"]),
                                 f"`c0_27c_3.30v` / 1uF_100mohm -- this record "
                                 f"{here} dB, that one {there} dB")

    def test_a_mixed_pair_disagrees_beside_a_finite_pair_within_tolerance(self):
        d = anchor_deltas((9.0, math.inf), (12.0, 11.5))
        ok, _wpm, wgm, _wf0, n, mism = sweep.xcheck_verdict(d)
        self.assertEqual((ok, wgm, n), (False, 0.5, 2))
        self.assertEqual([x[0].corner_id for x in mism], ["c0_27c_3.30v"])


class TestAnchorCrossingMismatchIsReported(unittest.TestCase):
    """The console line and the record section both name the mismatch (#900)."""

    MISMATCH_AT_C0 = "`c0_27c_3.30v` / 1uF_100mohm -- this record 9.00 dB, that one inf dB"

    @staticmethod
    def section(deltas):
        return sweep.record.xcheck_section(
            {"here": deltas, "here_verdict": sweep.xcheck_verdict(deltas)})

    @staticmethod
    def console(deltas):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sweep.print_xcheck("same-host re-run", sweep.xcheck_verdict(deltas))
        return out.getvalue()

    def test_the_console_names_the_mismatch_and_disagrees(self):
        text = self.console(anchor_deltas((9.0, math.inf), (12.0, 11.5)))
        self.assertIn("2 shared points", text)
        self.assertIn("1 GM crossing mismatch -> DISAGREES", text)
        self.assertIn(self.MISMATCH_AT_C0, text)
        self.assertNotIn("-> AGREES", text)

    def test_the_record_section_names_the_mismatch_and_disagrees(self):
        md = self.section(anchor_deltas((9.0, math.inf), (12.0, 11.5)))
        self.assertIn("**gain-margin crossing mismatch at 1 of 2 points**", md)
        self.assertIn(self.MISMATCH_AT_C0, md)
        self.assertIn("**verdict: DISAGREES**", md)
        self.assertNotIn("**verdict: AGREES**", md)

    def test_both_summaries_count_the_mismatches_when_there_are_none(self):
        deltas = anchor_deltas((12.0, 11.5), (math.inf, math.inf))
        self.assertIn("0 GM crossing mismatches -> AGREES", self.console(deltas))
        md = self.section(deltas)
        self.assertIn("gain-margin crossing mismatches: **0 of 2**", md)
        self.assertIn("**verdict: AGREES**", md)
        self.assertNotIn("DISAGREES", md)

    def test_both_summaries_list_a_bounded_number_of_mismatches_and_count_the_rest(self):
        n = sweep.XCHECK_MISMATCH_SHOWN + 2
        deltas = anchor_deltas(*[(9.0, math.inf)] * n)
        verdict = sweep.xcheck_verdict(deltas)
        self.assertEqual(len(verdict[5]), n)
        self.assertFalse(verdict[0])
        md = self.section(deltas)
        self.assertIn(f"**gain-margin crossing mismatch at {n} of {n} points**", md)
        self.assertEqual(md.count("this record 9.00 dB"), sweep.XCHECK_MISMATCH_SHOWN)
        self.assertIn(f"and {n - sweep.XCHECK_MISMATCH_SHOWN} more", md)
        text = self.console(deltas)
        self.assertEqual(text.count("this record 9.00 dB"), sweep.XCHECK_MISMATCH_SHOWN)
        self.assertIn(f"and {n - sweep.XCHECK_MISMATCH_SHOWN} more", text)


class TestCommittedRecordCrossCheckReplaysUnchanged(unittest.TestCase):
    """Record `20260910-015601-2387ece` is the regression baseline (#900).

    Its anchor cross-check is replayed through `compare_anchor` /
    `xcheck_verdict` from what it committed: the anchor rows of its matrix
    CSV, the same-host `sim/loop-stability/` re-run's `ROW` logs under
    `corners/`, and the committed `20260906-071437-fff0bf0` matrix. No
    simulator runs. The CSV stores PM and GM to two decimals, so the replayed
    worst movements sit within 0.01 of the record's own (0.009 deg / 0.016 dB
    and 0.726 deg / 0.252 dB, taken from unrounded values).
    """

    RECORD = "20260910-015601-2387ece"

    @classmethod
    def anchor_rows(cls) -> list:
        def num(tok: str) -> float | None:
            return None if tok == "" else float(tok)

        rows = []
        path = _TB.parent / "records" / f"{cls.RECORD}-matrix.csv"
        with path.open(newline="") as fh:
            for r in csv.DictReader(fh):
                if (r["variant"], r["phase"]) != ("device", "anchor"):
                    continue
                rows.append(row_from_csv(r, num=num, allow_missing_gm=False))
        return rows

    @classmethod
    def same_host_rows(cls) -> dict:
        """The re-run's ROW lines, reduced by filename as its own run did.

        This record predates the re-run exposing its accepted set (#974), so
        its evidence is the raw logs alone, and reduced by filename those
        also carry the two void attempts at `ff_125c_3.63v` -- a corner the
        anchor has no row at, which is why every shared point below is an
        accepted one. `run_loop_stability_here` no longer reads the logs;
        that selection is `TestSameHostReferenceIsTheAcceptedSet`.
        """
        out = {}
        for log in sorted((_TB.parent / "corners" / cls.RECORD
                           / "loop-stability-rerun").glob("*.log")):
            for line in log.read_text().splitlines():
                if not line.startswith("ROW "):
                    continue
                f = loop_margin.parse_row_fields(line)
                phase = loop_margin.parse_opt_float(f["phase_at_f0_deg"])
                gain = loop_margin.parse_opt_float(f["gain_at_f180_db"])
                out[(log.stem, float(f["ceff_f"]), float(f["esr_ohm"]))] = {
                    "f0_hz": loop_margin.parse_opt_float(f["f0_hz"]),
                    "pm_deg": None if phase is None else 180.0 + phase,
                    "gm_db": math.inf if gain is None else -gain}
        return out

    def test_both_comparisons_still_agree_with_no_crossing_mismatch(self):
        anchor = self.anchor_rows()
        committed = sweep.read_committed_ls_matrix()
        self.assertEqual(len(anchor), 620)
        # The corner whose both attempts the re-run voided is not one the
        # anchor measured, so the 620 shared points join accepted rows only.
        self.assertNotIn("ff_125c_3.63v", {r.corner_id for r in anchor})
        for label, other, n, wpm, wgm, wf0_pct in (
            ("same host", self.same_host_rows(), 620, 0.013, 0.021, 0.044),
            ("committed", committed, 496, 0.730, 0.250, 1.457),
        ):
            with self.subTest(label):
                verdict = sweep.xcheck_verdict(sweep.compare_anchor(anchor, other))
                ok, got_pm, got_gm, got_f0, got_n, mism = verdict
                self.assertTrue(ok)
                self.assertEqual((got_n, mism), (n, []))
                self.assertAlmostEqual(got_pm, wpm, places=3)
                self.assertAlmostEqual(got_gm, wgm, places=3)
                self.assertAlmostEqual(100 * got_f0, wf0_pct, places=3)


def ls_row(corner_id: str, process: str = "tt", **kw) -> loop_margin.Row:
    """A `sim/loop-stability/` row: one 50 mA / 1 uF / 1 mOhm point."""
    base = dict(corner=process, temp_c=27.0, vin_v=3.3, iload_a=0.05, ceff_f=1e-6,
                esr_ohm=0.001, vout_v=1.8, dcgain_db=138.0, f0_hz=3e5,
                phase_at_f0_deg=-130.0, f180_hz=8e5, gain_at_f180_db=-12.0,
                f0_rising_hz=None, resurgence_db=None)
    base.update(kw)
    return _ls.Row(corner_id=corner_id, **base)


def ls_row_line(r: loop_margin.Row) -> str:
    """The ``ROW`` line a loop-stability deck echoes for one point."""
    def opt(v):
        return "" if v is None else repr(v)
    return ("ROW "
            f"iload_a={r.iload_a:g} ceff_f={r.ceff_f:g} esr_ohm={r.esr_ohm:g} "
            f"vout_v={r.vout_v:g} dcgain_db={r.dcgain_db:g} f0_hz={opt(r.f0_hz)} "
            f"phase_at_f0_deg={opt(r.phase_at_f0_deg)} f180_hz={opt(r.f180_hz)} "
            f"gain_at_f180_db={opt(r.gain_at_f180_db)} "
            f"f0_rising_hz={opt(r.f0_rising_hz)} resurgence_db={opt(r.resurgence_db)}\n")


class TestSameHostReferenceIsTheAcceptedSet(unittest.TestCase):
    """The same-host reference is what the re-run ACCEPTED, by corner id (#974).

    `run_loop_stability_here` re-runs `sim/loop-stability/` as a subprocess
    and joins this bench's anchor rows against the result. A corner that
    missed the regulating DC branch leaves its REJECTED first attempt at
    `<corner>.log` and its seeded retry at `<corner>_dcseed.log`, so a
    reference re-derived from the logs by filename admits the rejected rows
    under the real corner id and can never match the retry. Record
    `20260910-015601-2387ece` is the reproduction: `ff_125c_3.63v` failed both
    attempts at VOUT 1.56863 V, and the filename-based reader handed back its
    20 rejected rows beside the 620 accepted ones -- harmless there only
    because the anchor has no row at that corner. The reference is now the
    accepted set the re-run itself exposes; the logs are copied as evidence
    only.

    The subprocess is stubbed and the scratch directory is built with the
    loop-stability sweep's own `write_accepted_rows`, so writer and reader
    are exercised as the two scripts use them. No simulator runs.
    """

    RERUN = "20260910-023846-2387ece"       # the archived re-run's own id
    PLAIN = "tt_27c_3.30v"
    MISSED = "ff_125c_3.63v"
    CFG = (1e-6, 0.001)
    REJECTED_VOUT = 1.56863

    def setUp(self):
        self.plain = ls_row(self.PLAIN, phase_at_f0_deg=-134.673456789123,
                            gain_at_f180_db=-10.854512345678, f0_hz=308807.123456789)
        self.rejected = ls_row(self.MISSED, "ff", temp_c=125.0, vin_v=3.63,
                               vout_v=self.REJECTED_VOUT, phase_at_f0_deg=-110.5,
                               gain_at_f180_db=-7.25, f0_hz=250000.5)
        self.seeded = ls_row(self.MISSED, "ff", temp_c=125.0, vin_v=3.63,
                             phase_at_f0_deg=-129.543210987654,
                             gain_at_f180_db=-20.751234567891, f0_hz=410000.25)

    def _rerun(self, tmp: Path, *, retry_lands: bool, expose: bool = True):
        """Replay the cross-check against a re-run whose ``MISSED`` corner missed.

        ``retry_lands``: its seeded retry settled, so the corner is accepted
        under its own id; otherwise both attempts are void. ``expose=False``
        leaves no accepted-rows file behind, as a sweep older than #974 does.
        Returns ``(rows, error, the copied-evidence directory)``.
        """
        rerun = tmp / "sim" / ".work" / "loop-stability" / self.RERUN
        rerun.mkdir(parents=True)
        (rerun / f"{self.PLAIN}.log").write_text(ls_row_line(self.plain))
        (rerun / f"{self.MISSED}.log").write_text(ls_row_line(self.rejected))
        (rerun / f"{self.MISSED}_dcseed.log").write_text(
            ls_row_line(self.seeded if retry_lands else self.rejected))
        if expose:
            _ls.write_accepted_rows(
                rerun / _ls.ACCEPTED_ROWS_FILENAME,
                [self.plain, self.seeded] if retry_lands else [self.plain])
        console = SimpleNamespace(
            stdout=f"record id : {self.RERUN} (NOT WRITTEN: --no-write)\n",
            stderr="FATAL: simulation failures:\n", returncode=2)
        args = SimpleNamespace(supply_tol=0.1, ac_dec=400, jobs=1, in_flight=1)
        logdir = tmp / "logs"
        logdir.mkdir()
        with unittest.mock.patch.object(sweep, "REPO_ROOT", tmp), \
                unittest.mock.patch.object(sweep.subprocess, "run",
                                           lambda *a, **k: console), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            rows, err = sweep.run_loop_stability_here(args, tmp / "work", logdir,
                                                      ["tt", "ff"], [27.0, 125.0])
        return rows, err, logdir / "loop-stability-rerun"

    def test_a_successful_retry_is_the_reference_at_the_original_corner_id(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            rows, err, _ = self._rerun(Path(tmpdir), retry_lands=True)
        self.assertIsNone(err)
        self.assertEqual(sorted(rows), [(self.MISSED, *self.CFG), (self.PLAIN, *self.CFG)])
        ref = rows[(self.MISSED, *self.CFG)]
        self.assertEqual((ref["pm_deg"], ref["gm_db"], ref["f0_hz"]),
                         (self.seeded.pm_deg, self.seeded.gm_db, self.seeded.f0_hz))
        # The rejected first attempt at `<corner>.log` is nowhere in it.
        self.assertNotIn(self.rejected.pm_deg, [r["pm_deg"] for r in rows.values()])
        self.assertNotIn(self.REJECTED_VOUT, [r["vout_v"] for r in rows.values()])

    def test_two_failed_attempts_supply_no_reference_for_that_corner(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            rows, err, _ = self._rerun(Path(tmpdir), retry_lands=False)
        self.assertIsNone(err)
        self.assertEqual(sorted(rows), [(self.PLAIN, *self.CFG)])
        self.assertNotIn(self.rejected.pm_deg, [r["pm_deg"] for r in rows.values()])
        self.assertNotIn(self.REJECTED_VOUT, [r["vout_v"] for r in rows.values()])

    def test_a_valid_corner_of_the_same_partial_run_stays_comparable(self):
        anchor = sweep.Row(corner_id=self.PLAIN, corner="tt", temp_c=27.0, vin_v=3.3,
                           iload_a=0.05, ceff_f=1e-6, esr_ohm=0.001, vout_v=1.8,
                           dcgain_db=138.0, f0_hz=self.plain.f0_hz * 1.0001,
                           phase_at_f0_deg=self.plain.phase_at_f0_deg - 0.01,
                           f180_hz=8e5, gain_at_f180_db=self.plain.gain_at_f180_db - 0.02,
                           f0_rising_hz=None, phase="anchor")
        with tempfile.TemporaryDirectory() as tmpdir:
            rows, err, _ = self._rerun(Path(tmpdir), retry_lands=False)
        self.assertIsNone(err)
        ok, wpm, wgm, wf0, n, mism = sweep.xcheck_verdict(sweep.compare_anchor([anchor], rows))
        self.assertEqual((ok, n, mism), (True, 1, []))
        self.assertAlmostEqual(wpm, 0.01, places=9)
        self.assertAlmostEqual(wgm, 0.02, places=9)
        self.assertAlmostEqual(wf0, 1e-4, places=9)

    def test_without_the_exposed_set_the_logs_are_kept_and_nothing_is_inferred(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            rows, err, evidence = self._rerun(Path(tmpdir), retry_lands=True, expose=False)
            kept = sorted(p.name for p in evidence.glob("*.log"))
            console = (evidence.parent / "loop-stability-rerun.console.log").is_file()
        self.assertIsNone(rows)
        self.assertIn(_ls.ACCEPTED_ROWS_FILENAME, err)
        self.assertEqual(kept, [f"{self.MISSED}.log", f"{self.MISSED}_dcseed.log",
                                f"{self.PLAIN}.log"])
        self.assertTrue(console)

    def test_an_exposed_set_with_nothing_in_it_is_an_error_not_an_empty_reference(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            rerun = tmp / "sim" / ".work" / "loop-stability" / self.RERUN
            rerun.mkdir(parents=True)
            _ls.write_accepted_rows(rerun / _ls.ACCEPTED_ROWS_FILENAME, [])
            args = SimpleNamespace(supply_tol=0.1, ac_dec=400, jobs=1, in_flight=1)
            console = SimpleNamespace(stdout=f"record id : {self.RERUN}\n", stderr="")
            (tmp / "logs").mkdir()
            with unittest.mock.patch.object(sweep, "REPO_ROOT", tmp), \
                    unittest.mock.patch.object(sweep.subprocess, "run",
                                               lambda *a, **k: console), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rows, err = sweep.run_loop_stability_here(args, tmp / "work", tmp / "logs",
                                                          ["tt"], [27.0])
        self.assertIsNone(rows)
        self.assertIsNotNone(err)

    def test_both_benches_name_the_exposed_set_the_same(self):
        for mod in (sweep, _ls):
            self.assertIs(mod.ACCEPTED_ROWS_FILENAME, loop_margin.ACCEPTED_ROWS_FILENAME)

    def test_the_archived_replays_re_run_reproduces_its_reference_bit_for_bit(self):
        """Record `20260910-015601-2387ece`'s re-run, end to end through the new path.

        Its evidence predates the exposed set, but its accepted corners' raw
        logs are real ngspice output. Parsed by the sweep's own
        `rows_from_log` (the VOUT test included), written by
        `write_accepted_rows` and read back by `run_loop_stability_here`,
        they must reproduce bit for bit the reference the committed replay
        fixture reduces from the same logs, and that replay's own verdict.
        That is the claim that full precision survives the subprocess
        boundary on real values -- not a claim about any live run. The corner
        the archived console reports void after both attempts, `ff_125c_3.63v`,
        is left out of the accepted set by name.
        """
        record = TestCommittedRecordCrossCheckReplaysUnchanged
        archived = _TB.parent / "corners" / record.RECORD / "loop-stability-rerun"
        void = {"ff_125c_3.63v"}
        grid = {p.corner_id: p for p in _ls.build_grid(
            _ls.resolve_corners(list(_ls.PROCESS_CORNERS)), list(_ls.TEMPS_C),
            _ls.supply_points(_ls.NOMINAL_SUPPLY_V, _ls.SUPPLY_TOL))}
        accepted = []
        for log in sorted(archived.glob("*.log")):
            if log.stem in void or log.stem.endswith("_dcseed"):
                continue
            pts, err = _ls.rows_from_log(grid[log.stem], log.read_text(), 10, log)
            self.assertIsNone(err, log.name)
            accepted.extend(pts)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            rerun = tmp / "sim" / ".work" / "loop-stability" / record.RECORD
            rerun.mkdir(parents=True)
            _ls.write_accepted_rows(rerun / _ls.ACCEPTED_ROWS_FILENAME, accepted)
            console = SimpleNamespace(
                stdout=f"record id : {record.RECORD} (NOT WRITTEN: --no-write)\n", stderr="")
            (tmp / "logs").mkdir()
            with unittest.mock.patch.object(sweep, "REPO_ROOT", tmp), \
                    unittest.mock.patch.object(sweep.subprocess, "run",
                                               lambda *a, **k: console), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                rows, err = sweep.run_loop_stability_here(
                    SimpleNamespace(supply_tol=0.1, ac_dec=400, jobs=1, in_flight=1),
                    tmp / "work", tmp / "logs", list(_ls.PROCESS_CORNERS), list(_ls.TEMPS_C))
        self.assertIsNone(err)
        self.assertEqual(len(rows), 620)
        self.assertFalse(any(k[0].startswith("ff_125c_3.63v") for k in rows))
        expected = {k: v for k, v in record.same_host_rows().items()
                    if k[0] not in void and not k[0].endswith("_dcseed")}
        self.assertEqual(set(rows), set(expected))
        for key, ref in expected.items():
            self.assertEqual((rows[key]["f0_hz"], rows[key]["pm_deg"], rows[key]["gm_db"]),
                             (ref["f0_hz"], ref["pm_deg"], ref["gm_db"]))
        ok, wpm, wgm, wf0, n, mism = sweep.xcheck_verdict(
            sweep.compare_anchor(record.anchor_rows(), rows))
        self.assertEqual((ok, n, mism), (True, 620, []))
        self.assertAlmostEqual(wpm, 0.013, places=3)
        self.assertAlmostEqual(wgm, 0.021, places=3)
        self.assertAlmostEqual(100 * wf0, 0.044, places=3)


class TestPoleZeroFit(unittest.TestCase):
    """The attribution's arithmetic, against a known answer."""

    @staticmethod
    def synth(fz: float, fp: float, k_db: float = 0.0):
        num, den = [], []
        for i in range(0, 900):
            f = 10 ** (-2 + i / 100.0)
            h = complex(1, f / fz) / complex(1, f / fp)
            m = k_db + 20 * math.log10(abs(h))
            ph = math.degrees(math.atan2(h.imag, h.real))
            num.append((f, m, ph))
            den.append((f, 0.0, 0.0))
        return num, den

    def test_it_recovers_a_known_pole_and_zero(self):
        num, den = self.synth(2e5, 5e4, k_db=0.0)
        k_db, fz, fp, resid = sweep.fit_pole_zero(sweep.curve_difference(num, den))
        self.assertLess(abs(math.log10(fz / 2e5)), 0.06)
        self.assertLess(abs(math.log10(fp / 5e4)), 0.06)
        self.assertLess(resid, 0.5)

    def test_curve_extremes_finds_the_largest_deviation(self):
        num, den = self.synth(2e5, 5e4)
        dm, f_dm, dp, f_dp = sweep.curve_extremes(sweep.curve_difference(num, den))
        # H = (1+jf/fz)/(1+jf/fp) tends to fp/fz = 0.25 at high frequency,
        # i.e. -12.04 dB; the extremum is signed, and the check is on its size.
        self.assertLess(abs(abs(dm) - 20 * math.log10(2e5 / 5e4)), 0.5)
        self.assertGreater(f_dm, 1e6)
        self.assertGreater(abs(dp), 5.0)

    def test_mismatched_axes_are_refused_not_interpolated(self):
        num, den = self.synth(2e5, 5e4)
        pts = sweep.curve_difference(num, den[:-1])
        self.assertIsNone(pts)
        self.assertIsNone(sweep.curve_extremes(pts))
        self.assertIsNone(sweep.fit_pole_zero(pts))
        self.assertIsNone(sweep.delta_table(pts))

    def test_an_off_axis_sample_the_fit_subsample_skips_is_refused_everywhere(self):
        base = [(float(f), 0.0, 0.0) for f in range(1, 321)]
        off = [(10.5, 40.0, 20.0) if f == 10 else (float(f), 0.0, 0.0)
               for f in range(1, 321)]
        self.assertNotIn(off[9], sweep._sub(off))
        pts = sweep.curve_difference(base, off)
        self.assertIsNone(pts)
        self.assertIsNone(sweep.curve_extremes(pts))
        self.assertIsNone(sweep.fit_pole_zero(pts))
        self.assertIsNone(sweep.delta_table(pts))

    def test_an_empty_comparison_curve_is_incomparable_not_an_error(self):
        num, _den = self.synth(2e5, 5e4)
        pts = sweep.curve_difference(num, [])
        self.assertIsNone(pts)
        self.assertIsNone(sweep.curve_extremes(pts))
        self.assertIsNone(sweep.fit_pole_zero(pts))
        self.assertIsNone(sweep.delta_table(pts))

    def test_aligned_curves_keep_the_seven_fixed_frequency_deltas(self):
        num, den = self.synth(2e5, 5e4)
        table = sweep.delta_table(sweep.curve_difference(num, den))
        self.assertEqual(len(table), 7)
        for (f, dm, dp), target in zip(table, (1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7),
                                       strict=True):
            self.assertEqual(f, min((r[0] for r in num),
                                    key=lambda g: abs(math.log10(g) - math.log10(target))))
            h = complex(1, f / 2e5) / complex(1, f / 5e4)
            self.assertAlmostEqual(dm, 20 * math.log10(abs(h)), places=9)
            self.assertAlmostEqual(dp, math.degrees(math.atan2(h.imag, h.real)), places=9)


class TestAttributionReportsOneVerdictPerPair(unittest.TestCase):
    """Issue #964: every difference a sensitivity case reports -- the extrema,
    the pole/zero fit and the fixed-frequency table -- is read from ONE
    validated pairing of its two curves. A pair the frequency-axis check
    refuses gets the incomparable diagnostic on the console and in both
    record tables, and a number nowhere; the above-floor rule still decides
    when a comparable pair is fitted. Driven through `run_attribution` with
    every simulator call stubbed, so the shape of `out["fits"]` is the
    driver's, not the test's.
    """

    INCOMPARABLE = "*curves not comparable*"

    def _attribute(self) -> tuple[dict, str]:
        fs = [10 ** (-2 + i / 100) for i in range(900)]

        def pole_zero(f: float) -> tuple[float, float]:
            h = complex(1, f / 2e5) / complex(1, f / 5e4)
            return 20 * math.log10(abs(h)), math.degrees(math.atan2(h.imag, h.real))

        base = [(f, 0.0, 0.0) for f in fs]
        off_axis = list(base)
        off_axis[9] = (fs[9] * 1.05, 40.0, 20.0)
        curves = {
            "as-committed": base,
            "above-floor": [(f, *pole_zero(f)) for f in fs],
            "below-floor": [(f, 0.01, 0.05) for f in fs],
            "off-axis": off_axis,
            "binj": [],
        }
        worst = row()
        grid = [SimpleNamespace(corner_id=worst.corner_id)]
        args = SimpleNamespace(ac_dec=int(sweep.AC_DEC))
        attributions = tuple(
            (tag, f"{tag} stand-in", lambda t, tag=tag: t + f"* {tag}\n")
            for tag in ("above-floor", "below-floor", "off-axis"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            netlists = {v: root / f"{v}.spice" for v in ("device", "binj")}
            for p in netlists.values():
                p.write_text("stand-in netlist\n")
            console = io.StringIO()
            with \
                    unittest.mock.patch.object(sweep, "REPO_ROOT", root), \
                    unittest.mock.patch.object(sweep, "ATTRIBUTIONS", attributions), \
                    unittest.mock.patch.object(sweep, "run_point",
                                               lambda *a, **k: (grid[0], [worst], None)), \
                    unittest.mock.patch.object(sweep, "run_curve",
                                               lambda *a, **k: root / f"{a[-1]}.log"), \
                    unittest.mock.patch.object(
                        sweep, "parse_curve",
                        lambda p: curves[p.name.removeprefix("attr-").removesuffix("-curve.log")]), \
                    unittest.mock.patch.object(sweep, "run_fb_cap_ladder",
                                               lambda *a, **k: {"rungs": []}), \
                    contextlib.redirect_stdout(console):
                out = sweep.run_attribution(worst, grid, None, netlists, args,
                                            root, root, [])
        return out, console.getvalue()

    def test_every_consumer_reads_the_same_pairing(self):
        out, console = self._attribute()
        fits = {f["tag"]: f for f in out["fits"]}
        self.assertEqual(list(fits), ["above-floor", "below-floor", "off-axis", "binj"])

        above = fits["above-floor"]
        self.assertTrue(above["above_floor"])
        self.assertEqual(len(above["extremes"]), 4)
        self.assertLess(above["fit"][3], 0.5)
        self.assertEqual(len(above["deltas"]), 7)

        below = fits["below-floor"]
        self.assertFalse(below["above_floor"])
        self.assertIsNone(below["fit"])
        self.assertEqual(len(below["deltas"]), 7)

        for tag in ("off-axis", "binj"):
            self.assertIsNone(fits[tag]["extremes"], tag)
            self.assertIsNone(fits[tag]["fit"], tag)
            self.assertIsNone(fits[tag]["deltas"], tag)
            self.assertFalse(fits[tag]["above_floor"], tag)
            self.assertIn(f"T(as-committed)/T({tag}): curves not comparable", console)

    def test_the_record_gives_an_incomparable_pair_the_diagnostic_and_no_numbers(self):
        out, _console = self._attribute()
        md = sweep.record.attribution_section(out)
        self.assertEqual(md.count(self.INCOMPARABLE), 4)
        fixed = md.split("| ratio | d|T| (dB) | dphase (deg) |", 1)[1]
        rows = {cells(l)[0]: cells(l)[1:] for l in fixed.splitlines()[2:]
                if l.startswith("|")}
        self.assertEqual(list(rows), ["`as-committed / above-floor`",
                                      "`as-committed / below-floor`",
                                      "`as-committed / off-axis`",
                                      "`as-committed / binj`"])
        for tag in ("above-floor", "below-floor"):
            dm, dp = rows[f"`as-committed / {tag}`"]
            self.assertEqual(len(dm.split(", ")), 7, tag)
            self.assertEqual(len(dp.split(", ")), 7, tag)
            for cell in dm.split(", ") + dp.split(", "):
                self.assertRegex(cell, r"^[+-]\d+\.\d{3}$", tag)
        for tag in ("off-axis", "binj"):
            self.assertEqual(rows[f"`as-committed / {tag}`"], [self.INCOMPARABLE, ""], tag)


def hov(**kw) -> "sweep.HovPoint":
    base = dict(ssr_cmd=0.6, ssr_v=0.6, fb_v=1.2, vout_v=0.9, pg_v=2.0,
                erramp_v=2.0, isup_a=1e-3)
    base.update(kw)
    return sweep.HovPoint(**base)


def ideal_curve(variant="binj", gm=5e-6, release=1.2, **kw):
    """A HovCurve carrying exactly what `Binj_ss` computes.

    `I = max(0, (VREF - V(SSR)) * 5e-6)`, with VOUT the value the divider then
    puts on the output, so the derived `iinj_a` has to come back out equal to
    the current that was put in.
    """
    pts = []
    for ssr in sweep.HANDOVER_SSR_V:
        i = max(0.0, (release - ssr) * gm)
        fb = sweep.VREF_V
        # KCL at FB, solved for VOUT: I = fb/600k - (vout-fb)/300k
        vout = fb - 300e3 * (i - fb / 600e3)
        pts.append(hov(ssr_cmd=ssr, ssr_v=ssr, fb_v=fb, vout_v=vout))
    base = dict(corner_id="tt_27c_3.30v", corner="tt", temp_c=27.0, vin_v=3.3,
                variant=variant, points=pts)
    base.update(kw)
    return sweep.HovCurve(**base)


class TestHandoverPoint(unittest.TestCase):
    def test_the_injection_current_is_the_same_expression_as_the_margin_rows(self):
        p = hov(fb_v=1.2, vout_v=0.9)
        r = row(fb_v=1.2, vout_v=0.9)
        self.assertAlmostEqual(p.iinj_a, r.iinj_a, places=15)

    def test_it_stays_exact_when_the_loop_is_out_of_regulation(self):
        # FB pushed above VREF with the output at zero: KCL is a statement
        # about the node's branches, not about the loop being closed.
        p = hov(fb_v=1.45, vout_v=0.0)
        self.assertAlmostEqual(p.iinj_a * 1e6, 1.45 / 0.6 + 1.45 / 0.3, places=9)

    def test_in_regulation_is_a_band_around_the_reference(self):
        self.assertTrue(hov(fb_v=sweep.VREF_V).in_regulation)
        self.assertTrue(hov(fb_v=sweep.VREF_V + 0.004).in_regulation)
        self.assertFalse(hov(fb_v=sweep.VREF_V + 0.02).in_regulation)
        self.assertFalse(hov(fb_v=0.0).in_regulation)


class TestHandoverMetricsOnTheKnownIdealElement(unittest.TestCase):
    """The `binj` variant's transfer is closed-form, so the metrics have a
    known answer and are not merely self-consistent."""

    def setUp(self):
        self.c = ideal_curve()

    def test_the_start_current_is_the_intent(self):
        self.assertAlmostEqual(self.c.iinj_start_a * 1e6, 6.0, places=6)

    def test_the_fitted_transconductance_is_the_intent(self):
        self.assertAlmostEqual(self.c.gm_a_per_v * 1e6,
                               -sweep.HANDOVER_INTENT_GM_UA_PER_V, places=6)

    def test_it_releases_exactly_at_vref(self):
        self.assertAlmostEqual(self.c.release_ssr_v,
                               sweep.HANDOVER_INTENT_RELEASE_V, places=6)
        self.assertAlmostEqual(self.c.release_overshoot_v, 0.0, places=6)

    def test_nothing_is_left_flowing_at_vref(self):
        self.assertAlmostEqual(self.c.iinj_at_vref_a, 0.0, places=12)

    def test_the_ideal_element_never_takes_the_loop_out_of_regulation(self):
        self.assertIsNone(self.c.saturated_to_ssr_v)

    def test_interpolation_hits_the_analytic_value_between_samples(self):
        # 0.6125 V is deliberately off the 25 mV grid.
        self.assertAlmostEqual(self.c.iinj_at(0.6125) * 1e6,
                               (1.2 - 0.6125) * 5.0, places=4)


class TestHandoverMetricsCatchTheDefectsTheyExistToCatch(unittest.TestCase):
    def test_a_soft_tail_is_not_reported_as_a_release(self):
        """A threshold crossing that is not final must not count.

        This is the difference between "the element let go" and "the element
        dipped": a transfer that goes below the release threshold and comes
        back has not released, and reporting the first crossing would flatter
        it by exactly the width of the dip.
        """
        c = ideal_curve()
        self.assertAlmostEqual(c.release_ssr_v, 1.2, places=6)
        # put 1 uA back at 2.0 V, well past where the transfer first went
        # quiet, and leave the points above it quiet again
        i = next(k for k, p in enumerate(c.points) if abs(p.ssr_v - 2.0) < 1e-9)
        c.points[i].vout_v = c.points[i].fb_v - 300e3 * (
            1e-6 - c.points[i].fb_v / 600e3)
        self.assertAlmostEqual(c.release_ssr_v, c.points[i + 1].ssr_v,
                               places=6)

    def test_an_element_that_never_releases_reports_none_not_the_last_point(self):
        c = ideal_curve(release=99.0)     # still injecting everywhere
        self.assertIsNone(c.release_ssr_v)
        self.assertIsNone(c.release_overshoot_v)

    def test_an_over_injecting_element_is_reported_as_out_of_regulation(self):
        c = ideal_curve()
        for p in c.points[:5]:
            p.fb_v = 1.45
            p.vout_v = 0.0
        self.assertAlmostEqual(c.saturated_to_ssr_v, c.points[4].ssr_v,
                               places=6)
        self.assertAlmostEqual(c.fb_max_v, 1.45, places=9)

    def test_the_transconductance_fit_ignores_the_saturated_bottom(self):
        """A railed loop is not part of the element's linear range.

        Left in, the out-of-regulation points drag the fitted slope away from
        the transconductance the element actually has where it is in control.
        """
        c = ideal_curve()
        for p in c.points[:8]:
            p.fb_v = 1.45
            p.vout_v = 0.0
        self.assertAlmostEqual(c.gm_a_per_v * 1e6,
                               -sweep.HANDOVER_INTENT_GM_UA_PER_V, places=6)

    def test_the_acquisition_step_is_the_landed_output_not_a_recomputation(self):
        """It has to stay true where the loop is railed.

        Recomputing the step from `I_inj` would report a large negative
        "step" at a saturated ramp state, where the truth is that the output
        is held at zero by a railed error amplifier and there is no step at
        all -- the failure there is the recovery out of saturation, which is a
        different mechanism and belongs in a different sentence.
        """
        c = ideal_curve()
        i = next(k for k, p in enumerate(c.points) if abs(p.ssr_v - 0.05) < 1e-9)
        self.assertAlmostEqual(c.acquisition_step_v(0.05), c.points[i].vout_v,
                               places=12)
        # the ideal element's step is the ramp's own value, 1.5 * V(SSR)
        self.assertAlmostEqual(c.acquisition_step_v(0.05), 1.5 * 0.05, places=6)
        for p in c.points[:i + 1]:
            p.fb_v, p.vout_v = 1.45, 0.0
        self.assertAlmostEqual(c.acquisition_step_v(0.05), 0.0, places=12)

    def test_the_acquisition_state_is_one_of_the_pinned_margin_states(self):
        """The DC transfer and the margins have to be able to talk about the
        same ramp state, or neither can say anything about the other."""
        self.assertIn(sweep.HANDOVER_ACQUISITION_SSR_V,
                      sweep.PHASES["ramp"]["ssr"])
        self.assertIn(sweep.HANDOVER_ACQUISITION_SSR_V, sweep.HANDOVER_SSR_V)

    def test_the_release_threshold_is_small_against_the_divider_current(self):
        # VREF/600k = 2 uA flows in the divider at the settled point; the
        # release bar has to be small against it or "released" means nothing.
        self.assertLess(sweep.HANDOVER_RELEASE_A, 0.05 * sweep.VREF_V / 600e3)


class TestHandoverDeck(unittest.TestCase):
    TEMPLATE = (_TB / "tb_ss_handover.spice.in").read_text()

    class _Corner:
        name = "tt"
        sections = ("typical", "res_typical", "bjt_typical", "diode_typical",
                    "moscap_typical", "mimcap_typical")

    class _Pvt:
        temp_c, vdd, corner_id = 27.0, 3.3, "tt_27c_3.30v"
        corner = None

    class _Pdk:
        design_include, model_lib = "/d.ngspice", "/m.ngspice"

    def render(self, variant):
        pvt = self._Pvt()
        pvt.corner = self._Corner()
        return sweep.render_handover_deck(pvt, self._Pdk(), variant=variant,
                                          netlist=Path("/n.spice"))

    def test_every_placeholder_is_substituted_for_both_variants(self):
        for variant in nv.DUT_VARIANTS:
            with self.subTest(variant=variant):
                self.assertEqual(
                    TOKEN_RE.findall(self.render(variant)), [])

    def test_it_is_the_same_circuit_and_the_same_break_as_the_margin_deck(self):
        margin = (_TB / "tb_ss_loop_gain.spice.in").read_text()
        for line in ("Xdut VIN VOUT EN 0 AINJ BINJ VREF SSRPIN ldo_core",
                     "Vinj AINJ BINJ DC 0 AC 0",
                     "Vref VREF 0 DC 1.2"):
            self.assertIn(line, self.TEMPLATE)
            self.assertIn(line, margin)

    def test_it_uses_the_ramp_phases_load_model(self):
        self.assertIn(f"Rload VOUT NLD {sweep.RATED_LOAD_OHM:g}", self.TEMPLATE)
        self.assertEqual(sweep.PHASES["ramp"]["rload_ohm"],
                         sweep.RATED_LOAD_OHM)

    def test_it_pins_the_model_binning_flag(self):
        self.assertIn(".options wnflag=1", self.TEMPLATE)

    def test_neither_variant_names_the_retired_mirror_node(self):
        """Neither rendered deck probes the mirror node, in either variant.

        Issue #239 retired `has_gmsum`/the `GMSUM_*` substitutions. The node
        itself is back in one variant: since #246 `device` carries
        `design/netlist/ldo_softstart.spice`, where `GMSUM` is the gate of
        `XMgmc_ss`, while `binj` (the ideal `Binj_ss` source, frozen at
        `bfc4a0a`) has no such node. One template serves both, so the shared
        `HOV` line cannot carry a field only `device` could answer.

        What must be absent from BOTH rendered decks is any executable
        reference to the node: the retired `v(xdut.xsoftstart.gmsum)` probe,
        the `let gmsum_dc` alias it was stored under and the `gmsum_v` field
        it fed. In `binj` such a reference would hit a node the netlist
        lacks, and an actual PDK run (issue #239) confirmed ngspice does not
        fail the run for it: it prints a per-point diagnostic and the field
        comes out empty. So this is a check on the rendered text itself, not
        on a run completing.
        """
        dev, binj = self.render("device"), self.render("binj")
        for text in (dev, binj):
            # The template's own retirement comment mentions "gmsum" by name
            # (institutional memory); what must be gone is any executable
            # reference to the node itself.
            self.assertNotIn("v(xdut.xsoftstart.gmsum)", text.lower())
            self.assertNotIn("gmsum_v=", text.lower())
            self.assertNotIn("let gmsum_dc", text.lower())

    def test_the_field_list_matches_the_decks_own_echo(self):
        """The parser's field list and the deck's advertised columns are two
        statements of the same thing; if they drift, the record's columns are
        mislabelled and nothing catches it."""
        for variant in nv.DUT_VARIANTS:
            with self.subTest(variant=variant):
                m = re.search(r'echo "\* columns: HOV ([^"]*)"',
                              self.render(variant))
                self.assertIsNotNone(m)
                named = tuple(t.rstrip("=") for t in m.group(1).split())
                self.assertEqual(named, sweep.HOV_FIELDS)

    def test_the_echoed_line_emits_exactly_the_advertised_columns(self):
        """...and so are the column list and the line that is actually
        written, which is what the parser has to accept."""
        for variant in nv.DUT_VARIANTS:
            with self.subTest(variant=variant):
                text = self.render(variant)
                echo = next(l for l in text.splitlines()
                            if l.strip().startswith('echo "HOV '))
                body = echo.strip()[len('echo "HOV '):].rstrip('"')
                emitted = tuple(t.split("=", 1)[0] for t in body.split())
                cols = re.search(r'echo "\* columns: HOV ([^"]*)"', text)
                self.assertEqual(
                    emitted,
                    tuple(t.rstrip("=") for t in cols.group(1).split()))
                # and the parser accepts a line of exactly that shape
                sweep.parse_hov_fields(
                    "HOV " + " ".join(f"{k}=1.0" for k in emitted))

    def test_the_ssr_grid_spans_the_whole_ramp_including_past_vref(self):
        self.assertEqual(sweep.HANDOVER_SSR_V[0], 0.0)
        self.assertGreater(sweep.HANDOVER_SSR_V[-1], sweep.VREF_V + 1.0)
        step = sweep.HANDOVER_SSR_V[1] - sweep.HANDOVER_SSR_V[0]
        self.assertLessEqual(step, 0.05)
        for a, b in zip(sweep.HANDOVER_SSR_V, sweep.HANDOVER_SSR_V[1:]):
            self.assertAlmostEqual(b - a, step, places=9)


class TestHovParsing(unittest.TestCase):
    GOOD = ("HOV ssr_cmd=0.6 ssr_v=0.6 fb_v=1.2 vout_v=0.9 pg_v=2 "
            "erramp_v=2 isup_a=1e-3")

    def test_the_required_fields_are_required(self):
        self.assertEqual(set(sweep.parse_hov_fields(self.GOOD)),
                         set(sweep.HOV_FIELDS))

    def test_the_retired_mirror_node_field_is_now_unknown(self):
        """`gmsum_v` is an unknown field on the shared `HOV` line.

        It was optional once, reading the `device` variant's `GMSUM` mirror
        node, and issue #239 retired it. #246 brought the node back, but only
        to `device`: `binj` has no `GMSUM` to measure, and one line shape
        parses for both variants. So `HOV_FIELDS` leaves it out, and the
        strictness that makes a missing field an error makes an extra one an
        error too -- adding `gmsum_v` to a row that is otherwise valid
        raises `ValueError` rather than being ignored, the same as any other
        unknown field."""
        with self.assertRaises(ValueError):
            sweep.parse_hov_fields(self.GOOD + " gmsum_v=2.3")

    def test_a_missing_field_is_an_error_not_a_default(self):
        with self.assertRaises(ValueError):
            sweep.parse_hov_fields(self.GOOD.replace(" pg_v=2", ""))

    def test_an_unknown_field_is_rejected(self):
        with self.assertRaises(ValueError):
            sweep.parse_hov_fields(self.GOOD + " nonsense=1")

    def test_a_positional_field_is_rejected(self):
        with self.assertRaises(ValueError):
            sweep.parse_hov_fields(self.GOOD + " 1.234")

    def test_every_rejection_still_names_the_HOV_line_not_a_ROW_line(self):
        """The strictness is `harness.report.parse_row_fields()`, shared with
        the margin decks' `ROW` lines, so the one thing delegation could lose
        is which line kind the operator is being told about. Each failure mode
        must still say `HOV`, because that is the word in the log line they
        will go read."""
        for bad in (self.GOOD + " 1.234",            # positional
                    self.GOOD.replace(" pg_v=2", ""),  # missing
                    self.GOOD + " nonsense=1",       # unknown
                    self.GOOD + " pg_v=3"):          # repeated
            with self.subTest(line=bad):
                with self.assertRaises(ValueError) as cm:
                    sweep.parse_hov_fields(bad)
                msg = str(cm.exception)
                # prefix, not containment: the echoed line is part of every
                # message, so `assertIn("HOV", ...)` would hold for any tag
                self.assertTrue(msg.startswith("HOV "), msg)
                self.assertNotIn("ROW", msg)


class TestHandoverConsistencyCheck(unittest.TestCase):
    def test_it_compares_only_states_the_two_decks_actually_share(self):
        c = ideal_curve(variant="device")
        r = row(variant="device", phase="ramp", ssr_cmd="0.6", ssr_v=0.6,
                ceff_f=1e-6, esr_ohm=0.1, vout_v=c.iinj_at(0.6) * 0 + 0.9)
        worst, n = sweep.handover_consistency([c], [r])
        self.assertEqual(n, 1)
        # the sink/anchor phases use a different load model, so they are not
        # comparable and must not be counted
        other = row(variant="device", phase="sink", ssr_cmd="1.25", ssr_v=1.25,
                    ceff_f=1e-6, esr_ohm=0.1)
        _, n2 = sweep.handover_consistency([c], [r, other])
        self.assertEqual(n2, 1)

    def test_a_ramp_state_the_transfer_did_not_sample_is_not_compared(self):
        c = ideal_curve(variant="device")
        r = row(variant="device", phase="ramp", ssr_cmd="0.61", ssr_v=0.61,
                ceff_f=1e-6, esr_ohm=0.1)
        _, n = sweep.handover_consistency([c], [r])
        self.assertEqual(n, 0)


class TestKltFrontEnd(unittest.TestCase):
    """The `klt sim` batch front end: request shape and report parsing.

    Issue #451 moved this experiment's grid onto `klt sim`, so
    ``klt_run.py`` now decides what is simulated and how the returned report
    becomes `ROW`/`HOV` lines. Nothing here needs klt installed or a
    simulator: the request is a dict and the report is a dict, so both sides
    are checked against the deck's own strict parsers offline.

    These are *not* a substitute for a real batch run -- they cannot catch a
    klt-side schema change, only a drift between this front end and the
    decks it stands in for.
    """

    DUT = _TB / "sweep.py"      # any file: only copied and named, never simulated
    AXES = {"process": ("tt",), "temps": (27.0,), "supplies": (2.97, 3.30)}
    CID = "tt_27c_3.30v"
    FULL = dict(ssr_v=0.05, fb_v=1.2, vout_v=0.075, isup_a=1e-4,
                dcgain_db=60.0, f0_hz=1e5, phase_at_f0_deg=-120.0,
                f180_hz=1e6, gain_at_f180_db=15.0, f0_rising_hz=2e5,
                resurgence_db=-1.0)

    @property
    def klt_run(self):
        return sweep.klt_run

    def margin_request(self, phase):
        return self.klt_run.margin_job(
            "t", sweep.PHASES[phase], 1e-6, 0.1, self.DUT, 400, "0.01", "1e9",
            self.AXES).request()

    @staticmethod
    def corner(ssr, vals, diags=()):
        return {"process": "tt", "temperature_c": 27.0, "status": "ok",
                "passes": [], "params": {"vsup": 3.3, "vssr": ssr},
                "diagnostics": list(diags),
                "measurements": [{"name": k, "value": v, "status": "ok"}
                                 for k, v in vals.items()]}

    def test_a_pinned_phase_zips_the_supply_with_every_ramp_state(self):
        """Both axes are `.param` rows, not an `alter` of a source.

        The supply and V(SSR) have to be swept as corner parameters so each
        (supply, ramp state) pair is its own corner in the report; collapsing
        either into an `alter` would make the two indistinguishable on the
        way back.
        """
        ramp = sweep.PHASES["ramp"]
        prm = self.margin_request("ramp")["corners"]["params"]
        self.assertEqual(len(prm["vsup"]), 2 * len(ramp["ssr"]))
        self.assertEqual(len(prm["vssr"]), 2 * len(ramp["ssr"]))
        self.assertEqual(
            set(zip(prm["vsup"], prm["vssr"])),
            {(s, v) for s in self.AXES["supplies"] for v in ramp["ssr"]})
        self.assertNotIn("supply_v", self.margin_request("ramp")["corners"])

    def test_the_anchor_phase_has_no_ramp_axis_and_leaves_ssrpin_floating(self):
        req = self.margin_request("anchor")
        self.assertEqual(list(req["corners"]["params"]), ["vsup"])
        body = self.klt_run.margin_body(sweep.PHASES["anchor"], 1e-6, 0.1)
        self.assertFalse(any(ln.startswith("Vssr ")
                             for ln in body.splitlines()),
                         "the anchor phase must not pin SSRPIN")

    def test_the_margin_request_grades_every_margin_field_as_a_tian_metric(self):
        req = self.margin_request("anchor")
        self.assertEqual([p["name"] for p in req["analysis"]["passes"]],
                         ["inj_v", "inj_i"])
        self.assertEqual(
            {m["name"] for m in req["measurements"]},
            {"ssr_v", "fb_v", "vout_v", "isup_a", *self.klt_run.ROW_METRICS},
            "a margin field that is not a measurement is ungraded")

    def test_the_handover_request_is_an_op_sweep_with_no_tian(self):
        req = self.klt_run.handover_job(
            "h", self.DUT, sweep.HANDOVER_SSR_V, self.AXES).request()
        self.assertEqual(req["analysis"]["kind"], "op")
        self.assertEqual(len(req["corners"]["params"]["vssr"]),
                         len(self.AXES["supplies"]) * len(sweep.HANDOVER_SSR_V))
        self.assertTrue(all("tian" not in m for m in req["measurements"]))
        self.assertEqual({m["name"] for m in req["measurements"]},
                         set(sweep.HOV_FIELDS) - {"ssr_cmd"})

    def test_report_values_are_keyed_by_corner_and_ramp_state(self):
        """Two ramp states at one corner must stay two entries.

        Keying on the corner alone would silently keep whichever ramp state
        klt happened to return last and report it for all of them.
        """
        vals, probs = self.klt_run.collect(
            {"corners": [self.corner(0.05, self.FULL),
                         self.corner(1.15, dict(self.FULL, ssr_v=1.15))]})
        self.assertEqual(probs, [])
        self.assertEqual(set(vals), {(self.CID, "0.05"), (self.CID, "1.15")})
        self.assertEqual(vals[(self.CID, "0.05")]["ssr_v"], 0.05)
        self.assertEqual(vals[(self.CID, "1.15")]["ssr_v"], 1.15)

    def test_klt_written_row_lines_parse_with_the_decks_own_strict_parser(self):
        """The front end has to emit exactly what the deck emits.

        `parse_row_fields` is the same strict parser used on a local
        ngspice log, so this is the assertion that a batch row and a local
        row are the same record. The gain margin is also sign-flipped on the
        way through: klt reports the gain at the -180 deg crossing, the deck
        reports its negation.
        """
        vals, _ = self.klt_run.collect(
            {"corners": [self.corner(0.05, self.FULL),
                         self.corner(1.15, dict(self.FULL, ssr_v=1.15))]})
        log = self.klt_run.margin_log(
            self.CID, "device", "ramp", {"ssr": (0.05, 1.15)}, [1e-6], [0.1],
            {("device", "ramp", 1e-6, 0.1): vals})
        rows = [sweep.parse_row_fields(ln)
                for ln in log.splitlines() if ln.startswith("ROW ")]
        self.assertEqual([r["ssr_cmd"] for r in rows], ["0.05", "1.15"],
                         "the ramp state is the outermost loop")
        self.assertEqual(float(rows[0]["gain_at_f180_db"]), -15.0)

    def test_a_metric_klt_reports_unavailable_is_an_empty_row_field(self):
        """No -180 deg crossing in band is an absence, not a problem.

        Locally that is a `meas` that found nothing and wrote an empty
        field; through klt it arrives as a `tian_metric_unavailable`
        diagnostic. Both have to land as the same empty field, or the batch
        path would turn a legitimately unmeasurable corner into a failure.
        """
        gone = dict(self.FULL, f180_hz=None, gain_at_f180_db=None)
        diag = [{"code": "measurement",
                 "message": f"[tian_metric_unavailable] measurement "
                            f"'{n}': no crossing"}
                for n in ("f180_hz", "gain_at_f180_db")]
        vals, probs = self.klt_run.collect(
            {"corners": [self.corner(0.05, gone, diag)]})
        self.assertEqual(probs, [])
        line = self.klt_run.row_line("0.05", 1e-6, 0.1, vals[(self.CID, "0.05")])
        self.assertEqual(sweep.parse_row_fields(line)["f180_hz"], "")

    def test_klt_written_hov_lines_parse_with_the_handover_strict_parser(self):
        hlog = self.klt_run.handover_log(
            self.CID, (0.05,), {(self.CID, "0.05"): self.FULL})
        line = next(ln for ln in hlog.splitlines() if ln.startswith("HOV "))
        self.assertEqual(sweep.parse_hov_fields(line)["ssr_cmd"], "0.05")


class TestRecordIsAppendOnly(unittest.TestCase):
    def test_the_sweep_writes_through_the_guarded_helper(self):
        src = (_TB / "sweep.py").read_text()
        self.assertIn("write_markdown_record(record_id, md, records_dir)", src)
        self.assertNotIn(".write_text(md)", src)


class TestSharedLocalGridFlags(unittest.TestCase):
    """The local-grid CLI block comes from ``harness.klt_grid`` (issue #621).

    Static source checks live in ``test_cli.LocalGridCliTests``; this one
    drives the sweep's *real* parser, so a flag the dedup dropped or renamed
    fails here rather than at the top of someone's PVT run.
    """

    def test_every_grid_flag_the_sweep_listed_before_is_still_there(self):
        args = sweep.build_arg_parser().parse_args([])
        self.assertEqual(
            (args.backend, args.in_flight, args.jobs, args.no_write,
             args.subset_reason, args.supersedes),
            (None, 6, klt_grid.DEFAULT_JOBS, False, "", ""))

    def test_the_bench_specific_backend_clause_survived_the_move(self):
        text = " ".join(sweep.build_arg_parser().format_help().split())
        self.assertIn("each (variant, phase, C_eff, ESR) configuration is a "
                      "`klt sim` request", text)
        self.assertIn("the DC hand-over transfer is one `op` request per "
                      "variant", text)

    def test_the_bench_keeps_its_own_flags_out_of_the_shared_block(self):
        text = sweep.build_arg_parser().format_help()
        for flag in ("--variants", "--phases", "--skip-crosscheck",
                     "--skip-handover", "--explore", "--ac-dec", "--author"):
            self.assertIn(flag, text)


def gm_row(gm: float, **kw) -> "sweep.Row":
    """A `row()` whose gain margin is `gm` dB.

    `inf` is the sweep's own "no -180 deg crossing in band" (`Row.gm_db`):
    the deck's `meas` found nothing, which is an empty `gain_at_f180_db`.
    """
    return row(f180_hz=None if math.isinf(gm) else 1e7,
               gain_at_f180_db=None if math.isinf(gm) else -gm, **kw)


def cells(line: str) -> list[str]:
    """The cells of one rendered Markdown table row, stripped.

    A row is read by position (`AB_N`, `AB_DPM`, `AB_AT`, `AB_DGM`: the
    columns "n", "worst dPM", "at", "worst dGM"), so a test on it is a
    statement about the table's shape as well as its text.
    """
    return [c.strip() for c in line.strip().strip("|").split("|")]


AB_N, AB_DPM, AB_AT, AB_DGM = 2, 3, 4, 5


class TestAbGainMarginColumnCountsACrossingMismatch(unittest.TestCase):
    """A -180 deg crossing only one variant has is reported, not dropped.

    Issue #904. `ab_table` pairs every `device` row with the `binj` row at
    the same (phase, ramp state, corner, C_eff, ESR). Making a -180 deg
    crossing appear or disappear is the largest effect the injection element
    can have on the gain margin, and the "worst dGM" cell used to drop such
    a pair without a word: it showed the minimum over the pairs with two
    finite margins, or `n/a` when there were none. The delta is now the
    shared `record_compare.delta` -- two infinite margins are 0 dB apart,
    one infinite against one finite is a crossing mismatch with no dB value
    -- and the cell counts the mismatches beside the minimum whenever there
    are any.
    """

    def gm_cell(self, *pairs: tuple[float, float]) -> str:
        """The "worst dGM" cell over (device GM, binj GM) pairs.

        Each pair gets its own ESR so the points stay distinct, and every
        point has a measured phase margin.
        """
        rows = [gm_row(gm, variant=v, esr_ohm=0.1 * (i + 1))
                for i, pair in enumerate(pairs)
                for v, gm in zip(("device", "binj"), pair, strict=True)]
        lines, _ = sweep.record.ab_table(rows)
        self.assertEqual(len(lines), 3, lines)
        return cells(lines[2])[AB_DGM]

    def test_a_finite_pair_beside_a_crossing_mismatch_reports_both(self):
        self.assertEqual(self.gm_cell((9.0, 12.0), (9.0, math.inf)),
                         "-3.00 (1 crossing mismatch)")

    def test_the_opposite_ordering_is_the_same_one_mismatch(self):
        self.assertEqual(self.gm_cell((9.0, 12.0), (math.inf, 9.0)),
                         "-3.00 (1 crossing mismatch)")

    def test_an_all_mixed_bucket_reports_the_count_and_no_number(self):
        self.assertEqual(self.gm_cell((9.0, math.inf), (math.inf, 9.0)),
                         "*2 crossing mismatches*")

    def test_a_lone_mixed_pair_is_identified_as_a_crossing_mismatch(self):
        self.assertEqual(self.gm_cell((9.0, math.inf)),
                         "*1 crossing mismatch*")
        self.assertEqual(self.gm_cell((math.inf, 9.0)),
                         "*1 crossing mismatch*")

    def test_two_infinite_margins_are_zero_db_and_no_mismatch(self):
        self.assertEqual(self.gm_cell((9.0, 12.0), (math.inf, math.inf)),
                         "-3.00")
        self.assertEqual(self.gm_cell((math.inf, math.inf)), "+0.00")

    def test_two_infinite_margins_take_part_in_the_minimum(self):
        self.assertEqual(self.gm_cell((12.0, 9.0), (math.inf, math.inf)),
                         "+0.00")

    def test_a_finite_only_bucket_is_unchanged(self):
        self.assertEqual(self.gm_cell((9.0, 12.0), (9.0, 10.5)), "-3.00")
        self.assertEqual(self.gm_cell((12.0, 9.0)), "+3.00")

    def test_the_phase_margin_columns_keep_their_own_pairing_and_point(self):
        rows = [
            gm_row(9.0, variant="device", esr_ohm=0.1, phase_at_f0_deg=-114.0),
            gm_row(12.0, variant="binj", esr_ohm=0.1, phase_at_f0_deg=-115.0),
            gm_row(9.0, variant="device", esr_ohm=0.5, phase_at_f0_deg=-125.0,
                   vout_v=0.901),
            gm_row(math.inf, variant="binj", esr_ohm=0.5,
                   phase_at_f0_deg=-122.0),
        ]
        lines, pairs = sweep.record.ab_table(rows)
        c = cells(lines[2])
        self.assertEqual(len(c), 8)
        self.assertEqual(c[AB_N], "2")
        self.assertEqual(c[AB_DPM], "**-3.00**")
        self.assertEqual(c[AB_AT], "`tt_27c_3.30v` / 1uF_500mohm")
        self.assertEqual(c[AB_DGM], "-3.00 (1 crossing mismatch)")
        self.assertEqual(c[6], "+0.001")
        self.assertEqual([p[3] for p in pairs], [-3.0, None])


class TestAbGainMarginColumnWithoutAPairedPhaseMargin(unittest.TestCase):
    """The row layout with no paired 0 dB crossing renders the gain margin.

    Issue #904. At `V(SSR) = 0` the pass device is not conducting, so no
    point there has a 0 dB crossing and the bucket takes the `*no paired
    0 dB crossing*` layout. That layout used to exit before rendering the
    gain-margin cell -- and it is the one bucket of the committed matrix
    where the crossing mismatches are. The rows below are that bucket's:
    its two mismatches, at 4.7 uF / 500 mOhm, and its infinite `binj`
    margins that have no `device` mate.
    """

    ZERO_V = dict(phase="ramp", ssr_cmd="0", ssr_v=0.0, ceff_f=4.7e-6,
                  esr_ohm=0.5, phase_at_f0_deg=None, f0_hz=None,
                  dcgain_db=-150.0)

    def pair_at(self, corner_id: str, device_gm: float,
                binj_gm: float) -> tuple:
        """The `device` row and the `binj` row of one pair at `corner_id`."""
        return (gm_row(device_gm, variant="device", corner_id=corner_id,
                       **self.ZERO_V),
                gm_row(binj_gm, variant="binj", corner_id=corner_id,
                       **self.ZERO_V))

    def row_cells(self, *rows: "sweep.Row") -> list[str]:
        lines, _ = sweep.record.ab_table(list(rows))
        self.assertEqual(len(lines), 3, lines)
        return cells(lines[2])

    def test_the_gain_margin_stands_beside_the_absent_phase_margin(self):
        c = self.row_cells(
            *self.pair_at("fs_-40c_3.63v", 270.24, math.inf),
            *self.pair_at("fs_27c_3.63v", 266.88, math.inf),
            *self.pair_at("ff_27c_3.30v", 12.34, 15.66),
        )
        self.assertEqual(c[AB_N], "3")
        self.assertEqual(c[AB_DPM], "*no paired 0 dB crossing*")
        self.assertEqual(c[AB_AT], "-")
        self.assertEqual(c[AB_DGM], "-3.32 (2 crossing mismatches)")

    def test_a_lone_mixed_pair_without_phase_margin_is_still_identified(self):
        c = self.row_cells(*self.pair_at("fs_-40c_3.63v", 270.24, math.inf))
        self.assertEqual(c[AB_N], "1")
        self.assertEqual(c[AB_DPM], "*no paired 0 dB crossing*")
        self.assertEqual(c[AB_DGM], "*1 crossing mismatch*")

    def test_an_unmatched_row_cannot_inflate_the_mismatch_count(self):
        c = self.row_cells(
            *self.pair_at("fs_-40c_3.63v", 270.24, math.inf),
            gm_row(math.inf, variant="binj", corner_id="ff_-40c_3.63v",
                   **{**self.ZERO_V, "ceff_f": 1e-6}),
            gm_row(math.inf, variant="binj", corner_id="sf_-40c_3.63v",
                   **self.ZERO_V),
            gm_row(12.34, variant="device", corner_id="ff_27c_3.30v",
                   **{**self.ZERO_V, "ceff_f": 1e-6}),
        )
        self.assertEqual(c[AB_N], "1")
        self.assertEqual(c[AB_DPM], "*no paired 0 dB crossing*")
        self.assertEqual(c[AB_DGM], "*1 crossing mismatch*")


class TestCommittedZeroVoltRampBucket(unittest.TestCase):
    """The A/B table of record `20260910-015601-2387ece`, replayed (#904).

    That matrix has 440 matched device/binj pairs at `V(SSR) = 0` and no
    paired 0 dB crossing among them, so the committed record prints a dash
    in the gain-margin cell. Two of the pairs -- `binj` has no -180 deg
    crossing in band where `device` has one, at `fs_-40c_3.63v` (270.24 dB)
    and `fs_27c_3.63v` (266.88 dB), 4.7 uF / 500 mOhm -- are the crossing
    mismatches, and the other 438 pairs have two finite margins. The matrix
    CSV stores PM and GM to two decimals, so the replayed minimum is the
    CSV's, not the sweep's unrounded one. `EXPECTED_DGM` is the gain-margin
    cell of every bucket: the nine finite-only buckets print what they
    printed before #904 and must keep printing it. No simulator runs;
    nothing is written under `records/`.
    """

    RECORD = "20260910-015601-2387ece"
    KEY_FIELDS = ("variant", "phase", "ssr_cmd", "corner_id", "ceff_uf",
                  "esr_ohm")
    EXPECTED_DGM = {
        ("ramp", "0"): "-148.34 (2 crossing mismatches)",
        ("ramp", "0.05"): "-4.08",
        ("ramp", "0.15"): "-1.47",
        ("ramp", "0.6"): "-0.22",
        ("ramp", "1.15"): "+0.05",
        ("ramp", "1.25"): "+0.00",
        ("sink", "1.15"): "-0.30",
        ("sink", "1.25"): "-0.30",
        ("sink", "1.8"): "-0.16",
        ("anchor", "free"): "-0.05",
    }

    @classmethod
    def rows(cls) -> list:
        """The committed matrix as `Row`s: `csv_row()` read back."""
        matrix = record_compare.load(cls.RECORD, cls.KEY_FIELDS,
                                     _TB.parent / "records")
        return [
            row_from_csv(d, num=record_compare.parse_num, allow_missing_gm=True)
            for d in matrix.values()
        ]

    def table(self) -> list[str]:
        lines, _ = sweep.record.ab_table(self.rows())
        return lines

    def test_the_zero_volt_bucket_names_both_mismatches(self):
        by_bucket = {tuple(cells(l)[:2]): cells(l) for l in self.table()[2:]}
        zero_v = by_bucket[("`ramp`", "0")]
        self.assertEqual(zero_v[AB_N], "440")
        self.assertEqual(zero_v[AB_DPM], "*no paired 0 dB crossing*")
        self.assertEqual(zero_v[AB_AT], "-")
        self.assertEqual(zero_v[AB_DGM], "-148.34 (2 crossing mismatches)")

    def test_the_whole_gain_margin_column_of_the_committed_matrix(self):
        got = {(c[0].strip("`"), c[1]): c[AB_DGM]
               for c in map(cells, self.table()[2:])}
        self.assertEqual(got, self.EXPECTED_DGM)


class CountingRows(list):
    """A row list that counts how many times it is walked end to end.

    Every ``for``, comprehension or generator over the list is one full pass
    over the matrix; ``passes`` is that count, which is what #970 is about.
    """

    def __init__(self, items=()):
        super().__init__(items)
        self.passes = 0

    def __iter__(self):
        self.passes += 1
        return super().__iter__()


def _pre970_state_table(rows: list) -> list[str]:
    """``record.state_table`` exactly as it stood before #970: the oracle.

    The pre-change code, grouping the whole list once per key, kept so the
    test below compares the single-grouping renderer against what the
    committed records were rendered with rather than against a copy of
    itself.
    """
    rec = sweep.record
    keyfn = lambda r: (r.variant, r.phase, r.ssr_cmd)
    out = ["| phase | V(SSR) | variant | worst PM (deg) | GM there (dB) | f0 there (Hz) | worst corner / config | VOUT there (V) | I_inj there (uA) |",
           "|---|---|---|---|---|---|---|---|---|"]
    for key in sorted(rec.group(rows, keyfn), key=rec._state_order):
        bucket = rec.group(rows, keyfn)[key]
        measured = [r for r in bucket if r.pm_deg is not None]
        if not measured:
            out.append(
                f"| `{key[1]}` | {key[2]} | `{key[0]}` | *no 0 dB crossing at "
                f"any of the {len(bucket)} points* | - | - | - | "
                f"{bucket[0].vout_v:.4g} | {bucket[0].iinj_a * 1e6:+.3f} |")
            continue
        w = rec.worst_of(measured)
        out.append(
            f"| `{key[1]}` | {key[2]} | `{key[0]}` | **{rec.pm_str(w)}** | "
            f"{rec.gm_str(w)} | {rec._hz(w.f0_hz)} | `{w.corner_id}` / {w.cfg_id} | "
            f"{w.vout_v:.4g} | {w.iinj_a * 1e6:+.3f} |")
    return out


def _pre970_handover_table(rows: list, corner_id: str) -> list[str]:
    """``record.handover_table`` exactly as it stood before #970: the oracle.

    The minimum effective capacitance is re-evaluated inside the row filter,
    over the WHOLE input, for every row that reaches that clause.
    """
    sel = [r for r in rows
           if r.corner_id == corner_id and r.phase == "ramp"
           and r.ceff_f == min(r2.ceff_f for r2 in rows)
           and abs(r.esr_ohm - 0.1) < 1e-12]
    out = ["| V(SSR) | variant | landed VOUT (V) | landed FB (V) | I_inj into FB (uA) | 1.5*V(SSR) (V) |",
           "|---|---|---|---|---|---|"]
    for key in sorted({(r.ssr_cmd, r.variant) for r in sel},
                      key=lambda k: (float(k[0]), k[1])):
        for r in sel:
            if (r.ssr_cmd, r.variant) == key:
                out.append(
                    f"| {r.ssr_cmd} | `{r.variant}` | {r.vout_v:.5f} | "
                    f"{r.fb_v:.5f} | {r.iinj_a * 1e6:+.4f} | "
                    f"{1.5 * r.ssr_v:.5f} |")
                break
    return out


class TestRecordTablesScanTheMatrixOnce(unittest.TestCase):
    """`state_table` and `handover_table` walk the matrix once each (#970).

    Both renderers build their table from the whole matrix, and both used to
    rescan it per output row: `state_table` grouped the full list once for
    the keys and then once more for every key -- 21 passes over the committed
    record's 11,450 rows for 20 data rows -- and `handover_table` re-evaluated
    the grid's smallest effective capacitance, over the whole input, for
    every ramp row at the requested corner: 121 passes for 12 data rows.
    Neither value depends on the key or the row it is looked up for, so one
    grouping and one minimum are enough.

    The pass counts are pinned here, and so is the contract the change had to
    keep: byte-identical lines against the pre-#970 renderers on the
    committed matrix, on empty input and on an absent corner; the hand-over
    minimum taken over the WHOLE input, so a corner that lacks the grid's
    smallest capacitance renders no rows even when it has larger ones; and
    the header alone, never an exception, on an empty matrix. The committed
    matrix exercises both branches of `state_table` -- its first data row is
    a bucket with no 0 dB crossing, its second a measured one.
    """

    RECORD = "20260910-015601-2387ece"
    HANDOVER_CORNER = "tt_27c_3.30v"
    FIRST_HANDOVER_ROW = "| 0 | `binj` | 0.00018 | 1.20012 | +6.0000 | 0.00000 |"

    @classmethod
    def setUpClass(cls):
        matrix = record_compare.load(
            cls.RECORD, TestCommittedZeroVoltRampBucket.KEY_FIELDS,
            _TB.parent / "records")
        cls.matrix = [
            row_from_csv(d, num=record_compare.parse_num, allow_missing_gm=True)
            for d in matrix.values()
        ]

    def test_the_replay_is_the_whole_committed_matrix(self):
        """The sizes the pass counts below are read against.

        20 state keys mean the pre-#970 renderer grouped 1 + 20 times, and
        120 ramp rows at the hand-over corner mean it took the minimum
        1 + 120 times.
        """
        self.assertEqual(len(self.matrix), 11450)
        self.assertEqual(
            len({(r.variant, r.phase, r.ssr_cmd) for r in self.matrix}), 20)
        self.assertEqual(
            sum(r.corner_id == self.HANDOVER_CORNER and r.phase == "ramp"
                for r in self.matrix), 120)

    def test_state_table_groups_the_matrix_once(self):
        counted = CountingRows(self.matrix)
        lines = sweep.record.state_table(counted)
        self.assertEqual(len(lines) - 2, 20)
        self.assertEqual(counted.passes, 1)
        legacy = CountingRows(self.matrix)
        _pre970_state_table(legacy)
        self.assertEqual(legacy.passes, 21)

    def test_handover_table_reads_the_matrix_at_most_twice(self):
        counted = CountingRows(self.matrix)
        lines = sweep.record.handover_table(counted, self.HANDOVER_CORNER)
        self.assertEqual(len(lines) - 2, 12)
        self.assertLessEqual(counted.passes, 2)
        legacy = CountingRows(self.matrix)
        _pre970_handover_table(legacy, self.HANDOVER_CORNER)
        self.assertEqual(legacy.passes, 121)

    def test_lines_match_the_pre970_renderers_byte_for_byte(self):
        for label, rows, corner in (
            ("committed", self.matrix, self.HANDOVER_CORNER),
            ("empty", [], self.HANDOVER_CORNER),
            ("absent corner", self.matrix, "no_such_corner_27c_3.30v"),
        ):
            with self.subTest(label):
                self.assertEqual(sweep.record.state_table(rows),
                                 _pre970_state_table(rows))
                self.assertEqual(
                    sweep.record.handover_table(rows, corner),
                    _pre970_handover_table(rows, corner))

    def test_the_committed_tables_keep_their_ordering_and_first_row(self):
        state = sweep.record.state_table(self.matrix)
        self.assertEqual(
            state[2],
            "| `ramp` | 0 | `binj` | *no 0 dB crossing at any of the 630 "
            "points* | - | - | - | 0.0001902 | +6.000 |")
        self.assertTrue(state[3].startswith("| `ramp` | 0 | `device` | **"))
        handover = sweep.record.handover_table(self.matrix,
                                               self.HANDOVER_CORNER)
        self.assertEqual(handover[2], self.FIRST_HANDOVER_ROW)

    def test_handover_minimum_is_over_the_whole_input_not_the_corner(self):
        rows = [row(corner_id="tt_27c_3.30v", ssr_cmd=str(v), ssr_v=v,
                    vout_v=1.5 * v, ceff_f=c)
                for v in (0.05, 1.15) for c in (1e-6, 4.7e-6)]
        rows += [row(corner_id="ff_27c_3.30v", ssr_cmd=str(v), ssr_v=v,
                     vout_v=1.5 * v, ceff_f=0.47e-6)
                 for v in (0.05, 1.15)]
        # The grid's smallest capacitance is at `ff` only, so `tt` -- which
        # has ramp rows at two larger ones -- renders no rows at all.
        tt = sweep.record.handover_table(rows, "tt_27c_3.30v")
        self.assertEqual(tt, sweep.record.handover_table([], "tt_27c_3.30v"))
        self.assertEqual(tt, _pre970_handover_table(rows, "tt_27c_3.30v"))
        ff = sweep.record.handover_table(rows, "ff_27c_3.30v")
        self.assertEqual(len(ff) - 2, 2)
        self.assertEqual(ff, _pre970_handover_table(rows, "ff_27c_3.30v"))

    def test_an_empty_matrix_renders_the_header_alone(self):
        self.assertEqual(sweep.record.state_table([]),
                         sweep.record.state_table(self.matrix)[:2])
        self.assertEqual(sweep.record.handover_table([], self.HANDOVER_CORNER),
                         sweep.record.handover_table(
                             self.matrix, self.HANDOVER_CORNER)[:2])


class TestRenderRecordSmoke(unittest.TestCase):
    """`render_record` renders a whole record from fabricated inputs (#658).

    This driver mints its published evidence through `render_record`, and no
    test called it: a wrong key or a bad template splice in it raised only
    after the entire PVT grid had run, at record-write time -- the most
    expensive possible place to discover that, and invisible to a green
    `unittest` run before it. These smoke tests call it with a four-row
    fabricated device/binj A/B (two ramp states at one corner, one output
    network cell) and check the reported A/B measurements and environment
    metadata for no-klt, klt-local and klt-batch runs. Deliberately no golden
    file -- the record prose evolves (the #609 Champion ruling accepted
    exactly such a change), so pinning the full text would only make this
    test churn on every wording edit.

    Stubbed, and why: `ngspice_version` shells out to the host's ngspice and
    `ngspice_binary_sha256` hashes that binary. This module's contract is
    no-ngspice (matching `test_loop_stability.py`, where the same stubbing
    is reasoned through); a smoke render must not depend on what is (or is
    not) installed. `socket.gethostname()` is left live -- it is a plain
    stdlib call with no external dependency.
    """

    RECORD_ID = "unittest-000000-smoke"
    COMMAND_BULLET = "- Command: `./sim/soft-start-loop-gain/testbench/run.sh`"
    PDK_BULLET = "- PDK: gf180mcuD @ open_pdks `unittest`"

    def _render(self, klt_info=None, *, device_phases=(-120.0, -120.0),
                curves=(), xcheck=None) -> str:
        # device/binj mates at the same (phase, ramp state, corner, C_eff,
        # ESR), so `ab_table` has pairs to tabulate and `handover_table` has
        # a two-state transfer at the tt corner. VOUT follows the intended
        # 1.5*V(SSR) ramp and FB sits near VREF, which are the physical
        # relationships the derived columns (I_inj, the hand-over tracking
        # error) are computed from -- the values only have to be finite and
        # self-consistent, not measured.
        rows = [
            row(variant=variant, ssr_cmd=str(v), ssr_v=v, vout_v=1.5 * v,
                fb_v=1.1975, phase_at_f0_deg=phase,
                f0_hz=1e5 if phase is not None else None,
                dcgain_db=100.0 if phase is not None else -1.0)
            for variant, phases in (("device", device_phases), ("binj", (-120.0, -120.0)))
            for v, phase in zip((0.05, 1.15), phases, strict=True)
        ]
        args = SimpleNamespace(ac_dec=int(sweep.AC_DEC), author="unittest",
                               phases=["ramp"], subset_reason="", supersedes=None)
        pdk = SimpleNamespace(
            variant="gf180mcuD", version="unittest",
            provenance=lambda: {
                "path": "",
                "variant": "gf180mcuD",
                "open_pdks_version": "unittest",
                "discovered_via": "",
            })
        # Since the #608 split, `render_record` lives in `record.py` (loaded
        # by sweep as the `sweep.record` module object), so the stubs patch
        # THAT module's globals -- patching `sweep` itself would no longer
        # reach the code under test.
        with \
                unittest.mock.patch.object(sweep.record, "ngspice_version",
                                           lambda: "ngspice-46 (stubbed)"), \
                unittest.mock.patch.object(sweep.record, "ngspice_binary_sha256",
                                           lambda: "0" * 64):
            return sweep.record.render_record(
                record_id=self.RECORD_ID, rows=rows, grid=["tt_27c_3.30v"],
                ceffs=[1e-6], esrs=[0.1], pdk=pdk,
                prov={"commit": "abc1234", "short": "abc1234",
                      "branch": "unittest", "dirty": False},
                args=args,
                xcheck={"skipped": True} if xcheck is None else xcheck,
                attribution=[], seeded=(), curves=curves, klt_info=klt_info)

    @staticmethod
    def ab_rows(md: str) -> list[list[str]]:
        """The data rows of the record's A/B table (section 3), as cells."""
        after = md.split("worst dPM (deg) | at |", 1)[1]
        return [cells(l) for l in after.split("\n\n", 1)[0].splitlines()[2:]]

    def test_provenance_and_handover_describe_the_measured_variants(self):
        md = self._render(curves=[ideal_curve("device", gm=4e-6), ideal_curve()])
        provenance = md.split("**Netlist provenance**")[1].split("**Corner matrix run**")[0]
        for blurb in nv.VARIANT_BLURB.values():
            self.assertIn(blurb, provenance)
            self.assertEqual(md.count(blurb), 1)
        self.assertNotRegex(" ".join(md.split()), r"(?:same|identical) `Binj_ss`")
        self.assertIn("+345.0 mV to +345.0 mV", md)

    def test_paired_phase_margins_on_either_side_of_the_tolerance(self):
        for phases, span, relation, delta_range, mean, worst_pm in (
            ((-121.0, -118.0), "2.00", "within", "-1.00 deg to +2.00", "+0.50", "59.00"),
            ((-126.0, -117.0), "6.00", "above", "-6.00 deg to +3.00", "-1.50", "54.00"),
        ):
            with self.subTest(phases=phases):
                md = self._render(device_phases=phases)
                headline = md.split("**Result**:")[1].split("**1.")[0]
                self.assertIn(f"{span} deg", headline)
                self.assertIn(f"{relation} the {sweep.XCHECK_PM_TOL_DEG:g} deg", headline)
                self.assertIn("cannot isolate", headline)
                self.assertIn(f"{delta_range} deg", md)
                self.assertIn(f"mean {mean} deg", md)
                self.assertIn(f"{worst_pm} deg with `device`", md)
                self.assertIn("60.00 deg with `binj`", md)

    def test_no_paired_crossing_has_no_phase_margin_comparison(self):
        md = self._render(device_phases=(None, None))
        self.assertIn("no phase-margin comparison", md)
        self.assertIn("no phase-margin delta is computed", md)
        self.assertNotIn("no A/B delta is computed", md)
        self.assertIn("no paired 0 dB crossing", md)

    def test_no_paired_crossing_still_tabulates_the_gain_margin(self):
        # Neither variant has a -180 deg crossing in band at either state,
        # which the A/B counts as 0 dB apart over every pair (#904).
        rows = self.ab_rows(self._render(device_phases=(None, None)))
        self.assertEqual(len(rows), 2)
        for c in rows:
            self.assertEqual(c[AB_DPM], "*no paired 0 dB crossing*")
            self.assertEqual(c[AB_DGM], "+0.00")

    def test_no_klt_renders_the_environment_block_in_order(self):
        md = self._render()
        self.assertIn("## Environment", md)
        self.assertIn(self.COMMAND_BULLET, md)
        self.assertIn(self.PDK_BULLET, md)
        # Presence AND order: Environment header, then the provenance bullets
        # it introduces. Index comparisons, not byte comparison.
        self.assertLess(md.index("## Environment"),
                        md.index(self.PDK_BULLET))
        self.assertLess(md.index(self.PDK_BULLET),
                        md.index(self.COMMAND_BULLET))
        self.assertNotIn("- Backend:", md,
                         "a no-klt record must not claim a klt backend")

    def test_klt_local_renders_the_backend_bullet(self):
        md = self._render(klt_info={"backend": "local", "requests": 3,
                                    "klt": "klt (stubbed)"})
        self.assertIn("## Environment", md)
        self.assertIn("- Backend: `klt sim`", md)
        self.assertIn("--backend local", md)
        self.assertLess(md.index("## Environment"), md.index("- Backend:"))

    def test_klt_batch_renders_the_backend_bullet(self):
        md = self._render(klt_info={"backend": "batch", "requests": 3,
                                    "klt": "klt (stubbed)"})
        self.assertIn("## Environment", md)
        self.assertIn("- Backend: `klt sim`", md)
        self.assertIn("--backend batch", md)
        self.assertLess(md.index("## Environment"), md.index("- Backend:"))

    def test_environment_block_carries_the_binning_disclosure(self):
        # DR-0025: every new record must record the model-binning pin; this
        # driver's disclosure is the pinned-`.spiceinit` bullet (the deck
        # carries the `.options` card itself). Presence, not wording -- the
        # same guard as test_loop_stability's binning-line test (#648
        # review), shaped for where this driver pins the setting.
        md = self._render()
        self.assertIn("wnflag=1", md)
        self.assertIn("model binning", md)

    def test_an_empty_join_cross_check_renders_in_the_whole_record(self):
        anchor = row(phase="anchor", ssr_cmd="free", ceff_f=2.2e-6)
        reference = {(anchor.corner_id, 1e-6, anchor.esr_ohm):
                     {"vout_v": 1.8, "f0_hz": 1e5, "pm_deg": 60.0, "gm_db": 10.0}}
        empty = sweep.compare_anchor([anchor], reference)
        self.assertEqual(empty, [])
        verdict = sweep.xcheck_verdict(empty)
        md = self._render(xcheck={"here": empty, "here_verdict": verdict,
                                  "committed": empty, "committed_verdict": verdict})
        self.assertEqual(md.count("0 shared points"), 2)
        for label in ("Same host, same session, same ngspice binary",
                      "Against the committed record `20260906-071437-fff0bf0`"):
            self.assertIn(f"**{label}** -- **0 shared points**", md)

    # Claims that are only true when the committed join has matches, or that
    # state an outcome of the anchor check rather than its purpose.
    OVERCLAIMS = ("*does* have shared points", "compared above",
                  "**measures**\n  that this is so", "cross-checked against")

    def _join_xcheck(self, ceff):
        anchor = row(phase="anchor", ssr_cmd="free", ceff_f=ceff)
        reference = {(anchor.corner_id, 1e-6, anchor.esr_ohm):
                     {"vout_v": 1.8, "f0_hz": 1e5, "pm_deg": 60.0, "gm_db": 10.0}}
        deltas = sweep.compare_anchor([anchor], reference)
        verdict = sweep.xcheck_verdict(deltas)
        return {"here": deltas, "here_verdict": verdict,
                "committed": deltas, "committed_verdict": verdict}

    def test_an_empty_join_record_makes_no_overlap_or_outcome_claims(self):
        md = self._render(xcheck=self._join_xcheck(2.2e-6))
        for claim in self.OVERCLAIMS:
            with self.subTest(claim=claim):
                self.assertNotIn(claim, md)
        self.assertIn("no comparison with it\n  is claimed", md)

    def test_a_matched_join_record_keeps_the_overlap_claim(self):
        md = self._render(xcheck=self._join_xcheck(1e-6))
        self.assertNotIn("0 shared points", md)
        self.assertIn("shares points with", md)
        self.assertIn("compared above", md)


if __name__ == "__main__":
    unittest.main()
