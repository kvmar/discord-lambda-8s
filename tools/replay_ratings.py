"""Validate and replay authorized JSONL results OFFLINE. Never calls AWS.

Each line: {"match_id":"...","timestamp":1700000000,"winners":[four IDs],
            "losers":[four IDs],"namespace":"solo"}
For premade ratings use namespace=team and one team ID on each side.
Solo events normally use the ratings before each outcome. Live shared-SR
receipts with prediction_source="draft" retain their original promised odds.
Produce a new-season snapshot and permanent receipt items for operator review.
The default bundle targets the existing queue table. Use --storage dedicated
for deployments configured with a separate RATING_TABLE.
Do not install a snapshot without ALL its receipts; see docs/RATING_V2.md.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path

from rating.model import SkillState
from rating.state import outcome_fields, state_type
from rating.storage import RATING_PARTITION_PREFIX, queue_logical_item, queue_storage_item


def replay(events,guild_id,season,namespace='solo', *, storage='queue'):
    if not guild_id or not season or len(season)>64 or '#' in season:
        raise ValueError('Explicit guild and valid new season required')
    if storage not in ('queue', 'dedicated'):
        raise ValueError('Choose queue or dedicated storage')
    state=state_type(namespace)()
    seen={}
    receipts=[]
    scores=[]
    for index,event in enumerate(events,1):
        if str(event.get('guild_id', '')).startswith(RATING_PARTITION_PREFIX):
            event = queue_logical_item(event)
        if event.get('guild_id', guild_id) != guild_id:
            raise ValueError(f'Line {index}: source guild differs from the requested guild')
        if event.get('namespace',namespace)!=namespace:
            raise ValueError(f'Line {index}: mixed rating namespaces')
        match_id=event['match_id']
        timestamp=event['timestamp']
        if not isinstance(match_id,str) or not match_id or len(match_id)>128:
            raise ValueError(f'Line {index}: invalid match_id')
        if 'record_id' in event and event['record_id'] != 'MATCH#' + match_id:
            raise ValueError(f'Line {index}: receipt key does not match its match_id')
        if not isinstance(timestamp,int) or timestamp<=0:
            raise ValueError(f'Line {index}: timestamp must be positive UTC Unix seconds')
        a,b=event['winners'],event['losers']
        SkillState.validate_teams(a,b,4 if namespace=='solo' else 1)
        canonical=json.dumps([namespace,sorted(a),sorted(b)],separators=(',',':'))
        fingerprint=hashlib.sha256(canonical.encode()).hexdigest()
        if event.get('fingerprint',fingerprint)!=fingerprint:
            raise ValueError(f'Line {index}: receipt does not match its teams')
        captains=event.get('captains',())
        quote=None
        if namespace=='solo' and event.get('prediction_source')=='draft':
            if event.get('model')!=state.model_id:
                raise ValueError(f'Line {index}: draft odds belong to a different model')
            quote=float(event['predicted_winner_probability'])
        identity=(fingerprint,timestamp,tuple(sorted(captains)),quote)
        if match_id in seen:
            if seen[match_id]!=identity:
                raise ValueError(f'Line {index}: conflicting duplicate match_id')
            continue
        seen[match_id]=identity
        if timestamp<state.timestamp:
            raise ValueError(f'Line {index}: history is out of chronological order')
        if quote is None:
            probability=state.update(a,b,timestamp,captains=captains)
        else:
            probability=state.update(a,b,timestamp,captains=captains,winner_probability=quote)
        scores.append(probability)
        receipt=dict(guild_id=guild_id,record_id='MATCH#'+match_id,match_id=match_id,
            season=season,namespace=namespace,fingerprint=fingerprint,
            winners=a,losers=b,captains=list(captains),timestamp=timestamp,queue_id=event.get('queue_id','import'),
            state_version=len(receipts)+1,predicted_winner_probability=str(probability),
            notification_status='historical-import')
        receipt.update(outcome_fields(state,a,b))
        if namespace=='solo':
            receipt['prediction_source']='pre_result' if quote is None else 'draft'
            if quote is not None and 'quote_state_version' in event:
                receipt['quote_state_version']=int(event['quote_state_version'])
        receipts.append(receipt)
    if not receipts:
        raise ValueError('No results provided; SR-only records cannot reconstruct skill')
    snapshot=dict(guild_id=guild_id,record_id=f'STATE#{season}#{namespace}',version=len(receipts),
                  payload=json.dumps(state.to_dict(),separators=(',',':'),allow_nan=False))
    if storage == 'queue':
        snapshot = queue_storage_item(snapshot)
        receipts = [queue_storage_item(receipt) for receipt in receipts]
    return dict(storage=storage,schema_version=state.schema_version,snapshot=snapshot,receipts=receipts,
        metrics=dict(matches=len(receipts),prequential_log_loss=sum(-math.log(max(p,1e-12)) for p in scores)/len(scores),
                     brier=sum((1-p)**2 for p in scores)/len(scores)),
        warning='Offline review bundle, not an applied migration. Import into an empty reviewed season while the bot is paused. Preserve every receipt.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input',required=True)
    p.add_argument('--output',required=True)
    p.add_argument('--guild',required=True)
    p.add_argument('--season',required=True)
    p.add_argument('--namespace',choices=('solo','team'),default='solo')
    p.add_argument('--storage', choices=('queue', 'dedicated'), default='queue',
                   help='Output table layout. Use dedicated when RATING_TABLE is explicitly configured.')
    args=p.parse_args()
    events=[json.loads(line) for line in Path(args.input).read_text(encoding='utf-8').splitlines() if line.strip()]
    result=replay(events,args.guild,args.season,args.namespace,storage=args.storage)
    # Never overwrite an existing reviewed bundle by accident.
    with Path(args.output).open('x',encoding='utf-8') as stream:
        json.dump(result,stream,indent=2)
    print(json.dumps(result['metrics']))


if __name__=='__main__':
    main()
