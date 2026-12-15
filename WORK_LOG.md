# Work Log

Merged PRs and closed issues from the initial 30-day Guide review window.

## Archives

- [2026-10](work_log/WORK_LOG_2026-10.md)
- [2026-09](work_log/WORK_LOG_2026-09.md)

## Entries

### 2026-12-13

- **PR #1046**: chore(loom): resync installed Loom to v0.20.125

### 2026-12-10

- **PR #1044**: refactor(sim): load the soft-start peak sibling through load_script
- **Issue #1043** (closed): Use the shared script loader for the soft-start peak driver

### 2026-12-08

- **PR #1042**: chore(loom): resync installed Loom to v0.20.112

### 2026-12-07

- **PR #1040**: chore(loom): resync installed Loom to v0.20.108
- **PR #1039**: docs(sim): retire the hand-maintained per-bench status table
- **PR #1037**: chore(loom): resync installed Loom to v0.20.103
- **PR #1034**: refactor(sim): reuse the shared CSV merge for soft-start peak runs
- **Issue #1029** (closed): Reuse the shared CSV merge for soft-start peak runs
- **Issue #1017** (closed): Remove the hand-maintained per-bench status table from sim/README.md: it duplicates the generated sim/CHARACTERIZATION.md and 2 of 10 rows are stale
- **PR #1028**: refactor(sim): parse tb.analyses in measurements() via _split_states
- **PR #1032**: refactor: drop category_names from the native DRC result contract
- **PR #1036**: docs(sim): trim duplicated history from the two PSRR Claim fields
- **PR #1035**: docs: drop "schematic entry not landed" and pre-DR-0041 output prose
- **PR #1030**: docs: retire the status mirror from ROADMAP.md
- **PR #1025**: refactor: remove unread CellSpec.substrate_net field
- **Issue #1024** (closed): Collapse tb_adapter analyses parsing into _split_states()
- **Issue #1031** (closed): Drop the unused category_names result from native DRC
- **Issue #1033** (closed): Trim duplicated history from the two PSRR Claim fields
- **Issue #1026** (closed): Remove the stale "schematic entry has not landed (#8)" and pre-DR-0041 output-layout prose from sim/harness/README.md and its two echoes
- **Issue #1023** (closed): Remove the unread CellSpec.substrate_net field: #691 dropped its only reader
- **Issue #1022** (closed): Retire the status mirror in docs/ROADMAP.md: it went stale two days after it was written and every Now item is complete
- **Issue #992** (closed): Use the archived loop-gain tables as the regression oracle and delete both legacy renderers
- **Issue #984** (closed): Remove the unused raw pdk-deck LVS route and pmap shim from layout/drclvs.py
- **Issue #983** (closed): Remove the ignored --dut option from the batch record writer
- **Issue #1019** (closed): Replace signoff/check.sh's git-revision klt grading pin with PyPI klayout-tools==0.9.0: the release that contains it has shipped
- **PR #1021**: chore(signoff): swap the git grading pin for PyPI klayout-tools 0.9.0
- **PR #1012**: chore(loom): resync installed Loom to v0.20.101
- **PR #1018**: refactor: remove the unused raw pdk-deck LVS route and pmap shim

### 2026-12-06

- **PR #1016**: fix(sim): reject the ignored --dut flag in the record writer
- **PR #1015**: test(sim): check loop-gain report tables against the archived record

### 2026-12-05

- **PR #1011**: chore(loom): resync installed Loom to v0.20.92
- **PR #1010**: Bump Repo Skills 0.27.4 -> 0.27.8
- **PR #1007**: chore(loom): resync installed Loom to v0.20.87

### 2026-12-04

- **PR #1008**: Bump Repo Skills 0.27.3 -> 0.27.4
- **PR #1002**: chore(loom): resync installed Loom to v0.20.84

### 2026-12-03

- **Issue #999** (closed): Move loop-stability Markdown rendering out of the sweep driver
- **PR #1000**: refactor(sim): move loop-stability record rendering into a record.py sibling
- **Issue #998** (closed): Resync stale loom:reviewing / loom:evaluating label descriptions with .github/labels.yml
- **Issue #997** (closed): Sync the live ci:pdk-smoke label description after PR #996
- **Issue #995** (closed): CI re-runs on every label change, so each Judge claim restarts CI and the PR is never judged
- **PR #996**: ci: stop re-running the required checks on PR label events
- **PR #954**: Bump Repo Skills 0.26.1 -> 0.27.3

### 2026-12-02

- **Issue #974** (closed): Use accepted loop-stability rows for the soft-start anchor cross-check
- **PR #979**: fix(sim): read the same-host anchor reference from the re-run's accepted rows
- **Issue #975** (closed): Split sim/harness/tb_adapter.py: extract record staging and fail-closed preflight into record_staging.py
- **PR #978**: refactor: split record staging and fail-closed preflight out of tb_adapter
- **Issue #970** (closed): Avoid repeated matrix scans in the soft-start loop-gain report tables
- **PR #971**: refactor(sim): drop repeated matrix scans from loop-gain report tables
- **Issue #966** (closed): Reuse harness_run_point() in sim/devchar/lib/devchar.sh: remove duplicated ngspice runner and ladder-exhaustion helper
- **PR #972**: refactor: delegate devchar dc_run() to harness_run_point()
- **Issue #964** (closed): Share one frequency-axis check across soft-start attribution calculations
- **PR #967**: fix(sim): read every attribution difference from one validated curve pairing
- **Issue #968** (closed): Split layout/drclvs.py: extract the DRC stages into drc_stage.py
- **PR #969**: refactor: move the DRC stages out of drclvs.py into drc_stage
- **Issue #955** (closed): Split layout/drclvs.py: extract the cell registry into drclvs_cells.py
- **PR #963**: refactor: move layout cell specifications and registry into drclvs_cells
- **Issue #961** (closed): Share the CSV row conversion in the two soft-start matrix replay tests
- **PR #962**: test(sim): share CSV row conversion in soft-start replay tests
- **Issue #958** (closed): Remove dead harness_run_pvt_point() in sim/harness/lib/run_point.sh: both callers were removed in #595
- **PR #960**: refactor(sim): remove dead harness_run_pvt_point wrapper
- **Issue #956** (closed): Split sim/tests/test_harness.py: move deck, pvt_log, and load-sink suites into dedicated test modules
- **PR #959**: refactor: split deck, pvt_log, and load-sink suites out of test_harness.py
- **Issue #949** (closed): Split sim/build_characterization_report.py: extract record discovery and freshness into characterization_freshness.py
- **PR #952**: refactor: extract characterization freshness into characterization_freshness.py
- **Issue #950** (closed): Split layout/tests/test_drclvs.py: extract LVS-control and ERC-stage suites into test_lvs_controls.py and test_erc_stage.py
- **PR #951**: test: split LVS-control and ERC-stage suites out of test_drclvs.py
- **Issue #926** (closed): Remove the retired raw-deck DRC parity path from drclvs.py: #784's migration gate has discharged
- **PR #947**: refactor: drop retired --parity-raw-deck DRC parity path and its tests
- **PR #946**: test: extract freshness suites into test_characterization_freshness
- **Issue #945** (closed): Split sim/tests/test_build_characterization_report.py: extract freshness and record-selection suites into test_characterization_freshness.py

