import json
import os
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from dao import set_default
from rating import enabled as rating_enabled

table_name = "QueueTable"

if os.environ.get('BOT_ENV') == "PROD":
  table_name = "QueueTableProd"

class QueueRecord:
  def __init__(self, guild_id: str, money_queue, queue_id: str, team_1: list, team_2: list, queue: list, cancel_votes: list, team1_votes: list, team2_votes: list, maps: list, map_set: list, version: int, expiry: int, result_channel_id: str,
      team_1_channel_id: str, team_2_channel_id: str, message_id: str = None, channel_id: str = None, channel_config: dict = None, waitlist: list = None,
      is_team_queue: bool = False, team_1_id: str = None, team_2_id: str = None,
      is_bracket: bool = False, tournament_id: str = None, bracket_match_id: str = None, bracket: dict = None,
      map_hosts: list = None, match_id: str = None, rating_result: str = None, draft_mode: str = None,
      rating_quote: dict = None):
    self.guild_id = guild_id
    self.queue_id = queue_id
    self.team_1 = team_1
    self.team_2 = team_2
    self.cancel_votes = cancel_votes
    self.team1_votes = team1_votes
    self.team2_votes = team2_votes
    self.maps = maps
    # Indexed by map occurrence, so repeated maps can have different hosts.
    self.map_hosts = list(map_hosts) if map_hosts is not None else []
    self.map_set = map_set
    self.queue = queue
    self.version = int(version)
    self.message_id = message_id
    self.channel_id = channel_id
    self.team_1_channel_id = team_1_channel_id
    self.team_2_channel_id = team_2_channel_id
    self.expiry = expiry
    self.money_queue = money_queue
    self.result_channel_id = result_channel_id
    self.channel_config = channel_config
    self.waitlist = waitlist if waitlist is not None else list()
    # Team-queue (4v4 premade) fields. is_team_queue routes match results to
    # the team rating system; team_1_id / team_2_id reference the TeamRecords
    # that are playing this match.
    self.is_team_queue = is_team_queue
    self.team_1_id = team_1_id
    self.team_2_id = team_2_id
    # Bracket (double-elim tournament) fields. is_bracket marks a record as part
    # of a tournament; tournament_id groups all the per-match records together;
    # bracket_match_id identifies the match node (e.g. "WB-R1-M0"). The `bracket`
    # dict is only populated on the tournament's META record and holds the full
    # bracket structure (seeds, advance pointers, wave state).
    self.is_bracket = is_bracket
    self.tournament_id = tournament_id
    self.bracket_match_id = bracket_match_id
    self.bracket = bracket
    self.match_id = match_id
    self.rating_result = rating_result
    self.draft_mode = draft_mode
    self.rating_quote = rating_quote


  def clear_queue(self, reset_expiry: bool = True):
    self.match_id = None
    self.rating_result = None
    self.draft_mode = None
    self.rating_quote = None
    self.team_1 = list()
    self.team_2 = list()
    self.queue = list()
    self.cancel_votes = list()
    self.team1_votes = list()
    self.team2_votes = list()
    self.maps = list()
    self.map_hosts = list()
    # IMPORTANT: waitlist is intentionally NOT cleared here. It persists
    # so it can be promoted to the active queue when the game finishes.
    if reset_expiry:
      self.update_expiry_date()

  def update_expiry_date(self):
    time = datetime.utcnow() + timedelta(minutes=20)
    self.expiry = int(time.timestamp())

