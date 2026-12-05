"""Evidence-backed work comparison; no internet, process access, or spending."""
import json
from pathlib import Path

from bss_progression import Decision,npc_quests
from bss_gathering import contains
from bss_color_fields import ColorRouter,adaptive,fraction,available_fields,unavailable_reason


def knowledge():
    data=json.loads(Path(__file__).with_name('bss_growth_knowledge.json').read_text(encoding='utf-8'))
    if data.get('schema')!=1:raise ValueError('성장 공략 자료 형식이 맞지 않습니다.')
    return data


class GrowthPlanner:
    def __init__(self,catalog=None):
        self.catalog=catalog or knowledge()
        self.color_router=ColorRouter();self.selected=None;self.since=0;self.last_quest=None
        self.report={};self.inventory_stamp=None
        self.material_counts={};self.material_gain_at=None;self.material_cooldowns={}
        self.objectives=None

    @property
    def rates(self):return self.color_router.rates

    @rates.setter
    def rates(self,value):self.color_router.rates=value

    def observe(self,state,field,now):self.color_router.observe(state,field,now)

    def rate(self,field,target,now):return self.color_router.rate(field,target,now)

    def reward(self,quest):
        if quest.title.casefold().startswith('brown bear:'):
            return {'items':{'Royal Jelly':1},'source':'brown','lower_bound':True}
        return self.catalog['quest_rewards'].get(quest.title)

    def fields_for(self,task,state,settings,available):
        if task.target in state['fields']:return [task.target] if task.target in available else []
        if task.target in ('Red','Blue','White'):
            if adaptive(settings):
                chosen=self.color_router.pick(task.target,state,settings,available,getattr(self,'decision_now',0))
                return [chosen] if chosen else []
            pinned=settings.get('preferred_color_fields',{}).get(task.target)
            choices=[pinned] if pinned else available
            choices=[name for name in choices if name in available and fraction(state['fields'][name],task.target)>0]
            # Incidental color in a mostly different-color field is not a
            # sensible destination when a rich field is currently accessible.
            # Explicit field tasks and the user's pinned fields stay valid.
            richest=max((fraction(state['fields'][name],task.target) for name in choices),default=0)
            return [name for name in choices if fraction(state['fields'][name],task.target)>=richest*.5]
        return list(available) if not task.target else []

    def quest_eta(self,quest,state,settings,available,now):
        # Conservative estimate; tasks grouped by field overlap, but tasks in
        # distinct fields sum. Unknown rates or unsupported tasks stay unknown.
        durations={}
        for task in quest.tasks:
            if task.done:continue
            if task.kind!='pollen' or task.total<=0:return None
            choices=[]
            for name in self.fields_for(task,state,settings,available):
                speed=self.rate(name,task.target or '*',now)
                if speed:choices.append((max(0,task.total-task.current)/speed,name))
            if not choices:return None
            seconds,name=min(choices)
            durations[name]=max(durations.get(name,0),seconds)
        return sum(durations.values())

    def choose(self,state,settings,missing,inventory,material_fields,recipes,base,now,blocked,saving_goal=None):
        self.decision_now=now
        saving=bool(saving_goal and saving_goal.get('pending'))
        available=available_fields(state,settings,blocked,now)
        need_jelly=any(missing.get(item) for item in ('Enzymes','Glue','Oil','Red Extract','Blue Extract'))
        blockers=[]
        if need_jelly and inventory.get('Royal Jelly',0)<10:blockers.append('Royal Jelly')
        if missing.get('Glitter') and not inventory.get('Magic Bean'):blockers.append('Magic Bean')
        raw_missing={}
        for item in missing:
            for raw,count in recipes.get(item,{}).items():
                if inventory.get(raw,0)<count:raw_missing[raw]=max(raw_missing.get(raw,0),count-inventory.get(raw,0))
        priority_npc=settings.get('priority_quest_npc')
        priority=[q for q in npc_quests(state['quests'],priority_npc,settings.get('priority_quest_titles',())) if not q.done] if priority_npc else []
        quests=priority or [q for q in state['quests'] if not q.done]
        remaining_pollen=[t for q in quests for t in q.tasks if t.kind=='pollen' and not t.done]
        suspended=[{'quest':q.title,'field':t.target,'reason':unavailable_reason(t.target,state,settings,blocked,now)}
                   for q in quests for t in q.tasks if not t.done and t.kind=='pollen'
                   and t.target in state['fields'] and t.target not in available]
        color_only=adaptive(settings) and bool(remaining_pollen) and all(t.target in ('Red','Blue','White') for t in remaining_pollen)
        objectives=tuple(sorted((q.title,t.kind,t.target) for q in quests for t in q.tasks if not t.done))
        if self.objectives!=objectives:
            # Task completion/new quests invalidate the destination's hold
            # window immediately, even if incidental color still advances.
            self.objectives=objectives;self.selected=None;self.since=now
        def danger(field):
            data=state['fields'][field]
            if not data.get('position'):return 0
            return min(40,15*sum(m.get('health')!=0 and contains(data,m['position'],margin=-6,height=14)
                                for m in state.get('monsters',())))
        candidates=[]
        for quest in quests:
            unfinished=[t for t in quest.tasks if not t.done]
            feasible=bool(unfinished) and all(t.kind=='pollen' and self.fields_for(t,state,settings,available) for t in unfinished)
            reward=self.reward(quest) if feasible else None
            items=reward.get('items',{}) if reward else {}
            reward_value=sum(min(count,missing.get(item,0))*9 for item,count in items.items() if missing.get(item))
            honey_reward=reward.get('honey',0) if reward else 0
            savings_bonus=min(20,honey_reward/250000) if saving else 0
            if need_jelly:reward_value+=min(items.get('Royal Jelly',0),10)*(35 if 'Royal Jelly' in blockers else 5)
            if 'Magic Bean' in blockers:reward_value+=min(items.get('Magic Bean',0),1)*40
            completion=sum(1 if t.done else min(1,t.current/t.total) if t.total else 0 for t in quest.tasks)/max(1,len(quest.tasks))
            eta=self.quest_eta(quest,state,settings,available,now) if feasible else None
            explicit=[t.target for t in unfinished if t.kind=='pollen' and t.target in available]
            quest_fields=explicit if adaptive(settings) and explicit else available
            for field in quest_fields:
                advancing=[t for t in unfinished if t.kind=='pollen' and field in self.fields_for(t,state,settings,available)]
                if not advancing:continue
                overlap=0 if color_only else sum(missing.get(item,0)>0 and field in names for item,names in material_fields.items())
                work=sum(23 if t.target==field else 8*fraction(state['fields'][field],t.target) if t.target in ('Red','Blue','White') else 5 for t in advancing)
                measured=[]
                for task in advancing:
                    speed=self.rate(field,task.target or '*',now)
                    compared=[self.rate(n,task.target or '*',now) for n in self.fields_for(task,state,settings,available)]
                    compared=[v for v in compared if v is not None]
                    best_speed=max(compared,default=0)
                    # One measured field cannot establish superiority over
                    # unknown alternatives. Never treat unknown rates as zero.
                    if speed is not None and len(compared)>=2 and best_speed>0:measured.append(speed/best_speed)
                speed_bonus=20*sum(measured)/len(measured) if measured else 0
                only_color=all(t.kind=='pollen' and t.target in ('Red','Blue','White') for t in unfinished)
                preference=5 if only_color and any(self.catalog.get('user_color_preferences',{}).get(t.target)==field for t in advancing) else 0
                score=18+work+completion*18+min(8,overlap*2)+reward_value+speed_bonus+preference+savings_bonus-danger(field)
                shared=[q.title for q in state['quests'] if q not in quests and any(
                    not t.done and t.kind=='pollen' and (t.target==field or not t.target or
                    t.target in ('Red','Blue','White') and fraction(state['fields'][field],t.target)>0) for t in q.tasks)]
                if settings.get('quest_balance_focus'):score+=min(16,len(shared)*8)
                if eta is not None:score+=min(20,900/max(45,eta))
                if not feasible:score-=15
                routes={t.target:self.color_router.reports[t.target] for t in advancing
                        if adaptive(settings) and t.target in self.color_router.reports}
                candidates.append({'mode':'quest','field':field,'quest':quest.title,'score':round(score,2),
                                   'reward':items,'reward_source':reward.get('source') if reward else None,
                                   'reward_lower_bound':bool(reward and reward.get('lower_bound')),
                                   'honey_reward':honey_reward or None,'savings_bonus':savings_bonus,
                                   'completion':round(completion,3),'eta_seconds':round(eta) if eta is not None else None,
                                   'measured_speed_bonus':round(speed_bonus,2),'danger_penalty':danger(field),
                                   'advancing_targets':[t.target or '*' for t in advancing],
                                   'shared_quests':shared,
                                   'target_color_fractions':{t.target:fraction(state['fields'][field],t.target)
                                                             for t in advancing if t.target in ('Red','Blue','White')},
                                   'color_routes':routes,
                                   'reason':('퀘스트 지정 꽃밭 수집 · '+field+(' · 로열젤리 확정 보상' if 'Royal Jelly' in blockers and items.get('Royal Jelly') else '')) if any(t.target==field for t in advancing) else
                                            ' · '.join(r['reason'] for r in routes.values()) if routes else
                                            '제작을 막는 로열젤리 확정 보상' if 'Royal Jelly' in blockers and items.get('Royal Jelly') else
                                            '부족한 장비 재료의 퀘스트 보상' if reward_value else '남은 퀘스트 목표 진행'})
        for field in available:
            matching=[item for item in missing if field in material_fields.get(item,())]
            raw=[item for item in raw_missing if field in material_fields.get(item,())]
            if not matching and not raw:continue
            overlap=sum(any(t.kind=='pollen' and not t.done and field in self.fields_for(t,state,settings,available) for t in q.tasks) for q in quests)
            score=27+min(9,len(matching)*3)+overlap*7-danger(field)
            if raw:score+=4
            if any(item in raw for item in ('Pineapple','Sunflower Seed','Strawberry','Blueberry')):score+=20
            if 'Royal Jelly' in blockers:score-=12
            if saving:score-=10 if overlap else 25
            candidates.append({'mode':'materials','field':field,'score':score,'materials':matching+raw,
                               'savings_detour_penalty':(10 if overlap else 25) if saving else 0,
                               'eta_seconds':None,'reason':'장비 재료·퀘스트 동시 진행' if overlap else '부족한 장비 재료 수집 · 드롭 시간 미확인'})
        if settings.get('quest_balance_focus') and any(c['mode']=='quest' for c in candidates):
            candidates=[c for c in candidates if c['mode']=='quest']
        if color_only:candidates=[c for c in candidates if c['mode']=='quest']
        elif adaptive(settings):
            required={t.target for t in remaining_pollen if t.target in state['fields']}
            required_candidates=[c for c in candidates if c['mode']=='quest' and c['field'] in required]
            if required_candidates:candidates=required_candidates
        if not candidates:
            self.report={'selected':None,'blockers':blockers,'primary_goal':saving_goal,'suspended_quests':suspended,'reason':'진행 가능한 안전한 목표 없음 · 기존 대기 유지'}
            if color_only:
                self.report['color_routing']=self.color_router.reports
                return Decision('wait',reason='색깔 퀘스트 우선 꽃밭 진입/안전 대기 · 다른 밭으로 임의 전환하지 않음')
            return base
        current_material=next((c for c in candidates if (c['mode'],c.get('quest'),c['field'])==self.selected and c['mode']=='materials'),None)
        if current_material:
            names=current_material['materials']
            if self.material_gain_at is None or any(inventory.get(n,0)>self.material_counts.get(n,0) for n in names):
                self.material_gain_at=now
            self.material_counts={n:inventory.get(n,0) for n in names}
            if now-self.material_gain_at>=180:
                self.material_cooldowns[current_material['field']]=now+120
                self.material_gain_at=now
        for candidate in candidates:
            if candidate['mode']=='materials' and self.material_cooldowns.get(candidate['field'],0)>now:
                candidate['score']-=25
                candidate['reason']+=' · 최근 재료 증가가 없어 우선순위 하향'
        best=max(candidates,key=lambda c:(c['score'],c['mode']=='quest',c['field']))
        quest_candidates=[c for c in candidates if c['mode']=='quest']
        if self.last_quest is None:self.last_quest=now
        if quest_candidates and now-self.last_quest>=480:
            best=max(quest_candidates,key=lambda c:(c['score'],c['field']))
            best=dict(best,reason='장비 수집 중 퀘스트 장기 방치 방지 · '+best['reason'])
        # Keep a valid destination briefly when choices are close. A completed
        # target disappears and a newly critical bottleneck can preempt it.
        key=lambda c:(c['mode'],c.get('quest'),c['field'])
        current=next((c for c in candidates if key(c)==self.selected),None)
        explicit_in_progress=bool(adaptive(settings) and current and current['mode']=='quest' and any(
            q.title==current.get('quest') and any(not t.done and t.kind=='pollen' and t.target==current['field'] for t in q.tasks)
            for q in quests))
        if explicit_in_progress:
            # Finish the chosen required field. Mere mob appearance or small
            # scoring changes must not bounce between two unfinished fields;
            # actual danger/cooldown still removes this candidate entirely.
            best=current
        elif current and now-self.since<60 and best['score']<current['score']+15:best=current
        if key(best)!=self.selected:
            self.selected=key(best);self.since=now
            self.material_gain_at=now;self.material_counts={n:inventory.get(n,0) for n in best.get('materials',())}
        if best['mode']=='quest':self.last_quest=now
        if best['mode']=='materials' and suspended:
            waiting=' / '.join(dict.fromkeys(row['field']+' 대기: '+row['reason'] for row in suspended))
            best=dict(best,reason=waiting+' · 임시 재료 수집 · 해제 후 퀘스트 우선 복귀')
        self.report={'checked_at':self.catalog['checked_at'],'stage':self.catalog['stage']['label'] if 25<=state['hive']['bees']<=34 else '현재 계정 진행 단계',
                     'selected':best,'blockers':blockers,'raw_missing_for_next_craft':raw_missing,
                     'primary_goal':saving_goal,
                     'color_routing':self.color_router.reports if adaptive(settings) else {},
                     'suspended_quests':suspended,
                     'alternatives':sorted(candidates,key=lambda c:c['score'],reverse=True)[:6],
                     'score_note':'우선순위 정책 점수이며 실측 수익·드롭 확률을 뜻하지 않음',
                     'eta_note':'관측한 속도로 남은 채집 시간만 추정(변환·이동 제외) · 희귀 드롭 시간은 계산하지 않음'}
        title=best.get('quest','재료 수집')
        prefix='도자기 꿀뜨개 저축 · ' if saving else ''
        return Decision('gather',best['field'],f"{prefix}성장 판단 · {title} · {best['reason']}")