### 2026-12-01

- **PR #942**: refactor: split record_writer tests into test_record_writer.py and retire two private re-exports
- **Issue #941** (closed): Split sim/tests/test_report.py into test_record_writer.py and retire two test-only private re-exports
- **PR #940**: refactor: share record-gate CLI runner and contract test harness
- **Issue #939** (closed): Share the record-gate CLI runner and contract test harness across the two changed-record checks
- **PR #938**: refactor: drop loop-stability pin_klt_pdk_root wrapper and its duplicate test class
- **Issue #937** (closed): Remove loop-stability pin_klt_pdk_root wrapper and its duplicate test class
- **PR #935**: refactor: extract record renderers and writers into record_writer.py
- **Issue #934** (closed): Split sim/harness/report.py: extract Markdown record rendering and append-only writing into record_writer.py
- **PR #919**: chore(loom): resync installed Loom to v0.20.59
- **Issue #743** (closed): Merge queue: add the merge_group trigger and adapt the PR-metadata gates
- **PR #931**: refactor: extract ngspice provenance into ngspice_provenance.py
- **Issue #930** (closed): Split sim/harness/runner.py: extract ngspice toolchain provenance into ngspice_provenance.py
- **PR #928**: refactor: hoist the klt_run driver preamble and staging banner into tb_adapter
- **Issue #927** (closed): Define the klt_run.py driver preamble and staging banner once in tb_adapter: the append-only guard and mint instruction are 7 hand copies each

### 2026-11-30

- **PR #924**: test(sim): move harness.runner suites into test_runner.py
- **Issue #923** (closed): Split sim/tests/test_harness.py: move harness.runner suites into test_runner.py
- **PR #921**: test: share DR-0044 routing contract tests and PDK stub across driver suites
- **Issue #909** (closed): Share the DR-0044 driver-routing contract tests across the four routing test suites
- **PR #922**: test(sim): replace the ladder-phrase corpus scans with two pinned corner logs
- **Issue #901** (closed): Pin ngspice phrase checks to two committed corner logs
- **Issue #873** (closed): Resync installed Loom so large defaults no longer abort create-pr.sh with exit 126
- **PR #897**: fix(sim): use canonical corner IDs in shell sweep writers
- **Issue #888** (closed): Shell drivers still name corner logs with the caller's literal temperature spelling
- **PR #911**: chore: resync installed Loom surfaces

### 2026-11-29

- **Issue #914** (closed): Split sim/tests/test_harness.py: move harness.cli and harness.klt_grid suites into test_cli.py
- **PR #916**: test(sim): move harness.cli and harness.klt_grid suites into test_cli.py

### 2026-11-28

- **Issue #912** (closed): Split sim/tests/test_harness.py: move harness.report suites into test_report.py
- **PR #913**: test(sim): move harness.report suites into test_report.py

### 2026-11-26

- **Issue #905** (closed): soft-start loop-gain cross-check crashes on a grid that shares no point with its reference
- **PR #906**: fix(sim): report an empty anchor cross-check join instead of crashing
- **Issue #904** (closed): soft-start loop-gain A/B table silently skips device/binj pairs with a finite-vs-infinite gain margin
- **PR #907**: fix(sim): report GM crossing mismatches in the loop-gain A/B table
- **Issue #900** (closed): Reuse the shared gain-margin delta so the soft-start anchor flags a missing phase crossing
- **PR #903**: fix(sim): flag a GM crossing mismatch in the loop-gain anchor cross-check
- **Issue #886** (closed): sim/soft-start-loop-gain: the sink phase rationale in model.py still says both variants carry Binj_ss
- **PR #894**: docs(sim): correct the sink phase rationale in the loop-gain model
- **Issue #893** (closed): sim/soft-start-loop-gain: the 1.8 V point label in model.py still calls 1.8 V a margin past both variants' hand-over
- **PR #895**: fix(sim): label the 1.8 V soft-start sample as an operating point
- **Issue #896** (closed): layout: "stages 6..N" and "6 onwards. Negative controls" references still number the LVS controls from 6
- **PR #899**: docs(layout): name LVS negative controls by function instead of stage numbers
- **Issue #885** (closed): Use the shared corner ID formatter when looking up summary logs
- **PR #889**: fix(sim): resolve corner logs through the shared corner-id formatter
- **Issue #890** (closed): layout/README.md intro: stage-count summary is stale for ERC cells (divider is 10, not 8)
- **PR #898**: docs(layout): state the stage-count rule instead of per-cell totals
- **Issue #880** (closed): Group ngspice provenance tests and share their PATH setup
- **PR #892**: test(sim): move ngspice provenance suites to their own module
- **Issue #883** (closed): soft-start loop-gain README still reads as if both variants use Binj_ss and no GMSUM node exists
- **PR #887**: docs(sim): correct stale variant and GMSUM notes in loop-gain README
- **Issue #882** (closed): Trim the duplicated stage guide in the layout DRC/LVS driver
- **PR #891**: docs: shrink the layout DRC/LVS driver docstring to a README pointer
- **Issue #878** (closed): Soft-start hand-over deck template and two test docstrings still describe GMSUM as absent
- **PR #884**: docs(sim): correct the hand-over deck's GMSUM note and two docstrings
- **Issue #876** (closed): Condense stale GMSUM history in the soft-start loop-gain testbench
- **PR #879**: docs(sim): condense the GMSUM history notes in the soft-start loop-gain testbench
- **PR #872**: fix(sim): report phase and gain margins independently in loop-stability records
- **Issue #871** (closed): Report independent phase and gain margins in loop-stability summaries
- **PR #870**: fix(sim): share .meas card emission between both tb_adapter paths
- **Issue #869** (closed): Emit each .meas card once in the single-analysis testbench adapter
- **PR #868**: test(sim): resolve the runnable ngspice fixture through PATH in CLI provenance tests
- **Issue #867** (closed): Use the runnable ngspice fixture for PATH and version in CLI provenance tests
- **PR #865**: refactor(sim): route the four driver-routing suites through one corners-mint check
- **Issue #861** (closed): Route test_klt_run_drivers.py through driver_routing.py and share corners-mint assertions
- **PR #863**: refactor(sim): share grid-check rendering so batch records disclose waived checks
- **Issue #860** (closed): Share spread reporting so batch records disclose waived checks
- **PR #862**: test(sim): assert --check-env exit status with a valid PDK
- **Issue #858** (closed): Replace six missing-PDK mocks that mask ngspice provenance exit codes
- **PR #859**: refactor(sim): build every completed-run PointResult through one constructor
- **Issue #857** (closed): Consolidate the five PointResult constructors for completed ngspice corners
- **PR #856**: refactor: share the changed-record selector between the record CI gates
- **Issue #854** (closed): Share the changed-record selector between the two evidence checks
- **PR #855**: refactor(sim): share the evidence-store preflight gate across the seven entry points
- **Issue #853** (closed): Share the evidence-store preflight across seven simulation entry points
- **PR #851**: fix(sim): report measured loop margins at the light-load point
- **Issue #850** (closed): Remove fixed failure claims from loop-stability reports

