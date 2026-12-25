"""ngspice toolchain provenance: binary fingerprint, version floor, and the
Homebrew root check behind ``--check-env``.

Relocated verbatim from ``sim/harness/runner.py`` by issue #930, which
re-exports every public name here, so ``from harness.runner import
ngspice_version`` (and every item-9 attested testbench, ``cli.py`` and
``report.py`` that goes through it) keeps working unmodified. Three groups:

- the ``ngspice`` binary's own identity: ``ngspice_version`` (the banner it
  claims), ``ngspice_version_at`` / ``ngspice_major_version`` for a specific
  install, and ``ngspice_binary_sha256`` / ``sha256_of`` for the content
  fingerprint the banner cannot give (issue #182);
- the DR-0043 major-version *floor* -- ``NGSPICE_MIN_MAJOR`` and the
  ``ngspice_major_int`` / ``meets_ngspice_floor`` / ``below_ngspice_floor``
  helpers that compare against it;
- the expected toolchain root (``GF180_LDO_NGSPICE_ROOT`` override, then the
  versioned and the drifting Homebrew formula prefixes) and
  ``verify_ngspice_provenance``, which raises ``NgspiceIdentityMismatch``
  when the binary on ``PATH`` is not the pinned version under that root.

A stdlib-only leaf: nothing here imports another harness module.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "NGSPICE",
    "NgspiceMissing",
    "NgspiceIdentityMismatch",
    "NgspiceRoot",
    "NGSPICE_ROOT_ENV",
    "NGSPICE_MIN_MAJOR",
    "NGSPICE_FLOOR_TOKEN",
    "PINNED_HOMEBREW_FORMULA",
    "DRIFTING_HOMEBREW_FORMULA",
    "ngspice_version",
    "ngspice_version_at",
    "ngspice_major_version",
    "ngspice_major_int",
    "meets_ngspice_floor",
    "below_ngspice_floor",
    "sha256_of",
    "ngspice_binary_sha256",
    "homebrew_prefix",
    "expected_ngspice_root",
    "verify_ngspice_provenance",
]

NGSPICE = "ngspice"


class NgspiceMissing(RuntimeError):
    pass


def _parse_version_banner(out: str) -> str:
    for line in out.splitlines():
        if "ngspice-" in line:
            return line.strip().lstrip("* ").strip()
    return out.strip().splitlines()[0] if out.strip() else "unknown"


def ngspice_version() -> str:
    exe = shutil.which(NGSPICE)
    if not exe:
        raise NgspiceMissing(
            "ngspice not found on PATH.\n"
            "  macOS:  brew install ngspice\n"
            "  Debian: apt-get install ngspice"
        )
    out = subprocess.run(
        [exe, "--version"], capture_output=True, text=True, check=False
    ).stdout
    return _parse_version_banner(out)


def ngspice_version_at(exe: str | Path) -> str | None:
    """``<exe> --version``'s banner line, or ``None`` if it can't be run.

    Unlike :func:`ngspice_version` (which reports the binary resolved on
    ``PATH`` and raises when there is none), this answers the question "what
    version does *this particular* install provide?" for an arbitrary path --
    which is what identity checking against a pinned toolchain root needs
    (issue #247). A non-runnable / absent path is not an error here: it just
    means that root's version is unknown.
    """
    try:
        out = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return _parse_version_banner(out) if out.strip() else None


_NGSPICE_MAJOR_RE = re.compile(r"\bngspice-(\d+)\b")


def ngspice_major_version(banner: str | None) -> str | None:
    """``"ngspice-46"`` out of a full banner line, or ``None``.

    The banner ngspice prints is chatty ("``ngspice-46 : Circuit level
    simulation program``"); the only part that is comparable against
    ``docs/environment-setup.md``'s pin is the ``ngspice-<major>`` token.
    """
    if not banner:
        return None
    match = _NGSPICE_MAJOR_RE.search(banner)
    return f"ngspice-{match.group(1)}" if match else None


def sha256_of(path: Path) -> str:
    """SHA-256 of the file at ``path``, read in 1 MiB chunks.

    Chunked rather than a single ``read()`` because the callers hash
    executables (an ngspice build is tens of megabytes) and there is no
    reason to hold one in memory to fingerprint it.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ngspice_binary_sha256() -> str:
    """SHA-256 of the ``ngspice`` executable currently resolved on ``PATH``.

    ``ngspice_version()`` reports only the self-printed banner line (e.g.
    ``"ngspice-46"``), which is the tool's own *claimed* identity, not a
    fingerprint of what is actually on disk. Issue #182 found two installed
    binaries on one development machine -- one at the resolved-first PATH
    entry, one at an older, still-present install prefix -- that print the
    identical ``"ngspice-46 ... Compiled with KLU Direct Linear Solver"``
    banner yet differ byte-for-byte (a local rebuild silently replaced the
    resolved one between two evidence-gathering passes a month apart). The
    version string alone cannot detect that; a content hash can. Callers
    that want this in a record's Environment section should treat it the
    same way as the netlist/manifest hashes already recorded there: a
    reproducibility fingerprint, not a claim about correctness.
    """
    exe = shutil.which(NGSPICE)
    if not exe:
        raise NgspiceMissing(
            "ngspice not found on PATH.\n"
            "  macOS:  brew install ngspice\n"
            "  Debian: apt-get install ngspice"
        )
    return sha256_of(Path(exe))


class NgspiceIdentityMismatch(RuntimeError):
    """Raised when the ``ngspice`` resolved on ``PATH`` is not the toolchain
    ``docs/environment-setup.md`` pins.

    Issue #184 (a fleet-wide-provisioning follow-up to #182's binary-hash
    fingerprint): a content hash alone makes drift *attributable* after the
    fact, but does not stop a self-built binary from silently shadowing the
    Homebrew install the doc tells every host to use. This turns that into a
    loud, actionable failure instead.
    """


NGSPICE_ROOT_ENV = "GF180_LDO_NGSPICE_ROOT"

# The ngspice major-version FLOOR (DR-0043, operator ruling 2026-10-29): the
# one place the minimum is stated. Any ``ngspice-<major>`` at or above it
# passes the identity check; there is no ceiling. Kept next to the check that
# enforces it so the check can tell "the binary is below the floor" apart from
# "the *probe* root is below the floor" -- issue #247.
NGSPICE_MIN_MAJOR = 46
# Display token derived from the floor, for messages only (never compared).
NGSPICE_FLOOR_TOKEN = f"ngspice-{NGSPICE_MIN_MAJOR}"


def ngspice_major_int(version: str | None) -> int | None:
    """Integer major out of an ``ngspice-<major>`` token, else ``None``.

    ``None`` means *unknown*, which callers must never treat as below the
    floor. Compared as an int so ``ngspice-100`` is above ``ngspice-46``.
    """
    if not version:
        return None
    match = _NGSPICE_MAJOR_RE.search(version)
    return int(match.group(1)) if match else None


# Retained positive form of the floor: counterpart to below_ngspice_floor, tested in sim/tests/test_ngspice_provenance.py.
def meets_ngspice_floor(version: str | None) -> bool:
    """True when ``version`` is a known major at or above the floor."""
    major = ngspice_major_int(version)
    return major is not None and major >= NGSPICE_MIN_MAJOR


def below_ngspice_floor(version: str | None) -> bool:
    """True only for a *known* major strictly below the floor."""
    major = ngspice_major_int(version)
    return major is not None and major < NGSPICE_MIN_MAJOR

# Homebrew formula names probed for the expected toolchain root, in order.
#
# `brew --prefix ngspice` is NOT a pin: homebrew-core's unversioned `ngspice`
# formula tracks upstream, and on 2026-09-18 it moved to ngspice-47 -- which
# inverted the #184 identity check on every host that had upgraded. It began
# reporting the host's correctly-pinned ngspice-46 as the fault and naming
# the (unpinned) ngspice-47 Cellar as the root to "fix" towards. A *versioned*
# formula's prefix (`ngspice@46` -> `.../Cellar/ngspice@46/46_1`) cannot drift
# that way, so it is probed first and the unversioned formula is only a
# last-resort fallback whose version is checked before it is trusted.
PINNED_HOMEBREW_FORMULA = "ngspice@46"
DRIFTING_HOMEBREW_FORMULA = "ngspice"


@dataclass(frozen=True)
class NgspiceRoot:
    """A candidate toolchain root, plus how it was resolved and what it holds.

    ``source`` is human-readable provenance (``"brew --prefix ngspice@46"``,
    ``"GF180_LDO_NGSPICE_ROOT"``, ...) so a mismatch message can name *which*
    probe produced the root it is talking about. ``version`` is the
    ``ngspice-<major>`` token that root's own ``bin/ngspice`` reports, or
    ``None`` when that can't be determined -- a root whose major is *known*
    to be below the floor constant ``NGSPICE_MIN_MAJOR`` is not an authority
    to point a user at (issue #247); an unknown major is not itself
    disqualifying (see ``ngspice_major_int``).
    """

    path: str
    source: str
    version: str | None = None

    @property
    def drifted(self) -> bool:
        """This root exists but provides a version below the floor."""
        return below_ngspice_floor(self.version)


def homebrew_prefix(formula: str) -> str | None:
    """``brew --prefix <formula>``'s output, or ``None`` if unavailable.

    Returns ``None`` -- not an exception -- whenever this can't be answered
    (no ``brew`` on ``PATH``, ``brew`` errors, the formula isn't installed via
    it, or the call hangs): a host without Homebrew is not itself a fault
    (``docs/environment-setup.md``'s Linux/apt fallback exists for exactly
    this), it just means provenance can't be verified against the Homebrew
    pin on that host.
    """
    brew = shutil.which("brew")
    if not brew:
        return None
    try:
        out = subprocess.run(
            [brew, "--prefix", formula],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    path = out.stdout.strip()
    return path or None


def _root_ngspice_version(root: str) -> str | None:
    """The ``ngspice-<major>`` a candidate toolchain root actually provides."""
    exe = Path(root) / "bin" / NGSPICE
    if not exe.exists():
        return None
    return ngspice_major_version(ngspice_version_at(exe))


def expected_ngspice_root() -> NgspiceRoot | None:
    """The toolchain root this host's ``ngspice`` is expected to resolve
    under, per ``docs/environment-setup.md``.

    Resolution order (mirrors ``pdk.py``'s override-before-discovery
    convention):

    1. ``GF180_LDO_NGSPICE_ROOT`` -- explicit override, and the documented
       supported mechanism for any host whose validated ngspice-46 install
       is not a Homebrew keg (a Linux/apt install, a from-source build, or a
       Homebrew host whose unversioned formula has since moved on). Also
       blots out the Homebrew probes below in a test/CI environment.
    2. ``brew --prefix ngspice@46`` -- a *versioned*, keg-only formula, whose
       prefix cannot drift when Homebrew's unversioned ``ngspice`` upgrades.
    3. ``brew --prefix ngspice`` -- the unversioned formula. Still probed (it
       is what a host provisioned before #247 has), but it is explicitly NOT
       a pin: the returned :class:`NgspiceRoot` carries the version that root
       actually provides so callers can refuse to treat a drifted root as the
       authority (see :func:`verify_ngspice_provenance`).
    4. ``None`` -- no override and no Homebrew on this host's ``PATH``;
       provenance is not enforced there yet (only the version banner + sha256
       fingerprint are reported by ``--check-env``).

    A Homebrew candidate whose prefix does not exist on disk is skipped:
    ``brew --prefix <formula>`` answers for a *known* formula whether or not
    it is installed.
    """
    override = os.environ.get(NGSPICE_ROOT_ENV)
    if override:
        return NgspiceRoot(override, NGSPICE_ROOT_ENV, _root_ngspice_version(override))
    for formula in (PINNED_HOMEBREW_FORMULA, DRIFTING_HOMEBREW_FORMULA):
        prefix = homebrew_prefix(formula)
        if prefix and Path(prefix).exists():
            return NgspiceRoot(
                prefix, f"brew --prefix {formula}", _root_ngspice_version(prefix)
            )
    return None


def _wrong_version_message(
    resolved_exe: str,
    resolved_real: Path,
    resolved_version: str,
    expected_root: NgspiceRoot,
) -> str:
    return (
        f"ngspice resolved on PATH ({resolved_exe} -> {resolved_real}) reports "
        f"{resolved_version}, but docs/environment-setup.md #1 requires "
        f"at least {NGSPICE_FLOOR_TOKEN} (DR-0043).\n"
        f"  Expected toolchain root ({expected_root.source}): "
        f"{expected_root.path} ({expected_root.version or 'version unknown'}).\n"
        f"  Fix: install ngspice at least {NGSPICE_FLOOR_TOKEN} and make it "
        "resolve first on PATH.\n"
        f"  If this host intentionally runs an already-validated "
        f"{NGSPICE_FLOOR_TOKEN}-or-newer install at some other prefix, set "
        f"{NGSPICE_ROOT_ENV}=<prefix> to bless it.\n"
        "  See docs/environment-setup.md #1 and its \"Keeping the ngspice pin "
        "from drifting\" section."
    )


def _drifted_root_message(
    resolved_exe: str,
    resolved_real: Path,
    resolved_version: str | None,
    expected_root: NgspiceRoot,
    expected_real: Path,
) -> str:
    suggested = resolved_real.parent.parent
    return (
        f"ngspice resolved on PATH ({resolved_exe} -> {resolved_real}) is not "
        f"under the expected toolchain root -- but it is the ROOT that has "
        "drifted off the pin here, not the binary.\n"
        f"  expected root   : {expected_root.source} -> {expected_root.path} "
        f"-> {expected_real} ({expected_root.version})\n"
        f"  resolved ngspice: {resolved_real} "
        f"({resolved_version or 'version unknown'})\n"
        f"  docs/environment-setup.md #1 requires at least "
        f"{NGSPICE_FLOOR_TOKEN} (DR-0043); the root above provides "
        f"{expected_root.version}, which is below that floor.\n"
        "  Do NOT 'fix' this by putting that root first on PATH.\n"
        "  Corrective action, either of:\n"
        f"    1. Install a non-drifting pinned root -- a versioned, keg-only "
        f"`{PINNED_HOMEBREW_FORMULA}` formula -- so this probe stops falling "
        f"back to `brew --prefix {DRIFTING_HOMEBREW_FORMULA}`; or\n"
        f"    2. Bless the {NGSPICE_FLOOR_TOKEN}-or-newer install this host already "
        "uses:\n"
        f"         export {NGSPICE_ROOT_ENV}={suggested}\n"
        "  See docs/environment-setup.md #1 -> \"Keeping the ngspice pin from "
        "drifting\"."
    )


def _shadowed_binary_message(
    resolved_exe: str,
    resolved_real: Path,
    resolved_version: str | None,
    expected_root: NgspiceRoot,
    expected_real: Path,
) -> str:
    return (
        f"ngspice resolved on PATH ({resolved_exe} -> {resolved_real}) is not "
        f"under the pinned toolchain root ({expected_root.source}: "
        f"{expected_root.path} -> {expected_real}).\n"
        f"  resolved ngspice: {resolved_version or 'version unknown'}; "
        f"pinned root: {expected_root.version or 'version unknown'}; "
        f"docs floor: at least {NGSPICE_FLOOR_TOKEN}.\n"
        "  This is the #182 failure mode: a different ngspice build is "
        "shadowing the documented one on PATH (two builds can print the same "
        "version banner and still differ byte-for-byte).\n"
        "  Fix: `which -a ngspice` to see every candidate, then either "
        "reorder PATH so the pinned install resolves first, or remove/rename "
        "the shadowing binary.\n"
        "  If this host intentionally uses a different, already-validated "
        f"toolchain root, set {NGSPICE_ROOT_ENV}=<root> to bless it.\n"
        "  See docs/environment-setup.md #1 for the pinned version."
    )


def verify_ngspice_provenance(
    resolved_exe: str,
    expected_root: NgspiceRoot,
    resolved_version: str | None = None,
) -> None:
    """Raise :class:`NgspiceIdentityMismatch` unless ``resolved_exe`` is the
    pinned toolchain: the pinned *version*, living under ``expected_root``.

    Two independent assertions, because #247 showed that checking only the
    second one can invert the diagnosis:

    1. **Version.** ``resolved_exe`` must report
       :data:`NGSPICE_MIN_MAJOR` or newer. Without this, a host whose Homebrew
       ``ngspice`` formula silently upgraded would pass the containment check
       (the binary really is under ``brew --prefix ngspice``) while producing
       evidence on an unvalidated major version.
    2. **Containment.** ``resolved_exe`` must live under ``expected_root``,
       so a second, byte-different build of the *same* version cannot shadow
       the documented install (the original #182/#184 purpose). Both paths go
       through ``Path.resolve()`` (following symlinks) so a Homebrew Cellar
       symlink and a self-built binary at another prefix cannot alias.

    When containment fails, which of the two sides is at fault decides the
    message: a root that does not itself provide the pinned version is the
    drifted party, and the message says so instead of naming that root as the
    thing to "fix" towards.

    ``resolved_version`` (the ``ngspice-<major>`` token) is probed from
    ``resolved_exe`` when not supplied.
    """
    resolved_real = Path(resolved_exe).resolve()
    expected_real = Path(expected_root.path).resolve()
    if resolved_version is None:
        resolved_version = ngspice_major_version(ngspice_version_at(resolved_exe))

    if below_ngspice_floor(resolved_version):
        raise NgspiceIdentityMismatch(
            _wrong_version_message(
                resolved_exe, resolved_real, resolved_version, expected_root
            )
        ) from None

    try:
        resolved_real.relative_to(expected_real)
    except ValueError:
        pass
    else:
        return

    if expected_root.drifted:
        raise NgspiceIdentityMismatch(
            _drifted_root_message(
                resolved_exe,
                resolved_real,
                resolved_version,
                expected_root,
                expected_real,
            )
        ) from None
    raise NgspiceIdentityMismatch(
        _shadowed_binary_message(
            resolved_exe, resolved_real, resolved_version, expected_root, expected_real
        )
    ) from None
