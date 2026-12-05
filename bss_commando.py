"""Bounded Commando scheduling and observed lifecycle, independent of input."""
from bss_gathering import contains
from bss_progression import Decision


def arena_from_parts(territory, floors, walls):
    """Use the actual named territory and its matching floor/walls, not constants."""
    center=territory['position'];size=territory['size'];bottom=center[1]-size[1]/2
    floor=next((p for p in floors if abs(p['position'][1]+p['size'][1]/2-bottom)<3
                and abs(p['position'][0]-center[0])<p['size'][0]/2
                and abs(p['position'][2]-center[2])<p['size'][2]/2),None)
    if floor is None:return None
    bounds=[[center[i]-size[i]/2,center[i]+size[i]/2] for i in (0,2)]
    top=floor['position'][1]+floor['size'][1]/2
    for p in walls:
        if p['size'][1]<20 or p['position'][1]+p['size'][1]/2<top+5:continue
        for j,i in enumerate((0,2)):
            if p['size'][i]>=size[i]*.4:continue
            other=2 if i==0 else 0
            if p['size'][other]<size[other]*.6:continue
            lo=p['position'][i]-p['size'][i]/2;hi=p['position'][i]+p['size'][i]/2
            if lo>center[i]:bounds[j][1]=min(bounds[j][1],lo)
            elif hi<center[i]:bounds[j][0]=max(bounds[j][0],hi)
    if min(b[1]-b[0] for b in bounds)<25:return None
    return {'position':((bounds[0][0]+bounds[0][1])/2,top,(bounds[1][0]+bounds[1][1])/2),
            'size':(bounds[0][1]-bounds[0][0],1,bounds[1][1]-bounds[1][0])}


def live_commando(state, arena):
    return next((m for m in state.get('monsters',[]) if 'commando chick' in m['name'].casefold()
                 and (m.get('health') is None or m['health']>0)
                 and contains(arena,m['position'],margin=-3,height=65)),None)


class Commando:
    def __init__(self, activity):
        self.activity=activity
        self.record=activity.record.setdefault('commando',{'next_at':0,'phase':'waiting'})
        # A restart must not replay an interrupted fight immediately.
        if self.record.get('phase') in ('entering','fighting','loot'):
            self.record.update(phase='interrupted',message='이전 시도 중단 · 다음 예약까지 퀘스트 진행')
            activity.save()
        self.active=False;self.entered=False;self.started=0;self.deadline=0
        self.boss_id=None;self.last_health=None;self.damaged=False;self.last_seen=None
        self.baseline=set();self.loot_at=None;self.empty_since=None

    def finish(self, phase, now, message=''):
        self.active=False;self.record.update(phase=phase,message=message,finished_at=now)
        self.activity.save()

    def choose(self, base, state, settings, now, mono):
        if not settings.get('commando_enabled',False):return base
        if self.active and (mono>=self.deadline or now>=self.record['deadline_at']):
            self.finish('timeout',now,'2분 제한 종료 · 퀘스트 복귀');return base
        if self.active and (state.get('health',0)<=state.get('max_health',100)*settings.get('retreat_health_ratio',.25) or base.kind=='recover'):
            self.finish('low_health',now,'체력 부족 · 이번 시도 종료');return base
        if base.kind in ('dialogue','open_quests','recover') or state.get('shop') or state.get('blender'):return base
        if not self.active:
            if base.kind not in ('gather','wait') or now<self.record.get('next_at',0):return base
            self.active=True;self.entered=False;self.started=mono
            self.deadline=mono+settings.get('commando_timeout',120)
            self.boss_id=None;self.last_health=None;self.damaged=False;self.last_seen=None
            self.baseline=set();self.loot_at=None;self.empty_since=None
            self.record.update(phase='entering',started_at=now,deadline_at=now+settings.get('commando_timeout',120),
                               next_at=now+settings.get('commando_interval',1800),message='코만도 최대 2분 사냥')
            self.record['items_before']=(self.activity.record.get('inventory') or {}).get('items',{})
            self.activity.save()
        return Decision('commando','Commando Chick',self.record.get('message') or '코만도 사냥 · 보상 수집 후 퀘스트 복귀')

    def observe(self, state, arena, tokens, now, mono):
        boss=live_commando(state,arena);ids={t['id'] for t in tokens}
        if boss:
            if self.loot_at is not None:
                self.finish('new_boss',now,'새 개체 감지 · 추가 전투 없이 퀘스트 복귀');return None
            if self.boss_id is not None and self.boss_id!=boss['id']:
                self.finish('boss_changed',now,'전투 개체 변경 · 퀘스트 복귀');return None
            hp=boss.get('health')
            self.damaged=self.damaged or (hp is not None and self.last_health is not None and hp<self.last_health)
            self.boss_id=boss['id'];self.last_health=hp;self.last_seen=mono;self.baseline=ids
            self.record.update(phase='fighting',boss_health=hp,message='코만도 사냥 중 · 2분 제한')
            return boss
        explicit=self.boss_id is not None and self.boss_id in state.get('dead_monster_ids',[])
        fresh=bool(self.damaged and self.last_seen is not None and mono-self.last_seen<=5 and len(ids-self.baseline)>=3)
        if self.loot_at is None and (explicit or fresh):
            key=f'{self.activity.session}:{self.boss_id}:{self.record["started_at"]}'
            self.activity.kill('commando',key,now,'health_zero' if explicit else 'damage_then_fresh_drops')
            self.loot_at=mono;self.record.update(phase='loot',message='코만도 처치 근거 확인 · 도보 보상 수집')
            self.record['reward_check_pending']=True
            self.record['next_at']=max(self.record['next_at'],now+1800);self.activity.save()
        if self.loot_at is not None:
            if tokens:self.empty_since=None
            elif self.empty_since is None:self.empty_since=mono
            if mono-self.loot_at>=20 or (self.empty_since is not None and mono-self.empty_since>=3):
                self.finish('collected',now,'보상 수집 구간 종료 · 퀘스트 복귀 (아이템 증가는 별도 확인)')
        elif self.entered and mono-self.started>=12 and self.boss_id is None:
            self.finish('unavailable',now,'코만도 생성 미확인 · 퀘스트 복귀')
        elif self.last_seen is not None and mono-self.last_seen>=8:
            self.finish('missing',now,'코만도 사라짐 · 처치 횟수에 포함하지 않고 복귀')
        return None