### 2026-11-25

- **PR #849**: fix(layout): check the raw LVS runset only for pdk-deck cells
- **Issue #848** (closed): Require the raw LVS runset only for cells that select it
- **PR #845**: sim: remove the current-limit and enable-shutdown bash drivers and .control decks
- **Issue #595** (closed): Remove the bash run.sh drivers and .control decks for current-limit and enable-shutdown: superseded by klt_run.py since October

### 2026-11-24

- **PR #841**: refactor(layout): split LVS controls and ERC stage out of drclvs.py
- **Issue #837** (closed): Split layout/drclvs.py: extract LVS negative controls and ERC stage into sibling modules
- **PR #840**: layout: passives LVS on klt route with same-name net join; commit klt reports
- **Issue #784** (closed): layout: commit `klt drc` and `klt lvs` reports (and the GDS) for pass_array, divider and passives, and move drclvs.py stages 4-5 onto klt
- **PR #836**: fix: guard simulator boundaries against unrendered @TOKEN@ decks
- **Issue #827** (closed): No final @TOKEN@ guard before a deck body reaches the simulator
- **PR #833**: fix: accept labelled sha256 lines in the report's snapshot header regex
- **Issue #832** (closed): Characterization report's snapshot section regex stops matching the testbench-fragment header

### 2026-11-23

- **PR #835**: fix: validate evidence manifests before installing run records
- **Issue #834** (closed): Use the CI manifest schema in the evidence writer before installing run records
- **PR #830**: test: run batch resume and retry tests from the focused test_klt_batch.py
- **Issue #828** (closed): Group batch resume and retry tests in test_klt_batch.py
- **PR #829**: fix: label committed and rendered sha256 in netlist snapshot fragment chunk
- **Issue #826** (closed): Netlist snapshot records the committed fragment sha256 above rendered fragment text
- **PR #825**: refactor: render the load-sink Bload card from one harness definition
- **Issue #637** (closed): Define the compliance-limited load sink once: 10 hand copies in 9 decks, and #478's supply gate reached 1 of them
- **PR #824**: fix: fail current-limit thermal_ok closed on non-finite short-circuit power
- **Issue #823** (closed): current-limit staged grader: a one-sided max bound lets -infinity report thermal_ok
- **PR #800**: fix: reject non-finite staged check values via one shared scalar rule
- **Issue #798** (closed): Share the per-corner bounds check so staged simulation summaries reject NaN and infinity
- **PR #789**: fix(sim): report paired soft-start margins without attributing their cause
- **Issue #787** (closed): Use one description of the soft-start loop-gain variants in generated reports
- **PR #794**: docs(spec): add DR-0045 answering gf180-opamp's amplifier-slot offset, divider and noise questions
- **Issue #790** (closed): Answer gf180-opamp DR-0007 questions Q1 to Q3 (error-amp offset share, divider ratio and VCM, noise allowance) from this repo's committed evidence
- **PR #815**: sim: pin DR-0025 wnflag in the four remaining standalone decks
- **Issue #607** (closed): Pin DR-0025 per-finger model binning in the four remaining standalone decks
- **PR #817**: Hand fleet-capacity retries to klt via a 600 s request default
- **Issue #610** (closed): Delegate fleet-capacity retries to klt with a 600-second request default
- **PR #797**: test: compare bench DUT device cards against the design export
- **Issue #792** (closed): CI has no gate comparing a committed testbench DUT against the pinned-xschem export it claims to come from
- **PR #819**: refactor(sim): load sibling modules via load_script in three drivers
- **Issue #778** (closed): Use the shared script loader for four sibling loads in simulation drivers
- **PR #818**: feat(layout): klt erc supply runs on pass_array and divider with committed specs and tie-severing controls
- **Issue #785** (closed): T1 item 11 groundwork: write the `klt erc` supply spec and run it on `pass_array` and `fb_divider` now, ahead of the ldo_core assembly
- **PR #808**: fix(layout): double divider resistor widths with the shared dimension grammar
- **Issue #807** (closed): Share dimension parsing across LVS negative controls so resistor widths double consistently

### 2026-11-22

- **PR #799**: fix(sim): identity-check resumes against the staged circuit, not just the request
- **Issue #796** (closed): Share the simulation resume check so a changed circuit cannot reuse an old report
- **PR #810**: chore: ignore the daemon's .loom/account-ranking.codex runtime file
- **Issue #809** (closed): Ignore Loom’s generated .loom/account-ranking.codex file
- **PR #806**: test: chdir into the temp repo in LocalCliRecordScratchCleanupTests.setUp
- **Issue #805** (closed): LocalCliRecordScratchCleanupTests escapes its temp repo and writes a record into sim/<slug>/records/ when the suite is run from inside sim/

### 2026-11-21

- **PR #804**: fix: consume only the stored record's staging scratch, not the bench tree
- **Issue #802** (closed): Limit simulation staging cleanup to the record that was stored
- **PR #803**: feat(layout): drive drclvs stages 3-5 through klt; commit GDS + DRC/LVS reports for pass_array, divider, passives
- **Issue #801** (closed): Bench DUT .subckt port order is unchecked beside the device-card gate

### 2026-11-20

- **PR #781**: fix: share one corner-id formatter between the PVT grid and klt report rows
- **Issue #780** (closed): Use one corner-ID formatter so loop-stability can find fractional-temperature results
- **PR #777**: refactor(sim): import the shared ROW parser directly in the A/B reader
- **Issue #775** (closed): Import the shared ROW parser directly in the toolchain A/B reader

