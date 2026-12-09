## Why change solo 8s scoring?

The current bot compares each player’s hidden rating with the average hidden rating of all eight players, then applies that player’s expected result to a separate public SR total. Two teammates can win the same series and receive very different payouts. In the final match of the exported season, the four winners received **+10, +2, +12 and +9**. The ten-game placement award, daily loss forgiveness and inactivity deductions also affect where players appear on the leaderboard.

## How the new scoring works

- **One public rating.** Everyone starts a fresh solo season at **350 SR**. The bot uses that same rating to predict matches and order the leaderboard. Players get a numbered rank after their first result. Solo SR changes only when they play. There is no tenth-game jump, daily free loss or inactivity deduction.
- **One forecast per team.** Once the captain draft or automatic team selection finishes, the bot compares the sums of the two four-player teams’ public ratings. It saves the forecast for that match and shows both sides their possible gain and loss. Another match finishing before this one cannot change the quoted payout.
- **One payout per side.** If a team’s win probability is `p`, each teammate gains `20 × (1 − p)` for a win or loses `20 × p` for a loss. Each opponent gets the opposite change. The bot stores full precision and rounds the shared change for the Discord card.

| Team’s pregame chance | SR per teammate for a win | SR per teammate for a loss |
| --- | ---: | ---: |
| 50% | +10 | −10 |
| 60% | +8 | −12 |
| 80% | +4 | −16 |

**Where the percentage comes from.** Each player has an uncertainty estimate `σ = 100 / √(1 + games_played / 10)`. Divide the difference between the teams’ total SR by `√(sum of (100² + σ²) across all eight players)`, then apply the standard normal cumulative distribution function to get the first team’s probability. The other team gets the remaining probability. Equal team totals always give 50/50. The fixed 100 represents variation in performance from one match to the next.

**Newcomers count from game one.** Their starting estimate carries more uncertainty. With otherwise identical ratings, that uncertainty pulls an uneven matchup’s forecast closer to 50%. It affects the odds for everyone in the match. A newcomer and a veteran on the same side still receive the same payout. The [scoring guide](https://github.com/eZe-jreyes334/discord-lambda-8s-test/blob/skill-rating-overhaul/docs/RATING_V2.md#solo-4v4) gives the full probability formula and constants.

## Drafts, leaderboards and result reporting

With captains assigned, the six remaining picks follow A, B, B, A, A, B. Automatic team selection can also balance the eight queued players. Waitlists, map hosts and brackets remain available. The solo leaderboard shows SR, record and rank. Premade teams have a separate leaderboard and rating model with their own qualification rules. Solo results apply only to the eight players who participated. The scoring inputs are the rosters, their ratings and games played, and which team won. Individual kills and scoreboard stats do not enter the update.

Solo players show Recruit until they complete their first match. Then the badge uses the rounded SR on the card. Bronze is below 275, Silver is 275–324, Gold is 325–374, Diamond is 375–424, GrandMaster is 425–474, Celestial is 475–524, Eternity is 525–574 and OneAboveAll starts at 575. Premade teams continue to use their original 100-point bands.

Each match has a stable ID. A DynamoDB transaction records the new ratings, a permanent match receipt and the queue update together. A duplicate report cannot award points a second time. The solo results card reads the recorded payout, including when a newer match has already changed someone's SR. A bracket result rechecks the deciding votes before scoring. A result from an older lobby that lacks a saved forecast labels the odds as calculated at scoring. Discord message delivery is separate from the database transaction.

## What was verified

- Replayed **118 completed 4v4 series** from the October 31 reset and checked **all 944 player awards** against an independent calculation. The final match priced the winning team at **59.8%**, so all four would have received **+8** on the card. Across the replay, the eight players’ changes summed to zero each match.
- Applied both sets of badge thresholds to the same 50 final solo ratings. The previous bands put 43 players in Diamond. The new solo bands gave 10 Silver, 32 Gold, 7 Diamond and 1 Celestial.
- The test matrix runs on **Python 3.9 and 3.12**. It covers the scoring formula, newcomers, draft odds, leaderboard and waitlist displays, duplicate and conflicting results, bracket votes, replay validation and database transactions. The replay verifies the payouts on real rosters. Its forecast accuracy on this sample was about the same as predicting 50% for every match.
- Production AWS permissions and a live Discord lobby still need verification in the owner’s environment.

## Deployment and existing standings

- Merging into `master` triggers the production Lambda workflow. On a first rollout, the bot saves season standings and one permanent receipt per match in the existing `QueueTableProd`. It uses a reserved partition for each Discord server, so ordinary lobby lookups only see lobbies. Leave `RATING_TABLE` unset. The deployment checks the table's existing keys and status.
- An installation already using a dedicated ratings table keeps that table and its receipts through its existing `RATING_TABLE` setting. A storage change does not copy history. Use a fresh `RATING_SOLO_SEASON` if an earlier joint-model solo snapshot exists. Keep the premade `RATING_SEASON` to carry that ladder forward.
- Run a staging match and retry its result to confirm the Lambda role can update the standings and queue together and that the retry leaves SR unchanged. Finish active lobbies before the production merge.
- The release packages tracked source, retains the previous dependency layer for rollback, and preserves unrelated Lambda settings and layers.
- A fresh solo season starts everyone at 350. **Merging does not import the 118 games.** To keep this season, map roster names to stable Discord player IDs, include any later games, and review the offline replay before installing the snapshot and its match receipts while scoring is paused. The old records remain available for rollback.

[Deployment, migration and rollback instructions](https://github.com/eZe-jreyes334/discord-lambda-8s-test/blob/skill-rating-overhaul/docs/RATING_V2.md#storage-migration-deployment-and-rollback)
