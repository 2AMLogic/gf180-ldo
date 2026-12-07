"""gf180mcu PDK discovery.

No PDK path is ever hardcoded into a netlist or a testbench. Everything
resolves through this module so that the harness runs unchanged on a
developer box, a CI runner, or a fresh agent container.

Resolution order (first hit wins):

1. ``GF180_PDK_PATH``   -- absolute path to the *variant* directory
                           (the one containing ``libs.tech/``), e.g.
                           ``~/.ciel/gf180mcuD``.
2. ``PDK_ROOT`` (+ ``PDK``, default ``gf180mcuD``) -- the conventional
                           open_pdks / ciel / OpenLane environment.
3. ``sim/pdk.local.json`` -- machine-local override, git-ignored.
4. ``sim/pdk.json``      -- committed defaults: variant + search roots.
5. Built-in search roots -- ciel store, open_pdks install prefixes.

Whichever way a tree is resolved (explicit override included), its
``SOURCES`` open_pdks revision is checked against ``PINNED_OPEN_PDKS_REVISION``;
a mismatch or unreadable revision raises :class:`PdkPinMismatch` rather than
silently simulating against the wrong PDK.

This is the same resolution order (and the same env var names) as
2AMLogic/gf180-bandgap's harness, deliberately -- cross-block tooling and
review uniformity is the point of matching (see sim/README.md's provenance
note). ``design/xschemrc`` does not repeat the search: ``design/netlist.py``
resolves the PDK through :func:`find_pdk` and exports ``GF180_PDK_PATH`` /
``PDK_ROOT`` (+ ``PDK``) in the environment xschem runs with, so xschem and
this harness never disagree about which install is in use.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .paths import display_pdk_path, scrub_source

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"

DEFAULT_VARIANT = "gf180mcuD"

# The single source of truth for the PDK revision this repo is verified
# against (open_pdks commit, as recorded in the tree's SOURCES file).
# docs/environment-setup.md and CI cite this constant; bump it here first.
PINNED_OPEN_PDKS_REVISION = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
PINNED_CIEL_VERSION = "2.6.1"

# Search roots used when nothing else pins the PDK down. Each is a directory
# that is expected to *contain* variant directories (gf180mcuA..D).
BUILTIN_SEARCH_ROOTS = (
    "~/.ciel",
    "~/.volare",   # retired install path: still searched, but pin-checked
    "/usr/share/pdk",
    "/usr/local/share/pdk",
    "~/share/pdk",
    "/opt/pdk",
)

INSTALL_HINT = """\
gf180mcu PDK not found.

Install the pinned revision with ciel (recommended, ~5 GB):

    pip install ciel==%(ciel)s
    ciel enable --pdk-family gf180mcu -l gf180mcu_fd_pr %(rev)s

ciel installs into ~/.ciel/<variant> and this harness finds it there
automatically. If your PDK lives somewhere else, point the harness at it:

    export GF180_PDK_PATH=/path/to/gf180mcuD        # variant dir, contains libs.tech/
    # or the conventional pair:
    export PDK_ROOT=/path/to/pdk-root
    export PDK=gf180mcuD

...or commit-free machine-local config in sim/pdk.local.json:

    {"variant": "gf180mcuD", "search_roots": ["/my/pdks"]}