### 2026-11-19

- **PR #774**: docs(loop-stability): drop stale "preserved as written" clause from DR-0008 precondition
- **Issue #772** (closed): docs(loop-stability): "Where this stands … preserved as written" is stale after #769 rewrote that section
- **PR #770**: docs(loop-stability): make "Where this stands" record-agnostic
- **Issue #769** (closed): sim/loop-stability/README.md: 'Where this stands' names a three-generations-stale record as 'the current record'
- **PR #767**: docs: note soft-start per-corner peaks are not toolchain-comparable
- **Issue #746** (closed): soft-start inrush-peak and peak-dV/dt per-corner values move at the f6eeac7 re-pin (envelope intact)
- **PR #768**: docs(sim): disclose the loop-stability f6eeac7 re-qualification's 7 verdict flips
- **Issue #737** (closed): loop-stability at f6eeac7: 7 borderline PM points crossed the 45 deg bar vs the c6d73a3 record (DR-0018 envelope unchanged)
- **PR #766**: docs: replace the AC_DEC derivation comment with the bound and a README pointer
- **Issue #765** (closed): Keep the AC sweep-resolution derivation in the loop-stability README
- **Issue #430** (closed): Re-qualify reference records under open_pdks f6eeac7 and mark c6d73a3 superseded (phase 2 of #428)
- **Issue #428** (closed): Re-pin open_pdks to f6eeac7 (ciel) — fleet retires volare c6d73a3
- **PR #760**: sim(loop-stability): re-qualify the stability matrix at open_pdks f6eeac7
- **Issue #465** (closed): sim: re-qualify loop-stability and soft-start reference records at open_pdks f6eeac7 (part of #430)
- **PR #763**: fix: render harness diagnostics checkout-relative in namespaced worktrees
- **Issue #762** (closed): Harness diagnostics include the worktree name in paths from namespaced Loom worktrees
- **PR #761**: fix: run harness unittests after all test classes are defined
- **Issue #759** (closed): Move the harness unittest entry point below the 25 tests it skips

### 2026-11-18

- **PR #753**: fix: anchor provenance staging exemption to corners directories
- **Issue #750** (closed): sim/harness: git_provenance's staging exemption permanently exempts every netlist-snapshots file (and any flat file under corners/)
- **PR #745**: sim: resumable klt batch grids + soft-start re-qualification at open_pdks f6eeac7 (part of #465)
- **PR #748**: ci: run the PR-metadata gates on merge_group commits
- **PR #739**: sim(soft-start): split the extra part into one request per config
- **Issue #738** (closed): sim(soft-start): split the extra-part klt deck per config -- a 5-instance unit cannot fit the fleet per-unit ceiling

### 2026-11-17

- **PR #734**: signoff: narrow item 9 description to DR-bar harness modules
- **Issue #694** (closed): signoff: inventory-item9's new description promises every sim/harness/ module the benches import, but lists only 3 of 11
- **PR #731**: fix: restore PDK_ROOT in the probe _main test helper
- **Issue #728** (closed): test_mc_klt_run's probe _main helper leaks PDK_ROOT into the environment (cross-suite)
- **PR #730**: refactor(sim): split soft-start-loop-gain sweep.py into model/record siblings
- **Issue #608** (closed): Split sim/soft-start-loop-gain/testbench/sweep.py: 34% of it is self-contained report rendering
- **PR #661**: fix: pin klt's PDK staging to the pin-checked tree at every staging call site
- **Issue #639** (closed): sim: the three remaining os.environ.setdefault("PDK_ROOT", ...) sites can leave klt staging an un-pin-checked tree
- **Issue #609** (closed): Render the record Environment block once: three copies have already drifted, one cites a sim/README.md section that does not exist
- **PR #648**: refactor: render the record Environment block from one harness helper
- **Issue #721** (closed): Two live `.spice.in` deck templates still quote the pre-DR-0034 pass-device width W=2000u (#714's grep was py/md-only)
- **PR #725**: fix: quote post-DR-0034 pass width W=2800u in soft-start deck templates
- **Issue #723** (closed): test_load_script_sites: a locally-deleted tracked .py reports as a UTF-8 failure (and a null-byte file reports line `None`)
- **PR #724**: fix: give read_calls per-failure reasons; drop a None line number
- **Issue #716** (closed): test_load_script_sites guard: scope enumeration to tracked files and handle unparseable ones
- **PR #722**: fix: scope load-script-sites guard to tracked files, guarded parse
- **Issue #714** (closed): Record prose still quotes the pre-DR-0034 pass-device width W=2000u; the netlist is W=2800u
- **PR #718**: fix: quote the DR-0034 pass-device width W=2800u in record prose and probes
- **Issue #710** (closed): sim/harness: write_summary_csv's merge_key silently duplicates rows when a key column is not a string
- **PR #720**: fix(sim): refuse a non-str merge_key cell instead of silently duplicating rows
- **Issue #717** (closed): Cite CO.6a/CO.6b, not CO.6, for the 0.06 um Metal1 overlap of contact
- **PR #719**: docs(layout): cite CO.6a/CO.6b for the 0.06 um Metal1 contact overlap
- **PR #711**: chore(loom): resync installed Loom to v0.19.1306
- **Issue #603** (closed): Remove the per-file copies of the gf180mcu DRC rule minimums: define each rule once, as #588 did for the layer table
- **PR #643**: refactor: transcribe the gf180mcu DRC rule minimums once, in layout/drc_rules.py
- **Issue #695** (closed): sim: apply tb_adapter.refuse_protected_out to the three remaining caller-chosen output paths
- **PR #715**: fix(sim): refuse caller-chosen output paths inside append-only trees in three drivers
- **Issue #706** (closed): Re-consolidate 16 path-load sites that regrew after #625, and add the anti-regrowth guard
- **PR #712**: fix: route path loads through load_script and guard the idiom tree-wide
- **Issue #697** (closed): gen_gds.py's resistor docstring still cites a `lvs_sub` deck switch that does not exist
- **PR #713**: docs: cite the deck's hardcoded substrate net, not the dead lvs_sub switch
- **Issue #704** (closed): sim: klt_run.py's summary.csv is clobbered per --part, same bug #687 fixed in klt_peak_run.py
- **PR #708**: fix(sim): merge split-part rows in soft-start klt_run's summary.csv
- **Issue #649** (closed): Relocate divider-specific record note out of generic drclvs.py (import-time cost, 60 LOC)
- **PR #709**: refactor(layout): move the divider's --record note into layout/divider/, rendered lazily
- **Issue #655** (closed): record_diff.py: scrub status-derived 'tier' so a stale-evidence-only diff is not reported as a residual
- **PR #705**: fix(signoff): scrub derived top-level tier so a stale-evidence-only diff is not a residual
- **PR #703**: fix(sim): accumulate split-part rows in klt_peak_run's summary.csv
- **PR #701**: test(sim): enforce the unique-name sibling-load rule across testbench drivers
- **PR #636**: refactor: load path-imported scripts through one harness.load_script helper
- **Issue #700** (closed): sim: no structural test enforces the unique-name sibling-load rule across the 16 klt_run.py benches
- **Issue #687** (closed): sim: klt_peak_run.py's summary.csv is overwritten per --part, so a split-part record stores only the last part's rows
- **Issue #625** (closed): Define the path-loading idiom once: 21 hand-rolled importlib.util copies, and 10 of them skip the sys.modules step the other 11 take
- **PR #699**: fix(sim): load ss-loop-gain's klt_run under its unique name, dropping the last bare import
- **Issue #693** (closed): sim: ss-loop-gain sweep.py's bare `import klt_run` still leaks the name — soft-start's klt_peak_run wins the race, so the driver silently gets the wrong bench's klt_run
- **PR #692**: sim: hoist the append-only output refusal into tb_adapter and guard bias_acq's explicit --dest
- **Issue #686** (closed): sim: hoist the probe's append-only --out refusal into tb_adapter and apply it to bias_acq's explicit --dest
- **Issue #596** (closed): Route the hand-rolled klt_run.py drivers' batch evidence through the artifact store (605 of 913 post-DR-0041 files)
- **PR #696**: refactor(lvs): extract lvs_switches() and drop four switches the deck never reads
- **Issue #691** (closed): LVS switch dict passes four globals the pinned deck never reads (lvs_sub, scale, schematic_simplify, thr)
- **PR #690**: refactor(sim): home the shared loop-margin surface in sim/harness
- **PR #689**: fix(lvs): gate the MIM renderer to the flavour the run registers
- **PR #688**: docs: name klt_grid.DEFAULT_JOBS as the -j default in tb_startup.spice header
- **Issue #685** (closed): tb_startup.spice's -j advisory still names min(8, cpu_count) as the harness default after #626
- **PR #684**: fix(harness): take run_corners' -j default from klt_grid.DEFAULT_JOBS
- **PR #683**: sim: stage mc-output-accuracy and soft-start peak/bias drivers instead of committing
- **Issue #680** (closed): LVS: mapped MIM flavour is not cross-checked against the run's mim_cap switch, and CellSpec.simplify_extracted's comment still describes the pre-bump deck
- **PR #677**: sim: stage current-limit, enable-shutdown and soft-start klt runs instead of committing
- **PR #675**: fix(loop-stability): pin .options wnflag=1 so --backend local runs on any host
- **Issue #647** (closed): sim: route the four latent hand-rolled batch drivers (mc-output-accuracy, soft-start peak/bias_acq) through the store
- **Issue #646** (closed): sim: stage the current-limit, enable-shutdown and soft-start klt_run.py runs instead of committing them (all 673 hand-rolled-driver files as of 2026-11-15)
- **Issue #634** (closed): bug: loop-stability --backend local fails with 'could not find a valid modelname' on the pass device
- **Issue #630** (closed): Give loop-stability's borrowed testbench surface a home in sim/harness/: 40 symbols reached by filesystem path, and the shim shadows this bench's own modules
- **Issue #626** (closed): run_corners.py is the sixth local driver #366's -j cap never reached: sim/harness/cli.py still resolves -j to min(8, cpu_count())

