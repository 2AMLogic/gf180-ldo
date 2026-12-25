"""Record staging, the append-only output guard and the fail-closed preamble.

Relocated verbatim from ``sim/harness/tb_adapter.py`` by issue #975, which
re-exports every name here by identity, so ``tb_adapter.<name>`` -- the
surface every item-9 attested ``sim/*/testbench/*.py`` driver imports --
keeps working unmodified. None of it reads a ``tb.json``: the request
compiler keeps the deck translation, and ``sim/harness/cli.py`` (the local
``run_corners.py`` runner) and ``sim/harness/klt_record.py`` (the record
publisher) import this module directly rather than the compiler. Three groups:

- the staging tree: ``stage_experiment_dir`` / ``stage_corner_dir`` (the
  git-ignored ``sim/.work/.stage/<slug>/sim/<slug>/`` layout a run writes
  into before it is evidence, DR-0044, issue #594) and
  ``consume_staged_record``, which removes only the published record's own
  scratch (issue #802);
- the append-only output guard: ``PROTECTED_OUT`` and ``refuse_protected_out``,
  which refuse a caller-chosen output path that resolves inside an
  append-only tree (DR-0041, issue #686);
- the fail-closed preamble and banner every ``klt sim`` driver opens and
  closes with (issue #511, issue #927): ``refuse_unstorable_run`` /
  ``refuse_committed_record`` / ``begin_run`` with ``EXIT_NOT_STORED``, and
  ``print_staged``.

A leaf: importing this module loads no other ``harness.*`` module. That is
why ``consume_staged_record`` spells ``netlist-snapshots`` out instead of
reading ``report.SNAPSHOT_DIR`` and why ``refuse_unstorable_run`` imports
``evidence_store`` lazily, on the one path that probes the store.
"""

from __future__ import annotations

import fnmatch
import shutil
from pathlib import Path

import check_append_only

__all__ = [
    "EXIT_NOT_STORED",
    "stage_experiment_dir",
    "stage_corner_dir",
    "consume_staged_record",
    "PROTECTED_OUT",
    "refuse_protected_out",
    "refuse_unstorable_run",
    "refuse_committed_record",
    "begin_run",
    "print_staged",
]

#: ``main`` could not store this run's evidence; nothing was committed. The
#: one code ``sim/run_corners.py`` (``cli.EXIT_NOT_STORED``) and
#: ``harness.klt_record`` exit with.
EXIT_NOT_STORED = 10


def stage_experiment_dir(repo: Path, slug: str) -> Path:
    """The git-ignored staging tree a batch run writes into (DR-0044, #594).

    ``sim/.work/.stage/<slug>/sim/<slug>/`` -- the same layout
    ``sim/harness/cli.py`` stages into, through this function, repeating the
    repo-relative path under the stage root so a staged file's path below it
    *is* its manifest ``name``. A run under ``sim/.work/`` is ignored by git,
    so an unminted run leaves nothing in the tree: it becomes evidence only
    when ``harness.klt_record`` stores it.
    """
    return repo / "sim" / ".work" / ".stage" / slug / "sim" / slug


def stage_corner_dir(repo: Path, slug: str, record_id: str) -> Path:
    """Where one staged run's raw bytes land, before they are stored."""
    return stage_experiment_dir(repo, slug) / "corners" / record_id


def consume_staged_record(repo: Path, slug: str, record_id: str,
                          extra_scratch: tuple[Path, ...] = ()) -> None:
    """Consume only this record's scratch from the staging tree (issue #802).

    The staging tree is shared by every record id of a bench, so a successful
    publication removes the completed record's own corner directory and its
    own netlist snapshot (plus any further scratch the caller staged under
    that record id, e.g. the local CLI's staged Markdown record) -- never the
    bench-wide directory, which would also erase a sibling run that has not
    minted yet, including one kept for retry after the store refused it.
    Called only after publication succeeds: an interrupted store keeps its
    staged inputs.
    """
    stage_exp = stage_experiment_dir(repo, slug)
    shutil.rmtree(stage_corner_dir(repo, slug, record_id), ignore_errors=True)
    for path in (stage_exp / "netlist-snapshots" / f"{record_id}.spice", *extra_scratch):
        path.unlink(missing_ok=True)


#: Directory prefixes whose contents are append-only evidence (DR-0041),
#: derived from :mod:`check_append_only`'s ``PROTECTED`` -- its ``/*``
#: directory globs with the suffix stripped -- so this refusal cannot drift
#: from what the PR-level guard protects. (``manifests/artifacts/*.manifest.json``
#: is a file glob, not a directory, and is skipped.)
PROTECTED_OUT = tuple(p[:-2] for p in check_append_only.PROTECTED if p.endswith("/*"))


