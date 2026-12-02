"""Cell specifications and the registry for the layout driver's ``--cell`` option."""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Callable

from drclvs_common import LAYOUT_DIR, REPO_ROOT
from erc_stage import ErcSpec
from lvs_controls import MOS_CONTROLS, PASSIVE_CONTROLS, Control
from lvs_form import MIMCAP_CURATED_OPTION

_SIM_DIR = str(REPO_ROOT / "sim")
if _SIM_DIR not in sys.path:
    sys.path.insert(0, _SIM_DIR)
from harness.loader import load_script  # noqa: E402

__all__ = [
    "TESTCELL_DIR",
    "PASSIVES_DIR",
    "PASS_ARRAY_DIR",
    "DIVIDER_DIR",
    "SIM_NETLIST_DIR",
    "LVS_ROUTES",
    "CellSpec",
    "TESTCELL_SPEC",
    "PASSIVES_SPEC",
    "PASS_ARRAY_SPEC",
    "DIVIDER_SPEC",
    "CELLS",
]

TESTCELL_DIR = LAYOUT_DIR / "testcell"
PASSIVES_DIR = LAYOUT_DIR / "passives"
PASS_ARRAY_DIR = LAYOUT_DIR / "pass_array"
DIVIDER_DIR = LAYOUT_DIR / "divider"

# design/netlist/ holds the *simulation* netlists design/netlist.py generates
# and every sim/ testbench sources. Stage 2 writes `netlist_dir/<cell>.spice`
# unconditionally, so a CellSpec pointing netlist_dir there would silently
# overwrite one of them with the LVS-form export -- a corruption nothing
# re-checks until a sim run breaks. CellSpec.__post_init__ refuses it.
SIM_NETLIST_DIR = REPO_ROOT / "design" / "netlist"


#: The two routes stage 5 (and the negative controls) can take (issue #784):
#: "klt" drives the curated gf180mcu deck through `klt lvs` (engine
#: "klayout", JSON report, committed under layout/lvs/reports/); "pdk-deck"
#: keeps the raw `klayout -b -r` invocation of the PDK's own gf180mcu.lvs
#: runset. A cell stays on the raw route only for a named klt gap (see
#: CellSpec.lvs_route).
LVS_ROUTES = ("klt", "pdk-deck")


