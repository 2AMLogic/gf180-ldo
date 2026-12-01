"""Turn a bench's ``tb.json`` into a :class:`harness.klt_batch.Job` (issue #467).

The standalone benches declare themselves in ``sim/<slug>/testbench/tb.json``
for the local harness (``runner.compose_deck``): ``analyses`` are raw
``.control`` lines, ``measure`` maps a name to an ngspice expression that the
local deck evaluates as ``let m_<name> = <expr>``, and ``checks`` holds the
graded bounds. ``klt sim`` owns the deck's single ``.control`` block, so a
wrapper that wants the same bench on the batch fleet has to restate all three
in the request's own vocabulary. This module does that once, so a per-bench
``klt_run.py`` is a few lines and the measurements and bounds stay in
``tb.json``:

* the first analysis line becomes ``request.analysis`` (``dc Vsup 2.2 1.75
  -0.005`` -> ``{"kind": "dc", "args": "Vsup 2.2 1.75 -0.005"}``);
* ``meas <type> <name> ...`` lines become ``measurements[].spice`` ``.meas``
  cards;
* every ``measure`` entry becomes a ``measurements[].expr``, with the local
  deck's spelling mapped onto what ``klt`` evaluates: ``m_<name>`` references
  to another measurement become the bare ``<name>`` (``klt`` writes ``let
  <name> = <expr>``, not ``let m_<name>``), and a plot-qualified vector
  (``op1.v(x)``, ``ac1.ph_ugbw``) loses its ``<kind>1.`` qualifier when the
  request's single analysis is that kind;
* the circuit body is the bench's stimulus fragment plus the harness-owned
  preamble ``compose_deck`` would have written (``design.ngspice`` params,
  ``wnflag``, manifest ``options``/``nodeset``, ``.param vdd_val``, the DUT
  ``.include``), minus the PDK ``.lib`` lines and ``.temp``, which ``klt``
  derives from the corner axes.

A bench that chains several analyses in ``.control`` (an ``op`` then an ``ac``)
cannot be one ``klt`` request, which runs one analysis per corner. :func:`states`
splits it into one request per analysis (and supply point) -- ``op1``, ``ac1``, ``ac2`` in the
order the deck runs them -- and assigns each ``measure`` entry to the state
whose plot it reads (``ac1.x`` and ``meas ac`` card results to ``ac1``; a vector
read with no qualifier to the LAST analysis, which is the plot ngspice leaves
current); :func:`jobs` is the multi-state counterpart of :func:`job`. The
single-analysis path (:func:`job`) is unchanged.

What it deliberately does not do: a ``measure`` entry that reads two different
plots, or qualifies a vector by a plot its state does not produce, raises
:class:`UnsupportedTb` naming the entry, rather than running something
different from the local deck.

Nothing here decides pass/fail beyond :func:`grade`, which applies the
manifest's own ``checks`` bounds.
"""

from __future__ import annotations

import fnmatch
import re
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path

import check_append_only
from . import klt_batch as kb
from . import report
from . import testbench as tbmod

#: The nine-process axis the standalone PVT benches record over (the seven
#: LDO processes plus the two bipolar corners, which are no-ops for a design
#: with no BJT -- kept so a grid is point-for-point comparable to the
#: ``run_corners.py`` records).
FULL_PROCESS = kb.LDO_PROCESS + ("bjt_ff", "bjt_ss")

#: ngspice prints this many digits for a ``print``ed scalar / ``.meas`` value,
#: matching ``set numdgt=10`` in the local deck.
DIGITS = 10

#: Requests a multi-state bench keeps in flight on the fleet at once.
MAX_IN_FLIGHT = 6

#: ``main`` could not store this run's evidence; nothing was committed. Same
#: code ``sim/run_corners.py`` exits with (``cli.EXIT_NOT_STORED``).
EXIT_NOT_STORED = 10


