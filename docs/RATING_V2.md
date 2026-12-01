# CoD 8s skill rating replacement

Source audited: `eZe-jreyes334/discord-lambda-8s-test`, GitHub commit
`8715e2c8af661cc6469f3343a186b01a8b2c93a4` (November 3, 2026).
Before opening the upstream PR, integrated Kumar's current master at
`956d11cec5915ee48a5dd669df54ae6b8abcc1ae`, preserving PRs #84 and #85
(queue/result-channel repairs, numeric normalization, and map-host assignments).
Development and validation used a local source snapshot. No production database,
credentials, or historical match results were accessed during that work.
Deploying this release activates the new SR system. The rollout below covers
both a fresh season and an optional import of reviewed historical results.

## Solo 4v4

In the `solo` namespace each player starts at 350 SR. The captain draft or automatic team selection establishes the two rosters. The bot uses those players' public ratings at full precision to calculate one pregame win probability per side. Each player earns a numbered rank after their first completed game. Time away costs zero SR.

For player `i`, let `r_i` be their SR and `n_i` their games played before the result. A newcomer's rating has greater uncertainty. The defaults are

```text
sigma_i = 100 / sqrt(1 + n_i / 10)
variance = sum(100^2 + sigma_i^2 for all eight players)
p_A = Phi((sum(r_i on A) - sum(r_i on B)) / sqrt(variance))
```

`Phi` is the standard normal cumulative distribution function. The fixed 100 in the variance represents performance variation per player. Equal team totals give both sides 50%. With unequal totals, greater uncertainty brings the prediction closer to 50%. The confidence schedule is a modeling assumption that can be checked against future games.

Team A's change is `20 * (result_A - p_A)`, where `result_A` is 1 for a win and 0 for a loss. Apply this change to all four players on A and its negative to each opponent. At 60% odds a win earns each member of A 8 SR, and a loss costs each member 12 SR. Store full precision, including any rating below zero, and round the posted team change once per side. The difference between two independently rounded public SR totals can differ from the posted change by one point. Other players' ratings stay fixed. An inactive label appears after 28 days away.

To trial the rule beside a live ladder, replay the same captain-picked rosters in a test environment or with the offline command below. Keep a stable match ID, UTC Unix timestamp and player IDs for each result. Compare the odds recorded before each game with its eventual winner. Verify that everyone on the same team received the same signed change, each player earned a rank after one game, and a retry of the same match left all eight ratings intact.

### Solo badges

A player shows Recruit until their first completed solo match. After that result, the badge follows the **rounded SR displayed on Discord**. The leaderboard orders players by their full-precision rating. The 350 SR starting point lies in the middle of Gold.

| Solo badge | Displayed SR |
| --- | ---: |
| Bronze | Below 275 |
| Silver | 275–324 |
| Gold | 325–374 |
| Diamond | 375–424 |
| GrandMaster | 425–474 |
| Celestial | 475–524 |
| Eternity | 525–574 |
| OneAboveAll | 575 and above |

At the end of the 118-series replay, the previous 100-point bands put 43 of 50 players in Diamond. Applying the solo bands to the same final ratings gave 10 Silver, 32 Gold, 7 Diamond and 1 Celestial. The number of wins needed to reach a threshold depends on each match's pregame odds.

## Premade teams

In the `team` namespace a premade team is one rated entity. Its estimate uses the joint Gaussian team-probit model described below. Public SR displays the posterior mean by default. Competitive rank requires 20 team games and `sigma <= 6`. The leaderboard shows provisional teams with their current SR. An existing premade season can continue when a new solo season starts.

`RATING_SYSTEM=legacy` is rejected. The former `v2` setting continues to select the namespace-specific rating rules.

Season standings and match receipts use the existing queue table by default.
Both deployment workflows check the selected table's ACTIVE status and String
partition/sort keys before changing Lambda dependencies or source. Installations
with an existing dedicated `RATING_TABLE` can keep using it. Legacy player
fields remain available when restoring a previous release.

## Confirmed audit findings

