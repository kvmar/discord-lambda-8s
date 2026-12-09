"""One public rating per solo player and one pregame price for each 4v4 team."""

from bisect import bisect_right
from dataclasses import asdict, dataclass
from math import isfinite, sqrt

from rating.model import Drafting, SkillState, cdf


# Minimum displayed SR for Silver, Gold, Diamond, GrandMaster, Celestial,
# Eternity and OneAboveAll. Lower ratings receive Bronze.
SOLO_RANK_THRESHOLDS = (275, 325, 375, 425, 475, 525, 575)


@dataclass
class SoloPlayer:
    rating: float = 350.0
    games: int = 0
    wins: int = 0
    last_played: int = 0
    last_delta: int = 0
    streak: int = 0
    captain_count: int = 0

    def variance(self):
        # Separate our confidence in a player's rating from their public SR.
        return 100.0**2 / (1 + self.games / 10.0)


class SoloState(Drafting):
    schema_version = 3
    model_id = "shared-team-sr-v1"
    update_size = 20.0
    performance_sd = 100.0
    # The existing captain draw allows a one-unit gap in the former scale
    # (20 points of visible SR), then rotates near-equal candidates.
    captain_tolerance = 20.0
    inactive_days = 28

    def __init__(self):
        self.players = {}
        self.recent_teams = []
        self.timestamp = 0

    @property
    def ids(self):
        return list(self.players)

    @staticmethod
    def _validate_ids(ids):
        if any(not isinstance(pid, str) or not pid or len(pid) > 128 for pid in ids):
            raise ValueError("Player IDs must be nonempty strings <=128 characters")

    def ensure(self, ids):
        self._validate_ids(ids)
        for pid in ids:
            if pid not in self.players:
                self.players[pid] = SoloPlayer()

    def _player(self, pid):
        return self.players[pid] if pid in self.players else SoloPlayer()

    def _captain_stats(self, pid):
        player = self.players[pid]
        return player.rating, player.captain_count

    def predict(self, a, b, timestamp=None):
        SkillState.validate_teams(a, b, 4)
        self._validate_ids(a + b)
        if timestamp is not None and (not isfinite(timestamp) or timestamp < self.timestamp):
            raise ValueError("Matches must be chronological")
        left = [self._player(pid) for pid in a]
        right = [self._player(pid) for pid in b]
        gap = sum(p.rating for p in left) - sum(p.rating for p in right)
        variance = sum(p.variance() + self.performance_sd**2 for p in left + right)
        return cdf(gap / sqrt(variance))

    @classmethod
    def stake(cls, winner_probability):
        if (type(winner_probability) not in (int, float) or not isfinite(winner_probability)
                or not 0 <= winner_probability <= 1):
            raise ValueError("Expected a win probability between 0 and 1")
        return cls.update_size * (1 - winner_probability)

    def update(self, winners, losers, timestamp, captains=(), *, winner_probability=None):
        if timestamp is None:
            raise ValueError("Matches require a timestamp")
        probability = self.predict(winners, losers, timestamp)
        if winner_probability is not None:
            probability = winner_probability
        points = self.stake(probability)
        recorded_at = int(timestamp)
        picked = set(captains)
        self.ensure(winners + losers)
        for team, change, won in ((winners, points, True), (losers, -points, False)):
            display_delta = round(change)
            for pid in team:
                player = self.players[pid]
                player.rating += change
                player.games += 1
                player.wins += int(won)
                player.last_played = recorded_at
                player.last_delta = display_delta
                player.streak = max(0, player.streak) + 1 if won else min(0, player.streak) - 1
                player.captain_count += int(pid in picked)
        self.timestamp = recorded_at
        self.recent_teams = (self.recent_teams + [list(winners), list(losers)])[-40:]
        return probability

    def summary(self, pid, now=None):
        player = self._player(pid)
        sr = round(player.rating)
        played = player.games > 0
        return dict(
            mu=player.rating, sigma=sqrt(player.variance()), score=player.rating,
            sr=sr, rank=bisect_right(SOLO_RANK_THRESHOLDS, sr), games=player.games, wins=player.wins,
            losses=player.games - player.wins, last_played=player.last_played,
            delta=player.last_delta, eligible=played, status="Ranked" if played else "Unplayed",
            inactive=bool(played and now is not None and
                          now - player.last_played >= self.inactive_days * 86400),
            streak=player.streak,
        )

    def pair_probability(self, a, b):
        left, right = self._player(a), self._player(b)
        return cdf((left.rating - right.rating) / sqrt(left.variance() + right.variance()))

    def to_dict(self):
        return dict(
            model_id=self.model_id, schema_version=self.schema_version, timestamp=self.timestamp,
            players={pid: asdict(player) for pid, player in self.players.items()},
            recent_teams=[list(team) for team in self.recent_teams],
        )

    @classmethod
    def from_dict(cls, data):
        if data.get("schema_version") != cls.schema_version or data.get("model_id") != cls.model_id:
            raise ValueError("Unsupported solo rating snapshot; use a new season or replay the match history")
        state = cls()
        state.timestamp = data["timestamp"]
        if type(state.timestamp) is not int or state.timestamp < 0:
            raise ValueError("Invalid solo rating timestamp")
        records = data["players"]
        if not isinstance(records, dict):
            raise ValueError("Invalid solo rating players")
        state._validate_ids(records)
        for pid, record in records.items():
            if not isinstance(record, dict) or record.keys() != SoloPlayer.__dataclass_fields__.keys():
                raise ValueError("Invalid solo player record")
            player = SoloPlayer(**record)
            counts = (player.games, player.wins, player.captain_count, player.last_played)
            if (type(player.rating) not in (int, float) or not isfinite(player.rating)
                    or any(type(value) is not int or value < 0 for value in counts)
                    or player.wins > player.games or player.captain_count > player.games
                    or player.last_played > state.timestamp or type(player.last_delta) is not int
                    or abs(player.last_delta) > cls.update_size or type(player.streak) is not int
                    or not -(player.games - player.wins) <= player.streak <= player.wins):
                raise ValueError("Invalid solo player statistics")
            state.players[pid] = player
        recent = data["recent_teams"]
        if not isinstance(recent, list) or len(recent) > 40 or len(recent) % 2:
            raise ValueError("Invalid solo team history")
        for left, right in zip(recent[::2], recent[1::2]):
            if not isinstance(left, list) or not isinstance(right, list):
                raise ValueError("Invalid solo team history")
            state._validate_ids(left + right)
            SkillState.validate_teams(left, right, 4)
            if any(pid not in state.players for pid in left + right):
                raise ValueError("Unknown player in solo team history")
            state.recent_teams.extend((list(left), list(right)))
        return state
