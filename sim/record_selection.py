"""The changed-record selector and CLI runner shared by the two record CI gates (#854, #939).

sim/check_record_host_paths.py (#365/#413) and sim/check_record_reading.py
(#606) must inspect the same set of added and modified evidence records.
Until #854 each carried its own copy of the three pathspecs and the git
query, and the Reading check's copy carried a comment asking maintainers
to keep it identical -- an agreement with no mechanism behind it. A fourth
record location added to one gate left the other green while it silently
skipped those files, the shape of #413's missed top-level
``layout/records/``. This module is the mechanism: one definition that
both gates (and their regression tests,
``sim/tests/test_check_record_*.py`` and ``sim/tests/test_record_selection.py``)
bind, so they cannot disagree about which files are evidence records.

The selection policy: paths added or modified between ``<base>...HEAD``
under the three record locations -- per-bench sim records, signoff
records, and top-level layout records (#413). Deletions are excluded
(``--diff-filter=AM``): a deleted record is the append-only rule's
problem (``sim/check_append_only.py``), not these gates'. Historical
records outside the diff are never inspected, so append-only evidence is
never rewritten by a check.

The same consolidation for the gates' CLI and file reader (#939): once
#743 gave both the merge-queue ``--base`` handling, each carried its own
copy of the empty-base and unavailable-base exit-2 refusals, and the
Reading check's reader asked by comment to match the host-path check's
``errors="replace"``. ``run_record_check`` now owns the CLI and turns an
unusable base (``subprocess.CalledProcessError`` from ``changed_files``)
into the exit-2 diagnostic; ``read_record_lines`` is the one reader.
Stdlib + git only; no PDK, no network.
"""

from __future__ import annotations

import argparse
import subprocess

# Single source of truth for both CI gates and their regression tests.
PATHSPECS = (
    "sim/*/records/*",
    "signoff/records/*",
    "layout/records/*",
)


def changed_files(base: str) -> list[str]:
    """Return the record paths added or modified in ``base...HEAD``."""
    out = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=AM", f"{base}...HEAD",
         "--", *PATHSPECS],
        check=True, capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line]


def read_record_lines(path: str) -> list[str]:
    """Return ``path``'s lines without their trailing newlines.

    ``errors="replace"``: a stray non-UTF-8 byte in a record must not crash
    the gate reading it.
    """
    with open(path, encoding="utf-8", errors="replace") as fh:
        return [line.rstrip("\n") for line in fh]


def run_record_check(argv: list[str] | None, *, description: str,
                     check_name: str, offenders, failure_detail: str) -> int:
    """Run one record gate as a CLI and return its exit status.

    Both gates share this skeleton. ``--base`` is the PR's base SHA or, on
    a merge-queue run, ``github.event.merge_group.base_sha`` (#743); an
    empty base would diff nothing and silently pass, so it exits 2 naming
    the ``check_name`` refused, as does a base git cannot resolve.
    ``offenders(files)`` returns the records that fail; any is exit 1 with
    a ``::error::`` summary: the common prefix, then ``failure_detail``
    with ``{files}`` replaced by the offending paths.
    """
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--base", required=True)
    args = ap.parse_args(argv)
    if not args.base.strip():
        print("::error::--base is empty (a merge_group run whose "
              "github.event.merge_group.base_sha is empty?): refusing to "
              f"claim the {check_name} check was run")
        return 2
    try:
        files = changed_files(args.base)
    except subprocess.CalledProcessError as exc:
        print(f"::error::git diff failed against base {args.base!r} "
              f"(unavailable in this checkout?): {(exc.stderr or '').strip()}")
        return 2
    bad = offenders(files)
    if bad:
        print("::error::records added or modified in this diff "
              + failure_detail.replace("{files}", " ".join(bad)))
        return 1
    return 0
