#!/usr/bin/env python3
"""Driver-level tests for the three hand-rolled ``klt_run.py`` benches
(current-limit, enable-shutdown, soft-start): DR-0044, issue #646 -- a run
stages into ``sim/.work/.stage/`` instead of committing under
``sim/<bench>/corners/``, an unavailable store refuses the run before any
fleet time, a committed record id is never rewritten, the driver prints the
``--kind corners`` mint, and minting commits only the manifest, the summary
and the ``klt-report.json`` envelopes. No PDK, ngspice, klt or fleet
required; ``run_ab``, ``find_pdk``, and the store's ``klt`` calls are faked.

    python3 -m unittest sim/tests/test_klt_run_drivers.py -v
"""

from __future__ import annotations

import contextlib
import csv
import io
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
REPO = SIM_DIR.parent
sys.path.insert(0, str(SIM_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import pdk as pdk_mod  # noqa: E402
from harness.loader import load_script  # noqa: E402
from harness import klt_ab  # noqa: E402
from harness.klt_ab import write_summary_csv  # noqa: E402
import driver_routing as drt  # noqa: E402

_DRIVERS: dict[str, object] = {}


def _driver(slug: str):
    """The ``klt_run.py`` of ``sim/<slug>/testbench``, imported by path."""
    if slug not in _DRIVERS:
        _DRIVERS[slug] = load_script(
            f"klt_run_{slug.replace('-', '_')}",
            SIM_DIR / slug / "testbench" / "klt_run.py")
    return _DRIVERS[slug]


class _DriverCase(drt.RoutingContract):
    """One driver with ``run_ab`` faked: the fake writes each tag's envelope,
    one log and the frozen DUT into whatever ``dest`` the driver handed it.

    A plain mixin (not a TestCase) so the abstract base is not collected;
    the concrete classes below bind ``SLUG``."""

    SLUG = ""
    RID = "20261116-zz-driver-test"

    def setUp(self):
        self.mod = _driver(self.SLUG)
        super().setUp()

    def _run_ab(self, job_factory, dut, baseline_ref, dest, repo, **kw):
        self.dests.append(Path(dest))
        out = {}
        for tag in (["new", "baseline"] if baseline_ref else ["new"]):
            sub = Path(dest) / tag
            sub.mkdir(parents=True, exist_ok=True)
            (sub / "klt-report.json").write_text('{"corners": []}\n')
            (sub / "tt_27c_3.30v.log").write_text("m_x = 1.0\n")
            (sub / "dut.spice").write_text("* frozen dut\n")
            out[tag] = {"tt_27c_3.30v": {"m_x": 1.0, "_status": "pass", "_diagnostics": ""}}
        return out

    def _summarize(self, cmd, **kw):
        # enable-shutdown rolls its logs up through summarize.py as a
        # subprocess; summarize takes the directory as argv and so follows
        # dest on its own -- record where it was pointed.
        self.dests.append(Path(cmd[2]))
        return types.SimpleNamespace(returncode=0)

    def _main(self, argv, preflight):
        real = self.mod.run_ab
        self.mod.run_ab = self._run_ab
        self.addCleanup(lambda: setattr(self.mod, "run_ab", real))
        drt.stub_pinned_pdk(self, pdk_mod, "/pinned/root/gf180mcuD")
        with contextlib.redirect_stdout(self.stdout), \
                contextlib.redirect_stderr(self.stderr), \
                mock.patch("subprocess.run", side_effect=self._summarize):
            return self.mod.main(argv, preflight=preflight)

    def test_a_baseline_ab_run_stages_and_stores_both_tags(self):
        rc = self._main(["--record-id", self.rid, "--baseline-ref", "origin/main"],
                        lambda repo: None)
        self.assertEqual(rc, 0)
        staged = self._staged()
        for tag in ("new", "baseline"):
            self.assertTrue(list(staged.rglob(f"{tag}/klt-report.json")),
                            f"no staged envelope for the {tag} DUT")
        rc, root, committed = drt.mint(self.SLUG, self.rid, self._staged(),
                                        cleanup=self.addCleanup)
        self.assertEqual(rc, 0)
        for env in staged.rglob("klt-report.json"):
            rel = f"sim/{self.SLUG}/corners/{self.rid}/{env.relative_to(staged)}"
            self.assertIn(rel, committed, f"the {rel} envelope was not committed")

    # -- the mint, through run_store_evidence.py --kind corners (#645) ------

    def test_a_minted_run_commits_only_manifest_summary_and_envelopes(self):
        rc = self._main(["--record-id", self.rid], lambda repo: None)
        self.assertEqual(rc, 0)
        drt.assert_corners_mint(self, self.SLUG, self.rid, self._staged())


class CurrentLimitDriver(_DriverCase, unittest.TestCase):
    SLUG = "current-limit"


class CurrentLimitGrade(unittest.TestCase):
    """Issue #823: the ``current-limit`` staged grader's one-sided
    ``thermal_ok`` bound (``p_short_mw <= PSHORT_MAX_MW``) lets ``-inf`` pass
    it, so a non-finite short-circuit current must fail closed, the way the
    two-sided ``in_window`` / ``reg_ok`` already do."""

    BASE = {"ilim_1764_ma": 80.0, "vout_50ma": 1.8}

    def test_non_finite_short_current_fails_thermal_ok_only(self):
        mod = _driver("current-limit")
        for bad in (float("-inf"), float("inf"), float("nan")):
            with self.subTest(ilim_0000_ma=bad):
                out = mod.grade({**self.BASE, "ilim_0000_ma": bad}, 1.764)
                self.assertIs(out["thermal_ok"], False)
                # the two-sided checks keep their behaviour for these inputs
                self.assertIs(out["in_window"], True)
                self.assertIs(out["reg_ok"], True)

    def test_finite_short_current_keeps_the_bounded_behaviour(self):
        mod = _driver("current-limit")
        cases = {
            None: False,   # no measurement at all
            5.0: True,     # 8.82 mW, at or below PSHORT_MAX_MW
            250.0: False,  # 441.0 mW, above PSHORT_MAX_MW
            -1.0: True,    # finite negative passes the guard (#823: in scope only
                           # as "not rejected by this change")
        }
        for ilim, expected in cases.items():
            with self.subTest(ilim_0000_ma=ilim):
                out = mod.grade({**self.BASE, "ilim_0000_ma": ilim}, 1.764)
                self.assertIs(out["thermal_ok"], expected)


class EnableShutdownDriver(_DriverCase, unittest.TestCase):
    SLUG = "enable-shutdown"


class SoftStartDriver(_DriverCase, unittest.TestCase):
    SLUG = "soft-start"

    def _summary_rows(self, name: str) -> tuple[list[str], list[dict]]:
        path = self._staged() / name
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            return list(reader.fieldnames or []), list(reader)

    def test_split_parts_accumulate_into_one_summary_csv(self):
        # Issue #704: --part main then --part extra roll up into one
        # summary.csv (the 1 + 5 shape) instead of extra clobbering main.
        rc = self._main(["--record-id", self.rid, "--part", "main"], lambda repo: None)
        self.assertEqual(rc, 0)
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual(len(rows), 1, f"main alone: header + 1 row, got {rows}")
        rc = self._main(["--record-id", self.rid, "--part", "extra"], lambda repo: None)
        self.assertEqual(rc, 0)
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual(len(rows), 6, f"header + main's 1 + extra's 5, got {rows}")
        self.assertEqual([r["cout"] for r in rows],
                         ["1u", "0.33u", "0.33u", "4.7u", "4.7u", "1u"],
                         "main's row must survive the extra write")
        self.assertEqual(sorted(p.name for p in self._staged().iterdir()),
                         ["extra-c1", "extra-c2", "extra-c3", "extra-c4", "extra-c5",
                          "main", "summary.csv"])

    def test_extra_expands_to_one_request_per_config_in_distinct_subdirs(self):
        # Issue #738: a 5-instance extra deck cannot fit the fleet's per-unit
        # ceiling, so --part extra submits five 1-instance requests, each
        # staged into its own extra-c<k>/ subdir (run_ab writes the envelope
        # un-suffixed into dest/<tag>); main stays one request as before.
        seen = []

        def _record(job_factory, dut, baseline_ref, dest, repo, **kw):
            job = job_factory("new", Path(dut))
            Path(dest).mkdir(parents=True, exist_ok=True)
            seen.append((Path(dest).name, job))
            return {"new": {"tt_27c_3.30v": {"m_x": 1.0, "_status": "pass", "_diagnostics": ""}}}

        self._run_ab = _record  # instance attr: _main patches run_ab to it
        rc = self._main(["--record-id", self.rid, "--part", "both"], lambda repo: None)
        self.assertEqual(rc, 0)
        self.assertEqual([name for name, _ in seen],
                         ["main"] + [f"extra-c{k}" for k in range(1, 6)])
        inst = "Xdut1 VIN1 VOUT1 EN 0 EOUT1 PG1 VREF ldo_core"
        for name, job in seen:
            insts = [ln.strip() for ln in job.body.splitlines() if ln.strip().startswith("Xdut")]
            self.assertEqual(insts, [inst], f"{name}: a 1-instance deck")
            self.assertEqual(len(job.measurements), 13)
            self.assertTrue(all(m["name"].endswith("_1") for m in job.measurements),
                            f"{name}: measurement names read as instance 1")
        main_job = dict(seen)["main"]
        self.assertEqual(main_job.measurements, self.mod.measurements(1),
                         "main's request is unchanged: the same 1-instance measurement set")

    def test_wait_for_capacity_reaches_every_request(self):
        # Issue #783: the fleet refused the extra pair's launches for hours.
        # The wait is klt's own batch.capacity_wait_s, raised per invocation
        # through --wait-for-capacity, and lands on every request alike.
        seen = []

        def _record(job_factory, dut, baseline_ref, dest, repo, **kw):
            seen.append((Path(dest).name, job_factory("new", Path(dut)).request()["batch"]))
            Path(dest).mkdir(parents=True, exist_ok=True)
            return {"new": {"tt_27c_3.30v": {"m_x": 1.0, "_status": "pass", "_diagnostics": ""}}}

        self._run_ab = _record
        rc = self._main(["--record-id", self.rid, "--part", "extra", "--wait-for-capacity", "5400"],
                        lambda repo: None)
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [(f"extra-c{k}", {"capacity_wait_s": 5400}) for k in range(1, 6)])
        seen.clear()
        rc = self._main(["--record-id", self.rid, "--part", "main"], lambda repo: None)
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [("main", {"capacity_wait_s": self.mod.kb.DEFAULT_CAPACITY_WAIT_S})],
                         "the default is the dispatch-host rule's wait")

    def _peak_in_flight(self, argv):
        """Run ``argv`` with ``run_ab`` faked to report how many calls overlapped."""
        lock, active, peak = threading.Lock(), [0], [0]

        def _record(job_factory, dut, baseline_ref, dest, repo, **kw):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            Path(dest).mkdir(parents=True, exist_ok=True)
            return {"new": {"tt_27c_3.30v": {"m_x": 1.0, "_status": "pass", "_diagnostics": ""}}}

        self._run_ab = _record
        rc = self._main(["--record-id", self.rid, "--part", "extra", *argv], lambda repo: None)
        self.assertEqual(rc, 0)
        return peak[0]

    def test_on_the_batch_backend_every_request_is_in_flight_at_once(self):
        # Each of the five extra requests then draws on its own capacity wait
        # from the start of the invocation (issue #783), instead of the
        # fifth waiting only once the first four have launched and finished:
        # a request only returns once all five have been called.
        gate = threading.Barrier(5, timeout=60)

        def _record(job_factory, dut, baseline_ref, dest, repo, **kw):
            gate.wait()
            Path(dest).mkdir(parents=True, exist_ok=True)
            return {"new": {"tt_27c_3.30v": {"m_x": 1.0, "_status": "pass", "_diagnostics": ""}}}

        self._run_ab = _record
        rc = self._main(["--record-id", self.rid, "--part", "extra", "--backend", "batch"], lambda repo: None)
        self.assertEqual(rc, 0)

    def test_anywhere_else_the_requests_go_one_at_a_time(self):
        # Never a local fan-out: klt's own backend choice and --backend local
        # stay sequential.
        self.assertEqual(self._peak_in_flight([]), 1)
        self.assertEqual(self._peak_in_flight(["--backend", "local"]), 1)
        self.assertEqual(self._peak_in_flight(["--backend", "batch", "--only", "tt,27,3.30"]), 1)

    def _refusing(self, failing: str):
        """``run_ab`` faked to fail the ``failing`` request with a capacity refusal."""
        seen = []

        def _record(job_factory, dut, baseline_ref, dest, repo, **kw):
            seen.append(Path(dest).name)
            if Path(dest).name == failing:
                raise self.mod.kb.KltError(f"klt sim failed for {dest}: batch_no_capacity")
            Path(dest).mkdir(parents=True, exist_ok=True)
            return {"new": {"tt_27c_3.30v": {"m_x": 1.0, "_status": "pass", "_diagnostics": ""}}}

        self._run_ab = _record
        return seen

    def test_in_flight_together_a_refused_request_keeps_what_the_others_collected(self):
        # The driver still fails, but after staging the solved requests' rows,
        # so a partly launched run leaves a summary a resumable re-run merges
        # into (issue #783: four attempts lost every collected member this way).
        seen = self._refusing("extra-c3")
        with self.assertRaises(self.mod.kb.KltError):
            self._main(["--record-id", self.rid, "--part", "extra", "--backend", "batch"], lambda repo: None)
        self.assertEqual(len(seen), 5, "every request was submitted")
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual([r["cout"] for r in rows], ["0.33u", "0.33u", "4.7u", "1u"],
                         "extra-c3's configuration is the row that is missing")
        self.assertRegex(self.stderr.getvalue(),
                         r"(?m)^extra-c3 \[cout=4\.7u esr=0\.001 rload=36\] new/baseline: "
                         r"klt sim failed .*batch_no_capacity",
                         "the refused request is reported, with its job, before the error is raised")
        self.assertNotIn("extra-c1 [", self.stderr.getvalue())

    def test_one_at_a_time_a_refused_request_stops_the_run_with_nothing_staged(self):
        seen = self._refusing("extra-c1")
        with self.assertRaises(self.mod.kb.KltError):
            self._main(["--record-id", self.rid, "--part", "extra"], lambda repo: None)
        self.assertEqual(seen, ["extra-c1"], "the first refusal ends the invocation")
        self.assertIn("extra-c1 [cout=0.33u", self.stderr.getvalue())
        self.assertFalse((self._staged() / "summary.csv").exists())

    def test_a_delayed_refusal_still_ends_a_sequential_run(self):
        # A one-worker pool had the next request queued before the caller
        # woke up to the failure; no sequential mode may submit past it.
        for argv in ([], ["--backend", "local"], ["--backend", "batch", "--only", "tt,27,3.30"]):
            with self.subTest(argv=argv):
                seen = []

                def _record(job_factory, dut, baseline_ref, dest, repo, **kw):
                    seen.append(Path(dest).name)
                    time.sleep(0.05)
                    raise self.mod.kb.KltError("batch_no_capacity")

                self._run_ab = _record
                with self.assertRaises(self.mod.kb.KltError):
                    self._main(["--record-id", self.rid, "--part", "extra", *argv], lambda repo: None)
                self.assertEqual(seen, ["extra-c1"])

    def _fake_fleet(self, solved: set, argv: list, *, fails: bool = True,
                    run_root: Path | None = None) -> list:
        """Drive the real ``run_ab`` with only ``klt`` faked: the ``(request,
        dut)`` pairs in ``solved`` report one row, every other one is refused
        with its own job id. Returns the pairs submitted."""
        real_run_ab, submitted = klt_ab.run_ab, []

        def _stage(job, workdir):
            workdir.mkdir(parents=True, exist_ok=True)
            (workdir / "body.spice").write_text(job.body)
            (workdir / "dut.spice").write_bytes(Path(job.dut_netlist).read_bytes())
            (workdir / "request.json").write_text("{}\n")
            return workdir / "request.json"

        def _klt(req, outdir, **kw):
            if kw.get("resume"):
                self.mod.kb._claim_resume_outdir(outdir, req, log=lambda *_: None)
            key = (outdir.parents[1].name, outdir.parent.name)
            submitted.append(key)
            if key not in solved:
                raise self.mod.kb.KltError(f"batch_no_capacity job-{key[0]}-{key[1]}")
            return {"corners": [{"process": "tt", "temperature_c": 27, "supply_v": {"vin": 3.3},
                                 "status": "pass", "measurements": [
                                     {"name": "t_v04_1", "value": 1e-4},
                                     {"name": "t_v14_1", "value": 6e-4}]}]}

        def _git_show(cmd, **kw):
            return types.SimpleNamespace(returncode=0, stdout=b"* baseline dut\n")

        def _run_ab(job_factory, dut, baseline_ref, dest, repo, **kw):
            kw["run_root"] = root / Path(dest).name
            return real_run_ab(job_factory, dut, baseline_ref, dest, repo, log=lambda *_: None, **kw)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = run_root or Path(tmp.name)
        self._run_ab, self._summarize = _run_ab, _git_show
        with mock.patch.object(self.mod.kb, "stage", _stage), \
                mock.patch.object(self.mod.kb, "run", _klt), \
                (self.assertRaises(self.mod.kb.KltError) if fails else contextlib.nullcontext()):
            self._main(["--record-id", self.rid, "--part", "extra", "--baseline-ref", "origin/main",
                        *argv], lambda repo: None)
        return submitted

    def test_a_refused_dut_keeps_the_other_duts_rows_and_every_refusal_is_reported(self):
        # extra-c2 and extra-c3 are mixed pairs, the other three doubly refused.
        solved = {("extra-c2", "baseline"), ("extra-c3", "new")}
        submitted = self._fake_fleet(solved, ["--backend", "batch"])
        self.assertEqual(len(submitted), 10)
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual([(r["dut"], r["cout"], r["esr"]) for r in rows],
                         [("baseline", "0.33u", "0.5"), ("new", "4.7u", "0.001")])
        err = self.stderr.getvalue()
        for k in range(1, 6):
            for tag in ("new", "baseline"):
                line = rf"(?m)^extra-c{k} \[cout=\S+ esr=\S+ rload=\S+\] {tag}: batch_no_capacity job-extra-c{k}-{tag}$"
                if (f"extra-c{k}", tag) in solved:
                    self.assertNotRegex(err, line)
                else:
                    self.assertRegex(err, line)

    def test_a_sequential_mixed_pair_stages_the_solved_dut_and_stops(self):
        submitted = self._fake_fleet({("extra-c1", "baseline")}, [])
        self.assertEqual(sorted(submitted), [("extra-c1", "baseline"), ("extra-c1", "new")])
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual([r["dut"] for r in rows], ["baseline"])

    def test_a_local_refusal_does_not_go_on_to_the_baseline(self):
        submitted = self._fake_fleet(set(), ["--backend", "local"])
        self.assertEqual(submitted, [("extra-c1", "new")])

    def test_a_partial_retry_never_pairs_a_row_of_the_previous_candidate(self):
        pair = load_script("extra_pair", SIM_DIR / "soft-start" / "testbench" / "extra_pair.py")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dut = Path(tmp.name) / "candidate.spice"
        argv = ["--backend", "batch", "--dut", str(dut)]

        def _c3():
            rows = pair.load(str(self._staged() / "summary.csv"))
            points = pair.verdicts({k: r for k, r in rows.items() if r["cout"] == "4.7u"}, 1e-3)
            return sorted(k[0] for k in rows if k[2] == "4.7u"), [p["verdict"] for p in points]

        # A main-part row from an earlier invocation is not this run's to drop.
        dut.write_text("* candidate A\n")
        self._fake_fleet({("main", "new"), ("main", "baseline")}, [*argv, "--part", "main"], fails=False)
        self._fake_fleet({("extra-c3", "new")}, argv)
        self.assertEqual(_c3(), (["new"], ["unsolved"]))

        dut.write_text("* candidate B\n")
        self._fake_fleet({("extra-c3", "baseline")}, argv)
        self.assertEqual(_c3(), (["baseline"], ["unsolved"]))
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual(sorted(r["dut"] for r in rows if r["rload"] == "36" and r["cout"] == "1u"),
                         ["baseline", "new"])

        # Candidate B solves; the baseline comes back from its saved report.
        submitted = self._fake_fleet({("extra-c3", "new")}, argv)
        self.assertNotIn(("extra-c3", "baseline"), submitted)
        self.assertEqual(_c3(), (["baseline", "new"], ["no worse"]))

    def test_a_negative_capacity_wait_is_refused_before_the_checkpoint_is_touched(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self._fake_fleet(set(), ["--backend", "batch"], run_root=root)
        marker = root / "extra-c1" / "new" / "out" / "run-identity.json"
        self.assertTrue(marker.is_file())
        before = marker.read_text()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            self._fake_fleet(set(), ["--backend", "batch", "--wait-for-capacity", "-1"],
                             run_root=root, fails=False)
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(marker.read_text(), before)

    def _complete_extra_run(self) -> tuple[Path, list]:
        """Solve all ten ``extra`` DUT runs; returns ``(run_root, rows)``."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        solved = {(f"extra-c{k}", tag) for k in range(1, 6) for tag in ("new", "baseline")}
        self._fake_fleet(solved, ["--backend", "batch"], run_root=root, fails=False)
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual(len(rows), 10)
        return root, rows

    def test_an_early_stop_keeps_the_rows_of_requests_it_never_reached(self):
        root, before = self._complete_extra_run()
        submitted = self._fake_fleet(set(), ["--part", "both"], run_root=root)
        self.assertEqual(sorted(submitted), [("main", "baseline"), ("main", "new")])
        self.assertEqual(self._summary_rows("summary.csv")[1], before)

    def test_an_early_stop_still_drops_an_unreached_row_of_another_candidate(self):
        root, _ = self._complete_extra_run()
        dut = root / "candidate.spice"
        dut.write_text("* another candidate\n")
        self._fake_fleet(set(), ["--dut", str(dut)], run_root=root)
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual([r["dut"] for r in rows], ["baseline"] * 5)

    def test_a_malformed_only_leaves_the_summary_alone(self):
        root, before = self._complete_extra_run()
        with self.assertRaises(ValueError):
            self._fake_fleet(set(), ["--only", "tt,27"], run_root=root, fails=False)
        self.assertEqual(self._summary_rows("summary.csv")[1], before)

    def test_a_damaged_saved_report_costs_no_other_request_its_outcome(self):
        root, _ = self._complete_extra_run()
        report = self._staged() / "extra-c3" / "baseline" / "klt-report.json"
        report.write_text(report.read_text()[:20])
        submitted = self._fake_fleet(set(), ["--backend", "batch"], run_root=root)
        # Only the damaged one is run again; the other nine are still cached.
        self.assertEqual(submitted, [("extra-c3", "baseline")])
        self.assertEqual(len(self._summary_rows("summary.csv")[1]), 10)
        self.assertIn("baseline: batch_no_capacity job-extra-c3-baseline",
                      self.stderr.getvalue())

    def test_split_part_shards_at_one_process_accumulate_into_summary_tt(self):
        # Both parts at a fixed --process resolve to one summary-<process>.csv;
        # the second must merge, not clobber (#704).
        rc = self._main(["--record-id", self.rid, "--part", "main", "--process", "tt"],
                        lambda repo: None)
        self.assertEqual(rc, 0)
        _, rows = self._summary_rows("summary-tt.csv")
        self.assertEqual(len(rows), 1)
        rc = self._main(["--record-id", self.rid, "--part", "extra", "--process", "tt"],
                        lambda repo: None)
        self.assertEqual(rc, 0)
        self.assertIn("--part extra --process ff", self.stdout.getvalue(),
                      "the shard hint keeps the un-split part name (#738): one "
                      "`--part extra --process p` run covers all five requests")
        self.assertEqual(rc, 0)
        _, rows = self._summary_rows("summary-tt.csv")
        self.assertEqual(len(rows), 6, f"main's row must survive, got {rows}")
        self.assertEqual(sorted(p.name for p in self._staged().iterdir()),
                         ["extra-c1-tt", "extra-c2-tt", "extra-c3-tt", "extra-c4-tt",
                          "extra-c5-tt", "main-tt", "summary-tt.csv"],
                         "one shard file per --process, no unwritten summary.csv")

    def test_rerunning_the_same_part_replaces_its_rows_not_duplicates(self):
        rc = self._main(["--record-id", self.rid, "--part", "main"], lambda repo: None)
        self.assertEqual(rc, 0)
        rc = self._main(["--record-id", self.rid, "--part", "extra"], lambda repo: None)
        self.assertEqual(rc, 0)
        rc = self._main(["--record-id", self.rid, "--part", "extra"], lambda repo: None)
        self.assertEqual(rc, 0)
        _, rows = self._summary_rows("summary.csv")
        self.assertEqual(len(rows), 6,
                         f"extra's re-run replaces its own rows; main keeps its one: got {rows}")

    def test_shards_accumulate_into_one_record_and_mint_once_after_the_last(self):
        rc = self._main(["--record-id", self.rid, "--part", "main", "--process", "tt"],
                        lambda repo: None)
        self.assertEqual(rc, 0)
        self.assertTrue((self._staged() / "main-tt" / "new" / "klt-report.json").is_file())
        out = self.stdout.getvalue()
        self.assertIn("--part main --process ff", out)  # the shards still owed
        self.assertIn("after the last shard", out)
        self.stdout = io.StringIO()
        rc = self._main(["--record-id", self.rid, "--part", "main", "--process", "ff"],
                        lambda repo: None)
        self.assertEqual(rc, 0)
        # Both shards live in the same staged record; one mint commits both.
        staged = self._staged()
        self.assertTrue((staged / "main-tt" / "new" / "klt-report.json").is_file())
        self.assertTrue((staged / "main-ff" / "new" / "klt-report.json").is_file())
        committed, _ = drt.assert_corners_mint(self, self.SLUG, self.rid, staged)
        self.assertEqual(committed, sorted([
            f"manifests/artifacts/{self.SLUG}-{self.rid}.manifest.json",
            f"sim/{self.SLUG}/corners/{self.rid}.md",
            f"sim/{self.SLUG}/corners/{self.rid}/main-ff/new/klt-report.json",
            f"sim/{self.SLUG}/corners/{self.rid}/main-tt/new/klt-report.json",
        ]))


class WriteSummaryCsvMerge(unittest.TestCase):
    """The opt-in merge in ``harness.klt_ab.write_summary_csv`` (#704): rows
    keyed by ``merge_key`` replace their old row, headers union across
    invocations, a cell a row lacks is blank. ``strict_header`` (#1029) lets a
    fixed-schema driver opt out of the union."""

    def _write(self, rows, path):
        with contextlib.redirect_stdout(io.StringIO()):
            write_summary_csv(rows, path, merge_key=("dut", "corner"))

    def test_differing_field_lists_union_with_missing_cells_blank(self):
        # klt_run's field list legitimately differs across parts ("a point
        # missing a crossing lacks derived keys") -- a verbatim strict-header
        # refusal would refuse valid runs (#704).
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "summary.csv"
            self._write([{"dut": "new", "corner": "c1", "slope_vpms": "2.0"}], path)
            self._write([{"dut": "new", "corner": "c2", "icap_peak_ma": "1.5"}], path)
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                fields = list(reader.fieldnames or [])
                rows = list(reader)
        self.assertEqual(fields, ["corner", "dut", "icap_peak_ma", "slope_vpms"])
        self.assertEqual(rows[0]["icap_peak_ma"], "")
        self.assertEqual(rows[1]["slope_vpms"], "")

    def test_string_key_rerun_replaces_not_appends(self):
        # The headline merge contract (#704): a re-run of the same string key
        # replaces its old row instead of appending a duplicate.
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "summary.csv"
            self._write([{"dut": "new", "corner": "c1", "icap_peak_ma": "1.0"}], path)
            self._write([{"dut": "new", "corner": "c1", "icap_peak_ma": "2.0"}], path)
            with open(path, newline="") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1, "same string key: replace, not append")
        self.assertEqual(rows[0]["icap_peak_ma"], "2.0")

    def test_non_str_key_value_raises_instead_of_duplicating(self):
        # A non-str key cell (a float like 1e-6, say) never equals the str the
        # CSV round-trip wrote, so the old row would survive and a duplicate be
        # appended silently -- refuse loudly instead (#710).
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "summary.csv"
            self._write([{"dut": "new", "corner": "c1"}], path)
            with self.assertRaises(SystemExit):
                self._write([{"dut": "new", "corner": 1e-6}], path)
            with open(path, newline="") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual([r["corner"] for r in rows], ["c1"], "refusal leaves the file untouched")

    def test_none_key_value_raises_too(self):
        # A row missing a merge_key column reads as None -- same string-key
        # ambiguity, same refusal (#710).
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "summary.csv"
            self._write([{"dut": "new", "corner": "c1"}], path)
            with self.assertRaises(SystemExit):
                self._write([{"dut": "new", "icap_peak_ma": "1.5"}], path)

    def test_default_call_stays_truncate(self):
        # No merge_key -> the historical clobber, byte for byte: callers that
        # never opted in keep their behaviour (#704).
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "summary.csv"
            with contextlib.redirect_stdout(io.StringIO()):
                write_summary_csv([{"dut": "new", "corner": "c1"}], path)
                write_summary_csv([{"dut": "new", "corner": "c2"}], path)
            with open(path, newline="") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual([r["corner"] for r in rows], ["c2"], "no merge_key: clobber as before")

    def _write_strict(self, rows, path, keys):
        with contextlib.redirect_stdout(io.StringIO()):
            write_summary_csv(rows, path, keys, merge_key=("dut", "corner"), strict_header=True)

    def test_strict_header_refuses_a_differing_staged_header_and_leaves_it(self):
        # A fixed-schema driver (the soft-start peak driver, #687/#1029) opts
        # out of the union: a staged header that differs from this run's keys --
        # another column set, or the same columns in another order -- means the
        # staged record follows a different row schema. Refuse, and leave the
        # staged CSV exactly as found.
        fields = ["dut", "corner", "icap_peak_ma"]
        rows = [{"dut": "new", "corner": "c1", "icap_peak_ma": "2.0"}]
        for stale in ("dut,corner,cap\nold,tt,1u\n",                 # another column set
                      "corner,dut,icap_peak_ma\nnew,c1,1.0\n"):      # another column order
            with self.subTest(stale=stale), tempfile.TemporaryDirectory() as td:
                path = Path(td) / "summary.csv"
                path.write_text(stale)
                with self.assertRaises(SystemExit) as cm:
                    self._write_strict(rows, path, fields)
                self.assertIn("does not match", str(cm.exception))
                self.assertEqual(path.read_text(), stale, "a refused merge modified the staged CSV")

    def test_strict_header_merges_in_this_runs_order_without_a_union(self):
        # On an exact match the strict path merges like the union path does --
        # unmatched staged rows stay ahead of the incoming ones, a re-run
        # replaces its own row -- but the header stays this run's order rather
        # than a sorted or extended union.
        fields = ["dut", "icap_peak_ma", "corner"]  # deliberately unsorted
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "summary.csv"
            self._write_strict([{"dut": "new", "corner": "c1", "icap_peak_ma": "1.0"}], path, fields)
            self._write_strict([{"dut": "new", "corner": "c2", "icap_peak_ma": "2.0"}], path, fields)
            self._write_strict([{"dut": "new", "corner": "c1", "icap_peak_ma": "3.0"}], path, fields)
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                self.assertEqual(list(reader.fieldnames or []), fields)
                rows = list(reader)
        self.assertEqual([(r["corner"], r["icap_peak_ma"]) for r in rows], [("c2", "2.0"), ("c1", "3.0")])

    def test_strict_header_with_no_incoming_keys_keeps_the_staged_header(self):
        # A part whose run produced no rows brings no keys: the staged header
        # and its rows survive verbatim rather than being replaced by none.
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "summary.csv"
            self._write_strict([{"dut": "new", "corner": "c1", "icap_peak_ma": "1.0"}], path,
                               ["dut", "icap_peak_ma", "corner"])
            self._write_strict([], path, [])
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                self.assertEqual(list(reader.fieldnames or []), ["dut", "icap_peak_ma", "corner"])
                rows = list(reader)
        self.assertEqual([(r["corner"], r["icap_peak_ma"]) for r in rows], [("c1", "1.0")])


if __name__ == "__main__":
    unittest.main()