### 2026-11-16

- **PR #656**: chore(loom): resync installed Loom to v0.19.1302
- **PR #679**: fix: pass the pinned LVS runset's switches explicitly and emit its MIM-cap device class
- **Issue #642** (closed): LVS mismatches on pass_array and passives with current toolchain (klayout 0.30.12 + pinned PDK), pre-existing on main
- **PR #676**: fix: refuse kept-envelope collisions before klt_record commits anything
- **Issue #662** (closed): sim: klt_record.main commits the record before install_kept's collision check can refuse
- **PR #672**: fix: soft-start record says ngspice/host bullets are above the Backend bullet
- **PR #671**: fix: signoff drift message renders the cell's own status instead of 'met'
- **Issue #668** (closed): signoff/readme_claims.py: _fmt() renders a reason-less 'unmet' table cell as 'met' in the drift message
- **Issue #667** (closed): soft-start record prose: the klt Backend bullet says the ngspice/host bullets are "below" it; they are above
- **PR #627**: refactor: define the loop sweeps' local-grid CLI block once in klt_grid.py
- **Issue #621** (closed): Define the two loop sweeps' local-grid CLI block once in klt_grid.py: the help text drifted in 4 places and #366's -j cap reached 2 of 5 drivers
- **PR #666**: refactor: read A/B driver ROW lines through the deck's strict parser
- **PR #665**: test: smoke-cover both drivers' render_record with structural environment assertions
- **PR #664**: docs: restate DR-0044's netlist-snapshot rationale on stronger-check grounds (#622)
- **PR #663**: feat: give run_store_evidence.py --kind corners DR-0044's kept-file split
- **PR #659**: fix: signoff README prose now matches the record; per-item table check added
- **PR #657**: Remove tracked .loom/manifest.json.tmp atomic-write leftover
- **PR #624**: refactor: mint the sim record id through the harness in all four drivers
- **Issue #658** (closed): Neither sweep driver's render_record is covered by any test: 0 call sites in both driver suites vs 14 for the harness path
- **Issue #645** (closed): sim: give run_store_evidence.py DR-0044's kept-file split so a tb.json-free batch run can be stored
- **Issue #638** (closed): Remove ab_loop_stability.py's hand-rolled ROW parser: reuse loop-stability sweep.py's own parse_row_fields()
- **Issue #635** (closed): Remove .loom/manifest.json.tmp: a tracked, truncated atomic-write leftover that .gitignore:95 already covers
- **Issue #622** (closed): DR-0044 item 5 justifies keeping the netlist snapshot committed with a defect (#597) that is now fixed
- **Issue #618** (closed): Mint the record id once: handover_t15.py and ramp_ab.py hand-roll it from git rev-parse --short (8 chars at HEAD, vs the ratified 7) and drop the dirty-tree flag
- **Issue #617** (closed): signoff/README.md: the per-item table and item 8 notes contradict the verdict of record on item 5
- **PR #654**: fix: drive the PDK's deck driver, whose layout replaced the old decks
- **PR #652**: fix: diagnose stale attested evidence as a re-attest case in check.sh
- **PR #650**: refactor: drop dead NgspiceRoot.matches_pin; docstring now states floor semantics
- **Issue #641** (closed): layout/drclvs.py stage 4 (PDK DRC deck) cannot run against the pinned open_pdks revision: the deck layout changed
- **Issue #623** (closed): signoff/check.sh: name the stale pinned artifact and offer re-attest, not --write
- **Issue #619** (closed): Remove NgspiceRoot.matches_pin: dead property left behind by DR-0043's floor rewrite
- **Issue #612** (closed): klt_record's old-vs-new section asserts a hard-coded backend/PDK delta that is now false on every record

