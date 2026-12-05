"""Persistent repeat-NPC schedule; never waits at the NPC or sends input."""
import json
from pathlib import Path
import re
from kl_atomic import write_text


def cooldown_seconds(pages):
    for text in reversed(pages):
        if not re.search(r'come back|wait|next quest|another quest|ready|cooldown',text,re.I):
            continue
        clock=re.search(r'(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)',text)
        if clock:
            value=(int(clock[1])*3600+int(clock[2])*60+int(clock[3])) if clock[3] else int(clock[1])*60+int(clock[2])
            if value<=3600:return value
        units=[(r'(\d+)\s*(?:hours?|hrs?)\b',3600),(r'(\d+)\s*(?:minutes?|mins?)\b',60),(r'(\d+)\s*(?:seconds?|secs?)\b',1)]
        found=[int(m[1])*scale for pattern,scale in units for m in re.finditer(pattern,text,re.I)]
        if found and sum(found)<=3600:return sum(found)
    return None


class RepeatQuests:
    def __init__(self, account, path):
        self.account,self.path=account,Path(path)
        try:self.all=json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError,ValueError):self.all={}
        self.records=self.all.setdefault(account,{})

    def active(self,name,quests):
        known=set(self.records.get(name,{}).get('active_titles',[]))
        return [q for q in quests if q.title in known or q.title.casefold().startswith((name.casefold()+':',name.casefold()+"'s"))
                or q.giver==name]

    def due(self,state,now,settings):
        for name in settings.get('repeat_quest_npcs',['Brown Bear']):
            if name not in settings['quest_npcs'] or name not in state.get('npcs',{}):continue
            active=self.active(name,state['quests'])
            if active:
                if all(q.done for q in active) and now-self.records.get(name,{}).get('last_visit_at',-1e9)>=120:
                    return name
                continue
            if now>=self.records.get(name,{}).get('next_at',0):return name
        return None

    def after_visit(self,name,before,after,now,pages):
        added={q.title for q in after}-{q.title for q in before}
        previous=self.records.get(name,{})
        record=dict(previous,last_visit_at=now)
        if added:
            record.update(active_titles=sorted(added),next_at=now+3600,accepted_at=now,source='accepted')
        else:
            record['active_titles']=[q.title for q in self.active(name,after)]
            remaining=cooldown_seconds(pages)
            if remaining is not None:
                record.update(next_at=now+remaining+5,source='dialogue_timer')
            elif previous.get('next_at',0)<=now:
                record.update(next_at=now+300,source='bounded_retry')
        self.records[name]=record
        self.path.parent.mkdir(parents=True,exist_ok=True)
        write_text(self.path,json.dumps(self.all,ensure_ascii=False,indent=2))
        return record
