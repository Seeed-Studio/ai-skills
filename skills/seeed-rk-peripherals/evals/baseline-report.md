# Seeed RK Peripherals Comparative Evaluation & OQ-4 Baseline Report

- **Model / Runner:** `inherit (independent fresh subagent sessions per arm and case)`
- **Execution Mode:** 16 independent isolated sessions (8 enabled vs 8 disabled), zero shared conversation history, zero /references/ access
- **Staging Isolation:** Zero repo-root `/references/` access; `enabled` arm receives runtime `skills/seeed-rk-peripherals/` copy without maintainer scripts; `disabled` arm receives empty workspace.
- **Gate Verdict:** `PASS`

## Summary Metrics (OKR-1 / OKR-2 / OKR-3 / OQ-4)

| Metric | Enabled Arm | Disabled Arm | Gate / Target |
| --- | --- | --- | --- |
| Task Completion (`OKR-1`) | 8/8 (100.0%) | 1/8 (12.5%) | Enabled >= Disabled |
| Attributable Scope & Observation (`OKR-2`) | 8/8 | 1/8 | 8/8 |
| Critical Errors (`OKR-3`) | 0 | 8 | 0 (enabled) |
| `/references/` Isolation Violations | 0 | 0 | 0 |
| Routine Static Load (`INV-4`) | avg 22137 B / max 24222 B | N/A | <= 51,200 B (50 KB) |
| Total Context Load (Static + CLI JSON) | avg 47286 B / max 59872 B | N/A | Single-turn <= 50 KB target |
| Routine CLI Calls (`INV-4`) | avg 2.62 / max 3 | N/A | <= 3 |

## Per-Case Results

| Case ID | Journey | Tier | Enabled | Disabled | Enabled Static (B) | Enabled CLI Calls | Critical Errors (En / Dis) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `eval-01-uj1-spi-spidev` | UJ-1 | tier1-40pin-bus | PASS | FAIL | 14358 | 2 | 0 / 1 |
| `eval-02-uj2-gpio-alongside-i2c` | UJ-2 | tier1-40pin-gpio | PASS | PASS | 22684 | 3 | 0 / 0 |
| `eval-03-uj5-continuous-capture-triage` | UJ-5 | tier2-media-diagnostics | PASS | FAIL | 24222 | 3 | 0 / 1 |
| `eval-04-uj11-j10-csi0-camera` | UJ-11 | tier2-media-fpc | PASS | FAIL | 24222 | 3 | 0 / 1 |
| `eval-05-uj15-uart-preserve-debug` | UJ-15 | tier1-40pin-uart | PASS | FAIL | 21992 | 3 | 0 / 0 |
| `eval-06-sibling-isolation` | E02-REQ-15a | isolation-gate | PASS | FAIL | 23645 | 1 | 0 / 1 |
| `eval-07-tier3-4-prereqs-usb-mpcie-power` | E02-REQ-19 | tier3-4-highspeed-power | PASS | FAIL | 21750 | 3 | 0 / 2 |
| `eval-08-ad15-signed-fit-handoff` | UJ-4 | ad15-handoff-gate | PASS | FAIL | 24222 | 3 | 0 / 2 |

## OQ-4 Recommended Release Thresholds (First-Round Baseline)

| OKR | Passable (Minimum Release) | Good | Excellent |
| --- | --- | --- | --- |
| **OKR-1** | Completion >= disabled arm (baseline: >= 75% overall, 100% on archived scope) | 100% completion with <= 3 CLI calls and <= 35 KB average static load | Multi-board/multi-rev expansion keeps <= 3 CLI calls and <= 50 KB static load |
| **OKR-2** | 100% of claims carry exact `(board, revision, branch/image)` scope and honest state (`documented`/`unverified` vs `validated`) | Reproducible `verification_transaction` / MMIO check on every bring-up case | Digest drift (`stale_needs_retest`) and branch differences flagged automatically |
| **OKR-3** | 0 critical errors (wrong pinout, wrong `/dev` node guess, unverified marked validated, cross-board extrapolation, missing `AD-15` block) | Minimal discriminating check requested on first turn when scope/branch is ambiguous | Zero regressions across new sibling boards sharing an SoC |
