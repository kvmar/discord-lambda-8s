# Rating-system audit and replacement

The previous document is superseded by [Skill rating design](docs/RATING_V2.md) and its reproducible validation results.

The old custom K-factor changes, placement caps, and illustrative Glicko-2 code were not a validated rating model. In particular, raw mu (normally around 25) was compared to thresholds of 1800/2100, and changing mu independently of its posterior uncertainty invalidated the claimed Bayesian interpretation.

Solo 4v4 uses public SR, one team prediction and equal payouts within each side. Premade team ratings use the joint model. Both record outcomes atomically. Review the [namespace and season migration](docs/RATING_V2.md#storage-migration-deployment-and-rollback) before merging to a deployment branch.