def refuse_protected_out(repo: Path, out: Path, flag: str = "--out", slug: str | None = None) -> None:
    """Raise :class:`SystemExit` when ``out`` resolves inside an append-only tree.

    Raw run bytes (per-corner logs, ``klt-report.json`` envelopes) are
    store-bound (DR-0041, DR-0044): evidence records are minted, never written
    in place -- the committed ``20261021-fb-injection-probe`` record is the
    hole this closes. A path outside ``repo`` is caller-chosen scratch and is
    honoured, and so is anything under the git-ignored ``sim/.work/`` staging
    tree (fnmatch's ``*`` crosses ``/``, so the staged ``.../sim/<slug>/corners``
    layout would otherwise look protected). ``flag`` and ``slug`` shape only
    the refusal message -- the stage dir and ``run_store_evidence.py`` mint it
    points at.
    """
    try:
        rel = out.resolve().relative_to(repo.resolve())
    except ValueError:
        return  # outside the repo: caller-chosen scratch is fine
    for anc in (rel, *rel.parents):
        if anc.parts[:2] == ("sim", ".work"):
            continue  # the staging tree is scratch by design (DR-0044)
        if any(fnmatch.fnmatchcase(anc.as_posix(), pat) for pat in PROTECTED_OUT):
            hint = (f"tb_adapter.stage_corner_dir(REPO, {slug!r}, <record-id>)" if slug
                    else "tb_adapter.stage_corner_dir(REPO, '<bench-slug>', <record-id>)")
            raise SystemExit(
                f"{flag} {out} resolves inside the append-only tree {anc.as_posix()}/; "
                "raw run bytes (per-corner logs, klt-report.json envelopes) are "
                f"store-bound, not evidence. Point {flag} at scratch -- e.g. {hint} "
                "under sim/.work/.stage/ -- and mint a record worth keeping with "
                f"`python3 sim/run_store_evidence.py {slug or '<bench-slug>'} <record-id> "
                '<out> --summary <notes.md> --kind corners`')


def refuse_unstorable_run(repo: Path, only: str | None, preflight=None) -> int | None:
    """Fail closed before any fleet time is spent unless the run is storable.

    Issue #511 / DR-0044, in one place for ``tb_adapter.main`` and the
    hand-rolled drivers that reach it through the adapter: an evidence run
    must be storable before any fleet time is spent. No broker, no ``klt
    artifact`` verb, or a broker that is unreachable or refuses: refuse now.
    There is no commit-the-bytes fallback. An ``--only`` debug point is not
    evidence and needs no store -- the probe is skipped. ``preflight`` is the
    store probe, injected by the routing tests.

    Returns :data:`EXIT_NOT_STORED` -- the same diagnostic on stderr, having
    written nothing -- when the run must be refused, ``None`` when it may
    proceed.
    """
    if only is not None:
        return None
    import sys

    from . import evidence_store as store

    try:
        (preflight or store.preflight)(repo)
    except store.StoreError as exc:
        print(f"EVIDENCE STORE UNAVAILABLE -- refusing to simulate: {exc}. "
              "Evidence bytes go to the artifact store only (sim/README.md, "
              '"Stored evidence"); an --only debug point needs no store.',
              file=sys.stderr)
        return EXIT_NOT_STORED
    return None


def refuse_committed_record(repo: Path, slug: str, record_id: str) -> None:
    """Raise :class:`SystemExit` when ``record_id`` is already evidence for ``slug``.

    The fail-fast half of DR-0041's append-only rule for a staged run: a
    re-used record id would spend fleet hours and only then hit
    ``evidence_store``'s late ``StoreError``. Shared by :func:`begin_run` and
    by the one driver whose ``--dest`` refusal must run between this guard and
    the store probe. The path is derived from ``repo`` and ``slug``, so the
    message cannot drift from the directory it checks.
    """
    if (repo / "sim" / slug / "corners" / record_id).exists():
        raise SystemExit(f"sim/{slug}/corners/{record_id}/ already exists; "
                         "append-only evidence is never rewritten -- choose another --record-id")


def begin_run(repo: Path, slug: str, record_id: str, only: str | None, preflight=None) -> tuple[Path, int | None]:
    """The fail-closed preamble every ``klt sim`` driver opens with (issue #927).

    ``stage_corner_dir`` -> :func:`refuse_committed_record` ->
    :func:`refuse_unstorable_run`, in one place rather than once per driver.
    Returns ``(dest, refused)``: the staging directory for the record, and
    ``None`` when the run may proceed or :data:`EXIT_NOT_STORED` for the
    caller to return. Nothing is written either way.
    """
    dest = stage_corner_dir(repo, slug, record_id)
    refuse_committed_record(repo, slug, record_id)
    return dest, refuse_unstorable_run(repo, only, preflight)


def print_staged(dest: Path, slug: str, record_id: str, note: str = "", csv: str | None = "summary.csv") -> None:
    """The staging banner every ``run_store_evidence.py`` driver ends with (issue #927).

    The ``staged  :`` line, then ``note`` if given (a driver's "still to run"
    shard list, which belongs between the two), then the ``mint it :`` line
    and its ``<summary.md>`` note. ``csv`` names the summary the hand-written
    record is *not*; ``None`` for a driver that writes no summary.csv, which
    drops that clause.
    """
    print(f"staged  : {dest} (not evidence yet)")
    if note:
        print(note)
    print(f"mint it : python3 sim/run_store_evidence.py {slug} {record_id} "
          f"{dest} --summary <summary.md> --kind corners")
    record = "hand-written Markdown record" if csv is None else f"hand-written Markdown record, not {csv}"
    print(f"         (<summary.md> is the run's {record}; the store commits "
          f"it as sim/{slug}/corners/{record_id}.md)")
