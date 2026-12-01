#!/usr/bin/env python3
"""Fail if records added/modified in a PR embed absolute host paths (#365, #413).

Usage: check_record_host_paths.py --base <sha>

Only files added or modified between <base>...HEAD are inspected, so
historical append-only evidence is never rewritten. CI passes the PR's
github.event.pull_request.base.sha or, on a merge-queue run, the event's
github.event.merge_group.base_sha (issue #743); an empty or unavailable
base fails explicitly -- an empty base would otherwise diff nothing and
silently pass. Stdlib + git only.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# Which files are evidence records, the reader, and the CLI that runs the
# check over them are shared with sim/check_record_reading.py via
# sim/record_selection.py (issue #854, #939): one definition, so the two
# gates can never disagree about which files they inspect or skip the run.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from record_selection import (  # noqa: E402  -- needs the sys.path insert above
    read_record_lines, run_record_check)

HOST_PATH = re.compile(r"/home/[a-z]|/Users/[a-z]")


def offenders(files: list[str]) -> list[str]:
    bad = []
    for f in files:
        lines = read_record_lines(f)
        hits = [(n, line) for n, line in enumerate(lines, 1)
                if HOST_PATH.search(line)]
        for n, line in hits:
            print(f"{f}:{n}:{line}")
        if hits:
            bad.append(f)
    return bad


def main(argv: list[str] | None = None) -> int:
    return run_record_check(
        argv, description=__doc__, check_name="host-path", offenders=offenders,
        failure_detail="embed absolute host paths (/home/<user> or /Users/<user>): "
                       "{files} -- render paths repo-relative or via "
                       "sim/harness/paths.py (issue #365).")


if __name__ == "__main__":
    sys.exit(main())
