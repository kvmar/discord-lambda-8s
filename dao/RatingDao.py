"""Versioned snapshots and permanent result receipts, committed atomically.

Ratings share the queue table by default. An explicit RATING_TABLE preserves
the dedicated-table layout used by earlier deployments.
"""
import hashlib
import json
import os
import time

import boto3
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from rating.model import SkillState
from rating.state import outcome_fields, state_type
from rating.storage import queue_logical_item, queue_storage_item, queue_storage_key, storage_target


class RatingConflict(RuntimeError):
    pass


class ResultMismatch(ValueError):
    pass


class RatingDao:
    def __init__(self, client=None, table_name=None, season=None):
        self.table_name, sort_key = storage_target(os.environ, table_name)
        self.uses_queue_table = sort_key == "queue_id"
        self.season = season or os.environ.get("RATING_SEASON", "v2-1")
        self.solo_season = season or os.environ.get("RATING_SOLO_SEASON", self.season)
        if not self.season or len(self.season)>64 or "#" in self.season:
            raise ValueError("RATING_SEASON must be 1-64 characters without #")
        if not self.solo_season or len(self.solo_season)>64 or "#" in self.solo_season:
            raise ValueError("RATING_SOLO_SEASON must be 1-64 characters without #")
        # Match the existing queue/team DAOs: all transaction tables share a region.
        self.client = client or boto3.client("dynamodb",region_name="us-east-1")
        self.serializer = TypeSerializer()

    def _encode(self, item):
        return {k:self.serializer.serialize(v) for k,v in item.items()}

    def _rating_key(self, guild_id, record_id):
        if self.uses_queue_table:
            return queue_storage_key(guild_id, record_id)
        return {"guild_id": guild_id, "record_id": record_id}

    def _encode_rating(self, item):
        return self._encode(queue_storage_item(item) if self.uses_queue_table else item)

    def _get(self,guild_id,record_id):
        from boto3.dynamodb.types import TypeDeserializer
        response=self.client.get_item(TableName=self.table_name,
            Key=self._encode(self._rating_key(guild_id,record_id)),ConsistentRead=True)
        item = {k:TypeDeserializer().deserialize(v) for k,v in response.get("Item",{}).items()}
        return queue_logical_item(item) if item and self.uses_queue_table else item

    def snapshot_key(self, namespace):
        if namespace not in ("solo","team"):
            raise ValueError("Unknown rating namespace")
        season = self.solo_season if namespace == "solo" else self.season
        return f"STATE#{season}#{namespace}"

    def load(self,guild_id,namespace="solo"):
        model = state_type(namespace)
        item=self._get(guild_id,self.snapshot_key(namespace))
        if not item:
            return model(),0
        data = json.loads(item["payload"])
        if namespace == "solo" and data.get("schema_version") == SkillState.schema_version:
            raise ValueError("Existing solo snapshot uses joint ratings. Replay the season into a new "
                             "RATING_SOLO_SEASON before enabling shared solo SR, or start a new solo season.")
        return model.from_dict(data),int(item["version"])

    def quote_solo(self, queue):
        """Capture the team's forecast while the finalized roster is saved."""
        state, version = self.load(queue.guild_id, "solo")
        return dict(match_id=queue.match_id, season=self.solo_season, state_version=version,
                    fingerprint=self.fingerprint("solo", queue.team_1, queue.team_2),
                    team_1_probability=str(state.predict(queue.team_1, queue.team_2)))

    @staticmethod
    def fingerprint(namespace,winners,losers):
        data=json.dumps([namespace,sorted(winners),sorted(losers)],separators=(",",":"))
        return hashlib.sha256(data.encode()).hexdigest()

    def receipt(self,guild_id,match_id):
        # Deliberately independent of season: changing season cannot re-rate an old match.
        return self._get(guild_id,"MATCH#"+match_id)

    def commit(self,guild_id,match_id,namespace,winners,losers,*,queue_before,queue_after,
               queue_table,timestamp=None,captains=(),extra_writes=(),guard_writes=()):
        SkillState.validate_teams(winners,losers,4 if namespace=="solo" else 1)
        if not match_id or not isinstance(match_id,str) or len(match_id)>128:
            raise ValueError("A stable match ID is required")
        fingerprint=self.fingerprint(namespace,winners,losers)
        existing=self.receipt(guild_id,match_id)
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise ResultMismatch("This match already has a different recorded result")
            return False
        if queue_before.guild_id != guild_id or queue_after.guild_id != guild_id:
            raise ValueError("Cross-guild result rejected")
        state,version=self.load(guild_id,namespace)
        timestamp=int(time.time()) if timestamp is None else int(timestamp)
        # Live requests may race by seconds. The state version defines serialization.
        timestamp=max(timestamp,state.timestamp)
        season = self.solo_season if namespace == "solo" else self.season
        quote = getattr(queue_before, "rating_quote", None) if namespace == "solo" else None
        if quote is not None:
            if (quote["season"] != season or quote["match_id"] != match_id
                    or quote["fingerprint"] != self.fingerprint("solo", queue_before.team_1, queue_before.team_2)):
                raise ResultMismatch("The solo rating quote does not match this season, match and draft")
            p1 = float(quote["team_1_probability"])
            if set(winners) == set(queue_before.team_1) and set(losers) == set(queue_before.team_2):
                winner_probability = p1
            elif set(winners) == set(queue_before.team_2) and set(losers) == set(queue_before.team_1):
                winner_probability = 1 - p1
            else:
                raise ResultMismatch("The solo result does not match the drafted teams")
            probability=state.update(winners,losers,timestamp,captains=captains,
                                     winner_probability=winner_probability)
        else:
            probability=state.update(winners,losers,timestamp,captains=captains)
        snapshot=dict(guild_id=guild_id,record_id=self.snapshot_key(namespace),version=version+1,
                      payload=json.dumps(state.to_dict(),separators=(",",":"),allow_nan=False))
        receipt=dict(guild_id=guild_id,record_id="MATCH#"+match_id,match_id=match_id,
                     season=season,namespace=namespace,maps=list(queue_before.maps),
                     draft_mode=queue_before.draft_mode or "unknown",captains=list(captains),
                     rosters={"A":list(queue_before.team_1),"B":list(queue_before.team_2)},
                     fingerprint=fingerprint,winners=winners,losers=losers,
                     timestamp=timestamp,queue_id=queue_before.queue_id,state_version=version+1,
                     predicted_winner_probability=str(probability),
                     notification_status="pending")
        receipt.update(outcome_fields(state, winners, losers))
        if namespace == "solo":
            receipt["prediction_source"] = "draft" if quote else "pre_result"
            if quote:
                receipt["quote_state_version"] = int(quote["state_version"])
        from dao import set_default
        after=json.loads(json.dumps(queue_after.__dict__,default=set_default))
        after["version"]=int(queue_before.version)+1
        # Queue objects contain only integers/strings/lists; rating floats are in JSON payload.
        writes=[{"Put":{"TableName":self.table_name,"Item":self._encode_rating(receipt),
                         "ConditionExpression":"attribute_not_exists(guild_id)"}},
                {"Put":{"TableName":self.table_name,"Item":self._encode_rating(snapshot),
                         "ConditionExpression":"#v = :v" if version else "attribute_not_exists(guild_id)",
                         **({"ExpressionAttributeNames":{"#v":"version"},"ExpressionAttributeValues":{":v":{"N":str(version)}}} if version else {})}},
                {"Put":{"TableName":queue_table,"Item":self._encode(after),
                         "ConditionExpression":"#v = :v AND match_id = :m",
                         "ExpressionAttributeNames":{"#v":"version"},
                         "ExpressionAttributeValues":{":v":{"N":str(queue_before.version)},":m":{"S":match_id}}}}]
        writes.extend(extra_writes)
        writes.extend(guard_writes)
        try:
            self.client.transact_write_items(TransactItems=writes)
        except ClientError as exc:
            code=exc.response["Error"]["Code"]
            if code in ("TransactionCanceledException","TransactionConflictException"):
                existing=self.receipt(guild_id,match_id)
                if existing:
                    if existing["fingerprint"] != fingerprint:
                        raise ResultMismatch("Conflicting match result") from exc
                    return False
                reasons=exc.response.get("CancellationReasons",[])
                if any(r.get("Code") not in (None,"None","ConditionalCheckFailed","TransactionConflict") for r in reasons):
                    raise
                raise RatingConflict("Queue or ratings changed; reload and retry the result") from exc
            raise
        queue_after.version=after["version"]
        return True

    def mark_notified(self,guild_id,match_id):
        self.client.update_item(TableName=self.table_name,
            Key=self._encode(self._rating_key(guild_id,"MATCH#"+match_id)),
            UpdateExpression="SET notification_status = :s",
            ConditionExpression="attribute_exists(guild_id)",
            ExpressionAttributeValues={":s":{"S":"sent"}})