def stage_experiment_dir(repo: Path, slug: str) -> Path:
    """The git-ignored staging tree a batch run writes into (DR-0044, #594).

    ``sim/.work/.stage/<slug>/sim/<slug>/`` -- the same layout
    ``sim/harness/cli.py`` stages into, repeating the repo-relative path under
    the stage root so a staged file's path below it *is* its manifest ``name``.
    A run under ``sim/.work/`` is ignored by git, so an unminted run leaves
    nothing in the tree: it becomes evidence only when ``harness.klt_record``
    stores it.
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
    for path in (stage_exp / report.SNAPSHOT_DIR / f"{record_id}.spice", *extra_scratch):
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

_ANALYSIS_KINDS = ("op", "dc", "ac", "tran", "noise", "tf", "sens", "pz", "disto")
_M_REF = re.compile(r"\bm_([A-Za-z0-9_]+)")
_PLOT_REF = re.compile(r"\b(op|dc|ac|tran|noise|tf|sens|pz|disto)(\d+)\.", re.IGNORECASE)


_IDENT = re.compile(r"(?<![\w.])[A-Za-z_]\w*(?!\w*\()")
_VECTOR_READ = re.compile(r"\b[vi]\(", re.IGNORECASE)
#: a plot-qualified read, ``ac1.ph_ugbw`` or ``op1.v(x1.tail)``
_QUALIFIED = re.compile(r"\b(?:op|dc|ac|tran|noise|tf|sens|pz|disto)\d+\.\w+(?:\([^()]*\))?", re.IGNORECASE)


class UnsupportedTb(ValueError):
    """The manifest asks for something the single-analysis request cannot say."""


def split_analyses(analyses) -> tuple[dict, list[dict]]:
    """``tb.analyses`` -> (``request.analysis``, [``.meas`` measurement specs])."""
    analysis: dict | None = None
    cards: list[dict] = []
    for line in (a.strip() for a in analyses):
        if not line:
            continue
        head, _, rest = line.partition(" ")
        word = head.lower()
        if word in ("meas", "measure"):
            fields = rest.split()
            if len(fields) < 2:
                raise UnsupportedTb(f"malformed meas line: {line!r}")
            cards.append({"name": fields[1], "spice": f".meas {rest.strip()}"})
        elif word in _ANALYSIS_KINDS:
            if analysis is not None:
                raise UnsupportedTb(
                    f"second analysis line {line!r} after {analysis['kind']!r}: this adapter "
                    "maps a bench with ONE analysis; a chained op/ac bench needs "
                    "request.analysis_steps"
                )
            analysis = {"kind": word, "args": rest.strip()}
        else:
            raise UnsupportedTb(f"unsupported analysis line {line!r}")
    if analysis is None:
        raise UnsupportedTb("no analysis line in 'analyses'")
    return analysis, cards


def map_expr(expr: str, kind: str, measure_names, n: int = 1) -> str:
    """The local ``let m_<name> = <expr>`` spelling -> what ``klt`` evaluates.

    ``<kind><n>.`` is the request's own plot (``n`` is the 1-based index of
    that analysis kind in the deck) and is dropped; any other plot qualifier
    is refused.
    """
    names = set(measure_names)

    def m_ref(m: re.Match) -> str:
        return m.group(1) if m.group(1) in names else m.group(0)

    def plot_ref(m: re.Match) -> str:
        if m.group(1).lower() == kind and int(m.group(2)) == n:
            return ""
        raise UnsupportedTb(
            f"expression {expr!r} reads plot {m.group(0)!r}, which the {kind}{n} "
            "request does not produce"
        )

    return _PLOT_REF.sub(plot_ref, _M_REF.sub(m_ref, expr))


def param_expr(expr: str) -> str:
    """``expr`` spelled for a ``.meas ... param='<expr>'`` card.

    A ``.meas`` param is evaluated by ngspice's parameter parser, which has no
    ``db()``: the card errors out and reports no value. ``db(x)`` becomes
    ``(20*log10(abs(x)))``, which is what the control-language ``db`` computes.
    """
    for m in reversed(list(re.finditer(r"\bdb\(", expr))):
        depth, i = 1, m.end()
        while i < len(expr) and depth:
            depth += {"(": 1, ")": -1}.get(expr[i], 0)
            i += 1
        if depth:
            raise UnsupportedTb(f"unbalanced parentheses in {expr!r}")
        expr = f"{expr[:m.start()]}(20*log10(abs({expr[m.end():i - 1]}))){expr[i:]}"
    return expr


def measurement_specs(tb: tbmod.Testbench, cards: list[dict], names, kind: str, n: int = 1) -> list[dict]:
    """``cards`` followed by the ``measure`` entries ``names``, in order, as
    ``request.measurements`` specs.

    A ``meas`` card's result is a scalar ngspice prints, not a vector a later
    ``let`` can read, so a ``measure`` entry built from card results (``(vin_knee_v
    - 1.764)*1e3``) is emitted as a ``.meas <kind> <name> param='<expr>'`` card,
    which does see them. An entry that mixes card results with vector reads
    (``v(...)``/``i(...)``) has no single-request spelling and is refused, and so
    is an entry that reuses the name of one of ``cards`` for anything but that
    card itself (``a0_db: ac1.a0_db`` is the card, emitted once).
    """
    scalars = {c["name"] for c in cards}
    specs = list(cards)
    for name in names:
        expr = tb.measure[name]
        mapped = map_expr(expr, kind, tb.measure, n)
        if name in scalars:
            # map_expr checked the plot. Only that qualifier can precede a card alias.
            plot = _PLOT_REF.match(expr)
            if expr == name or (plot and expr[plot.end():] == name):
                continue
            raise UnsupportedTb(f"measure {name!r} reuses the name of a .meas card in {kind}{n}")
        if scalars & set(_IDENT.findall(mapped)):
            if _VECTOR_READ.search(mapped):
                raise UnsupportedTb(
                    f"measure {name!r} = {expr!r} mixes .meas results with vector reads"
                )
            specs.append({"name": name, "spice": f".meas {kind} {name} param='{param_expr(mapped)}'"})
            scalars.add(name)
        else:
            specs.append({"name": name, "expr": mapped})
    return specs


def measurements(tb: tbmod.Testbench) -> tuple[dict, list[dict]]:
    """(``request.analysis``, ``request.measurements``) for ``tb``: the bench's
    one analysis, its ``meas`` cards and ``measure`` entries emitted by
    :func:`measurement_specs` (the rules :func:`states` applies to each of a
    chained bench's states), with ``limits`` / ``spec_row`` declared on the
    bench's spec rows (:func:`with_spec_rows`).
    """
    analysis, cards = split_analyses(tb.analyses)
    return analysis, with_spec_rows(tb, measurement_specs(tb, cards, list(tb.measure), analysis["kind"]))


def with_spec_rows(tb: tbmod.Testbench, specs: list[dict]) -> list[dict]:
    """Declare ``limits`` (the bench's ``checks`` bound) and ``spec_row`` on the
    measurements ``tb.spec_rows`` names; every other measurement is untouched."""
    out = []
    for spec in specs:
        row = tb.spec_rows.get(spec["name"])
        if row:
            lim = {k: v for k, v in tb.checks[spec["name"]].items() if k in ("min", "max")}
            spec = {**spec, "limits": lim, "spec_row": row}
        out.append(spec)
    return out


@dataclass
class State:
    """One analysis of a chained ``.control`` block, as its own ``klt sim`` request."""

    kind: str
    n: int                     # 1-based index among analyses of this kind: ac2 is the 2nd ``ac``
    analysis: dict
    cards: list = field(default_factory=list)
    specs: list = field(default_factory=list)
    names: list = field(default_factory=list)   # ``measure`` entries this state computes

    @property
    def name(self) -> str:
        return f"{self.kind}{self.n}"


def _split_states(analyses) -> tuple[list[State], list[str]]:
    """``tb.analyses`` -> ([State], ngspice ``set`` lines) in deck order."""
    out: list[State] = []
    counts: dict[str, int] = {}
    init: list[str] = []
    for line in (a.strip() for a in analyses):
        if not line:
            continue
        head, _, rest = line.partition(" ")
        word = head.lower()
        if word == "set":
            init.append(line)
        elif word in _ANALYSIS_KINDS:
            counts[word] = counts.get(word, 0) + 1
            out.append(State(word, counts[word], {"kind": word, "args": rest.strip()}))
        elif word in ("meas", "measure"):
            fields = rest.split()
            if len(fields) < 2:
                raise UnsupportedTb(f"malformed meas line: {line!r}")
            owner = [s for s in out if s.kind == fields[0].lower()]
            if not owner:
                raise UnsupportedTb(f"meas line {line!r} precedes any {fields[0]!r} analysis")
            owner[-1].cards.append({"name": fields[1], "spice": f".meas {rest.strip()}"})
        else:
            raise UnsupportedTb(f"unsupported analysis line {line!r}")
    if not out:
        raise UnsupportedTb("no analysis line in 'analyses'")
    return out, init


def states(tb: tbmod.Testbench) -> tuple[list[State], list[str]]:
    """Split ``tb`` into one :class:`State` per analysis, with measurements assigned.

    A ``measure`` entry belongs to the state whose plot it reads: ``<kind><n>.``
    qualifiers and ``meas`` card results name it explicitly; a vector read with
    no qualifier is the deck's current plot, i.e. the LAST analysis; an entry
    built only from other ``measure`` entries follows them. Reading two states
    in one entry has no single-request spelling and is refused. A state left
    with nothing to measure (a trailing ``ac lin 1 1k 1k`` whose only job in
    the local deck was to set the current plot) is dropped.

    Returns (non-empty states, ``set`` lines for ``options.ngspice_init``).
    """
    sts, init = _split_states(tb.analyses)
    card_state = {c["name"]: s for s in sts for c in s.cards}
    by_plot = {(s.kind, s.n): s for s in sts}
    owner: dict[str, State] = {}

    def resolve(name: str, seen=()) -> State:
        if name in owner:
            return owner[name]
        if name in seen:
            raise UnsupportedTb(f"measure {name!r} depends on itself")
        expr = tb.measure[name]
        found: set[int] = set()
        for kind, n in _PLOT_REF.findall(expr):
            s = by_plot.get((kind.lower(), int(n)))
            if s is None:
                raise UnsupportedTb(f"measure {name!r} = {expr!r} reads plot {kind}{n}, which the deck never runs")
            found.add(sts.index(s))
        found |= {sts.index(card_state[i]) for i in _IDENT.findall(expr) if i in card_state}
        found |= {sts.index(resolve(m, seen + (name,))) for m in _M_REF.findall(expr) if m in tb.measure}
        if _VECTOR_READ.search(_QUALIFIED.sub("", expr)):
            found.add(len(sts) - 1)
        if len(found) > 1:
            raise UnsupportedTb(
                f"measure {name!r} = {expr!r} reads {sorted(sts[i].name for i in found)}: a "
                "klt request has one analysis, so an entry must read one"
            )
        owner[name] = sts[found.pop()] if found else sts[-1]
        return owner[name]

    for name in tb.measure:
        resolve(name).names.append(name)
    for s in sts:
        s.specs = measurement_specs(tb, s.cards, s.names, s.kind, s.n)
    return [s for s in sts if s.names], init


def body(tb: tbmod.Testbench, vdd: float | None = None) -> str:
    """Circuit body: the harness-owned preamble, the DUT include, the stimulus.

    ``vdd`` sets ``vdd_val`` for a request that does not sweep the supply.
    """
    lines = [
        f"* {tb.name} -- klt sim circuit body, GENERATED by sim/harness/tb_adapter.py",
        f".param vdd_nom={tb.nominal_supply_v!r}",
        f".param vdd_val={(tb.nominal_supply_v if vdd is None else vdd)!r}",
    ]
    lines += [f".param {k}={v}" for k, v in tb.params.items()]
    lines += [kb.DESIGN_PARAMS, kb.WNFLAG]
    lines += [f".options {o}" for o in tb.options]
    if tb.nodeset:
        lines.append(".nodeset " + " ".join(f"v({n})={v}" for n, v in tb.nodeset.items()))
    lines += ['.include "dut.spice"', "", tb.fragment_text()]
    return "\n".join(lines)


def job(tb: tbmod.Testbench, name: str, dut: Path, only: str | None = None,
        process=FULL_PROCESS, supply_key: str = "vsup", body_override: str | None = None,
        extra_measurements: list[dict] | None = None) -> kb.Job:
    """The :class:`klt_batch.Job` that runs ``tb`` on ``dut`` over its PVT grid.

    ``body_override`` replaces the generated circuit body (a bench whose deck
    differs from ``tb.netlist``, e.g. one with extra metering sources);
    ``extra_measurements`` are appended to ``measurements(tb)``. ``None`` for
    both leaves the request unchanged.
    """
    from .corners import supply_points

    analysis, specs = measurements(tb)
    specs = [*specs, *(extra_measurements or [])]
    axes = {
        "process": tuple(process),
        "temps": tuple(tb.temperatures_c),
        "supplies": tuple(supply_points(tb.nominal_supply_v, tb.supply_tolerance)),
        **kb.only_axes(only),
    }
    return kb.Job(name=name, body=body(tb) if body_override is None else body_override, dut_netlist=dut,
                  analysis=analysis, measurements=specs, supply_key=supply_key, stage_model_inputs=True,
                  ngspice_init=(f"set numdgt={DIGITS}", f"set measureprec={DIGITS}"), **axes)


#: A voltage source whose PWL/PULSE levels are ``{vdd_val...}`` expressions: ``klt``'s
#: ``corners.supply_v`` cannot ``alter`` a waveform source, and
#: ``corners.supply_waveforms`` refuses expression levels.
_SUPPLY_WAVEFORM = re.compile(r"\b(?:pwl|pulse)\s*\([^)]*\{\s*vdd_val", re.IGNORECASE)


def supply_in_waveform(tb: tbmod.Testbench) -> bool:
    return bool(_SUPPLY_WAVEFORM.search(tb.fragment_text()))


def supply_jobs(tb: tbmod.Testbench, tag: str, dut: Path, only: str | None = None,
                process=FULL_PROCESS) -> dict[float, kb.Job]:
    """{supply: Job} for a single-analysis bench whose supply is a ``{vdd_val}`` waveform.

    One request per supply point over the process x temperature grid, with
    ``vdd_val`` written into the body (``Job.supply_in_body``) instead of swept.
    """
    from .corners import supply_points

    analysis, specs = measurements(tb)
    axes = {"process": tuple(process), "temps": tuple(tb.temperatures_c),
            **{k: v for k, v in kb.only_axes(only).items() if k != "supplies"}}
    supplies = kb.only_axes(only).get("supplies") or supply_points(tb.nominal_supply_v, tb.supply_tolerance)
    return {v: kb.Job(name=f"{tb.name}-{v:.2f}v-{tag}", body=body(tb, v), dut_netlist=dut,
                      analysis=analysis, measurements=specs, supply_key="vdd_val", supplies=(v,),
                      supply_in_body=True, stage_model_inputs=True,
                      ngspice_init=(f"set numdgt={DIGITS}", f"set measureprec={DIGITS}"), **axes)
            for v in supplies}


def jobs(tb: tbmod.Testbench, tag: str, dut: Path,
         only: str | None = None) -> dict[tuple[str, float], kb.Job]:
    """{(state name, supply): Job} for a bench whose ``.control`` chains several analyses.

    One request per :func:`states` entry and supply point over the bench's own
    process x temperature grid (``tb.corners`` -> process axis). These fragments
    take their supplies, and expressions of them (``{vdd_val-0.4-vcm}``), from
    the ``.param vdd_val``; the batch fleet's worker does not honor a swept
    ``corners.params`` axis (``params_unsupported_worker``), so each supply point
    is its own request with ``vdd_val`` written into the body.
    """
    from .corners import resolve_corners, supply_points

    sts, init = states(tb)
    supplies = kb.only_axes(only).get("supplies") or supply_points(tb.nominal_supply_v, tb.supply_tolerance)
    axes = {
        "process": tuple(c.name for c in resolve_corners(tb.corners)),
        "temps": tuple(tb.temperatures_c),
        **{k: v for k, v in kb.only_axes(only).items() if k != "supplies"},
    }
    return {(s.name, v): kb.Job(name=f"{s.name}-{v:.2f}v-{tag}", body=body(tb, v), dut_netlist=dut,
                                analysis=s.analysis, measurements=with_spec_rows(tb, s.specs), supply_key="vdd_val",
                                supplies=(v,), supply_in_body=True, stage_model_inputs=True,
                                ngspice_init=(*init, f"set numdgt={DIGITS}", f"set measureprec={DIGITS}"),
                                **axes)
            for s in sts for v in supplies}


def grade(tb: tbmod.Testbench, values: dict) -> bool:
    """Every ``checks`` bound holds; a missing value fails.

    The scalar rule itself is the record evaluator's
    :func:`harness.report.scalar_bound_failure` (issue #798): a value a minted
    record would reject -- NaN, an infinity, an out-of-bound number, or a
    missing key -- never passes the staged summary's pass column either.
    """
    return all(report.scalar_bound_failure(values.get(key), lim) is None
               for key, lim in tb.checks.items())


def refuse_unstorable_run(repo: Path, only: str | None, preflight=None) -> int | None:
    """Fail closed before any fleet time is spent unless the run is storable.

    Issue #511 / DR-0044, in one place for :func:`main` and the drivers that
    import this adapter: an evidence run must be storable before any fleet
    time is spent. No broker, no ``klt artifact`` verb, or a broker that is
    unreachable or refuses: refuse now. There is no commit-the-bytes
    fallback. An ``--only`` debug point is not evidence and needs no store --
    the probe is skipped. ``preflight`` is the store probe, injected by the
    routing tests.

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


def main(testbench_dir: Path, doc: str, argv=None, *, body_override: str | None = None,
         extra_measurements: list[dict] | None = None, preflight=None, **job_opts) -> int:
    """The whole ``klt_run.py`` for a bench: grid -> fleet -> staging tree.

    The run lands in :func:`stage_corner_dir`, under git-ignored
    ``sim/.work/``, not in ``sim/<slug>/corners/``. It becomes evidence only
    when ``python3 -m harness.klt_record <slug> --record-id <id>`` stores its
    bytes and mints the record (DR-0044, issue #594); a run that is never
    minted leaves nothing in git.

    Fail closed: unless this is an ``--only`` debug point, the evidence store
    is probed before any fleet time is spent, and an unstorable run exits
    :data:`EXIT_NOT_STORED` having written nothing
    (:func:`refuse_unstorable_run`).

    ``body_override`` / ``extra_measurements`` are :func:`job`'s; only a
    single-analysis bench with a swept supply supports them.
    ``job_opts`` are :class:`klt_batch.Job` fields every request of the bench
    sets (``timeout_s``, ``batch``). ``preflight`` is the store probe, injected
    by the tests.
    """
    import argparse

    from . import pdk
    from .klt_ab import add_ab_args, parse_params, run_ab, write_summary_csv

    repo = Path(__file__).resolve().parents[2]
    tb = tbmod.load(testbench_dir)
    chained = len(_split_states(tb.analyses)[0]) > 1
    ap = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_ab_args(ap, repo)
    ap.add_argument("--param", action="append", default=[], metavar="NAME=VALUE",
                    help="override a tb.json `params` entry for this run (repeatable), e.g. --param esr_val=0.2")
    # A bench with no `dut_netlist` of its own (an amplifier cell bench) runs its
    # first design include; `--dut` re-points it.
    if len(tb.design_netlists) > 1:
        raise UnsupportedTb(f"{tb.name}: several design netlists; the request body includes one DUT")
    default_dut = tb.design_netlists[0] if tb.design_netlists else repo / "design/netlist/ldo_core.spice"
    dut_rel = tb.dut_netlist_rel or str(default_dut.relative_to(repo))
    ap.set_defaults(dut=str(default_dut))
    args = ap.parse_args(argv)
    overrides = parse_params(args.param)
    unknown = sorted(set(overrides) - set(tb.params))
    if unknown:
        raise SystemExit(f"--param {', '.join(unknown)}: not in {tb.name}'s tb.json params {sorted(tb.params)}")
    tb = replace(tb, params={**tb.params, **overrides})
    dest, refused = begin_run(repo, tb.experiment, args.record_id, args.only, preflight)
    if refused is not None:
        return refused
    hooks = {"body_override": body_override, "extra_measurements": extra_measurements}
    if (body_override is not None or extra_measurements) and (chained or supply_in_waveform(tb)):
        raise UnsupportedTb(f"{tb.name}: body_override/extra_measurements need a single-analysis bench with a swept supply")
    # Resolved last, immediately before the first request: every refusal above
    # is cheap and PDK-free, so the fail-closed gates hold on a host with no
    # PDK install (the lane CI calls "no PDK required"). Only the fleet request
    # needs it. pdk.pin_klt_pdk_root() pins klt's own PDK search to the
    # harness-resolved, pin-checked tree; see its docstring for why that is an
    # assignment rather than a setdefault.
    pdk.pin_klt_pdk_root()
    if not chained and supply_in_waveform(tb):
        results = _run_supplies(tb, args, dest, repo, dut_rel, job_opts)
    elif not chained:
        results = run_ab(lambda n, d: replace(job(tb, n, d, args.only, **hooks), **job_opts), Path(args.dut), args.baseline_ref,
                         dest, repo, backend=args.backend)
    else:
        results = _run_states(tb, args, dest, repo, dut_rel, job_opts)
    rows = []
    for tag, vals in results.items():
        for cid, v in sorted(vals.items()):
            rows.append({"dut": tag, "corner": cid, **{k: v[k] for k in v if not k.startswith("_")},
                         "status": v.get("_status"), "diagnostics": v.get("_diagnostics"),
                         "pass": grade(tb, v)})
    write_summary_csv(rows, dest / "summary.csv")
    print(f"staged  : {dest} (not evidence yet)")
    print(f"mint it : PYTHONPATH=sim python3 -m harness.klt_record {tb.experiment} "
          f"--record-id {args.record_id}")
    return 0


def _run_supplies(tb, args, dest: Path, repo: Path, dut_rel: str, job_opts: dict) -> dict[str, dict]:
    """Run each supply point of a ``{vdd_val}``-waveform bench as its own request.

    Raw reports and logs land in ``dest/klt-<vin>v/<new|baseline>/``. Off-host up
    to ``MAX_IN_FLIGHT`` requests are in flight at once; a single-point or local
    run goes one at a time, never a local fan-out.
    """
    from concurrent.futures import ThreadPoolExecutor

    from .klt_ab import run_ab

    supplies = list(supply_jobs(tb, "probe", Path(args.dut), args.only))

    def go(vin):
        return run_ab(lambda n, d: replace(supply_jobs(tb, n, d, args.only)[vin], **job_opts), Path(args.dut),
                      args.baseline_ref, dest / f"klt-{vin:.2f}v", repo,
                      backend=args.backend, dut_rel=dut_rel)

    workers = 1 if (args.only or args.backend == "local") else min(len(supplies), MAX_IN_FLIGHT)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        per_supply = list(pool.map(go, supplies))
    merged: dict[str, dict] = {}
    for by_tag in per_supply:
        for tag, vals in by_tag.items():
            merged.setdefault(tag, {}).update(vals)
    return merged


def _run_states(tb, args, dest: Path, repo: Path, dut_rel: str, job_opts: dict) -> dict[str, dict]:
    """Run each analysis state and supply point as its own request; merge per corner.

    Raw reports and logs land in ``dest/klt-<state>-<vin>v/<new|baseline>/``.
    Off-host up to ``MAX_IN_FLIGHT`` requests are in flight at once; a
    single-point or local run goes one at a time, never a local fan-out.
    """
    from concurrent.futures import ThreadPoolExecutor

    from .klt_ab import run_ab

    names = list(jobs(tb, "probe", Path(args.dut), args.only))

    def go(key):
        state, vin = key
        return state, run_ab(lambda n, d: replace(jobs(tb, n, d, args.only)[key], **job_opts), Path(args.dut),
                             args.baseline_ref, dest / f"klt-{state}-{vin:.2f}v", repo,
                             backend=args.backend, dut_rel=dut_rel)

    workers = 1 if (args.only or args.backend == "local") else min(len(names), MAX_IN_FLIGHT)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        per_state = list(pool.map(go, names))
    merged: dict[str, dict] = {}
    for state, by_tag in per_state:
        for tag, vals in by_tag.items():
            for cid, v in vals.items():
                m = merged.setdefault(tag, {}).setdefault(cid, {"_status": "pass", "_diagnostics": ""})
                m.update({k: x for k, x in v.items() if not k.startswith("_")})
                if v.get("_status") != "pass":
                    m["_status"] = f"{state}:{v.get('_status')}"
                if v.get("_diagnostics"):
                    m["_diagnostics"] = ";".join(filter(None, [m["_diagnostics"], f"{state}:{v['_diagnostics']}"]))
    return merged