class QueueDao:
  def __init__(self):
    session = boto3.Session(
      aws_access_key_id=os.environ.get('AWS_ACCESS_KEY_ID'),
      aws_secret_access_key=os.environ.get('AWS_SECRET_ACCESS_KEY'),
    )
    dynamodb = boto3.resource('dynamodb', region_name="us-east-1")
    self.table = dynamodb.Table(table_name)

  def get_queue(self, guild_id: str, queue_id: str = "1"):
    response = self.table.get_item(
      ConsistentRead=True,
      Key={
        'guild_id': guild_id,
        'queue_id': queue_id,
      }
    )

    print(f'Queue Dao get_queue response: {response}')
    return self.get_queue_record_attributes(response["Item"])

  def get_queue_or_none(self, guild_id: str, queue_id: str):
    """Like get_queue, but returns None instead of raising when the record
    does not exist yet (used by team matches that create their record fresh)."""
    response = self.table.get_item(
      ConsistentRead=True,
      Key={
        'guild_id': guild_id,
        'queue_id': queue_id,
      }
    )
    if "Item" not in response:
      return None
    return self.get_queue_record_attributes(response["Item"])

  def put_queue(self, queue_record: QueueRecord, *, finalize_draft: bool = False):
    current_version = queue_record.version
    # Persist identity before any result can be voted on; retries reuse this ID.
    if not queue_record.match_id and queue_record.team_1 and queue_record.team_2:
      queue_record.match_id = str(uuid.uuid4())
    # New bracket records arrive fully drafted. Older open lobbies may lack a
    # quote, but a vote or waitlist edit must never be labeled a pregame forecast.
    if ((current_version == 0 or finalize_draft) and rating_enabled() and not queue_record.is_team_queue
        and len(queue_record.team_1) == 4 and len(queue_record.team_2) == 4):
      from dao.RatingDao import RatingDao
      quote = queue_record.rating_quote
      fingerprint = RatingDao.fingerprint("solo", queue_record.team_1, queue_record.team_2)
      if not quote or quote["match_id"] != queue_record.match_id or quote["fingerprint"] != fingerprint:
        queue_record.rating_quote = RatingDao().quote_solo(queue_record)
    item = dict(queue_record.__dict__, version=current_version + 1)
    json_ = json.dumps(item, default=set_default)
    print(f'Putting following queue_record: {json_}')
    queue_dict = json.loads(json_, parse_float=Decimal)

    response = None
    try:
      if current_version != 0:
        response = self.table.put_item(Item=queue_dict, ConditionExpression=Attr("version").eq(current_version))
      else:
        response = self.table.put_item(Item=queue_dict,
            ConditionExpression=Attr("queue_id").not_exists())
    except ClientError as err:
      if err.response["Error"]["Code"] == 'ConditionalCheckFailedException':
        # Somebody changed the item in the db while we were changing it!
        print("Queue updated since read, retry!")
        return response
      else:
        raise err

    queue_record.version = current_version + 1
    print(f'Queue Dao put_queue response: {response}')
    return response


  def get_queue_record_attributes(self, response):
    queue = list()
    for user in response['queue']:
      queue.append(user)

    team_1 = list()
    for user in response['team_1']:
      team_1.append(user)

    team_2 = list()
    for user in response['team_2']:
      team_2.append(user)

    cancel_votes = list()
    for user in response['cancel_votes']:
      cancel_votes.append(user)

    team1_votes = list()
    for user in response['team1_votes']:
      team1_votes.append(user)

    team2_votes = list()
    for user in response['team2_votes']:
      team2_votes.append(user)

    maps = list()
    for map in response['maps']:
      maps.append(map)

    waitlist = list()
    if response.get('waitlist') is not None:
      for user in response['waitlist']:
        waitlist.append(user)

    money_queue = False
    if response.get("money_queue") is not None:
      money_queue = response['money_queue']

    is_team_queue = bool(response.get("is_team_queue", False))
    team_1_id = response.get("team_1_id")
    team_2_id = response.get("team_2_id")

    is_bracket = bool(response.get("is_bracket", False))
    tournament_id = response.get("tournament_id")
    bracket_match_id = response.get("bracket_match_id")
    bracket = response.get("bracket")

    return QueueRecord(guild_id=response["guild_id"], queue_id=response["queue_id"], expiry=int(response["expiry"]),
                       team_1=team_1, team_2=team_2, queue=queue, cancel_votes=cancel_votes,
                       money_queue=money_queue,
                       map_set=response["map_set"],
                       result_channel_id=response["result_channel_id"],
                       team_1_channel_id=response["team_1_channel_id"], team_2_channel_id=response["team_2_channel_id"],
                       team1_votes=team1_votes, team2_votes=team2_votes, maps=maps,
                       map_hosts=response.get("map_hosts"),
                       version=response["version"], message_id=response["message_id"], channel_id=response["channel_id"], channel_config=response["channel_config"],
                       waitlist=waitlist,
                       is_team_queue=is_team_queue, team_1_id=team_1_id, team_2_id=team_2_id,
                       is_bracket=is_bracket, tournament_id=tournament_id, bracket_match_id=bracket_match_id, bracket=bracket,
                       match_id=response.get("match_id"),rating_result=response.get("rating_result"),draft_mode=response.get("draft_mode"),
                       rating_quote=response.get("rating_quote"))

  def get_queues_by_prefix(self, guild_id: str, prefix: str):
    """Return all queue records whose queue_id starts with prefix. Used to
    enumerate every per-match record of a bracket tournament in one query."""
    from boto3.dynamodb.conditions import Key
    response = self.table.query(
      KeyConditionExpression=Key("guild_id").eq(guild_id) & Key("queue_id").begins_with(prefix)
    )
    records=[self.get_queue_record_attributes(item) for item in response.get("Items", [])]
    while response.get('LastEvaluatedKey'):
      response=self.table.query(KeyConditionExpression=Key('guild_id').eq(guild_id) & Key('queue_id').begins_with(prefix),
          ExclusiveStartKey=response['LastEvaluatedKey'])
      records.extend(self.get_queue_record_attributes(item) for item in response.get('Items',[]))
    return records
