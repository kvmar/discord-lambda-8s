from copy import deepcopy
from unittest.mock import MagicMock

import pytest


def test_cancel_is_atomic_and_cannot_later_rate(database,match,monkeypatch):
    import core.QueueManager as qm
    from core.RatingService import cancel_vote,commit_result
    from dao.RatingDao import RatingConflict
    match.cancel_votes=['0','1','2','3']
    database[2].put_queue(match)
    inter=MagicMock(guild_id='g',user_id='4',custom_id='cancel_match#q#'+match.match_id)
    monkeypatch.setattr(qm,'update_queue_embed',lambda record:record)
    after=cancel_vote(inter,'q',database[2])
    assert after.queue==['next']
    assert database[1].load('g')[1]==0
    with pytest.raises(RatingConflict):
        commit_result(match,'A',database[1])


def test_lobby_reservation_does_not_double_book_teams(database,match):
    from dao.TeamDao import TeamDao,TeamRecord
    from core.TeamManager import reserve_match
    td=TeamDao()
    a=TeamRecord('g','a','A','0',players=match.team_1,status='queued')
    b=TeamRecord('g','b','B','4',players=match.team_2,status='queued')
    td.put_team(a)
    td.put_team(b)
    match.queue_id='unique-lobby'
    match.version=0
    assert reserve_match(match,a,b)
    second=deepcopy(match)
    second.queue_id='another-lobby'
    second.version=0
    assert not reserve_match(second,a,b)
    assert database[2].get_queue_or_none('g','another-lobby') is None
    assert td.get_team('g','a').status=='in_match'


def test_solo_leaderboard_ranks_new_player_by_public_rating_after_one_game(database):
    import json
    from dao.PlayerDao import PlayerRecord
    from rating.solo import SoloState
    from core.RatingViews import leaderboard_entries
    state=SoloState()
    state.update(['skilled','one','two','three'],['grinder','four','five','six'],1000)
    state.update(['skilled','new','five','six'],['grinder','one','two','three'],2000)
    store=database[1]
    store.client.put_item(TableName=store.table_name,Item=store._encode(dict(guild_id='g',
        record_id=store.snapshot_key('solo'),version=1,payload=json.dumps(state.to_dict()))))
    records=[PlayerRecord('g','skilled','Skilled',sr=50),PlayerRecord('g','grinder','Grinder',sr=900),PlayerRecord('g','new','New')]
    entries=leaderboard_entries('g',records)
    by_name={e['name']:e for e in entries}
    assert by_name['Skilled']['medal']=='`#1`'
    assert by_name['New']['medal']=='`#2`'
    assert by_name['New']['wins']==1
    assert by_name['Skilled']['sr']>by_name['New']['sr']>by_name['Grinder']['sr']


def test_first_solo_result_shows_gold_and_historical_card_keeps_saved_badge(database, match):
    from core.LeaderboardManager import build_leaderboard_page
    from core.QueueManager import generate_match_done_embed
    from core.RatingService import commit_result
    from dao.PlayerDao import PlayerDao, PlayerRecord

    players = PlayerDao()
    for pid in match.team_1 + match.team_2:
        players.put_player(PlayerRecord(match.guild_id, pid, f"Player {pid}"))
    store = database[1]
    assert commit_result(match, "A", store)[0]
    receipt = store.receipt(match.guild_id, match.match_id)
    assert {row["rank"] for row in receipt["player_results"].values()} == {2}
    page, _ = build_leaderboard_page(match.guild_id, 0)
    assert page.desc.count("<:Gold:") == 8
    card = generate_match_done_embed(match.team_1, match.team_2, match.guild_id, match, receipt)
    assert card.desc.count("<:Gold:") == 8
    assert "360 (+10)" in card.desc and "340 (-10)" in card.desc

    previous = deepcopy(receipt)
    previous["player_results"][match.team_1[0]]["rank"] = 3  # Diamond when this card was recorded.
    historical = generate_match_done_embed(match.team_1, match.team_2, match.guild_id, match, previous)
    assert "<:Diamond:1367281170613801101>Player 0 360 (+10)" in historical.desc


