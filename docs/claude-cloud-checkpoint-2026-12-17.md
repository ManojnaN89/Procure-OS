# ProcureOS checkpoint for Claude Code on the web

17 December 2026 · Handoff from the VS Code session **Autopilot step 0 setup**

## Where work stopped

The 16 December run finished after the VS Code session lost OAuth authentication. B1 was the next manual acceptance check. The supplier-selection proposal was still open. This checkpoint records the existing state and does not change the application.

| Reference | What it contains |
| --- | --- |
| `serve8011` / `7618b62c338f9a0ecb74d90eef4373af86dad3ac` | The application snapshot used for the December 16 manual test instance. |
| `e34-fix` / `081f69f4435bf1af84299769f511bc5d5013634d` | The full retest baseline and the parent of this checkpoint. Compared with `serve8011`, only `evals/run.py` and `evals/block4.py` differ. The runner cleans up after a crashed check, and the order check finds the Manager in Apex. |
| `phase1-core` / `0be405455fb9984e311e78ca3ec77485400e4e84` | The original local checkout. It is behind the retest baseline. |

## Verified evidence

- The latest full suite finished at **21:50 IST on 16 December**. Lane 0 passed **98/109** and lane 1 passed **105/109**, for **203/218 overall**. The preceding 218-check run passed **175/218**. Of its 43 failures, 30 cleared, 13 repeated, and 2 failures appeared in the new run.
- **E33 passed**, covering the demo request-to-payment flow. **E350 passed**, covering the approval threshold. The manual guide recorded Part A passing and B1 pending. The original port 8011 had no listener when the checkpoint was recovered.
- Repeated failures were **E159, E200, E202, E203, E204, E205, E206, E210, E213, E216, E217, E234, E243**. The two new failures were **E59 and E230**.
- The raw reports and logs are on the original machine under `C:/CBC/codex-work/shards/evfull/`, with the earlier run under `run1-16dec/`. The manual guide is `C:/CBC/PRPO-plan/Test-Guide-16-Dec.md`. The relevant evidence and B1 steps are recorded here for the cloud session.

## Next steps

1. **Start from the checkpoint branch.** Read `CLAUDE.md` and `evals/README.md`. Set up an isolated development database using the checked-in examples and synthetic Apex demo data. The Windows virtual environment, test databases, and local `8011` instance are machine-specific.
2. **Review E159 first.** The full retest again reported an unexpected success response in a bill-access check that previously passed alone. Review the expected permissions, the check's setup, and the application's authorization path. Treat the report as an unresolved access-control finding.
3. **Group the remaining failures before a full rerun.** E200, E202, E203, E204, E205 and E206 share the demo setup error `no ready line`. E210 and E213 also report missing flow records. E216 and E217 report date validation, E230 disagrees with the expected D-5 delivery calculation, and E234 and E243 disagree with stock messages. E59 ran for roughly 49 minutes before a request returned an expired-token error. Run focused checks to distinguish setup or evaluation problems from application defects.
4. **Complete manual B1 on a test instance.** As Operations at Apex, request `RM-06`, quantity `1388`. At ₹36 per unit that is ₹49,968. If flagged as a possible repeat, have the Manager allow the repeat. Expect the request to approve automatically after the repeat check and stay out of the Manager's Approvals.
5. **Keep the supplier-selection decision open.** The proposal was to skip suppliers such as Deccan Castings for a bearing line when at least two suppliers already have a price on file, and broaden the search when fewer than two have one. Confirm that rule with the owner before changing it.

## Start the cloud session

Have the repository owner review and push `codex/claude-cloud-checkpoint-2026-12-17` to the intended GitHub repository. The configured `origin` is `ManojnaN89/Procure-OS`. This branch carries the local retest baseline and its history as well as this handoff. In Claude Code on the web, select that repository and branch and start a new cloud session.

> Read `docs/claude-cloud-checkpoint-2026-12-17.md` and `CLAUDE.md`. Continue the ProcureOS work from this checkpoint. Start by confirming the cloud test environment and reviewing E159 defensively. Then group the remaining eval failures and verify B1 on a test instance. Leave the supplier-selection rule pending my decision.
