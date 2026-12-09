import json
import random

import unittest
from math import isclose

from rating.model import SkillState
from rating.solo import SoloState


BLUE = ["a", "b", "c", "d"]
RED = ["e", "f", "g", "h"]


class SoloSharedRatingTests(unittest.TestCase):
    def test_solo_badges_use_rounded_public_sr_at_every_cutoff(self):
        state = SoloState()
        state.update(BLUE, RED, 100)
        player = state.players["a"]
        for rank, cutoff in enumerate((275, 325, 375, 425, 475, 525, 575), start=1):
            for rating, expected_sr, expected_rank in (
                (cutoff - .51, cutoff - 1, rank - 1),
                (cutoff - .49, cutoff, rank),
                (cutoff, cutoff, rank),
            ):
                with self.subTest(cutoff=cutoff, rating=rating):
                    player.rating = rating
                    view = state.summary("a")
                    self.assertEqual((view["sr"], view["rank"]), (expected_sr, expected_rank))

    def test_new_players_rank_as_gold_after_first_result_and_keep_badge_on_reload(self):
        state = SoloState()
        self.assertFalse(state.summary("a")["eligible"])
        state.update(BLUE, RED, 100)
        restored = SoloState.from_dict(json.loads(json.dumps(state.to_dict())))
        for pid in BLUE + RED:
            self.assertTrue(restored.summary(pid)["eligible"])
            self.assertEqual(state.summary(pid)["rank"], 2)
            self.assertEqual(restored.summary(pid), state.summary(pid))

    def test_first_match_counts_and_inactivity_never_changes_sr(self):
        state = SoloState()
        assert state.summary("a")["sr"] == 350
        assert not state.summary("a")["eligible"]
        assert state.update(BLUE, RED, 1, captains=["a", "e"]) == .5
        assert [state.summary(p)["sr"] for p in BLUE + RED] == [360] * 4 + [340] * 4
        assert all(state.summary(p)["eligible"] for p in BLUE + RED)
        assert state.summary("a", 1 + 30 * 86400)["inactive"]
        assert state.predict(BLUE, RED, 1) == state.predict(BLUE, RED, 1 + 30 * 86400)
        assert state.summary("e", 1 + 30 * 86400)["sr"] == 340
        assert state.players["a"].captain_count == state.players["e"].captain_count == 1


    def test_newcomer_changes_confidence_but_every_teammate_gets_the_same_stakes(self):
        state = SoloState()
        state.ensure(BLUE + RED + ["spectator"])
        for pid in BLUE + RED:
            state.players[pid].games = 50
        assert state.predict(BLUE, RED) == .5
        state.players["a"].games = 0
        assert state.predict(BLUE, RED) == .5
        state.players["d"].rating += 90.9
        with_rookie = state.predict(BLUE, RED)
        state.players["a"].games = 50
        assert .5 < with_rookie < state.predict(BLUE, RED)
        state.players["a"].games = 0
        assert isclose(state.predict(RED, BLUE), 1 - with_rookie)
        assert state.predict(["a", "b", "c", "e"], ["d", "f", "g", "h"]) < .5
        spectator = state.summary("spectator")
        before = {pid: state.summary(pid)["score"] for pid in BLUE + RED}
        assert isclose(state.update(RED, BLUE, 1), 1 - with_rookie)
        expected = 20 * with_rookie
        for pid in BLUE + RED:
            change = expected if pid in RED else -expected
            assert isclose(state.summary(pid)["score"] - before[pid], change)
            assert state.summary(pid)["delta"] == round(change)
        assert state.summary("spectator") == spectator
        assert isclose(sum(state.summary(p)["score"] for p in before), sum(before.values()))


    def test_game_ten_has_no_placement_jump_and_ratings_can_go_below_zero(self):
        state = SoloState()
        state.ensure(BLUE + RED)
        for player in state.players.values():
            player.games = 9
            player.rating = 2.0
        state.update(BLUE, RED, 10)
        assert state.summary("a")["sr"] == 12
        assert state.summary("e")["sr"] == -8
        assert state.summary("e")["rank"] == 0


    def test_match_settles_at_its_saved_draft_odds_even_after_another_result(self):
        state = SoloState()
        saved = state.predict(BLUE, RED)
        state.update(BLUE, RED, 30)
        assert state.predict(BLUE, RED) != saved
        assert state.update(BLUE, RED, 31, winner_probability=saved) == saved
        assert all(state.summary(pid)["delta"] == 10 for pid in BLUE)
        before = state.to_dict()
        with self.assertRaises(ValueError):
            state.update(RED, BLUE, 40, winner_probability=1.1)
        assert state.to_dict() == before


    def test_snapshot_roundtrip_and_drafts_preserve_scores(self):
        state = SoloState()
        state.update(BLUE, RED, 100)
        state.update(BLUE[:2] + RED[:2], BLUE[2:] + RED[2:], 200)
        before = state.to_dict()
        loaded = SoloState.from_dict(json.loads(json.dumps(before)))
        assert loaded.to_dict() == before
        teams = loaded.balanced_teams(BLUE + RED, random.Random(1))
        captains = loaded.captains(BLUE + RED, random.Random(1))
        assert sorted(teams[0] + teams[1]) == BLUE + RED
        assert len(set(captains)) == 2
        assert loaded.to_dict() == before
        with self.assertRaises(ValueError):
            SoloState.from_dict(SkillState().to_dict())
        corrupt = loaded.to_dict()
        corrupt["players"]["a"]["rating"] = float("nan")
        with self.assertRaises(ValueError):
            SoloState.from_dict(corrupt)
        with self.assertRaises(ValueError):
            loaded.update(BLUE, BLUE, 201)
        with self.assertRaises(ValueError):
            loaded.update(BLUE, RED, 199)
        assert loaded.to_dict() == before
