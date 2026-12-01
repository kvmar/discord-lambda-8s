import json

import pytest
from tools.replay_ratings import replay


def event(**kwargs):
    return dict(match_id='m1',timestamp=1000,winners=['a','b','c','d'],losers=['e','f','g','h'],**kwargs)


def test_replay_duplicate_identical_skipped():
    result=replay([event(),event()],'g','new')
    assert result['metrics']['matches']==1
    assert result['receipts'][0]['state_version']==1
    assert result['storage']=='queue'
    assert result['snapshot']['queue_id']=='STATE#new#solo'
    assert result['snapshot']['guild_id']=='RATING#g'


def test_replay_conflicting_duplicate_rejected():
    other=event()
    other['winners'],other['losers']=other['losers'],other['winners']
    with pytest.raises(ValueError,match='conflicting'):
        replay([event(),other],'g','new')


def test_replay_rejects_other_guild_even_for_identical_match_id_and_rosters():
    same_guild = replay([event()], 'g', 'old')['receipts'][0]
    other_guild = dict(same_guild, guild_id='RATING#other')
    with pytest.raises(ValueError, match='Line 2: source guild'):
        replay([same_guild, other_guild], 'g', 'new')
    migrated = replay([same_guild], 'g', 'new')
    assert migrated['snapshot']['queue_id'] == 'STATE#new#solo'
    assert migrated['receipts'][0]['guild_id'] == 'RATING#g'
    assert migrated['receipts'][0]['season'] == 'new'


def test_replay_no_future_leakage_and_no_timestamp_sorting():
    result=replay([event()],'g','new')
    assert float(result['receipts'][0]['predicted_winner_probability'])==.5
    other=event()
    other.update(match_id='m2',timestamp=999)
    with pytest.raises(ValueError,match='chronological'):
        replay([event(),other],'g','new')


def test_empty_or_sr_only_history_cannot_seed_skill():
    with pytest.raises(ValueError):
        replay([],'g','new')
    with pytest.raises(KeyError):
        replay([{'player_id':'a','sr':800}],'g','new')


def test_replay_selects_same_solo_state_and_awards_as_live():
    from rating.solo import SoloState

    first=event()
    bundle=replay([first,first],'g','new')
    receipt=bundle['receipts'][0]
    state=SoloState.from_dict(json.loads(bundle['snapshot']['payload']))
    assert bundle['schema_version']==receipt['schema_version']==state.schema_version
    assert receipt['model']==state.model_id
    assert receipt['displayed_winner_delta']==10
    assert receipt['displayed_loser_delta']==-10
    for player in first['winners']:
        assert state.summary(player)['sr']==360
        assert state.summary(player)['eligible']
    for player in first['losers']:
        assert state.summary(player)['sr']==340


def test_replay_keeps_original_premade_model():
    from rating.model import SkillState

    match={'match_id':'m','timestamp':1000,'winners':['wolves'],'losers':['hawks']}
    bundle=replay([match],'g','new',namespace='team')
    state=SkillState.from_dict(json.loads(bundle['snapshot']['payload']))
    receipt=bundle['receipts'][0]
    assert all(record['schema_version']==2 for record in (receipt,bundle))
    assert receipt['model']=='joint-probit-adf-v1'
    assert 'displayed_winner_delta' not in receipt
    assert state.summary('wolves')['wins']==1
    assert not state.summary('wolves')['eligible']


def test_replay_honors_frozen_live_quote_and_rejects_conflicting_copy():
    quoted=dict(event(),prediction_source='draft',model='shared-team-sr-v1',
                predicted_winner_probability='0.6',quote_state_version=0)
    bundle=replay([quoted],'g','new')
    receipt=bundle['receipts'][0]
    assert float(receipt['predicted_winner_probability'])==.6
    assert receipt['displayed_winner_delta']==8
    assert receipt['prediction_source']=='draft' and receipt['quote_state_version']==0
    assert replay([receipt],'g','new')==bundle
    with pytest.raises(ValueError,match='conflicting'):
        replay([quoted,dict(quoted,predicted_winner_probability='0.5')],'g','new')


def test_replay_round_trips_queue_and_dedicated_receipts_with_original_queue():
    original = event(queue_id='Friday 8s')
    shared = replay([original], 'g', 'new')
    dedicated = replay([original], 'g', 'new', storage='dedicated')
    assert dedicated['storage'] == 'dedicated'
    assert dedicated['snapshot']['record_id'] == shared['snapshot']['queue_id']
    source = dedicated['receipts'][0]
    assert (source['guild_id'], source['record_id'], source['queue_id']) == ('g', 'MATCH#m1', 'Friday 8s')
    item = shared['receipts'][0]
    assert (item['guild_id'], item['queue_id'], item['source_queue_id']) == ('RATING#g', 'MATCH#m1', 'Friday 8s')
    assert 'record_id' not in item and 'expiry' not in item
    assert replay([item], 'g', 'new', storage='dedicated') == dedicated
    assert replay([source], 'g', 'new') == shared
    with pytest.raises(ValueError, match='receipt key'):
        replay([dict(item, queue_id='MATCH#another')], 'g', 'new')