""" % {"ciel": PINNED_CIEL_VERSION, "rev": PINNED_OPEN_PDKS_REVISION}


class PdkNotFound(RuntimeError):
    """Raised when no usable gf180mcu install can be located."""


class PdkPinMismatch(PdkNotFound):
    """Raised when a located tree is not at ``PINNED_OPEN_PDKS_REVISION``.

    Subclasses :class:`PdkNotFound` so every existing caller that turns a
    PDK-resolution failure into a clean error exit handles it too.
    """


@dataclass(frozen=True)
class Pdk:
    """A located gf180mcu install."""

    path: Path          # .../gf180mcuD
    variant: str        # gf180mcuD
    source: str         # how we found it (for provenance in results)

    @property
    def ngspice_dir(self) -> Path:
        return self.path / "libs.tech" / "ngspice"

    @property
    def xschem_dir(self) -> Path:
        return self.path / "libs.tech" / "xschem"

    @property
    def klayout_dir(self) -> Path:
        # KLayout material lives under libs.tech/klayout/tech/ in the pinned
        # open_pdks revision: the DRC driver (tech/drc/gf180mcu.drc + its
        # tech/drc/rule_decks/*.rb tables), the LVS deck
        # (tech/lvs/gf180mcu.lvs) and the PCell library (tech/pymacros).
        # Older revisions nested them directly under libs.tech/klayout/, so a
        # tree pin-checked against PINNED_OPEN_PDKS_REVISION always has the
        # tech/ level -- no dual-layout fallback.
        return self.path / "libs.tech" / "klayout" / "tech"

    @property
    def design_include(self) -> Path:
        """Global switches / corner params. Must be included before models."""
        return self.ngspice_dir / "design.ngspice"

    @property
    def model_lib(self) -> Path:
        """Main device model library (``.lib <section>`` sections)."""
        return self.ngspice_dir / "sm141064.ngspice"

    @property
    def version(self) -> str:
        """open_pdks commit recorded in SOURCES by ciel/volare, or 'unknown'."""
        sources = self.path / "SOURCES"
        if sources.is_file():
            for line in sources.read_text().splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "open_pdks":
                    return parts[1]
            text = sources.read_text().strip()
            if text:
                return text.splitlines()[0].strip()
        return "unknown"

    def provenance(self) -> dict:
        return {
            "path": display_pdk_path(self.path),
            "variant": self.variant,
            "open_pdks_version": self.version,
            "discovered_via": scrub_source(self.source),
        }


def check_pin(pdk: Pdk) -> Pdk:
    """Return *pdk* if its open_pdks revision is the pinned one, else raise."""
    found = pdk.version
    if found == PINNED_OPEN_PDKS_REVISION:
        return pdk
    detail = (
        "has no readable open_pdks revision (missing or empty SOURCES file)"
        if found == "unknown"
        else f"is at open_pdks {found}"
    )
    raise PdkPinMismatch(
        f"gf180mcu PDK at {pdk.path} {detail}, but this repo is pinned to "
        f"open_pdks {PINNED_OPEN_PDKS_REVISION} (found via {pdk.source}). "
        "Refusing to use a mismatched PDK. A stale ~/.volare tree is the usual "
        "cause; install the pinned revision with ciel and point PDK_ROOT at "
        "~/.ciel.\n\n" + INSTALL_HINT
    )


def pin_klt_pdk_root(pdk: Pdk | None = None) -> str:
    """Point ``klt``'s own PDK search at the tree ``check_pin()`` approved.

    ``klt`` decides *which* local install to stage model files from on its own:
    it searches the usual prefixes first-match-wins and, when several provide
    the variant, warns on stderr and proceeds. ``$PDK_ROOT`` is the only
    client-side pin the ``batch`` backend accepts, so every
    ``stage_model_inputs=True`` submission must have ``$PDK_ROOT`` naming the
    install ``find_pdk()`` has already run ``check_pin()`` on -- otherwise a
    record minted from the run cannot honestly claim the pin.

    That install's variant-directory parent is the tree (``sim/env.sh``'s
    ``PDK_ROOT`` convention); without an argument, ``find_pdk()`` resolves it.
    Assigned, never ``setdefault``-ed: ``find_pdk()`` resolves
    ``$GF180_PDK_PATH`` ahead of ``$PDK_ROOT``, so an ambient ``$PDK_ROOT`` can
    name a *different*, un-pin-checked tree while ``find_pdk()`` correctly
    returns the ``$GF180_PDK_PATH`` one -- leaving the ambient value in place
    would send klt there, silently. Returns the value exported.
    """
    if pdk is None:
        pdk = find_pdk()
    root = str(pdk.path.parent)
    os.environ["PDK_ROOT"] = root
    return root


def _is_valid_variant_dir(path: Path) -> bool:
    return (path / "libs.tech" / "ngspice" / "sm141064.ngspice").is_file()


def _load_config() -> dict:
    """Merge sim/pdk.json with sim/pdk.local.json (local wins)."""
    config: dict = {}
    for name in ("pdk.json", "pdk.local.json"):
        candidate = SIM_DIR / name
        if candidate.is_file():
            try:
                config.update(json.loads(candidate.read_text()))
            except json.JSONDecodeError as exc:  # pragma: no cover - config typo
                raise RuntimeError(f"{candidate} is not valid JSON: {exc}") from exc
    return config


def _expand(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path)))


def find_pdk(variant: str | None = None) -> Pdk:
    """Locate a gf180mcu install, or raise :class:`PdkNotFound` (or :class:`PdkPinMismatch`)."""
    config = _load_config()
    variant = variant or os.environ.get("PDK") or config.get("variant") or DEFAULT_VARIANT

    direct = os.environ.get("GF180_PDK_PATH")
    if direct:
        path = _expand(direct)
        if not _is_valid_variant_dir(path):
            raise PdkNotFound(
                f"GF180_PDK_PATH={direct} does not look like a gf180mcu variant "
                f"directory (expected {path}/libs.tech/ngspice/sm141064.ngspice).\n\n"
                + INSTALL_HINT
            )
        return check_pin(Pdk(path=path, variant=path.name, source="GF180_PDK_PATH"))

    tried: list[str] = []

    pdk_root = os.environ.get("PDK_ROOT")
    if pdk_root:
        path = _expand(pdk_root) / variant
        tried.append(str(path))
        if _is_valid_variant_dir(path):
            return check_pin(Pdk(path=path, variant=variant, source="PDK_ROOT"))

    roots = list(config.get("search_roots") or ()) + list(BUILTIN_SEARCH_ROOTS)
    for root in roots:
        path = _expand(root) / variant
        tried.append(str(path))
        if _is_valid_variant_dir(path):
            return check_pin(Pdk(path=path, variant=variant, source=f"search_root:{root}"))

    raise PdkNotFound(
        "Looked for gf180mcu variant %r in:\n  %s\n\n%s"
        % (variant, "\n  ".join(tried), INSTALL_HINT)
    )
