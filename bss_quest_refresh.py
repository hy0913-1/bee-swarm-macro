"""Detect stale quest text from real harvesting, without guessing completion."""
from bss_gathering import contains
from bss_mob_hover import field_monsters
from bss_survival import clearance


class QuestDisplayRefresh:
    def __init__(self):
        self.field=None;self.previous=None;self.values={};self.changed_at=0
        self.harvest=0;self.last_refresh=-100000;self.unchanged=0;self.report={}
        self.needs_baseline=False

    def tasks(self,state,field):
        pending=[(q,t) for q in state.get('quests',()) for t in q.tasks if not t.done]
        explicit=[(q,t) for q,t in pending if t.kind=='pollen' and t.target==field]
        useful=explicit or [(q,t) for q,t in pending if (t.kind=='pollen' and (
            not t.target or t.target in ('Red','Blue','White') and state['fields'][field].get('colors',{}).get(t.target,0)>0))
            or t.kind=='tokens']
        return {(q.title,t.kind,t.target):(t.current,t.total) for q,t in useful}

    def observe(self,state,field,now):
        data=state.get('fields',{}).get(field)
        if not data or not contains(data,state['position'],margin=0) or state.get('health',0)<=0:
            self.previous=None;return
        if not state.get('quest_panel_ready'):self.previous=None;return
        values=self.tasks(state,field)
        if field!=self.field:self.needs_baseline=True
        if field!=self.field or values!=self.values:
            self.field=field;self.values=values;self.changed_at=now;self.harvest=0
        if self.previous and self.previous[0]==field and .1<=now-self.previous[1]<=8:
            self.harvest+=max(0,state['pollen']-self.previous[2])
        self.previous=(field,now,state['pollen'])

    def due(self,state,decision,now):
        if (not self.field or not self.values or decision.kind not in ('gather','wait','convert','wealth_clock')
                or not state.get('quest_panel_ready') or state.get('dialogue') or state.get('shop') or state.get('blender')
                or state.get('health',0)<state.get('max_health',100)*.85
                or not contains(state['fields'][self.field],state['position'],margin=0)):
            return False
        mobs=field_monsters(state,self.field)
        if mobs and min(clearance(state['position'],m,.5) for m in mobs)<50:return False
        near_end=any(k[1]=='pollen' and k[2]==self.field and total>cur and self.harvest>=total-cur
                     for k,(cur,total) in self.values.items())
        changing_field=decision.kind=='gather' and decision.target!=self.field
        ready=self.needs_baseline or (now-self.changed_at>=15 and self.harvest>=2000) or (near_end and self.harvest>0) or (changing_field and self.harvest>=2000)
        return bool(ready and now-self.last_refresh>=(3 if self.needs_baseline or near_end or changing_field else 20))

    def refreshed(self,after,now):
        before=dict(self.values);fresh=self.tasks(after,self.field)
        progressed=before!=fresh;gained=self.harvest
        explicit=any(k[1]=='pollen' and k[2]==self.field for k in before)
        baseline=self.needs_baseline
        self.unchanged=0 if progressed or baseline else self.unchanged+1
        self.report={'field':self.field,'at':after.get('observed_at'),'counter_changed':progressed,
                     'harvest_since_read':gained,'unchanged_refreshes':self.unchanged,'baseline':baseline,
                     'before':[{'quest':k[0],'target':k[2],'current':v[0]} for k,v in before.items()],
                     'after':[{'quest':k[0],'target':k[2],'current':v[0]} for k,v in fresh.items()]}
        self.last_refresh=now;self.changed_at=now;self.values=fresh;self.harvest=0;self.previous=None
        self.needs_baseline=False
        return bool(not baseline and not progressed and explicit and gained>=5000 and self.unchanged>=2)
