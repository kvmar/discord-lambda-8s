## Why this change

The goal is for the 8s leaderboard to reflect estimated skill in a small group of 15–25 recurring players, even when people play different numbers of matches. The current public SR adds up points separately from TrueSkill and includes daily loss forgiveness, placement jumps, and inactivity deductions. Those rules can reward playing more without providing equivalent evidence of better skill.

## Rating changes

- Solo 4v4 uses one public rating per player, starting at 350. Win odds use the final rosters and a confidence estimate that depends on each player's completed games.
- Everyone on the winning side receives the same signed SR change. Each opponent loses that amount. Store updates at full precision and round the shared change for display. A player in their first game and a veteran on the same team earn the same payout.
- Solo players receive a numbered rank after game one. There is no placement award, loss forgiveness or inactivity deduction. Ratings change only for the eight participants.
- Premade team ratings retain the joint Gaussian model in their own namespace, including its confidence and qualification rules. Both ladders keep their existing rank icons.

## Matchmaking and existing features

- Automatic teams evaluate all 35 unique 4v4 splits and use recent teammate repetition to break ties among similarly balanced options.
- Captain selection favors similar estimated skill and considers previous captain assignments.
- Preserve queues, waitlists, snake drafts, premade teams, brackets, leaderboard pagination, and map-host assignments.
- Require valid, unique rosters; reject stale buttons, invalid draft picks, and incorrect picking turns. Match buttons identify the specific match instead of only a reusable queue.
- Reserve premade teams atomically so concurrent starts cannot book the same team twice.
- Preserve upstream #84 and #85, including queue/results-channel repairs and saved per-map hosts. The branch is based on upstream master `956d11c`.

## Reliability and storage

- Store ratings in versioned, guild-specific snapshots with a permanent receipt for each completed match.
- Commit ratings, the receipt, and the queue transition together. Premade results also return both teams to idle in that transaction.
- Prevent retries, conflicting reports, and concurrent updates from rating one match twice. Bracket advancement retries reuse the saved result.
- Remove hardcoded guild overrides, follow database query pagination, and fix version handling after failed conditional saves.
- Keep legacy rating values intact for rollback.
- Record pending notifications when Discord delivery fails. Discord messages and tournament-wide championship side effects are still outside the rating transaction and may require reconciliation.

## Historical validation of the joint model

These results refer to the earlier branch. Check the current solo rule separately with the [offline replay and repository test commands](RATING_V2.md#reproduction-and-validation).

- **240 tests passed on both Python 3.9 and 3.12 in [GitHub Actions](https://github.com/eZe-jreyes334/discord-lambda-8s-test/actions/runs/41693948786):** 176 historical/upstream reference tests and 64 production-default tests using real rating math, emulated DynamoDB, and configuration checks. The production suite runs without a mode flag. No tests failed or were skipped.
- Compare legacy behavior, default TrueSkill, OpenSkill variants, and joint-model settings across **3,456 held-out model/scenario runs**.
- In **300 targeted simulations**, a strong player with 25 games ranked above an average player with 200 games every time. Ten forced wins remained provisional.
- The selected model had approximately **1.8% lower log loss** than default TrueSkill on the held-out synthetic set. It did not win every scenario, and its uncertainty intervals were conservative.
- Include all numerical results and reproduction scripts. These are synthetic findings, not proof of performance on the actual community; no production history was available.

## Deployment and rollback

Solo uses the shared-payout rule, while premade teams continue on the joint model. If the guild has an existing joint-model solo snapshot, select a fresh `RATING_SOLO_SEASON` and preserve the existing `RATING_SEASON` for premade teams.

Before deployment, provision the dedicated DynamoDB rating table and permissions, finish/cancel active lobbies, and set `RATING_TABLE` and `RATING_SEASON` in the DEV/PROD GitHub environment. Both workflows check that the table is ACTIVE with the required String keys before changing Lambda. Source deployment waits for dependencies. Missing configuration fails clearly instead of falling back to the old system. Merging to master triggers the existing production workflow, so storage and IAM must be prepared first. The deployment identity needs `dynamodb:DescribeTable` for the check; the runtime role needs the permissions documented in the migration guide.

Without trustworthy history, the new season starts from the same prior for everyone. The offline replay tool can produce a reviewed snapshot and receipt bundle from chronological outcomes; existing SR alone cannot reconstruct that history. Rollback requires restoring the previous application release and configuration. Old values remain available, but new-system results are not automatically backfilled into them.

See `docs/RATING_V2.md` for the full audit, formulas, migration, and rollback procedure, and `docs/VALIDATION.md` for the comparisons, evidence archive, and limitations. Staging and authorized real-match validation remain before production activation.
