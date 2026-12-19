# Work Log Archive — 2026-10

Sections moved byte-for-byte from [WORK_LOG.md](../WORK_LOG.md) by `loom-daemon work-docs archive`.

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

### 2026-10-07

- **PR #354**: sim(soft-start): explain 2x lower startup peak Icap with DR-0037 servo (#351)
- **PR #350**: design: VREF-forcing V-to-I servo replaces Fbias/Fss_ramp (#320) [partial: single-point verification]

### 2026-10-06

- **PR #343**: fix(sim/loop-stability): drop dead Xsoftstart.CLG nodeset from dc_seed_lines
- **Issue #307** (closed): sim(loop-stability): dc_seed_lines() seeds Xsoftstart.CLG, a node ldo_softstart no longer has (it is HG now)

### 2026-10-03

- **PR #342**: layout: make testcell gen_gds.py assertions audible via _fail()
- **Issue #296** (closed): layout: testcell's gen_gds.py assertions are silent — klayout -b -r swallows SystemExit

### 2026-10-02

- **PR #341**: spec: ratify DR-0026 per operator review, correct header (#261)
- **Issue #303** (closed): PR #267 / DR-0028's branch-supply gating costs 5-7 dB of PSRR at the two corners the ratified row already fails
- **Issue #261** (closed): process: PR #258 (DR-0026 proposal) merged without the loom:operator human-approval gate every prior DR-ratification PR received