### 2026-11-15

- **PR #653**: feat: limit-check short-circuit power as spec_row Thermal, cite it for T1 item 5
- **PR #640**: fix: declare --param only in tb_adapter, the wrapper that reads it
- **PR #620**: refactor(sim): drop six parameters no caller supplies and no body reads
- **Issue #631** (closed): Stop offering --param on the four klt_run.py benches that never read it: add_ab_args declares it for every wrapper, only tb_adapter consumes it
- **Issue #616** (closed): current-limit: tag the short-circuit power measurement with spec_row Thermal and cite it for T1 item 5
- **Issue #613** (closed): Remove six dead function parameters in sim/ that the correctness-only lint gate cannot see
- **PR #644**: fix: derive klt_record's provenance claims from run data, not frozen prose
- **PR #614**: docs: roadmap as of 2026-11-13
- **PR #602**: feat(sim): route klt-batch adapter runs through the artifact store
- **Issue #604** (closed): Replace klt_record.py's frozen provenance narrative with the report data it already reads
- **Issue #594** (closed): Remove the klt-batch adapters' commit-the-bytes path: every evidence run since DR-0041 bypassed the artifact store (913 files in git, 0 manifests)

### 2026-11-14

- **PR #633**: fix: stage models and split the loop-stability klt grid under the job ceiling
- **PR #632**: refactor: parse README's spec table through the ratified-spec gate's parser
- **PR #611**: ci: reject added records that still carry klt_record's "(to be written)"
- **Issue #628** (closed): Remove the second README spec-table parser: build_characterization_report.py forks the ratified parse_table
- **Issue #615** (closed): loop-stability sweep.py: stage model files and split each klt batch request under the whole-job ceiling
- **Issue #606** (closed): CI does not reject an added evidence record that still carries klt_record's `(to be written)` placeholder
- **PR #605**: fix: grade a store-backed record from its own committed netlist hashes
- **PR #599**: refactor(sim): one harness @TOKEN@ renderer and netlist preflight for eight drivers
- **Issue #597** (closed): build_characterization_report.py skips store-backed records: latest_record() needs a committed netlist snapshot
- **Issue #592** (closed): Remove the per-driver copies of the @TOKEN@ deck-template renderer and netlist-freshness preflight: one harness helper each (3 drifted guard regexes)

### 2026-11-13

- **PR #600**: test: move soft-start-loop-gain's selftest part 2 into the unit tests
- **PR #598**: refactor: define PDK_OPTION, DBU_UM and the GDS layer table once in gen_gds_common
- **PR #591**: fix: grade the current-limit bench against DR-0005's ratified window once
- **PR #590**: docs: grade soft-start against DR-0024 as ratified, not proposed
- **PR #589**: refactor: parse HOV lines with the shared strict parser, hoist the FB-node KCL
- **PR #583**: refactor: read the divider's geometry from plan.py in area_estimate
- **PR #582**: refactor: share delta-CSV writer and spread() between the two compare_records
- **Issue #593** (closed): Remove the duplicated simulator-free checks from soft-start-loop-gain selftest.py: delegate to the unit tests, and move its CI-invisible klt_run checks there
- **Issue #588** (closed): Remove the four per-generator copies of PDK_OPTION, DBU_UM and the GDS layer table: define once in gen_gds_common.py
- **Issue #587** (closed): Remove the expired "proposed, not yet ratified" wording from soft-start summarize.py and README: DR-0024 was ratified 2026-09-15
- **Issue #585** (closed): Remove the superseded 65-80 mA window from current-limit summarize.py: one ratified (DR-0005) bound shared with klt_run.grade()
- **Issue #584** (closed): Remove parse_hov_fields()'s hand-copied parser body in soft-start-loop-gain sweep.py: reuse harness.report.parse_row_fields()
- **Issue #581** (closed): Remove duplicate delta-CSV writer and spread() in soft-start-loop-gain/testbench/compare_records.py: reuse loop-stability's
- **Issue #580** (closed): Remove area_estimate.py's duplicate divider constants: read layout/divider/plan.py instead
- **PR #578**: refactor: drop three unread module constants and the parse_measurements wrapper
- **Issue #577** (closed): Remove three dead module constants and a test-only parse_measurements() wrapper

### 2026-11-12

- **PR #573**: chore: regenerate DR index and T1 tier report
- **PR #571**: Bump Repo Skills 0.25.10 -> 0.26.1
- **Issue #572** (closed): main CI red: decision README and T1 verdict of record are stale

### 2026-11-11

- **PR #569**: feat(sim): treat the ngspice pin as a major-version floor
- **Issue #568** (closed): runner: accept ngspice >= floor instead of exact ngspice-46 identity

### 2026-11-08

- **Issue #519** (closed): load-transient: 81-point run at C_eff = 1 uF, ESR 200 and 500 mOhm, with a measured recovery time (evidence for DR-0042)
- **PR #564**: feat: add 1 uF load-transient PVT records with recovery time

### 2026-11-07

- **PR #562**: Bump Repo Skills 0.25.1 -> 0.25.10

### 2026-11-06

- **PR #557**: feat: report files and bytes added per sim slug on PRs (non-blocking)
- **Issue #388** (closed): ci: report sim/ evidence growth per PR and cap runaway additions (append-only evidence can only grow)
- **PR #558**: refactor(layout): share one guard_ring in gen_gds_common
- **Issue #555** (closed): Deduplicate the two _guard_ring implementations into gen_gds_common
- **PR #553**: refactor: collapse quiescent-current klt_run onto tb_adapter
- **Issue #476** (closed): Collapse quiescent-current klt_run.py onto tb_adapter (duplicate grade/main/PDK pin gap)
- **PR #556**: feat: cite limit-checked sim envelopes as T1 item 5 evidence
- **Issue #552** (closed): T1 item 5: cite #538's limit-checked envelopes for Current limit, Dropout, Load reg, Enable/shutdown

### 2026-11-05