| Area | Confirmed behavior and consequence | Change |
|---|---|---|
| Leaderboard | Sorted accumulated, inactivity-adjusted `sr`, not estimated ability | v2 reads one authoritative skill snapshot |
| Free daily loss | At even odds, one win and one forgiven loss nets +10 SR | On the shared solo ladder an even matchup pays +10 or −10 to each participant |
| Inactivity | After seven days, subtracts 10 SR/day; returning matches commit the decay | No direct SR decay; show inactive after 28 days |
| Win odds | Each player compared to the average conservative rating of all eight players | Probability of one team's summed performance exceeding the other |
| Custom K | Multiplies updated mu but leaves sigma from a different posterior | Solo uses one payout scale per match. Premade teams use the joint update |
| Scale mismatch | `elo > 1800/2100` checks use raw mu, normally around 25 | Removed from v2 entirely |
| Placement | Tenth solo game/first premade game seeds a band midpoint with Diamond cap | Solo ranks start at game one. Premade qualification does not overwrite SR |
| Rank gaps | Inclusive ranges leave 99.5, 199.5, etc. unmatched and return the highest rank | Every displayed SR has a band. The top badge starts at 575 for solo and 700 for premade teams |
| Solo result | Clears queue before rating; rates even when the clear's conditional write fails | v2 snapshot, receipt and queue transition in one transaction |
| Player saves | Eight independent writes can partially succeed; conditional conflicts ignored | v2 never writes eight separate rating records |
| Team result | Rates before clearing, with separate team status writes | Team snapshot, receipt, queue and both statuses committed together |
| Bracket retry | Rates again inside the metadata retry loop | Permanent match receipt; bracket retries reuse the committed outcome |
| Server isolation | Player/queue DAOs silently rewrite every guild ID to one hardcoded ID | Use the requested guild; existing original-guild data stays there |
| Stale buttons | Match buttons identify a reusable queue, not a particular match | v2 result, cancel and draft buttons include a persisted match UUID |
| Draft validation | A forged/stale pick can repeat a player or pick someone outside the queue | Reject invalid picks, wrong turn, stale lobby and duplicate roster entries |
| Match start | Repeated starts can append teams; >8 players can be silently truncated | Require eight unique participants and an unused lobby |
| Premade start | Reused truncated team-based lobby ID, non-atomic team reservations | Unique lobby IDs; v2 reserves both teams atomically |
| DAO concurrency | Mutates the local version before a failed conditional save; version zero writes unconditionally | Advance version on success; new records use create-only conditions |
| Queries | Player/team guild-index queries stop after the first page | Follow DynamoDB pagination |
| Tests | Global mocks replace both TrueSkill and boto3 | Separate real-math/emulated-transaction test suite |

The old `ELO_SYSTEM_IMPROVEMENTS.md` presented unsupported research claims and
an incomplete, mathematically incorrect Glicko-2 sketch. It has been replaced.
The earlier assertions about top-rank exclusivity and 15–20-game convergence
were not evidence that the old implementation achieved those outcomes.

## Earlier joint-model evaluation

| Approach | Fit for this bot | Evaluation/decision |
|---|---|---|
| Original TrueSkill | Native changing-team outcome model; already a dependency | Benchmarked unmodified with its standard dynamics; strong simple baseline |
| TrueSkill 2 | Additional telemetry, squads, modes and fitted parameters can help | Research reviewed; not implemented without the required reliable data and estimation pipeline |
| OpenSkill Plackett–Luce | Practical Bayesian approximation, team support | Benchmarked official implementation; two-team results coincide with its Bradley–Terry full model here |
| OpenSkill Bradley–Terry full | Logistic performance comparison with regularized skill estimates | Benchmarked; not a separate advantage over PL in this two-team experiment |
| Glicko-2 | Well-defined head-to-head rating periods | Research reviewed; no native individual attribution for changing four-player teams. No fabricated "team Glicko-2" benchmark |
| Joint Bayesian team-probit | Same simple outcome likelihood; retains unresolved teammate correlations | Selected, with empirical sensitivity checks and analytical invariant tests |
| Learned hierarchical skill/squad effects | Could model role, persistent squad synergy or population hyperparameters | Too many weakly identified parameters for current data; defer until history supports validation |
| Ad hoc hybrid bonuses | Easy to build but changes the meaning of mu/sigma | Rejected experience multipliers, point grants, K/D bonuses and arbitrary confidence penalties |

