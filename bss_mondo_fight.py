"""Opt-in Mondo encounter policy and walking geometry, independent of input."""
import math
from bss_gathering import contains, flat_distance
from bss_survival import path_clearance, clearance, prediction
from bss_progression import Decision


def live_mondo(state):
    field=state.get('fields',{}).get('Mountain Top Field')
    if not field:
        return None
    return next((m for m in state.get('monsters',[]) if 'mondo chick' in m['name'].casefold()
                 and (m.get('health') is None or m['health']>0)
                 and contains(field,m['position'],margin=-10,height=40)),None)


class MondoFight:
    def __init__(self):
        self.boss_id=None
        self.blocked_id=None
        self.started=self.damage_at=0
        self.lowest_health=None
        self.entered=False
        self.phase='watching'
        self.missing_since=None
        self.active_seconds=0
        self.no_damage_active=0
        self.last_tick=None
        self.last_active=False
        self.retries=0
        self.retry_at=0
        self.retry_reason=''

    def pause(self,now):
        self.last_tick=now;self.last_active=False;self.damage_at=now

    def retry(self,reason,now,settings):
        self.entered=False;self.last_active=False;self.retry_reason=reason
        if self.retries>=settings.get('mondo_retry_limit',2):
            self.skip(reason);return
        self.retries+=1;self.retry_at=now+settings.get('mondo_retry_delay',30)
        self.phase='retry_wait'

    def skip(self, reason):
        self.blocked_id=self.boss_id
        self.phase=reason

    def choose(self,state,now,settings):
        if not settings.get('mondo_fight_enabled',False) or state.get('hive',{}).get('bees',0)<25:
            self.pause(now)
            self.phase='disabled'
            return None
        boss=live_mondo(state)
        if boss is None:
            self.pause(now)
            if self.missing_since is None:
                self.missing_since=now
            if now-self.missing_since>=10:
                self.boss_id=self.blocked_id=None
                self.entered=False
            if self.blocked_id is None and self.phase!='retry_wait':
                self.phase='watching'
            return None
        self.missing_since=None
        if self.blocked_id==boss['id']:
            return None
        if self.boss_id!=boss['id']:
            self.boss_id=boss['id'];self.started=self.damage_at=now
            self.lowest_health=boss.get('health');self.entered=False
            self.active_seconds=0;self.last_tick=now;self.last_active=False
            self.no_damage_active=0
            self.retries=0;self.retry_at=0;self.retry_reason=''
        if self.phase=='retry_wait':
            self.pause(now)
            if now<self.retry_at:return None
            self.active_seconds=0;self.no_damage_active=0;self.damage_at=now;self.phase='watching'
        active=bool(self.entered and contains(state['fields']['Mountain Top Field'],state['position'],margin=-5)
                    and state.get('health',0)>state.get('max_health',100)*settings.get('retreat_health_ratio',.25))
        if active and self.last_active and self.last_tick is not None:
            # Missing observations, recovery, and respawn are not fighting time.
            delta=min(2,max(0,now-self.last_tick))
            self.active_seconds+=delta;self.no_damage_active+=delta
        self.last_tick=now;self.last_active=active
        health=boss.get('health')
        if health is not None and (self.lowest_health is None or health<self.lowest_health):
            self.lowest_health=health;self.damage_at=now;self.no_damage_active=0
        if now-self.started>=settings.get('mondo_encounter_timeout',1200):
            self.skip('encounter_timeout')
            return None
        if self.active_seconds>=settings.get('mondo_fight_timeout',600):
            self.retry('timeout',now,settings)
            return None
        if health is not None and self.no_damage_active>=settings.get('mondo_no_damage_seconds',90):
            self.retry('no_health_progress',now,settings)
            return None
        self.phase='fighting'
        return Decision('mondo_fight','Mountain Top Field','몬도 직접 사냥 · 주변 도보 회피·벌 공격 → 처치 후 보상 수집')


def mondo_decision(base,state,now,settings,fighter,loot_ready):
    # Finish blocking UI or heal first. A full pollen bag alone does not pull
    # the player out of an ongoing encounter or a pending loot opportunity.
    if base.kind in ('recover','dialogue','open_quests') or state.get('shop'):
        fighter.pause(now)
        if base.kind=='recover':
            fighter.entered=False
        return base
    fight=fighter.choose(state,now,settings)
    if loot_ready and live_mondo(state) is None:
        return Decision('mondo_walk','Mountain Top Field','몬도 이후 드롭 감지 · 도보 수집 후 퀘스트 복귀')
    return fight or base


def fight_waypoint(field, own, boss, monsters, distance=22):
    """Pick a nearby orbit point, excluding paths through the boss body."""
    center=prediction(boss,.35)
    angle=math.atan2(own[2]-center[2],own[0]-center[0])
    preferred=angle+.35
    candidates=[]
    for i in range(32):
        theta=preferred+i*math.tau/32
        p=(center[0]+distance*math.cos(theta),field['position'][1]+3,
           center[2]+distance*math.sin(theta))
        if contains(field,p,margin=4):
            candidates.append(p)
    if not candidates:
        return None
    active=[boss]+[m for m in monsters if m['id']!=boss['id'] and m.get('health')!=0
                          and contains(field,m['position'],margin=-10)]
    def score(p):
        path=path_clearance(own,p,active)
        end=min(clearance(p,m,.35) for m in active)
        orbit=abs(math.atan2(math.sin(math.atan2(p[2]-center[2],p[0]-center[0])-preferred),
                             math.cos(math.atan2(p[2]-center[2],p[0]-center[0])-preferred)))
        return min(path,12)*5+min(end,20)*2-flat_distance(own,p)*.2-orbit*2
    return max(candidates,key=score)
