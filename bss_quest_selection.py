"""Account-bound quest selection; all policy functions are input/process free."""
import json
import re
from functools import lru_cache
from pathlib import Path

MODES=('auto','npc','quest')
NPCS=('Black Bear','Brown Bear','Polar Bear','Panda Bear','Science Bear','Mother Bear',
      'Dapper Bear','Spirit Bear','Onett','Bee Bear')


def selection_spec(settings,account=None):
    value=settings.get('quest_selection',{})
    if not isinstance(value,dict) or value.get('mode','auto') not in MODES:return {'mode':'auto'}
    if value.get('account') and account is not None and value['account']!=account:return {'mode':'auto'}
    return value


@lru_cache(maxsize=1)
def catalog():
    data=json.loads(Path(__file__).with_name('bss_growth_knowledge.json').read_text('utf-8'))
    return {title:value.get('giver','') for title,value in data.get('quest_rewards',{}).items()}


def quest_giver(quest,known=None):
    if quest.giver:return quest.giver
    if catalog().get(quest.title):return catalog()[quest.title]
    matches=[npc for npc,titles in (known or {}).items() if quest.title in titles]
    return matches[0] if len(matches)==1 else ''


def ready_to_turn_in(quest,npc):
    return quest.done or bool(npc and quest.tasks and all(t.done or re.match(
        r'^Talk to '+re.escape(npc)+r'(?:[.!\n]|$)',t.text) for t in quest.tasks))


def apply_selection(state,settings,known=None):
    spec=selection_spec(settings,state.get('account',settings.get('account')));mode=spec.get('mode','auto')
    if mode=='auto':return state,settings,{'mode':'auto','phase':'automatic'}
    npc=spec.get('npc','');title=spec.get('title','');known=dict(known or {})
    if npc and spec.get('known_titles'):known[npc]=list(set(known.get(npc,()))|set(spec['known_titles']))
    quests=list(state.get('quests',()))
    if mode=='npc':selected=[q for q in quests if quest_giver(q,known)==npc] if npc else []
    else:selected=[q for q in quests if q.title==title]
    inferred={quest_giver(q,known) for q in selected}-{''}
    mismatch=bool(npc and inferred and inferred!={npc})
    if not npc and len(inferred)==1:npc=next(iter(inferred))
    phase=('invalid' if mismatch or mode=='npc' and not npc or mode=='quest' and not title else
           'ambiguous' if mode=='quest' and len(selected)>1 else
           'need_quest' if mode=='npc' and not selected else
           'missing' if not selected else 'complete' if all(ready_to_turn_in(q,npc) for q in selected) else 'working')
    report={'mode':mode,'npc':npc,'title':title,'phase':phase,'titles':[q.title for q in selected]}
    effective=dict(settings,quest_balance_enabled=False,quest_balance_focus=None,initial_quest_npc=None,
                   priority_quest_npc=None,priority_quest_titles=[],mythic_priority_enabled=False,
                   quest_npcs=[npc] if npc else [],
                   repeat_quest_npcs=[npc] if mode=='npc' and npc in settings.get('repeat_quest_npcs',()) else [],
                   selected_quest_titles=report['titles'],manual_quest_selection=True)
    effective.update(auto_buy=False,purchase_goals=[])
    observed=dict(state,quests=tuple(selected),alerts=[n for n in state.get('alerts',()) if n==npc])
    return observed,effective,report


def quest_choices(state,known=None):
    return [{'title':q.title,'npc':quest_giver(q,known),'done':q.done} for q in state.get('quests',())]