def test_waitlist_shows_public_solo_sr_for_ranked_and_unplayed_members(database, match, monkeypatch):
    from commands import waitlist
    from dao.PlayerDao import PlayerRecord
    from rating.solo import SoloState

    state = SoloState()
    state.update(["ranked", "a", "b", "c"], ["d", "e", "f", "g"], 1000)
    match.waitlist = ["ranked", "unplayed"]
    monkeypatch.setattr(waitlist.queue_dao, "get_queue", lambda **kwargs: match)

    def player_with_legacy_sr(guild_id, player_id):
        player = PlayerRecord(guild_id, player_id, player_id, sr=17)
        player.rating_v2 = state.summary(player_id)
        return player

    monkeypatch.setattr(waitlist.player_dao, "get_player", player_with_legacy_sr)
    interaction = MagicMock(guild_id=match.guild_id)
    waitlist.waitlist_command(interaction, match.queue_id)
    embed = interaction.send_followup.call_args.kwargs["embeds"][0].to_dict()
    assert "ranked • 360" in embed["description"]
    assert "unplayed • 350" in embed["description"]


def test_stale_and_duplicate_draft_pick_rejected(database,match,monkeypatch):
    import core.QueueManager as qm
    match.team_1=['0']
    match.team_2=['4']
    match.queue=[str(i) for i in range(8)]
    database[2].put_queue(match)
    monkeypatch.setattr(qm,'queue_dao',database[2])
    inter=MagicMock(guild_id='g',user_id='0',custom_id='player_pick#0#q#'+match.match_id)
    assert qm.player_pick(inter,'q') is None
    inter.custom_id='player_pick#1#q#previous-match'
    assert qm.player_pick(inter,'q') is None
    assert database[2].get_queue('g','q').team_1==['0']


def open_solo_lobby(queues, match, roster):
    match.clear_queue()
    match.queue = roster.copy()
    match.waitlist = []
    match.map_set = ["Map A", "Map B", "Map C"]
    queues.put_queue(match)


@pytest.mark.parametrize("count", [8, 9, 12])
def test_captains_pick_from_entire_queue_and_only_eight_get_rated(database, match, count):
    import core.QueueManager as qm
    from core.RatingService import commit_result
    from dao.PlayerDao import PlayerDao, PlayerRecord

    _, store, queues = database
    roster = [str(i) for i in range(count)]
    open_solo_lobby(queues, match, roster)
    players = PlayerDao()
    for pid in roster:
        players.put_player(PlayerRecord("g", pid, f"Player {pid}"))

    inter = MagicMock(guild_id="g", user_id=roster[-1])
    _, controls = qm.start_match(inter, "q", autopick=False)
    draft = queues.get_queue("g", "q")
    caps = [draft.team_1[0], draft.team_2[0]]
    available = [pid for pid in reversed(roster) if pid not in caps]
    buttons = {button["label"]: button["custom_id"]
               for row in controls for button in row.components if not button["disabled"]}
    assert all(f"Player {pid}" in buttons for pid in available)
    assert draft.rating_quote is None

    if count > 8:
        inter.user_id = available[-1]
        inter.custom_id = f"cancel_match_custom_id#q#{draft.match_id}"
        assert qm.cancel_match(inter, "q") is not None

    pick_order = [caps[0], caps[1], caps[1], caps[0], caps[0], caps[1]]
    for pid, captain in zip(available[:6], pick_order):
        inter.user_id = captain
        inter.custom_id = buttons[f"Player {pid}"]
        assert qm.player_pick(inter, "q") is not None

    ready = queues.get_queue("g", "q")
    selected = set(caps + available[:6])
    assert len(ready.team_1) == len(ready.team_2) == 4
    assert set(ready.team_1 + ready.team_2) == selected
    assert len(ready.map_hosts) == len(ready.maps) == 3
    assert set(ready.map_hosts) <= selected
    assert ready.rating_quote["fingerprint"] == store.fingerprint("solo", ready.team_1, ready.team_2)

    if count > 8:
        inter.user_id = available[-1]
        inter.custom_id = f"cancel_match_custom_id#q#{ready.match_id}"
        assert qm.cancel_match(inter, "q") is None
        assert not queues.get_queue("g", "q").cancel_votes

    assert commit_result(ready, "A", store)[0]
    receipt = store.receipt("g", ready.match_id)
    assert set(receipt["player_results"]) == selected
    state, _ = store.load("g")
    assert all(state.summary(pid)["games"] == int(pid in selected) for pid in roster)


