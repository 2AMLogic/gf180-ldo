#!/usr/bin/env python3
"""Regression fence for the CI workflows' pull_request triggers (issue #995).

`.github/workflows/ci.yml` -- the workflow behind both required checks -- used
to trigger on ``pull_request: types: [opened, synchronize, reopened,
labeled]``. Every label change on a PR re-ran the required checks on an
unchanged head, and the workflow-level concurrency group then cancelled the
run in progress. Each Judge claim (``loom:reviewing``) therefore restarted CI
and the PR was never judged.

The fix keeps ``labeled`` out of the required workflow. The one label that has
to run something, ``ci:pdk-smoke``, is served by the optional
``.github/workflows/pvt-smoke.yml`` (a direct ``labeled`` trigger whose job
``if`` admits only that label), which ``ci.yml`` also calls on its eligible
events. These tests pin that contract to the files. Tool-free: stdlib only,
no PyYAML on the CI runner.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CI = ".github/workflows/ci.yml"
SMOKE = ".github/workflows/pvt-smoke.yml"
LABELS = ".github/labels.yml"

# main's ruleset requires exactly these two status contexts. A renamed job
# stops satisfying the ruleset and no PR can merge.
REQUIRED_CHECKS = {
    "harness self-test (unit tests, no PDK required)",
    "T1 tier report (klt signoff --manifest, no PDK required)",
}


def _lines(rel):
    return (REPO / rel).read_text().splitlines()


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _block(lines, key, indent):
    """Find ``key:`` at exactly ``indent`` columns in a block-mapping excerpt.

    Returns ``(inline, nested)``: whatever follows the colon on the key's own
    line, and the lines of its nested block (those indented deeper than the
    key, up to the next non-blank line at the key's level or shallower).
    ``None`` when no such key is present.
    """
    pattern = re.compile(r" {%d}%s:\s*(.*)$" % (indent, re.escape(key)))
    for i, line in enumerate(lines):
        match = pattern.match(line)
        if match is None:
            continue
        nested = []
        for follow in lines[i + 1:]:
            if follow.strip() and _indent(follow) <= indent:
                break
            nested.append(follow)
        return match.group(1).strip(), nested
    return None


def _keys(lines, indent):
    """Mapping keys at exactly ``indent`` columns in a block-mapping excerpt."""
    pattern = re.compile(r" {%d}([A-Za-z_][A-Za-z0-9_-]*):" % indent)
    return [m.group(1) for m in map(pattern.match, lines) if m]


def _fold(lines):
    """Render a ``>-`` folded scalar's body the way YAML does: one line."""
    return " ".join(line.strip() for line in lines if line.strip())


def _flow_seq(inline):
    """Parse a one-line flow sequence such as ``[opened, synchronize]``."""
    return [item.strip().strip("'\"")
            for item in inline.strip()[1:-1].split(",") if item.strip()]


def _jobs(lines):
    """``{job_id: (display name, body lines)}`` for a workflow's jobs."""
    out = {}
    for job_id in _keys(_block(lines, "jobs", 0)[1], 2):
        inline, body = _block(_block(lines, "jobs", 0)[1], job_id, 2)
        name = _block(body, "name", 4)
        out[job_id] = (name[0] if name else inline, body)
    return out


def _or_terms(condition):
    """The ``||``-separated alternatives of a job ``if``, whitespace-folded."""
    return {term.strip() for term in condition.split("||")}


class RequiredWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.ci = _lines(CI)

    def test_label_events_do_not_trigger_the_required_checks(self):
        # The root cause of issue #995: a `labeled` trigger here re-ran every
        # required check on an unchanged head for each claim label.
        triggers = _block(self.ci, "on", 0)[1]
        types = _flow_seq(_block(_block(triggers, "pull_request", 2)[1],
                                 "types", 4)[0])
        self.assertEqual(set(types), {"opened", "synchronize", "reopened"})

    def test_every_other_trigger_survives(self):
        # push to main and the merge queue carry the required checks (issue
        # #743); schedule and manual dispatch carry the nightly smoke.
        triggers = _block(self.ci, "on", 0)[1]
        self.assertEqual(set(_keys(triggers, 2)),
                         {"push", "pull_request", "merge_group", "schedule",
                          "workflow_dispatch"})

    def test_ruleset_required_job_names_are_unchanged(self):
        names = {name for name, _ in _jobs(self.ci).values()}
        self.assertLessEqual(REQUIRED_CHECKS, names)

    def test_pdk_backed_steps_live_only_in_the_optional_workflow(self):
        # ngspice + the PDK stay out of the required workflow's runner.
        ci, smoke = "\n".join(self.ci), "\n".join(_lines(SMOKE))
        for step in ("apt-get install -y ngspice",
                     "sim/selftest.sh --require-pdk",
                     "run_corners.py startup"):
            self.assertNotIn(step, ci)
            self.assertIn(step, smoke)

    def test_caller_job_keeps_the_smoke_eligibility(self):
        # Nightly, manual, and a PR code update on an already opted-in PR.
        name, body = _jobs(self.ci)["pvt-smoke"]
        self.assertEqual(_block(body, "uses", 4)[0], "./" + SMOKE)
        condition = _fold(_block(body, "if", 4)[1])
        for clause in ("github.event_name == 'schedule'",
                       "github.event_name == 'workflow_dispatch'",
                       "(github.event_name == 'pull_request' && "
                       "contains(github.event.pull_request.labels.*.name, "
                       "'ci:pdk-smoke'))"):
            self.assertIn(clause, condition)
        # Never on a push to main or on the queue's trial merge.
        self.assertNotIn("'push'", condition)
        self.assertNotIn("'merge_group'", condition)


class OptionalWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.smoke = _lines(SMOKE)
        self.name, self.body = _jobs(self.smoke)["pvt-smoke"]

    def test_label_events_are_its_only_direct_trigger(self):
        triggers = _block(self.smoke, "on", 0)[1]
        self.assertEqual(set(_keys(triggers, 2)), {"workflow_call", "pull_request"})
        types = _flow_seq(_block(_block(triggers, "pull_request", 2)[1],
                                 "types", 4)[0])
        self.assertEqual(types, ["labeled"])

    def test_only_the_opt_in_label_runs_the_smoke(self):
        # Every invocation runs the smoke except a label event for any other
        # label. The workflow_call path is gated by the caller's job `if`.
        condition = _fold(_block(self.body, "if", 4)[1])
        self.assertEqual(_or_terms(condition), {
            "github.event.action != 'labeled'",
            "github.event.label.name == 'ci:pdk-smoke'",
        })

    def test_registry_label_matches_and_points_at_the_optional_workflow(self):
        condition = _fold(_block(self.body, "if", 4)[1])
        label = re.search(r"github\.event\.label\.name == '([^']+)'",
                          condition).group(1)
        labels = _lines(LABELS)
        entry = labels.index("- name: " + label)
        description = _block(labels[entry + 1:], "description", 2)[0]
        self.assertIn(SMOKE, description)

    def test_read_only_with_a_job_timeout(self):
        # A `uses:` job cannot carry either; both have to live here.
        permissions = _block(self.smoke, "permissions", 0)[1]
        self.assertEqual(_block(permissions, "contents", 2)[0], "read")
        self.assertIsNotNone(_block(self.body, "timeout-minutes", 4))


if __name__ == "__main__":
    unittest.main()