@dataclasses.dataclass(frozen=True)
class CellSpec:
    """Everything the stages need to know about one layout cell.

    A real block's layout registers one of these in ``CELLS`` instead of
    editing the stage functions -- the stages themselves are generic.
    """

    key: str
    # Base name used for generated file names (<cell>.gds, <cell>.spice, ...)
    # and, by convention, the schematic's own .subckt name.
    cell: str
    # The layout top cell name gen_gds emits -- the DRC/LVS decks' `topcell`
    # switch. Not necessarily equal to `cell` (see testcell: DRCLVS_TESTCELL).
    top_cell: str
    # klayout -b -r script that builds the GDS (see layout/testcell/gen_gds.py
    # for the expected -rd out=/-rd pdk= contract).
    gen_gds: Path
    # The .sch xschem netlists in LVS form for the LVS reference netlist.
    schematic: Path
    # Where the committed LVS reference netlist (<cell>.spice) lives. Stage 2
    # WRITES `netlist_dir/<cell>.spice` (unless --check), so this must be a
    # directory owned by the layout flow -- by convention layout/<block>/netlist/,
    # mirroring layout/testcell/netlist/. It must NOT be design/netlist/, which
    # holds the simulation netlists design/netlist.py generates; __post_init__
    # enforces that, see SIM_NETLIST_DIR.
    netlist_dir: Path
    # Directories joined into XSCHEM_USER_LIBRARY_PATH so the schematic's own
    # symbol references resolve (e.g. design/ for a cell that instantiates
    # design/error_amp.sym and friends).
    xschem_library_paths: tuple[Path, ...]
    # The two (or more) LVS negative controls run against this
    # cell. See REQUIRED_CONTROL_TAGS: a cell must register a topology
    # control and a parameter control, and every one of them must actually
    # apply to this cell's netlist (check_controls_apply, called before any
    # LVS run, turns "this control does nothing here" into a hard error).
    controls: tuple[Control, ...]
    # The schematic's bulk/substrate port NAME. Not an LVS deck switch: the
    # pinned deck dereferences no lvs_sub global (see lvs_switches, issue
    # #691) and names the substrate itself instead --
    # rule_decks/substrate_connections.lvs hardcodes
    # `connect_global(..., 'SUB')`. This field is only the port name the
    # schematic netlist carries; whether the deck should ever take the
    # substrate net from the run is a separate decision, deliberately not
    # made here.
    substrate_net: str = "VSS"
    # The LVS deck's `poly_res` switch: which high-sheet ppolyf_u_* flavour
    # the deck extracts. A `case POLY_RES` in rule_decks/res_extraction.lvs
    # means exactly one of 1k/2k/3k is recognised per run, so a cell built
    # from ppolyf_u_3k units is unextractable -- and mismatches -- under the
    # default. Not a free choice: it is which flavour the cell is drawn in.
    poly_res: str = "1k"
    # Whether the LVS deck may collapse series/parallel device chains before
    # comparing. Despite the name, this is not an extracted-side-only choice:
    # the pinned runset has ONE switch for it -- $simplify -- and it gates
    # BOTH sides, `netlist.simplify` and `schematic.simplify`
    # (gf180mcu.lvs:427-428), so a True here lets chains fold on the
    # schematic side too. Harmless for a cell whose devices cannot be
    # combined; for a unit-resistor string it erases the very structure the
    # layout exists to prove, so such a cell sets this False. run_lvs()
    # maps this onto $simplify -- there is no extracted-only switch to set.
    simplify_extracted: bool = True
    # One-line human description, quoted verbatim in --record's run record.
    description: str = ""
    # What a passing run of THIS cell does not establish, quoted verbatim in
    # --record's run record. Left empty for a real block, where the generic
    # "certifies exactly this cell, nothing more" note is the right one; a
    # flow vehicle sets it so no record can be read as a claim about the LDO.
    scope_note: str = ""
    # Extra markdown sections --record appends to the run record: whatever
    # this cell's own verification claim needs stated alongside the verdicts
    # (for a matched array, the as-drawn matching against floorplan.md's
    # numeric target). A zero-argument callable, invoked only when --record
    # writes this cell's record -- NOT evaluated at CellSpec-construction
    # time, which kept every cell's import paying for the divider's sources
    # (issue #649). None for a cell with no note; see
    # layout/divider/record_note.py for the one registered example.
    record_notes: Callable[[], str] | None = None
    # Where this cell's GDS is COMMITTED (issue #784), or None for a
    # scratch-only cell (the flow vehicles that are not design blocks). A
    # committed GDS is the input artifact every committed klt report pins by
    # content hash, so a run against it never silently regenerates it:
    # stage 1 builds a fresh copy in the scratch run directory, compares it
    # against the committed file ignoring GDS timestamp records
    # (gds_equal_modulo_timestamps), runs every stage against the COMMITTED
    # bytes, and raises on a geometry difference -- re-minting the committed
    # GDS (and the reports pinning it) is a deliberate act, not a side
    # effect of running the flow.
    gds_path: Path | None = None
    # Which LVS route stage 5 (and the negative controls) take for this cell:
    # "klt" runs `klt lvs` on the curated gf180mcu deck; "pdk-deck" keeps the
    # raw `klayout -b -r` invocation of the PDK's own gf180mcu.lvs runset.
    # A cell stays on the raw route only for a named klt gap.
    lvs_route: str = "klt"
    # Per-device-class parameters the `klt lvs` compare is scoped to for
    # this cell (request ``options.compare_parameters``). KLayout declares a
    # resistor class's L/W/A/P *secondary*, so by default NONE of them take
    # part in the compare -- the geometry negative controls would MATCH, and
    # a control that matches is a failed run. Naming ["L", "W"] for the
    # cell's resistor class puts the drawn geometry back into the compare
    # (disclosed by klt as a device.parameter_excluded warning per
    # narrowed-away sibling, e.g. R). Empty for a cell with no passives.
    lvs_compare_parameters: dict[str, tuple[str, ...]] = dataclasses.field(
        default_factory=dict
    )
    # Whether the `klt lvs` compare may fold parallel device chains on BOTH
    # sides (request ``options.combine_devices``, klt default false) for this
    # cell. pass_array needs it: its reference expresses the 40-unit array as
    # one ``nf=40`` MOS card (the schematic's own lvs_format rendering), and
    # the plain-M-card side of klt's subckt-call conversion does not expand
    # ``nf`` the way its X-card conversion does -- so the 40 drawn unit
    # devices must fold to meet the one reference card, with the negative
    # controls still proving the folded compare is live (the width control
    # still mismatches: the folded layout side holds the drawn total). A unit
    # string cell (divider) keeps this False: folding its series chain would
    # erase exactly the structure the layout exists to prove (the same
    # reason simplify_extracted is False there).
    lvs_combine_devices: bool = False
    # Request ``layout.join_same_named_nets``: KLayout's implicit join of
    # same-named label shapes before extraction -- the `klt lvs` counterpart
    # of the PDK runset's ``connect_implicit('*')`` (2AMLogic/klayout-tools#7030).
    # Needed by a cell whose reference expects disconnected same-named shapes
    # (passives' two S straps / two G labels) to land on one net. The report
    # discloses the join; it stays False wherever the layout is strapped.
    lvs_join_same_named_nets: bool = False
    # The `klt erc` supply-spec contract (issue #785), or None for a cell
    # with no committed supply spec (the flow vehicles). Registers the
    # cell's declared ties, its disclosed expected findings, and the ERC
    # negative control's mutation. When set, the flow gains two stages:
    # the intact supply run (spec emitted from the committed GDS, report
    # committed under layout/erc/reports/<key>/) and, after the LVS
    # controls, the tie-severing negative control. T1 item 11 stays
    # `unmet` on these sub-cell runs -- they are the groundwork #524's
    # ldo_core run reuses, not the item's evidence (signoff/README.md).
    erc: ErcSpec | None = None

    def __post_init__(self) -> None:
        if self.lvs_route not in LVS_ROUTES:
            raise ValueError(
                f"CellSpec({self.key!r}).lvs_route is {self.lvs_route!r}; "
                f"expected one of {sorted(LVS_ROUTES)}"
            )
        # Structural guard, not a convention: a CellSpec that would clobber a
        # simulation netlist cannot be constructed at all, so the mistake is
        # an import-time crash with a name attached rather than a silently
        # corrupted design/netlist/<cell>.spice discovered days later by a
        # failing sim run. Checked on the resolved path so `../design/netlist`
        # and a symlink to it are caught too.
        target = self.netlist_dir.resolve()
        forbidden = SIM_NETLIST_DIR.resolve()
        if target == forbidden or forbidden in target.parents:
            raise ValueError(
                f"CellSpec({self.key!r}).netlist_dir points inside "
                f"{forbidden}, which holds the SIMULATION netlists "
                "design/netlist.py generates and every sim/ testbench "
                "sources. layout/drclvs.py stage 2 writes "
                f"{self.netlist_dir}/{self.cell}.spice unconditionally, so "
                "this would overwrite one of them with the LVS-form export. "
                f"Use a layout-owned directory instead, e.g. "
                f"{LAYOUT_DIR / self.key / 'netlist'}."
            )


