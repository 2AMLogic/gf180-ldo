#!/usr/bin/env python3
"""The DRC stages (3 and 4) of ``layout/drclvs.py`` and the report tree
they commit to.

Relocated verbatim from ``layout/drclvs.py`` by issue #968, which re-exports
every public name here; ``layout/tests/test_drclvs.py`` still exercises
stage 4's whole contract through ``drclvs.run_pdk_drc``. Two stages:

- stage 3, ``run_klt_drc``: the curated ``klt drc --deck gf180mcu`` deck;
- stage 4, ``run_pdk_drc``: the PDK's own ``gf180mcu.drc`` driver through
  ``klt drc --engine klayout``, with the deck's declared rule-category set
  (``list_rule_categories``) asserted against the run -- a deck that ran
  zero (or swapped) categories is a hard error, never a clean pass.

The stage imports the registry's ``CellSpec`` and the harness's ``Pdk`` only
for type checking, so importing it loads neither the driver nor ``harness``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parent))
from drclvs_common import (  # noqa: E402
    LAYOUT_DIR,
    REPO_ROOT,
    StageError,
    repo_arg,
    variant_switches,
)

if TYPE_CHECKING:
    from drclvs_cells import CellSpec
    from harness.pdk import Pdk

__all__ = [
    "DRC_REPORTS_DIR",
    "run_klt_drc",
    "native_drc_deck_vars",
    "list_rule_categories",
    "run_pdk_drc",
]


# Committed klt report trees, mirroring 2AMLogic/gf180-bandgap's
# layout/drc/reports/<cell>/ and layout/lvs/reports/<cell>/ layout (issue
# #784): append-only evidence files named by the same record id as the run
# record they accompany, never overwritten (a re-run mints a new id).
DRC_REPORTS_DIR = LAYOUT_DIR / "drc" / "reports"


# --------------------------------------------------------------------------
# stage 3 -- klt drc (curated deck)
# --------------------------------------------------------------------------

def run_klt_drc(gds: Path, out_json: Path) -> dict:
    """Curated-deck DRC through ``klt drc``, report written by ``-o``.

    ``-o`` (rather than capturing stdout) is the committed-report contract:
    klt writes the envelope atomically, and the file at ``out_json`` is the
    same artifact a ``--record`` run commits and ``klt drc --check`` later
    re-hashes. Both paths are repo-relative and the subprocess runs from the
    repo root so the report records machine-independent, repo-scoped paths.
    """
    rel_gds = repo_arg(gds)
    rel_out = repo_arg(out_json)
    proc = subprocess.run(
        [
            "klt", "drc", str(rel_gds),
            "--deck", "gf180mcu", "--format", "json", "-o", str(rel_out),
        ],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    # docs/cli/drc.md's contract: 0 clean, 3 violations, 1 run failure,
    # 2 usage error.
    if proc.returncode not in (0, 3):
        raise StageError(
            f"klt drc failed (exit {proc.returncode})\n{proc.stdout}\n{proc.stderr}"
        )
    try:
        report = json.loads(out_json.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise StageError(f"klt drc wrote no readable report at {out_json}: {exc}")
    return report


# --------------------------------------------------------------------------
# stage 4 -- the PDK's own DRC deck, through klt
# --------------------------------------------------------------------------

def native_drc_deck_vars(pdk: Pdk) -> dict[str, str]:
    """The ``--deck-var`` set stage 4 passes to the PDK's own DRC driver.

    klt passes ``input=``/``report=`` itself and selects the top cell via
    ``--top``, so these are the remaining switches the raw ``klayout -b -r``
    invocation passed: the ``decks=all,-antenna,-density`` table selection
    (antenna and density are each carried by exactly one deck file, so the
    selection excludes exactly what the pre-driver-era assembly excluded)
    plus the variant's metal-stack switches. The driver SILENTLY IGNORES
    unknown ``-rd`` switches, so every entry here is one the driver honours
    -- see layout/tests/test_drclvs.py's stage-4 tests.
    """
    return {
        "run_mode": "deep",
        "threads": str(max(1, min(4, os.cpu_count() or 1))),
        "decks": "all,-antenna,-density",
        "verbose": "false",
        **variant_switches(pdk),
    }


def _native_deck_args(
    pdk: Pdk, deck_vars: dict[str, str]
) -> tuple[list[str], list[str]]:
    """The native deck as ``klt drc`` arguments: ``(deck, switches)``.

    Stage 4 names the deck twice -- ``list_rule_categories`` lists what it
    declares, ``run_pdk_drc`` runs it on the layout -- and the category
    assertion is only sound when both name the same deck under the same
    switches. So the engine, the deck path and the ``--deck-var`` rendering
    are built here and nowhere else: a change to any of them reaches the
    listing and the run together.

    Two lists rather than one because the run carries its ``--top``
    selection between the deck and its switches.
    """
    deck = [
        "--engine", "klayout",
        "--deck-file", str(pdk.klayout_dir / "drc" / "gf180mcu.drc"),
    ]
    switches: list[str] = []
    for key, value in deck_vars.items():
        switches += ["--deck-var", f"{key}={value}"]
    return deck, switches


def list_rule_categories(pdk: Pdk, deck_vars: dict[str, str], out: Path) -> list[str]:
    """The rule categories the PDK's DRC deck *declares* under these vars.

    ``klt drc --list-rule-categories`` runs the real deck against a
    klt-generated empty layout, so the set is independent of the layout
    being signed off (not a circular derivation). The names feed straight
    into ``--expect-rule-categories-file`` -- the exact-set coverage
    assertion that keeps a zero-category (or swapped-category) deck run a
    hard error rather than a clean pass.
    """
    deck, switches = _native_deck_args(pdk, deck_vars)
    cmd = [
        "klt", "drc",
        *deck,
        *switches,
        "--list-rule-categories", "--format", "text",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO_ROOT)
    if proc.returncode != 0:
        raise StageError(
            "klt drc --list-rule-categories failed "
            f"(exit {proc.returncode})\n{proc.stdout}\n{proc.stderr}"
        )
    names = [line for line in proc.stdout.splitlines() if line.strip()]
    if not names:
        raise StageError(
            "the PDK DRC deck declared ZERO rule categories "
            f"({out}). A zero-category deck cannot support the coverage "
            "assertion, and a zero-violation result from a deck that ran "
            "no rules is not a DRC-clean result -- treat this as a broken "
            "invocation, not a pass."
        )
    out.write_text("\n".join(names) + "\n")
    return names


def run_pdk_drc(
    pdk: Pdk, spec: CellSpec, gds: Path, run_dir: Path, log: Path, out_json: Path
) -> dict:
    """Run the PDK's own DRC deck through ``klt drc --engine klayout``.

    The pinned open_pdks revision ships the deck as a driver script
    (``tech/drc/gf180mcu.drc``) that ``require_relative``s its own rule
    tables; klt drives the standalone klayout binary on it with our deck
    vars, then parses the RDB into the JSON-contracted report. Two
    deck-abort failure modes the raw invocation could not see are klt's
    job now: a deck that exits non-zero or prints an ``ERROR`` line is a
    failed run even when a partial report file exists, and the deck's
    declared category set is asserted against the ``--list-rule-categories``
    listing of the same deck under the same switches -- so a deck that ran
    zero (or swapped) categories is a hard error, never a clean pass.
    """
    deck_vars = native_drc_deck_vars(pdk)
    manifest = run_dir / f"{spec.cell}.categories.txt"
    expected = list_rule_categories(pdk, deck_vars, manifest)

    rel_gds = repo_arg(gds)
    rel_out = repo_arg(out_json)
    deck, switches = _native_deck_args(pdk, deck_vars)
    cmd = [
        "klt", "drc", str(rel_gds),
        *deck,
        "--top", spec.top_cell,
        *switches,
        "--expect-rule-categories-file", str(repo_arg(manifest)),
        "--timeout-s", "900",
        "--format", "json", "-o", str(rel_out),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, cwd=REPO_ROOT
    )
    log.write_text(proc.stdout + proc.stderr)
    # 0 clean (assertion satisfied), 3 violations; 1/2 are failures, and a
    # failed category assertion is exit 1 with no report.
    if proc.returncode not in (0, 3):
        raise StageError(
            f"klt drc --engine klayout failed (exit {proc.returncode}); "
            f"full log at {log}\n" + "\n".join((proc.stdout + proc.stderr).splitlines()[-20:])
        )
    try:
        report = json.loads(out_json.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise StageError(f"klt drc wrote no readable report at {out_json}: {exc}")

    assertion = report.get("coverage_assertion") or {}
    if not assertion.get("satisfied"):
        raise StageError(
            "the native-deck rule-category coverage assertion was not "
            f"satisfied: {json.dumps(assertion)[:400]}"
        )
    coverage = report.get("coverage") or {}
    categories = coverage.get("rule_categories") or []
    return {
        "report": out_json,
        "rule_categories": len(categories),
        "violations": report["violation_count"],
        "status": report["status"],
        "deck": "gf180mcu.drc",
        "decks_selection": deck_vars["decks"],
        "engine": "klt drc --engine klayout",
        "asserted_categories": len(expected),
        "coverage": {
            key: coverage.get(key)
            for key in (
                "layers_in_stream_without_rules", "rules_skipped", "deck_scope"
            )
        },
    }
