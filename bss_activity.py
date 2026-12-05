"""Account-scoped observed stock and encounter records; no input or game writes."""
import json
from pathlib import Path
from kl_atomic import write_text


def read_activity(data, account):
    try:
        return json.loads((Path(data)/'activity.json').read_text(encoding='utf-8')).get(account,{})
    except (OSError,ValueError):
        return {}


class Activity:
    def __init__(self, data, account, session):
        self.path=Path(data)/'activity.json';self.account=account;self.session=session
        try:self.records=json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError,ValueError):self.records={}
        self.record=self.records.setdefault(account,{'tracking_since':None,'bosses':{}})
        self.last_save=0

    def save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        write_text(self.path,json.dumps(self.records,ensure_ascii=False,indent=2))

    def inventory(self, counts, now):
        if not counts:return
        self.record['inventory']={'items':dict(counts),'observed_at':now,'source':'visible_inventory'}
        self.record.pop('inventory_error',None);self.save()

    def kill(self, name, key, now, evidence):
        self.record['tracking_since']=self.record.get('tracking_since') or now
        boss=self.record.setdefault('bosses',{}).setdefault(name,{'confirmed':0,'events':[]})
        if any(e['key']==key for e in boss['events']):return False
        boss['confirmed']+=1
        boss['events']=(boss['events']+[{'key':key,'at':now,'evidence':evidence}])[-100:]
        boss['last_at']=now;self.save();return True

    def observe_mondo(self, state, tokens, now):
        """Count a participating encounter only with death or corroborated drops.

        Despawn/missing alone is deliberately insufficient. State is durable so a
        worker restart cannot count the same death again.
        """
        if state.get('health',0)<=0:return
        ids={t['id'] for t in tokens};boss=state.get('mondo')
        prior=self.record.get('mondo_observation',{})
        if boss and boss.get('alive'):
            health=next((m.get('health') for m in state.get('monsters',[]) if m['id']==boss['id']),None)
            key=f'{self.session}:{boss["id"]}'
            if prior.get('key')!=key or (prior.get('counted') and now-prior.get('last_seen',now)>120):
                prior={'key':key,'spawn_at':now,'id':boss['id'],'counted':False}
            old=prior.get('health')
            from bss_gathering import contains
            field=state.get('fields',{}).get('Mountain Top Field')
            participating=bool(field and contains(field,state['position'],margin=-10,height=40))
            if participating and old is not None and health is not None and health<old:
                prior['participated_at']=now
            prior.update(health=health,last_seen=now,tokens=list(ids))
            self.record['mondo_observation']=prior
        elif prior and not prior.get('counted') and now-prior.get('last_seen',0)<=10:
            participated=now-prior.get('participated_at',-1000)<=15
            explicit=bool((boss and boss['id']==prior['id'] and not boss.get('alive')) or prior['id'] in state.get('dead_monster_ids',[]))
            drops=len(ids-set(prior.get('tokens',[])))>=5
            if participated and (explicit or drops):
                event=prior['key']+':'+str(prior['spawn_at'])
                self.kill('mondo',event,now,'health_zero' if explicit else 'damage_then_fresh_drops')
                prior['counted']=True;self.save()
        if now-self.last_save>=5:
            self.last_save=now;self.save()