# --------------------------------------------------------------------------
# the cell registry
# --------------------------------------------------------------------------


TESTCELL_SPEC = CellSpec(
    key="testcell",
    cell="drclvs_testcell",
    top_cell="DRCLVS_TESTCELL",
    gen_gds=TESTCELL_DIR / "gen_gds.py",
    schematic=TESTCELL_DIR / "drclvs_testcell.sch",
    netlist_dir=TESTCELL_DIR / "netlist",
    xschem_library_paths=(TESTCELL_DIR,),
    controls=MOS_CONTROLS,
    substrate_net="VSS",
    description="one nfet_03v3, W=2 um, L=0.28 um, nf=1",
    scope_note=(
        "It says **nothing** about the LDO. The cell is one transistor; no "
        "block-level layout exists yet."
    ),
)

PASSIVES_SPEC = CellSpec(
    key="passives",
    cell="drclvs_passives",
    top_cell="DRCLVS_PASSIVES",
    gen_gds=PASSIVES_DIR / "gen_gds.py",
    schematic=PASSIVES_DIR / "drclvs_passives.sch",
    netlist_dir=PASSIVES_DIR / "netlist",
    xschem_library_paths=(PASSIVES_DIR,),
    controls=MOS_CONTROLS,
    substrate_net="VSS",
    description=(
        "one ppolyf_u_1k H-poly resistor, one cap_mim_2f0 MIM cap, and one "
        "2-finger nfet_03v3 -- the passive-bearing flow vehicle (issue #313)"
    ),
    scope_note=(
        "It says **nothing** about the LDO. The cell is three unconnected "
        "devices that exist only to prove the flow handles a netlist whose "
        "devices are not all FETs; no block-level layout exists yet."
    ),
    gds_path=PASSIVES_DIR / "drclvs_passives.gds",
    # The curated `klt lvs` route. The cell's two `S` straps / two `G` labels
    # rely on the PDK runset's implicit label join, which klt now expresses as
    # layout.join_same_named_nets (2AMLogic/klayout-tools#7030); the MIM cap's
    # PDK-current `cap_mim_2f0fF` spelling is accepted by the reference
    # converter (2AMLogic/klayout-tools#7031).
    lvs_join_same_named_nets=True,
    # The 2-finger nfet extracts as two unit devices against one nf=2
    # reference card; fold them as pass_array does.
    lvs_combine_devices=True,
    # Geometry compare for the H-poly resistor class (the LVS-deck analogue
    # of divider's entry; the raw route compares W/L via the deck's own
    # BResistor class).
    lvs_compare_parameters={
        "ppolyf_u_1k": ("L", "W"),
        MIMCAP_CURATED_OPTION: ("A", "P"),
    },
)