- **PR #550**: refactor: run xschem netlist export through klt netlist with a bounded timeout
- **Issue #549** (closed): Simplify: replace hand-rolled xschem subprocess in xschem_export.py with klt netlist (also adds missing timeout)
- **PR #546**: sim: soft-start startup peak is equal in both DUTs across the full PVT and EXTRA_CAPS matrix
- **Issue #351** (closed): Explain the 2x lower peak Icap / dV/dt at soft-start with the DR-0037 bias servo (142 vs 282 mA at tt/27C)

### 2026-11-04

- **PR #543**: sim(enable-shutdown): add 63-corner batch envelope with ratified limits
- **Issue #538** (closed): sim: declare limits and spec_row in klt_run front ends and re-mint envelopes for the passing T1 item-5 rows (current limit, enable/shutdown, dropout, load reg)
- **PR #541**: feat(sim): declare ratified limits and spec_row in klt envelopes
- **PR #539**: signoff: declare all ratified item-5 rows as gaps and grade against a klt git rev
- **Issue #523** (closed): T1 item 5 (corner verification): declare the ratified row set and cite klt sim corner envelopes per row in the block manifest

### 2026-11-02

- **Issue #366** (closed): sim: route the remaining ratified-row PVT grid drivers (loop-stability, current-limit, enable-shutdown, soft-start) through klt_batch instead of local fan-out

### 2026-10-31

- **PR #534**: Bump Repo Skills 0.24.7 -> 0.25.1

### 2026-10-27

- **PR #527**: chore(signoff): pin klayout-tools to PyPI 0.8.0 and regenerate T1 record
- **Issue #526** (closed): Bump klayout-tools pin dc136150a49e → 0.8.0

### 2026-10-25

- **PR #520**: sim: parameterise load-transient output network, add --param override and recovery measures

### 2026-10-24

- **PR #517**: refactor: restore helper names and wrap long line in gen_gds
- **Issue #510** (closed): pass_array/gen_gds.py: revert over-broad renames from #509 (_insert_merged_region, _contacts_per_merged_region)
- **PR #509**: refactor: hoist PCell-instantiate and merged-region helpers into gen_gds_common
- **Issue #508** (closed): Hoist repeated PCell-instantiate and merged-layer-region helpers into gen_gds_common.py

### 2026-10-23

- **PR #512**: feat: store new sim evidence via the artifact store, commit manifests only
- **Issue #511** (closed): Adopt the common artifact store for sim evidence (manifests in git, bytes via klt artifact)

### 2026-10-22

- **PR #505**: feat(signoff): attest T1 items 1, 9 and 10 via klt signoff --attest
- **Issue #448** (closed): signoff: attest T1 items 1, 9 and 10 with klt signoff --attest envelopes
- **PR #490**: sim: attribute load-transient excursions to the DR-0034 pass width and the out-of-envelope output network
- **PR #499**: docs: record pass-array generator stays its own vs gate-driver power_array_folded (DR-0040)
- **Issue #498** (closed): Adopt or record: pass-device array generator vs gf180-gate-driver's folded power array (REUSE.md)

### 2026-10-21

- **PR #494**: refactor(sim): share klt grid retry driver between loop sweeps
- **Issue #492** (closed): Dedup run_grid_klt() DC-seed retry driver and backend selection between loop sweeps
- **PR #491**: refactor(sim): share ROW coercion and curve capture between loop sweeps
- **Issue #489** (closed): Dedup run_curve() and ROW coercion between loop-stability and soft-start-loop-gain sweep.py (falsy-zero NaN drift)
- **PR #487**: sim(mc-output-accuracy): attribute the divider-identity residual to the soft-start FB injection element
- **PR #481**: Bump Repo Skills 0.24.3 -> 0.24.7
- **PR #486**: sim: re-qualify load-transient, startup and mc-output-accuracy at f6eeac7 via klt sim
- **Issue #464** (closed): sim: add klt sim front ends and re-qualify the tb.json reference benches at open_pdks f6eeac7 (part of #430)
- **Issue #469** (closed): sim: re-qualify transient and Monte Carlo benches load-transient, startup, mc-output-accuracy at f6eeac7 via klt sim (part of #464)
- **PR #480**: sim: gate the psrr-vs-freq-50ma sink on the supply so ss/-40C/2.97V reaches 50 mA physically
- **PR #479**: fix(sim): reach DC bench operating points by continuation so the sweeps stay off the pass-device-off root
- **PR #477**: sim: re-qualify amp-openloop and the PSRR benches at open_pdks f6eeac7 on the batch fleet
- **PR #475**: spec: DR-0039 attributes the ff/125C line-regulation failure to the soft-start injection residual
- **PR #474**: sim: shared tb.json klt adapter and fleet re-qualification of three DC-sweep benches at open_pdks f6eeac7
- **PR #471**: refactor: share one ngspice measurement-line parser across harness consumers
- **PR #466**: sim: re-qualify iq, current-limit, enable-shutdown at open_pdks f6eeac7 via staged models
- **Issue #478** (closed): sim: psrr-vs-freq-50ma ss_-40c_2.97v converges to the pass-device-off state (Vout 0.145 V, 5.0 mA)
- **Issue #473** (closed): line-regulation: ff_125c_3.30v reads ~8.2 mV/V against the ratified 5 mV/V bound (design or spec decision; split from #472)
- **Issue #472** (closed): sim: three DC-sweep benches regress on the DR-0037 DUT (dropout knee guard x5, ss/-40C false convergence x2)
- **Issue #470** (closed): Consolidate three drifting ngspice measurement parsers into one
- **Issue #468** (closed): sim: re-qualify AC benches amp-openloop, psrr-dc, psrr-vs-freq, psrr-vs-freq-50ma at f6eeac7 via klt sim (part of #464)
- **Issue #467** (closed): sim: shared tb.json klt adapter + re-qualify dropout-vs-load, line-regulation, load-regulation at f6eeac7 (part of #464)
- **PR #462**: refactor: hoist grid rollup and CSV writer into harness.pvt_log
- **Issue #461** (closed): Dedup rollup/write_csv between enable-shutdown and current-limit summarize.py

### 2026-10-20

- **PR #431**: feat(sim): pin PDK to open_pdks f6eeac7 via ciel and refuse mismatched trees
- **Issue #429** (closed): Re-pin open_pdks to f6eeac7: ciel install, PDK search + revision check (phase 1 of #428)

### 2026-10-18

- **PR #458**: refactor(sim): share klt_run argparse prologue and summary.csv writer
- **Issue #456** (closed): Dedupe klt_run.py wrappers: shared argparse prologue and summary.csv writer

### 2026-10-17