Selection is based on synthetic development experiments, interpretability, the
fixed-teammate uncertainty invariant, and integration cost. Synthetic accuracy
is **not measured accuracy on this CoD community**. OpenSkill/default TrueSkill
were compared at documented defaults, not exhaustively tuned to these generators.
This is not proof that the selected model dominates every implementation/dataset.

## Joint-model formulas and defaults

This section documents the premade team engine and the historical solo configuration used in the joint-model benchmarks. Current solo matches use the [shared payout](#solo-4v4).

For a guild and rating namespace, keep a skill vector `m` and covariance `C`.
New players start with `mu=25`, `sigma=25/3`, independent of existing players.
The prior anchors the scale: results establish relative ability, not an external
worldwide skill standard.

For team A versus B, `x_i = +1` on A, `-1` on B, and `0` otherwise.
Performance noise is `beta=25/6` per player. With elapsed calendar days `dt`:

```text
C_prior = C + 0.25 * dt * I
c²      = xᵀ C_prior x + 8 beta²        (historical 4v4 benchmark)
P(A wins) = Phi(xᵀ m / c)
```

Orient `x` toward the actual winning team for the update, and set:

```text
t = xᵀ m / c
v = phi(t) / Phi(t)
w = v * (v + t)
m_new = m + (C_prior x / c) * v
C_new = C_prior - ((C_prior x)(C_prior x)ᵀ / c²) * w
```

`phi`/`Phi` are the standard normal density/CDF. The one-observation Gaussian
posterior moments are exact given the current Gaussian approximation. Repeated
updates approximate the increasingly non-Gaussian posterior. Extreme upsets use
an asymptotic inverse-Mills-ratio calculation, with tests for numerical stability.

Each premade team is a separate rated entity in namespace `team`; its likelihood
uses `2 beta²` for two entities. It never changes solo ratings. A stable team ID
continues to represent that team when its roster is edited; a future roster-version
policy may be appropriate if teams replace most of their members.

```text
SkillScore = mu - lambda * sigma, with lambda = 0 by default
SR = max(0, round(350 + 20 * (SkillScore - 25)))
rank_index = clamp(floor(SR / 100), 0, 7)
```

The leaderboard sorts on unrounded `SkillScore`, not stored/cumulative SR and
not match count. Equal estimates share a position. Provisional/limited-evidence
players remain visible after qualified players, without a competitive position.
Premade qualification requires at least 20 matches and sigma <=6. Premade teams use
the original eight icons and 100-point badge bands, with the highest starting at 700.
The center/scale are presentation choices; calibrate them only with a reviewed
season change, not to force someone into the top tier.

The development grid compared lambda in `{0,.25,.5,1,2,3}`. Large deductions
increased activity-related disadvantage. Ranking by mu avoids turning uncertainty
reduction into point earnings. Qualification and visible uncertainty handle the
small-sample tradeoff instead. A conservative score remains configurable in a
new state's `Config`, but is not the deployed default.

Read-only leaderboard views do not age/change ratings. At the next result,
elapsed-time uncertainty grows before conditioning on the result. This does not
reduce mu by itself or grant points for playing. Related players' means can change
without participating when later results provide information about earlier shared
results; this is a consequence of retaining correlations, not inactivity decay.
Long gaps can reduce qualification confidence. The "inactive" label is informational.
With correlated estimates, an individual need not gain SR after every team win:
the update increases the winning side's estimated advantage while attributing
evidence across the whole connected history. The displayed delta is from that
player's last played match, not every subsequent indirect inference update.

An "Order uncertain" label appears if another qualified player has a pairwise
posterior ordering probability between 20% and 80%. It uses
`Phi((mu_i-mu_j)/sqrt(C_ii+C_jj-2*C_ij))`; these are approximate model probabilities,
not guarantees about who wins a real-world 1v1 or who is best at a particular role.

## Matchmaking and competitive limits

Automatic teams examine the 35 unique 4v4 partitions, choose a near-best predicted
balance, and use recent teammate repetition as a tie-break within two percentage
points of the best probability. Team side is randomized. Captain selection uses
similar estimated mean ability, then fewer completed captain assignments among
near-equal candidates, with randomized ties and first side. The existing snake
draft order is preserved. Cancelling drafts does not earn rating or captain credit.

No individual K/D, objective, role or score modifiers are used because the bot
does not collect validated inputs for them. Win/loss evidence cannot separate
inseparable teammates, infer unobserved IGL/entry contributions, identify actual
match fixing, or remove all squad synergy bias. Verified match logs, mixing teams,
moderation, and accurate result reporting remain important. Repeated easy wins
produce diminishing evidence, but even an ideal outcome model cannot distinguish
deliberate loss trading from genuine surprise wins using outcomes alone.

## Storage, migration, deployment and rollback

1. Use a **test environment first**. Finish or cancel active lobbies and pause new
   lobbies and results until both Lambda configuration and code updates finish.
   Old buttons lack a match UUID and are intentionally rejected.
2. For a first rollout, leave `RATING_TABLE` unset in both the target Lambda
   and GitHub environment. The bot uses the existing `QueueTable` in DEV and
   `QueueTableProd` in PROD, in `us-east-1`. A lobby keeps its real Discord
   `guild_id`. Rating records instead use `guild_id = RATING#<guild ID>` and
   `queue_id = STATE#<season>#<namespace>` or `MATCH#<match ID>`. This keeps
   ordinary queues, brackets and rating records in distinct partitions. Rating
   records omit the queue's `expiry` field so receipts survive normal lobby
   expiration. When cleaning up lobbies, target their real guild partition.
   Clearing the entire queue table would also erase the standings and receipts.

   An installation already using a dedicated table should retain its
   `RATING_TABLE` setting. That layout uses the real guild ID and String sort
   key `record_id`. Switching layouts does not copy snapshots or receipts.
   Keeping both in the same storage location preserves duplicate-result
   detection across seasons.
3. Verify the runtime role has `dynamodb:GetItem`, `dynamodb:PutItem` and
   `dynamodb:UpdateItem` on the selected storage table. The queue table also
   needs `dynamodb:ConditionCheckItem` for bracket guards. Premade results
   require team `UpdateItem` alongside existing read permissions. DynamoDB
   authorizes each operation in the transaction using these underlying
   actions. Scope permissions to the actual table ARNs, including the reserved rating
   partitions if the policy restricts partition keys. The deployment identity
   needs `dynamodb:DescribeTable` on the selected table, `lambda:GetFunction` and
   `lambda:GetFunctionConfiguration` on the target function for checks and waiters,
   `lambda:UpdateFunctionConfiguration`, `lambda:UpdateFunctionCode` and
   `lambda:PublishVersion` for deployment. Retain S3 upload/read and
   `lambda:PublishLayerVersion` permissions for the dependency archive.
4. A first rollout can use the default season `v2-1`. Solo uses
   `RATING_SOLO_SEASON` when configured and otherwise uses `RATING_SEASON`.
   Starting a fresh solo season leaves the old leaderboard data intact. If
   the target season already has a joint-model
   solo snapshot, set `RATING_SOLO_SEASON` to a fresh ID such as `solo-shared-1`.
   Preserve the previous snapshot and choose whether to seed the new season
   with reviewed historical outcomes or start everyone at 350. Keep the premade
   season ID to carry its standings forward. For each guild using this deployment,
   read the target `STATE#<solo season>#solo` key in the rating table and check
   that it is absent or holds a shared-payout snapshot. The workflow checks the
   table schema, function runtime/architecture and season settings before registering
   commands or publishing artifacts. The operator performs the targeted guild
   checks and verifies the runtime role's permissions.

   Optional overrides belong in the GitHub environment for DEV or PROD.
   An unset GitHub variable preserves the existing Lambda setting. Keep any
   dedicated-table override that points to live ratings and receipts. Remove
   any old `RATING_SYSTEM=legacy`
   setting before deployment. The workflow packages tracked source from the selected
   commit and builds the existing Python 3.9 x86_64 dependency layer. Deployments
   to each target function run serially. The update replaces the bot's dependency
   layer with the version the same run published, retains other layers in order
   and preserves unrelated environment variables.
5. With no trustworthy history, start all v2 players from the same prior. Legacy
   `sr`, `elo`, `sigma`, wins/losses and championships are left intact. v2 games,
   wins, uncertainty, streaks and latest match deltas live in the snapshot.
   Do not convert accumulated SR or customized legacy mu/sigma into claimed
   accurate v2 estimates. Existing records need no new required fields.
6. If authorized historical results become available, run the offline replay
   below. Review dates, rosters, outcome semantics and IDs; a series should be
   recorded consistently as one result, not both a series and its maps.
   Replay refuses out-of-order history, conflicting IDs and SR-only records.
   It returns a review bundle containing the snapshot **and every permanent receipt**.
   An operator can install it into an empty new season while the bot is paused,
   with conditional create-only writes and receipt verification before activation.
   Use the replay's default `--storage queue` for the existing queue table
   or `--storage dedicated` for a dedicated `RATING_TABLE`. Review the
   exported keys against the target table before any writes.
   There is intentionally no automatic production importer in this patch.
7. Shared-payout solo snapshots use schema 3 and model `shared-team-sr-v1`.
   Premade joint-model snapshots use schema 2. An incompatible solo snapshot
   raises an error and retains its data. Keep the old season and its receipts
   available for rollback. Match receipt IDs span seasons within a guild.
   Trial previously committed results offline or on an isolated test table so
   the trial cannot conflict with production receipts.
8. To roll back, pause results and restore the previous reviewed application,
   environment and layer version before reopening queues. The workflow retains
   prior published layers. Record the working function version and environment
   before rollout. If a code update fails after a configuration update, keep
   results paused while retrying the release or restoring that configuration.
   A mode flag cannot reactivate old SR in this release. Original values remain available,
   but results recorded only in v2 are not automatically backfilled into legacy
   SR. Keep receipts/snapshots for a later replay. Merely changing season cannot
   rate an old match twice because receipt keys are independent of the season.

In DEV, run one 4v4 from draft through result. Check the reported SR, refresh
the leaderboard, and retry the same result. The first report should produce one
receipt and one standings update. The retry should leave both teams' SR totals
unchanged. Verify the ordinary queue can open for the next match.

All result retries use a permanent `MATCH#<UUID>` receipt, a versioned
`STATE#<season>#<namespace>` snapshot, and queue-version/match-ID conditions.
One transaction commits them together. A concurrent match or waitlist change
causes a reload/recompute; there are no partial eight-player rating writes.
Premade results also atomically return both teams to idle.

Discord notification delivery is **not exactly once**: DynamoDB cannot transact
with Discord. Ratings remain committed if posting fails, and receipts retain
`notification_status=pending`. An operator can inspect pending receipts and
refresh `/leaderboard` or repost the result after checking the channel. A response
can be lost after Discord accepted it, so automatic blind resend would duplicate
messages. No background notification worker is added here.

Bracket rating is idempotent through the same receipt, and the committed winning
side is stored on the match. Subsequent bracket metadata retries do not re-rate it.
Bracket advancement and tournament announcements retain the existing separate
workflow. A crash may require retrying the result/advancement; tournament-wide
championship awards and all bracket side effects are not made atomic by this patch.

## Reproduction and validation

```bash
python -m pip install -r requirements-testing.txt
python -m pytest tests -q
python -m pytest tests_rating -q

# Benchmarks require Python 3.10+ for the external OpenSkill comparator.
python -m pip install -r requirements-evaluation.txt
python -m tools.benchmark_ratings --seeds 2 --start-seed 0 --matches 200 --output docs/benchmark-development.json
python -m tools.benchmark_ratings --seeds 8 --start-seed 100 --matches 400 --output docs/benchmark-evaluation.json
python -m tools.stress_ratings

python -m tools.replay_ratings --namespace solo --input authorized-results.jsonl --output reviewed-new-season.json --guild YOUR_GUILD_ID --season solo-shared-1
```

The solo replay reads one JSON object per line, in chronological order, with `match_id`, `timestamp`, and two arrays `winners` and `losers`, each containing four distinct stable player IDs. Resolve Discord display names and aliases before preparing a production import. The output is an offline review bundle.

Run the two test suites in **separate processes**. The inherited historical conftest
replaces third-party modules and explicitly selects historical reference paths
inside its test process; it does not enable a production legacy mode. Combining
suites would contaminate the real-library tests. The production-default suite runs
without `RATING_SYSTEM` and uses real boto3 with Moto, fake AWS credentials,
real TrueSkill for one-step moment equivalence, and NumPy only for a covariance
eigenvalue check. [GitHub Actions](https://github.com/eZe-jreyes334/discord-lambda-8s-test/actions/runs/41693948786)
passed all 240 tests (176 historical/reference and 64 production-default) on
Python 3.9.25 and 3.12.15 at commit `0f59e6f`. Earlier local execution used
Python 3.12.14, with a Python 3.9 syntax parse check.
OpenSkill is an evaluation-only dependency requiring Python 3.10+; it is excluded
from Lambda dependencies and from the Python 3.9 test dependency set.

The development set chooses the dynamics/default policy. Held-out seed numbers
are fixed separately and receive the same schedules/results across models.
Every prediction is made before updating on that outcome. Generators include
both probit and variance-matched logistic outcomes; models also face unmodelled
noise in draft scenarios. Full results, not only favorable scenarios, are retained.
Reported ranking correlations include all simulated players, including those
marked provisional by the earlier joint-model qualification rule.

The benchmark covers 15/20/25-player pools, weighted participation, balanced
rosters, captain-style snake drafts, fixed pods, carried teammates, strongest-vs-
weakest farming, forced early luck, a return after 28 days, and changing skill.
It reports prequential log loss, Brier score, accuracy, calibration bins/ECE,
approximate interval coverage, ranking movement, rank recovery, and residual
correlation with activity. Scenario averages and seed-level standard errors are
provided; match observations within a session are not independent samples.
See `VALIDATION.md` for the recorded run results.

## Sources and scope of evidence

- [Microsoft TrueSkill overview and FAQ](https://www.microsoft.com/en-us/research/project/trueskill-ranking-system/): additive team skill, uncertainty, and inability to separate players who always play together.
- [Original TrueSkill technical report](https://www.microsoft.com/en-us/research/wp-content/uploads/2006/01/TR-2006-80.pdf): Gaussian skill/performance likelihood and approximate inference.
- [TrueSkill Python documentation](https://trueskill.readthedocs.io/en/latest/): reference team win probability and implementation API.
- [TrueSkill 2 paper](https://www.microsoft.com/en-us/research/wp-content/uploads/2018/03/trueskill2.pdf): richer telemetry and parameter estimation; its published game-specific gains are not transferred to this bot.
- [Weng and Lin, JMLR 2011](https://www.jmlr.org/papers/v12/weng11a.html): Bayesian approximations for team ranking, including Bradley–Terry and Plackett–Luce.
- [OpenSkill manual](https://openskill.me/en/v6.1.1/manual.html) and [project](https://github.com/vivekjoshy/openskill.py): supported models; benchmark pinned to 6.1.3.
- [Official Glicko-2 specification](https://www.glicko.net/glicko/glicko2.pdf): rating-period semantics and original equations; no invented team proxy claimed to be Glicko-2.
- [Probit posterior research](https://arxiv.org/abs/1802.09565): Gaussian-prior probit posteriors are generally skew-normal, supporting the explicit approximation caveat.
- [AWS DynamoDB transaction documentation](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html): atomic multi-item writes and conditional conflict handling.
- [IAM for DynamoDB transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html): underlying action permissions and `ConditionCheckItem`.

The full-covariance implementation, qualification policy, public scale, simulator
and measured comparisons here are this project's engineering decisions/results;
the sources do not endorse these particular parameters for Call of Duty.
