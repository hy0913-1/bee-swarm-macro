"""Bounded Brown/Black work slices, using observed harvesting time only."""
import json
from pathlib import Path


NAMES=('Brown Bear','Black Bear')


class QuestBalance:
    def __init__(self,record=None):
        record=record or {}
        # Start with the previously starved main quest. Never infer a giver
        # merely because a quest has no NPC prefix.
        self.phase=record.get('phase') if record.get('phase') in NAMES else 'Black Bear'
        self.used={n:max(0,min(3600,float(record.get('used',{}).get(n,0)))) for n in NAMES}
        self.known={n:list(titles) for n,titles in record.get('known_titles',{}).items() if isinstance(n,str) and isinstance(titles,list)}
        for n in NAMES:self.known.setdefault(n,[])
        catalog=json.loads(Path(__file__).with_name('bss_growth_knowledge.json').read_text(encoding='utf-8'))
        for title,reward in catalog.get('quest_rewards',{}).items():
            if reward.get('giver') in NAMES and title not in self.known[reward['giver']]:
                self.known[reward['giver']].append(title)
        self.focus=None;self.previous=None;self.report={};self.limits={};self.tasks=();self.mode='balanced'

    def remember(self,npc,before,after):
        if not npc:return
        added={q.title for q in after}-{q.title for q in before}
        self.known[npc]=sorted(set(self.known.get(npc,()))|added)

    def record(self):
        return {'phase':self.phase,'used':self.used.copy(),'known_titles':self.known}

    def settings(self,state,settings,now,blocked):
        from bss_progression import npc_quests,task_can_progress
        from bss_color_fields import available_fields
        if not settings.get('quest_balance_enabled'):
            self.focus=None;self.previous=None;self.report={};return settings
        self.mode=settings.get('quest_balance_mode','balanced')
        primary=self.mode=='black_primary'
        self.limits={n:max(60,min(3600,float(settings.get(key,default)))) for n,key,default in (
            ('Brown Bear','brown_quest_slice_seconds',600),('Black Bear','black_quest_slice_seconds',300))}
        available=available_fields(state,settings,blocked,now)
        groups={n:npc_quests(state['quests'],n,self.known[n]+(
            list(settings.get('priority_quest_titles',())) if n==settings.get('priority_quest_npc') else [])) for n in NAMES}
        actionable={n:[q for q in groups[n] if not q.done and any(
            task_can_progress(t,state['fields'],available,settings) for t in q.tasks)] for n in NAMES}
        if primary:
            self.phase='Black Bear'
        elif self.used[self.phase]>=self.limits[self.phase]:
            self.used[self.phase]=0
            self.phase=next(n for n in NAMES if n!=self.phase)
            self.previous=None
        self.focus=self.phase if actionable[self.phase] else next((n for n in NAMES if actionable[n]),None)
        self.tasks=tuple(t for q in groups.get(self.focus,()) for t in q.tasks if not t.done)
        self.report={'enabled':True,'mode':self.mode,'phase':self.phase,'focus':self.focus,'used_seconds':self.used.copy(),
                     'slice_seconds':self.limits.copy(),
                     'remaining_seconds':round(max(0,self.limits[self.focus]-self.used[self.focus])) if self.focus and not primary else None,
                     'main_quest_missing':not groups['Black Bear'],
                     'waiting':{n:[q.title for q in groups[n] if not q.done] for n in NAMES if not actionable[n]},
                     'reason':'검은곰 주력 · 갈색곰은 공통 목표/검은곰 진행 불가 시 보조' if primary else '실제 채집 시간 교대 · 회복/변환/이동 시간 제외'}
        # A work focus is temporary and never overwrites the user's config.
        return dict(settings,priority_quest_npc=self.focus,
                    priority_quest_titles=[q.title for q in groups.get(self.focus,())],
                    quest_balance_focus=self.focus)

    def observe(self,state,decision,field,now):
        from bss_gathering import contains
        data=state.get('fields',{}).get(field)
        active=bool(self.focus and data and data.get('position') and
                    decision.kind in ('gather','corner_kite','mob_hover') and decision.target==field and
                    state.get('quest_panel_ready') and not state.get('dialogue') and not state.get('shop') and
                    state.get('health',0)>0 and contains(data,state['position'],margin=0) and
                    any(t.kind=='pollen' and (t.target==field or not t.target or
                        t.target in ('Red','Blue','White') and data.get('colors',{}).get(t.target,0)>0) for t in self.tasks))
        # Count only a confirmed positive harvest interval in the same field.
        # Long UI/input stalls and non-gathering jobs never exhaust a slice.
        if active and self.previous:
            focus,old_field,at,pollen=self.previous
            elapsed=now-at
            if focus==self.focus and old_field==field and 0<elapsed<=5 and state['pollen']>pollen:
                self.used[self.focus]+=elapsed
        self.previous=(self.focus,field,now,state['pollen']) if active else None
        if self.report:
            self.report['used_seconds']=self.used.copy()
            self.report['remaining_seconds']=round(max(0,self.limits[self.focus]-self.used[self.focus])) if self.focus and self.mode!='black_primary' else None

    def slice_finished(self):
        return bool(self.mode!='black_primary' and self.focus==self.phase and self.focus and self.used[self.focus]>=self.limits.get(self.focus,float('inf')))
