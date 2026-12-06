# Work Log Archive — 2026-10

Sections moved byte-for-byte from [WORK_LOG.md](../WORK_LOG.md) by `loom-daemon work-docs archive`.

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