PASS_ARRAY_SPEC = CellSpec(
    key="pass_array",
    cell="pass_array",
    top_cell="PASS_ARRAY",
    gen_gds=PASS_ARRAY_DIR / "gen_gds.py",
    schematic=PASS_ARRAY_DIR / "pass_array.sch",
    netlist_dir=PASS_ARRAY_DIR / "netlist",
    xschem_library_paths=(PASS_ARRAY_DIR,),
    controls=MOS_CONTROLS,
    # The pass device is a PMOS in an n-well tied to VIN; nothing in this cell
    # touches the p-substrate, but the deck still needs a name for it.
    substrate_net="VSS",
    gds_path=PASS_ARRAY_DIR / "pass_array.gds",
    # The reference expresses the array as one nf=40 MOS card; the klt
    # compare must fold the 40 drawn parallel units to meet it (see the
    # field's declaration-site comment).
    lvs_combine_devices=True,
    # The `klt erc` supply stage (issue #785): VIN and VOUT declared as
    # supplies (VOUT is the regulated rail feeding the 0-50 mA load), the
    # n-well tie to VIN declared, the p-substrate class disclosed
    # undeclared (no substrate tap exists in this pfet-only cell). The one
    # disclosed finding is the standalone cell's label-only gate bus: no
    # gate contact is drawn (gate routing lands at ldo_core assembly), so
    # erc.floating_gate on PASS_GATE is a true statement about the sub-cell
    # view, quoted in the record rather than hidden.
    erc=ErcSpec(
        ties=("nwell_vin_tie",),
        expected_findings=(("erc.floating_gate", "PASS_GATE"),),
        control_mutation=(
            "every via1 landing between the VIN straps and both n-well "
            "guard-ring arms deleted"
        ),
    ),
    description=(
        "40 pfet_03v3 pass unit cells (L=0.28 um, W=70 um, nf=1) plus 1 "
        "Msense unit cell of the same cell at the array centroid -- "
        "Mpass W=2.8 mm, N/M = 40 (issue #285)"
    ),
)

DIVIDER_SPEC = CellSpec(
    key="divider",
    cell="fb_divider",
    top_cell="FB_DIVIDER",
    gen_gds=DIVIDER_DIR / "gen_gds.py",
    schematic=DIVIDER_DIR / "fb_divider.sch",
    netlist_dir=DIVIDER_DIR / "netlist",
    xschem_library_paths=(DIVIDER_DIR,),
    controls=PASSIVE_CONTROLS,
    substrate_net="VSS",
    poly_res="3k",
    simplify_extracted=False,
    gds_path=DIVIDER_DIR / "fb_divider.gds",
    # KLayout declares a resistor class's L/W/A/P parameters *secondary*, so
    # none of them take part in a default klt compare and the geometry
    # negative control (unit width doubled) would MATCH -- a control that
    # matches is a failed run. Scoping the class to ["L", "W"] puts the
    # drawn geometry back into the compare (klt discloses the narrowed-away
    # siblings, e.g. R, as device.parameter_excluded warnings).
    lvs_compare_parameters={"ppolyf_u_3k": ("L", "W")},
    # The `klt erc` supply stage (issue #785): VSS declared as the supply
    # (the substrate-tap ring is the cell's only VSS conductor), the
    # substrate tie asserted over the measured ring band. VOUT_S stays a
    # signal -- it is the Kelvin sense port of the regulated rail, which is
    # declared a supply where the force current flows, on the pass array.
    erc=ErcSpec(
        ties=("substrate_vss_tie",),
        expected_findings=(),
        control_mutation=(
            "every contact cut between the p+ substrate-tap ring and its "
            "metal1 VSS ring deleted"
        ),
    ),
    description=(
        "18 ppolyf_u_3k units (W=2 um, L=31.8 um) + 2 dummies, "
        "common-centroid 6 up / 12 down -- layout/floorplan.md §4.1"
    ),
    record_notes=lambda: load_script(
        "divider_record_note", DIVIDER_DIR / "record_note.py"
    ).render(),
)

# The registry a real block's layout plugs into -- add an entry here (see
# TESTCELL_SPEC's / DIVIDER_SPEC's fields) and drive it with `--cell <key>`.
# Two of the four entries are flow vehicles rather than design blocks:
# `testcell` proves the flow on a single FET, `passives` proves it on a cell
# whose devices are NOT all FETs (the case layout/lvs_form.py exists for).
# `pass_array` is the first real block -- issue #285, under epic #173 -- and
# `divider` the first all-passive one (issue #286).
CELLS: dict[str, CellSpec] = {
    TESTCELL_SPEC.key: TESTCELL_SPEC,
    PASSIVES_SPEC.key: PASSIVES_SPEC,
    PASS_ARRAY_SPEC.key: PASS_ARRAY_SPEC,
    DIVIDER_SPEC.key: DIVIDER_SPEC,
}
