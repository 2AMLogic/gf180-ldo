#!/usr/bin/env python3
"""What ``layout/drclvs.py`` and its sibling stage modules share.

Issue #837 split the LVS negative controls (``layout/lvs_controls.py``) and
the ``klt erc`` supply stage (``layout/erc_stage.py``) out of the DRC/LVS
driver, and issue #968 split the DRC stages (``layout/drc_stage.py``) out
the same way. The siblings raise the driver's ``StageError`` and the stages
run their subprocesses from the repo root exactly as the driver's own
stages do; the driver and the DRC stage both read the same per-variant
metal-stack switches. So these names live here, in the one module of the
family that every other one imports and that imports nothing but the
standard library.

``layout/drclvs.py`` re-exports all six names: ``drclvs.StageError`` is the
one class every stage raises and ``main()`` catches.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from harness.pdk import Pdk

__all__ = [
    "LAYOUT_DIR",
    "REPO_ROOT",
    "StageError",
    "repo_arg",
    "VARIANT_SWITCHES",
    "variant_switches",
]


LAYOUT_DIR = Path(__file__).resolve().parent
REPO_ROOT = LAYOUT_DIR.parent

# metal_top / mim_option / metal_level per gf180mcu variant, transcribed from
# the PDK's own libs.tech/klayout/tech/lvs/run_lvs.py (the pinned revision's
# DRC driver carries the same presets as its built-in variant table). The
# variant is not a free choice: it is which metal stack the
# installed PDK was built for.
VARIANT_SWITCHES = {
    "A": {"metal_top": "30K", "mim_option": "A", "metal_level": "3LM"},
    "B": {"metal_top": "11K", "mim_option": "B", "metal_level": "4LM"},
    "C": {"metal_top": "9K", "mim_option": "B", "metal_level": "5LM"},
    "D": {"metal_top": "11K", "mim_option": "B", "metal_level": "5LM"},
}


class StageError(RuntimeError):
    """A stage could not run at all (missing tool, bad invocation)."""


def repo_arg(path: Path) -> Path:
    """A path argument for a repo-root-cwd subprocess: repo-relative when
    the path lives in this repo (so reports record machine-independent,
    repo-scoped paths), absolute when it does not (scratch dirs elsewhere)."""
    try:
        return Path(os.path.relpath(path, REPO_ROOT))
    except ValueError:
        return path


def variant_switches(pdk: Pdk) -> dict[str, str]:
    letter = pdk.variant[-1].upper()
    return dict(VARIANT_SWITCHES.get(letter, VARIANT_SWITCHES["D"]))
