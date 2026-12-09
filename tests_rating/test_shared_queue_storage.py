"""Exercise the default ratings backend using the existing queue table schema."""
from copy import deepcopy

from boto3.dynamodb.conditions import Key
import pytest

from core.RatingService import commit_result
from dao.RatingDao import RatingConflict, RatingDao, ResultMismatch


@pytest.fixture
def database(database, monkeypatch):
    # Override the suite's dedicated-table fixture for this module. The shared
    # match fixture also uses this backend when it records the draft forecast.
    client, dedicated, queues = database
    client.delete_table(TableName=dedicated.table_name)
    monkeypatch.delenv('RATING_TABLE')
    return client, RatingDao(client=client), queues


def test_standings_and_receipt_coexist_with_legacy_queues(database, match):
    client, store, queues = database
    assert store.table_name == queues.table.name == 'QueueTable'
    receipt_key = 'MATCH#' + match.match_id
    snapshot_key = store.snapshot_key('solo')

    # Queue names are supplied by Discord users and can look like rating keys.
    other = deepcopy(match)
    other.queue_id = receipt_key
    other.version = 0
    queues.put_queue(other)
    old_key = {'guild_id': match.guild_id, 'queue_id': other.queue_id}
    previous = queues.table.get_item(Key=old_key)['Item']

    assert commit_result(match, 'A', store)[0]
    assert queues.get_queue(match.guild_id, match.queue_id).queue == ['next']
    assert queues.table.get_item(Key=old_key)['Item'] == previous
    assert [q.queue_id for q in queues.get_queues_by_prefix(match.guild_id, 'MATCH#')] == [other.queue_id]

    items = queues.table.query(KeyConditionExpression=Key('guild_id').eq('RATING#' + match.guild_id))['Items']
    assert {item['queue_id'] for item in items} == {receipt_key, snapshot_key}
    assert all('expiry' not in item and 'ttl' not in item for item in items)
    state, version = store.load(match.guild_id)
    assert version == 1
    assert state.summary(match.team_1[0])['sr'] == 360
    assert store.load('another-guild')[1] == 0
    assert store.load(match.guild_id, 'team')[1] == 0

    store.mark_notified(match.guild_id, match.match_id)
    receipt = store.receipt(match.guild_id, match.match_id)
    assert receipt['guild_id'] == match.guild_id
    assert receipt['record_id'] == receipt_key
    assert receipt['queue_id'] == match.queue_id
    assert receipt['notification_status'] == 'sent'
    assert receipt['displayed_winner_delta'] == 10
    assert not commit_result(match, 'A', store)[0]
    with pytest.raises(ResultMismatch):
        commit_result(match, 'B', store)
    new_season = RatingDao(client=client, season='next-season')
    assert not commit_result(match, 'A', new_season)[0]
    assert new_season.load(match.guild_id)[1] == 0
    assert store.load(match.guild_id)[1] == 1


def test_stale_lobby_rolls_back_shared_table_result(database, match):
    _, store, queues = database
    newer = queues.get_queue(match.guild_id, match.queue_id)
    newer.waitlist.append('waiting')
    queues.put_queue(newer)

    with pytest.raises(RatingConflict):
        commit_result(match, 'A', store)
    assert store.load(match.guild_id)[1] == 0
    assert not store.receipt(match.guild_id, match.match_id)
    assert queues.get_queue(match.guild_id, match.queue_id).waitlist == ['next', 'waiting']
    assert commit_result(newer, 'A', store)[0]
    assert queues.get_queue(match.guild_id, match.queue_id).queue == ['next', 'waiting']
