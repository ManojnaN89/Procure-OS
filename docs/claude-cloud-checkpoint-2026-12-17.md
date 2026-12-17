# ProcureOS checkpoint for Claude Code on the web

17 December 2026 · Follow-up to the VS Code session **Autopilot step 0 setup**

## What was fixed

The 16 December full run passed 203 of 218 evals and recorded 15 failures. The VS Code session lost OAuth authentication before it could report the results. This checkpoint builds on the same retest baseline and adds evaluation fixes and a Clients authentication correction.

- Every eval now starts with the default pinned business date. A scenario that advances the clock can no longer affect the next scenario. This cleared the demo setup, MRP, delegation, delivery date and stock-check failures seen in the earlier shared run.
- E159 now assigns the two synthetic bills to distinct authorisers. The current Apex fixture assigned both cost centres to the same person. The eval verifies both that an authoriser can open their bill and that access to the other bill is refused.
- The pricing eval helper renews its login if a cached access token has expired. The regression for an expired login confirmed that it signs in once and reuses the new token while it remains valid.

- Signed-out requests to the Clients endpoints now receive `401 Login required`, including when the development super admin feature is off. Client management still requires a valid, unswitched platform administrator session.

## Verification

- **50 of 50 selected evals passed**. The selection included every previous failure and 35 samples from the 203 previous passes. Samples covered the main flow and a cross-section of approvals, sourcing, supplier selection, stock, invoicing, cutover and payments. The 218-case suite was last run on 16 December.
- A separate run passed **84 application tests** for read permissions, client access and approvals after the Clients fix. Backend lint and mypy passed. The repository-wide format check still flags the existing formatting in `tests/test_autopilot_demand.py` and `tests/test_rfq_confirmation.py`.
- Previously failed evals now passing: `E59`, `E159`, `E200`, `E202`, `E203`, `E204`, `E205`, `E206`, `E210`, `E213`, `E216`, `E217`, `E230`, `E234`, `E243`.
- Previously passing evals sampled: `E01`, `E06`, `E27`, `E33`, `E39`, `E49`, `E73`, `E81`, `E83`, `E85`, `E97`, `E103`, `E111`, `E113`, `E121`, `E122`, `E132`, `E155`, `E156`, `E160`, `E167`, `E172`, `E180`, `E182`, `E221`, `E237`, `E238`, `E252`, `E253`, `E254`, `E350`, `E356`, `E360`, `E361`, `E363`.

### B1 browser walkthrough

On the fresh Apex demo, RM-06 was ₹38 per unit. The guide's 1,388 units estimated ₹52,744. Using 1,315 units gave a ₹49,970 estimate. Operations submitted the request, the Manager allowed the held need through Exceptions, and the resulting ₹48,450 purchase request approved automatically. It had no pending approval step and no row in the Manager's Approvals list.

Choose the B1 quantity using the unit price displayed on the current demo. The test case requires a value under ₹50,000.

## Git references

| Reference | What it contains |
| --- | --- |
| `serve8011` / `7618b62c338f9a0ecb74d90eef4373af86dad3ac` | Application snapshot used for the December 16 manual test instance. |
| `e34-fix` / `081f69f4435bf1af84299769f511bc5d5013634d` | Original retest baseline. Compared with `serve8011`, only two eval files differ. |
| `codex/claude-cloud-checkpoint-2026-12-17` | The retest baseline, the fixes, and this handoff. |

## Continue in Claude Code on the web

1. Have the repository owner review and push the checkpoint branch to the intended GitHub repository. The configured remote is `ManojnaN89/Procure-OS`. The branch carries the local retest baseline and its history.
2. Open Claude Code on the web and select the repository and checkpoint branch. Read `CLAUDE.md` and `evals/README.md` for the environment and test commands. The Windows test environment and its databases are local to the original machine.
3. The remaining product decision is whether to skip suppliers without a price on file for a bearing line when at least two suppliers already have one. The proposal was to broaden the search only when fewer than two suppliers have a price on file. Confirm that rule with the owner before changing it.

> Read `docs/claude-cloud-checkpoint-2026-12-17.md` and `CLAUDE.md` to continue ProcureOS from this checkpoint. Use the recorded test coverage as the baseline. The supplier-selection proposal is still pending my decision.