- **PR #455**: sim(soft-start-loop-gain): add klt sim batch front end for the margin and hand-over decks
- **Issue #451** (closed): sim: batch front end for the soft-start-loop-gain Tian bench (follow-up to #366)
- **PR #452**: sim(loop-stability): add klt sim batch front end for the Tian loop-gain grid
- **PR #450**: sim: add klt sim batch front end for enable-shutdown PVT grid
- **PR #446**: sim: cap local jobs at 2 and require explicit backend for remaining grid drivers

### 2026-10-16

- **PR #442**: sim(soft-start): cap per-unit batch timeout at 3480 s to fit the fleet job ceiling (#320, partial)
- **PR #439**: sim(soft-start): complete the 63-point PVT matrix for the DR-0037 servo via per-process batch shards
- **PR #434**: Bump Repo Skills 0.24.1 -> 0.24.3

### 2026-10-15

- **PR #432**: sim(quiescent-current): 81-point PVT record for the DR-0037 bias servo (#320, partial)
- **PR #427**: test: disable git auto-maintenance in temp-repo test fixtures
- **PR #425**: sim(current-limit): full PVT record for the DR-0037 bias servo (#320, partial)
- **PR #424**: Bump Repo Skills 0.19.5 -> 0.24.1
- **PR #419**: fix(harness): validate manifest checks at load (#418)
- **PR #380**: fix(sim): protect frozen netlist snapshots with the append-only guard
- **Issue #426** (closed): test flake: test_lock_note_text_tamper_fails errors on temp-dir cleanup (Directory not empty)
- **Issue #418** (closed): sim: reject malformed check definitions before a PVT run
- **Issue #378** (closed): Protect frozen DUT netlist snapshots with the append-only evidence guard
- **Issue #374** (closed): sim: phase 2 of #366 - route current-limit, enable-shutdown, soft-start, soft-start-loop-gain grid drivers through klt_batch

### 2026-10-14

- **Issue #293** (closed): README: embed the fleet burndown chart (one line)

### 2026-10-13

- **PR #400**: ci: fail when README T1 tier/count prose disagrees with the verdict of record
- **Issue #398** (closed): ci: fail when README T1 tier/count prose disagrees with signoff/records/t1-tier-report.json

### 2026-10-12

- **PR #423**: sim: make append-only record writes atomic under concurrent writers
- **PR #421**: fix(sim): fail closed on non-finite measurements and statistics (#420)
- **PR #417**: spec: extend the amendment guard to ratified README notes
- **PR #415**: fix(ci): size nightly startup smoke budget from measurement (#409)
- **PR #414**: fix(ci): cover top-level layout/records in host-path guard (#413)
- **PR #412**: fix(sim): require complete unique stability-matrix coverage before row PASS
- **Issue #422** (closed): sim: make append-only record writes atomic under concurrent writers
- **Issue #420** (closed): sim: prevent measurement overflow from silently passing spread checks
- **Issue #416** (closed): spec: extend the amendment guard to ratified README notes
- **Issue #413** (closed): ci: include top-level layout records in the host-path evidence guard
- **Issue #411** (closed): Auditor: CI reader counts superseded cancelled checks as failures
- **Issue #410** (closed): Require complete, unique stability-matrix coverage before the characterization row can PASS
- **Issue #409** (closed): Build/runtime failure on main: nightly startup smoke times out after 300 seconds

### 2026-10-10

- **PR #407**: sim: reject failed ngspice runs even when all generic PVT measurements parse
- **Issue #406** (closed): sim: reject failed ngspice runs even when all generic PVT measurements parse

### 2026-10-09

- **PR #404**: ci: pin the ratified README spec table behind a lock and DR amendments
- **PR #403**: ci: harden ci.yml (permissions, concurrency, timeouts, pin uv/volare)
- **Issue #397** (closed): ci: pin the ratified README spec table so a row cannot change without a decision record
- **Issue #402** (closed): ci: harden ci.yml (least-privilege permissions, concurrency, timeouts, pin uv/volare)

### 2026-10-08

- **PR #394**: Bind characterization freshness to the designated DUT
- **PR #392**: spec: index design citations of unratified decision records (#387)
- **PR #389**: spec: DR-0038 resolves error_amp reuse 'evaluate' (keep own)
- **PR #386**: test: golden-record unit tests for the sim rollup scripts
- **PR #385**: docs: README repository layout lists every tracked top-level path (#383)
- **PR #382**: ci: adopt correctness-only ruff (F+E9) lint gate
- **PR #379**: Dedupe gen_gds helpers: route divider and testcell through gen_gds_common (#370)
- **PR #375**: sim(loop-stability): cap local jobs at 2, require explicit --backend local (Part of #366)
- **PR #373**: fix(sim): stop embedding absolute host paths in records (#365)
- **PR #372**: ci: enforce append-only evidence rule at PR level
- **PR #369**: Generate status index for spec/decision-records (#362)
- **PR #368**: docs(signoff): README reflects the two drawn layout cells (Part of #79)
- **PR #364**: Enforce pinned xschem 3.4.7 in netlist export (#361)
- **PR #360**: sim(soft-start): bias-acquisition characterization of both DR-0037 servos (#352)
- **Issue #393** (closed): Bind characterization freshness to the designated DUT
- **Issue #387** (closed): Cross-check design/ schematic DR citations against decision-record status (surface load-bearing unratified records)
- **Issue #384** (closed): Resolve reuse.lock.json 'evaluate' for error_amp vs gf180-opamp with a decision record
- **Issue #381** (closed): Unit-test the sim rollup scripts (summarize.py / peak_analyze.py) against committed raw logs
- **Issue #383** (closed): README: Repository layout block omits signoff/, ratification/, docs/, reuse.lock.json
- **Issue #377** (closed): ci: adopt a correctness-only Python lint gate (ruff F+E9) in place of the no-op lint script
- **Issue #370** (closed): Dedupe gen_gds helpers: route divider and testcell through gen_gds_common.py
- **Issue #365** (closed): sim harness: records embed absolute host paths (home dirs, worktree paths) into public append-only evidence
- **Issue #371** (closed): ci: enforce sim/ append-only evidence rule at PR level (no modify/delete/rename of committed records)
- **Issue #362** (closed): Generate a status index for spec/decision-records (23 of 36 records are still 'proposed')
- **Issue #361** (closed): design/netlist.py --check is unwired and cannot distinguish a stale netlist from a different xschem build (pin: 3.4.7)
- **Issue #357** (closed): Auditor Capability Request: Python runtime missing on audit host
- **Issue #352** (closed): Investigate the gmin-stepping 'nonconvergence' diagnostic on the DR-0037 self-biased servo (possible zero-current operating point)