@pytest.mark.parametrize("roster, starter, autopick", [
    (list("0123456"), "0", False),
    (list("0123456780"), "0", False),
    (list("012345678"), "outsider", False),
    (list("012345678"), "0", True),
])
def test_invalid_start_leaves_queue_intact(database, match, roster, starter, autopick):
    import core.QueueManager as qm

    queues = database[2]
    open_solo_lobby(queues, match, roster)
    inter = MagicMock(guild_id="g", user_id=starter)
    assert qm.start_match(inter, "q", autopick=autopick) is None
    saved = queues.get_queue("g", "q")
    assert saved.version == match.version
    assert saved.queue == roster
    assert saved.match_id is None


def test_pagination_and_rank_icons_preserved(database,monkeypatch):
    import core.LeaderboardManager as lm
    monkeypatch.setattr(lm,'build_leaderboard_entries',lambda guild:[dict(medal=f'#{i}',rank_emoji='<:Gold:1367281171729354812>',
        streak_emoji='',name=f'Player {i}',sr=350,delta='+0',wins=20,losses=20,status='Ranked',mu=25,sigma=3)
        for i in range(25)])
    embed,components=lm.build_leaderboard_page('g',99)
    assert 'Player 24' in embed.to_dict()['description']
    assert 'Player 19' not in embed.to_dict()['description']


def test_old_update_path_fails_closed_in_v2(database):
    from trueskillapi import TrueSkillAccessor
    with pytest.raises(RuntimeError,match='atomic'):
        TrueSkillAccessor().post_match(['a'],['b'],'g')


def test_v2_does_not_forgive_first_daily_loss(database,match):
    from core.RatingService import commit_result
    commit_result(match,'B',database[1])
    state,_=database[1].load('g')
    assert state.summary('0')['sr']==340
    assert state.summary('0')['losses']==1


def test_read_corrupt_covariance_rejected():
    from rating.model import SkillState
    state=SkillState()
    state.ensure(['a','b'])
    data=state.to_dict()
    data['cov']=[[1,2],[2,1]]
    with pytest.raises(ValueError,match='positive definite'):
        SkillState.from_dict(data)


def test_nonparticipant_cannot_resume_bracket_result(database,match,monkeypatch):
    import core.BracketManager as bm
    match.rating_result='A'
    monkeypatch.setattr(bm.queue_dao,'get_queue_or_none',lambda *args:match)
    advance=MagicMock()
    monkeypatch.setattr(bm,'_on_match_decided',advance)
    inter=MagicMock(guild_id='g',user_id='outsider')
    bm.report_winner(inter,'tournament','match','A')
    advance.assert_not_called()
    inter.send_followup.assert_called_once()
    inter.user_id='0'
    bm.report_winner(inter,'tournament','match','B')
    advance.assert_called_once_with(inter,'tournament','match','A')


def test_team_lobby_and_pool_use_v2_stats(database,monkeypatch):
    from dao.TeamDao import TeamRecord
    import core.TeamManager as tm
    from rating.model import SkillState
    team=TeamRecord('g','a','Team A','0',players=['0','1','2','3'],tmw=999,team_sr=999)
    state=SkillState()
    state.ensure(['a'])
    state.games[0]=25
    state.wins[0]=15
    state.cov[0][0]=16
    team.rating_v2=state.summary('a')
    assert '15W / 10L' in tm.build_team_lobby_embed(team).to_dict()['description']
    monkeypatch.setattr(tm.team_dao,'get_queued_teams',lambda guild:[team])
    embeds,_=tm.build_team_pool_embed('g','q')
    assert 'SR 350' in embeds[0].to_dict()['description']
    state.games[0]=10
    state.wins[0]=8
    team.rating_v2=state.summary('a')
    assert 'Provisional 10/20' in tm.build_team_lobby_embed(team).to_dict()['description']
