"""Observed progression policies and durable bounded jobs. Ordinary UI only."""
import json
import math
import re
import time
from pathlib import Path
from kl_atomic import write_text
from bss_progression import Decision
from bss_gathering import contains,FieldWalker
from bss_color_fields import available_fields
from bss_advanced_reader import AdvancedReader,flat
from bss_ant_amulet import compare_amulets,read_ant_reward,reward_modal_visible,RewardNeedsAttention

NECTAR_FIELDS={
 'Comforting':['Dandelion Field','Bamboo Field','Pine Tree Forest'],
 'Motivating':['Mushroom Field','Spider Field','Stump Field','Rose Field'],
 'Satisfying':['Sunflower Field','Pineapple Patch','Pumpkin Patch'],
 'Refreshing':['Blue Flower Field','Strawberry Field','Coconut Field'],
 'Invigorating':['Mountain Top Field','Clover Field','Cactus Field','Pepper Patch']}
PERMANENT=('Plastic Planter','Candy Planter','Red Clay Planter','Blue Clay Planter','Tacky Planter',
           'Pesticide Planter','Heat-Treated Planter','Hydroponic Planter','Petal Planter','The Planter Of Plenty')
CONSUMABLE=('Paper Planter','Ticket Planter')
def pending(state):return [(q,t) for q in state.get('quests',()) for t in q.tasks if not t.done]


def token_priority(token,buffs,quests=()):
    from bss_token_policy import token_policy
    return token_policy(token,buffs,quests)['priority']


def balloon_due(state,record,now,settings):
    if now<record.get('retry_at',0):return False
    view=state.get('advanced',{}).get('balloons',{})
    if not settings.get('balloon_conversion_enabled',True) or not view.get('verified') or not (view.get('pollen') or 0)>0:return False
    near=flat(state['position'],state['hive']['position'])<9
    large=(view.get('pollen') or 0)>=state.get('capacity',1)*.5
    return bool((near and state.get('pollen',0)<=1) or large and now-record.get('last_completed_at',0)>=settings.get('balloon_interval_seconds',1800))


def relevant_toy(state):
    from bss_mythic import identify
    main=[q for q in state.get('quests',()) if identify(q.title) is not None]
    tasks=[t for q,t in pending(state) if t.kind=='pollen' and (not main or q in main)]
    explicit={t.target for t in tasks if t.target in state.get('fields',{})}
    colors={t.target for t in tasks if t.target in ('Red','Blue','White','')}
    # A colour buff never supersedes an unrelated mandatory field objective.
    if explicit:
        pools={'Field Booster':{'Sunflower Field','Dandelion Field','Spider Field','Clover Field','Pineapple Patch','Pumpkin Patch','Cactus Field'},
               'Blue Field Booster':{'Blue Flower Field','Bamboo Field','Pine Tree Forest'},
               'Red Field Booster':{'Mushroom Field','Strawberry Field','Rose Field'}}
        best=max(pools,key=lambda name:len(pools[name]&explicit))
        return best if pools[best]&explicit else None
    if 'Blue' in colors:return 'Blue Field Booster'
    if 'Red' in colors:return 'Red Field Booster'
    if colors:return 'Field Booster'
    return None


def planter_choice(state,inventory,active,settings,now,record):
    if len(active)>=3:return None
    available=available_fields(state,settings,{},time.monotonic())
    occupied={x.get('field') for x in active};used={x.get('type') for x in active}
    owned=[x for x in PERMANENT if inventory.get(x,0)>0 and x not in used]
    if not owned and now-record.get('last_consumable_at',-1e12)>=settings.get('planter_consumable_interval',86400):
        owned=[x for x in CONSUMABLE if inventory.get(x,0)>0 and x not in used]
    if not owned:return None
    buffs=state.get('advanced',{}).get('buffs',{});names=buffs.get('values',{})
    colors={t.target for _,t in pending(state) if t.kind=='pollen'}
    order=(['Satisfying','Motivating','Comforting','Refreshing','Invigorating'] if 'White' in colors
           else ['Refreshing','Invigorating','Motivating','Comforting','Satisfying'] if 'Red' in colors
           else ['Comforting','Motivating','Refreshing','Satisfying','Invigorating'])
    if buffs.get('verified'):order.sort(key=lambda n:any(n.lower() in k.lower() for k in names))
    current=next((f for f,v in state['fields'].items() if f in available and contains(v,state['position'],margin=3)),None)
    here=next((n for n,fields in NECTAR_FIELDS.items() if current in fields),None)
    if here and not any(here.lower() in k.lower() for k in names):order=[here]+[n for n in order if n!=here]
    for nectar in order:
        fields=[f for f in NECTAR_FIELDS[nectar] if f in available and f not in occupied and f not in settings.get('passive_avoid_fields',[])]
        if not fields:continue
        field=current if current in fields else fields[0]
        return {'item':owned[0],'field':field,'nectar':nectar}
    return None


class AdvancedJobs:
    def __init__(self,r,data):
        self.r=r;self.path=Path(data)/'advanced_jobs.json';self.account=r.settings['account']
        try:self.records=json.loads(self.path.read_text(encoding='utf8'))
        except (OSError,ValueError):self.records={}
        self.record=self.records.setdefault(self.account,{'toys':{},'balloon':{},'ant':{},'planter':{},'boss':{},'sprout':{}})
        for key in ('toys','balloon','ant','planter','boss','sprout'):self.record.setdefault(key,{})
        self.observer=AdvancedReader(r.reader);self.scan_at=0;self.view={};self.ant_walker=FieldWalker(22,6)
        self.ant_scan_at=0
        r.reader.token_enricher=self.enrich_token
        self.loot_walker=FieldWalker(130,3);self.last_attack=0;self.previous_hp=None;self.boss_damaged=False
        # A transaction marked submitting is never replayed after restart.
        for key in ('planter','ant'):
            job=self.record[key]
            if job.get('phase')=='submitting':job.update(phase='uncertain',message='이전 입력 결과 확인 대기 · 재사용하지 않음')
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        write_text(self.path,json.dumps(self.records,ensure_ascii=False,indent=2))

    def update(self,key,**values):self.record[key].update(values);self.save()

    def observe(self,state,force=False):
        if force or time.monotonic()>=self.scan_at:
            self.view=self.observer.snapshot(state);self.scan_at=time.monotonic()+3
            proofs=self.record['planter'].get('placement_proofs',{})
            planters=self.view.get('planters',{})
            for row in planters.get('unbound',[]):
                proof=proofs.get(str(row['id']),{})
                if (proof.get('job_id')==self.r.settings.get('private_server_job_id') and proof.get('field')==row['field']
                        and proof.get('item')==row['type']):
                    planters.setdefault('rows',[]).append(row)
        state['advanced']=self.view
        if self.record['ant'].get('phase') in ('entering','fighting') and time.monotonic()>=self.ant_scan_at:
            self.view['ant']=self.observer.ant();self.ant_scan_at=time.monotonic()+.25
        if self.record.get('bee_summary',{}).get('bees')!=state.get('hive',{}).get('bees'):
            cells=self.r.reader.hive_cells()
            self.record['bee_summary']={'bees':sum(not c['locked'] and c['type']!='Empty' for c in cells),
                                        'buoyant':sum(not c['locked'] and c['type']=='BuoyantBee' for c in cells)}
            self.save()
        return state

    def enrich_token(self,obj):
        if not self.r.settings.get('token_priority_enabled',True):return {}
        token=self.observer.assets.token(obj)
        state=getattr(self.r.reader,'last_state',None) or {}
        from bss_quest_selection import apply_selection
        known=getattr(getattr(getattr(self.r,'planner',None),'quest_balance',None),'known',{})
        state,_,_=apply_selection(state,self.r.settings,known)
        from bss_token_policy import token_policy
        token.update(token_policy(token,self.view.get('buffs',{}),state.get('quests',()),
                                  self.r.settings.get('token_hive_profile','mixed')))
        return token

    def choose(self,state,base,now):
        r=self.r;cfg=r.settings
        if state.get('ant_reward'):
            return Decision('advanced','ant_reward','개미 아뮬렛 수치 비교 · 보상창 우선 처리')
        if not cfg.get('advanced_progression_enabled',True):return base
        if state.get('advanced',{}).get('error'):return base
        ant=self.record['ant'];boss=self.record['boss'];planter=self.record['planter']
        if ant.get('phase') in ('entering','fighting'):
            from bss_quest_selection import selection_spec
            if selection_spec(cfg,state.get('account')).get('mode','auto')!='auto' and not any(t.target=='Ant Field' for _,t in pending(state)):
                self.update('ant',phase='interrupted',retry_at=now+900,message='선택한 퀘스트 변경 · 이전 개미 챌린지 작업을 재개하지 않음')
                return base
            return Decision('advanced','ant','개미 챌린지 진행 · 종료/사망/통행권 결과 확인')
        if base.kind not in ('gather','wait','convert') or any(state.get(k) for k in ('dialogue','shop','blender')):return base
        if state.get('health',0)<state.get('max_health',100)*.5:return base
        if boss.get('phase') in ('approach','fighting','loot'):
            return Decision('advanced','boss','퀘스트 지정 보스 · 제한 시간 전투/보상 수집')
        if self.record['balloon'].get('phase')=='converting' or balloon_due(state,self.record['balloon'],now,cfg):
            if cfg.get('balloon_conversion_enabled',True):return Decision('advanced','balloon','벌집 풍선 별도 변환 · 가방이 비어도 풍선 수치 확인')
        if base.kind=='convert':return base
        if cfg.get('ant_automation_enabled',True) and any(t.target=='Ant Field' for _,t in pending(state)) and now>=ant.get('retry_at',0):
            if ant.get('phase')!='uncertain':return Decision('advanced','ant','개미밭 퀘스트 목표 → 통행권·입장·채집·보상 확인')
        if cfg.get('field_bosses_enabled',True) and now>=boss.get('retry_at',0):
            for field,needle in [('Coconut Field','coconut crab'),('Stump Field','stump snail')]:
                if any(t.target==field for _,t in pending(state)) and field in state['fields']:
                    mob=next((m for m in state.get('monsters',[]) if needle in m['name'].lower() and m.get('health')!=0),None)
                    if mob:
                        self.update('boss',phase='fighting',field=field,id=mob['id'],name=needle,started_at=now,
                                    deadline=now+cfg.get('field_boss_timeout',600),initial_health=mob.get('health'),last_health=mob.get('health'),
                                    last_damage_at=now,last_seen_at=now,damage=False,drop_ids=[])
                        return Decision('advanced','boss',needle+' · 처치 속도 측정·회피 전투')
                    if field=='Coconut Field' and state.get('coconut_crab_ready') is False:
                        self.update('boss',phase='approach',field=field,name=needle,started_at=now,deadline=now+15,
                                    message='필수 코코넛밭 · 가장자리에서 크랩 출현/재생성 상태 확인')
                        return Decision('advanced','boss','필수 코코넛밭 · 크랩 출현/안전 타이머 확인')
        if cfg.get('planter_automation_enabled',True) and now>=planter.get('retry_at',0):
            rows=state['advanced'].get('planters',{}).get('rows',[])
            candidates=[x for x in state['advanced'].get('planters',{}).get('unbound',[])
                        if x['type']==planter.get('item') and x['field']==planter.get('field') and not any(y['id']==x['id'] for y in rows)]
            if len(candidates)==1 and planter.get('phase') in ('uncertain','growing','reconcile'):
                self.update('planter',phase='reconcile',target=candidates[0])
                return Decision('advanced','planter','이전에 배치한 화분 · 수확 표시로 소유/위치 재확인')
            ready=next((x for x in rows if x.get('growth') is not None and x['growth']>=100),None)
            if ready:
                self.update('planter',phase='harvest_ready',target=ready)
                return Decision('advanced','planter','성장 100% 내 화분 · 회수 후 드롭 수집')
            if planter.get('phase')=='loot':return Decision('advanced','planter','화분 보상 도보 수집')
            if planter.get('phase') not in ('uncertain','submitting') and state['advanced'].get('planters',{}).get('verified'):
                inv=r.activity.record.get('inventory') or {}
                if 0<=now-inv.get('observed_at',0)<=300:
                    unknown=[x for x in state['advanced'].get('planters',{}).get('unbound',[]) if not any(y['id']==x['id'] for y in rows)]
                    choice=planter_choice(state,inv.get('items',{}),rows+unknown,cfg,now,planter)
                    if choice:
                        self.update('planter',phase='place_ready',target=choice)
                        return Decision('advanced','planter','보유 화분 배치 · '+choice['nectar']+' 넥타 준비')
        if cfg.get('quest_boosters_enabled',True):
            name=relevant_toy(state)
            if name and name in state['advanced'].get('toys',{}) and now>=self.record['toys'].get(name,{}).get('next_at',0):
                return Decision('advanced','toy:'+name,'퀘스트 색에 맞는 무료 필드 부스터 확인')
        if cfg.get('free_dispenser_enabled',True) and now-self.record.get('last_free_trip_at',0)>=900:
            for name in ('Treat Dispenser','Blueberry Dispenser','Strawberry Dispenser','Free Royal Jelly Dispenser'):
                toy=state['advanced'].get('toys',{}).get(name)
                if toy and now>=self.record['toys'].get(name,{}).get('next_at',0):
                    self.record['last_free_trip_at']=now;self.save()
                    return Decision('advanced','toy:'+name,'재사용 대기 지난 무료 채집기 확인 · 구매 없음')
        if cfg.get('sprout_automation_enabled',True) and now>=self.record['sprout'].get('retry_at',0):
            sprout=self.record['sprout']
            if sprout.get('phase')=='loot':return Decision('advanced','sprout','자연 발생 새싹 드롭 수집 · 콩 소비 없음')
            for x in state['advanced'].get('sprouts',[]):
                if x['field']==base.target and base.kind=='gather':
                    if sprout.get('id')!=x['id']:self.update('sprout',phase='growing',id=x['id'],field=x['field'],started_at=now,drop_ids=[])
                    return Decision('advanced','sprout','현재 퀘스트 밭의 자연 새싹 채집·드롭 수집')
            if sprout.get('phase')=='growing':
                if any(x['id']==sprout.get('id') for x in state['advanced'].get('sprouts',[])):
                    self.update('sprout',phase='deferred',retry_at=now+300,message='퀘스트 꽃밭 변경 · 새싹 방문 종료');return base
                self.update('sprout',phase='loot',loot_until=now+20)
                return Decision('advanced','sprout','새싹 소멸 관측 · 주변 드롭 도보 수집')
        return base

    def step(self,state,target):
        if target.startswith('toy:'):self.use_toy(state,target[4:]);return
        getattr(self,target+'_step')(state)

    def move_to(self,state,point):
        if flat(state['position'],point)>5 or abs(state['position'][1]-point[1])>8:
            self.r.teleport(point);return False
        return True

    def attack(self,state):
        r=self.r
        if time.monotonic()-self.last_attack<.25:return
        if any(state.get(k) for k in ('dialogue','shop','blender')):return
        vw,vh=state['camera']['viewport'];r.controls.click((vw*.64,vh*.56),(vw,vh),combat=True)
        self.last_attack=time.monotonic()

    def walk(self,state,point,field):
        from bss_input import movement_keys
        r=self.r
        if not contains(field,point,margin=2):return False
        r.controls.movement(movement_keys(state['position'],point,state['camera']['rotation']))
        try:r.wait(min(.1,max(.025,flat(state['position'],point)/70)))
        finally:r.controls.movement(set())
        return True

    def loot(self,state,field,until):
        r=self.r;data=state['fields'][field]
        if time.time()>=until:return False
        if not contains(data,state['position'],margin=0):
            r.teleport(tuple(data['position'][i]+(3 if i==1 else 0) for i in range(3)));return True
        self.loot_walker.bind(field) if self.loot_walker.field_name!=field else None
        tokens=r.reader.field_tokens(data)
        if tokens:
            target=self.loot_walker.next_target(data,state['position'],tokens,time.monotonic())
            self.walk(state,target.position,data)
        else:r.wait(.25)
        return True

    def use_toy(self,state,name,allow_ant=False):
        r=self.r;now=time.time();toy=state['advanced'].get('toys',{}).get(name)
        if not toy:return False
        if allow_ant:
            if name!='Ant Challenge' or toy.get('cost_type')!='AntPass' or toy.get('cost_amount')!=1:return False
        elif toy.get('cost_type') or toy.get('cost_amount') not in (None,0):
            self.record['toys'][name]={'next_at':now+3600,'phase':'cost_blocked','message':'무료 사용으로 확인되지 않아 보류'};self.save();return False
        try:arrived=self.move_to(state,toy['position'])
        except Exception:
            self.record['toys'][name]={'next_at':now+600,'phase':'unreachable','message':'채집기 이동 보류 · 일반 퀘스트 복귀'};self.save();raise
        if not arrived:return None
        s=r.state();text=s.get('activation','').casefold()
        words={'Free Ant Pass Dispenser':('ant pass',),'Field Booster':('field booster',),
               'Blue Field Booster':('blue field booster',),'Red Field Booster':('red field booster',),
               'Ant Challenge':('ant challenge',)}.get(name,(name.lower(),))
        forbidden=any(x in text for x in ('robux','r$','ticket','buy','purchase'))
        if forbidden or not text or not any(x in text for x in words):
            self.record['toys'][name]={'next_at':now+300,'phase':'waiting','message':'사용 표시/쿨타임 확인 · 추가 입력 없음'};self.save();return False
        if 'cooldown' in text or re.search(r'\d+:\d\d',text):
            self.record['toys'][name]={'next_at':now+300,'phase':'cooldown','message':s.get('activation','')};self.save();return False
        before=s.get('activation','')
        self.record['toys'][name]={'next_at':now+max(60,toy.get('cooldown') or 300),'phase':'submitting','message':'사용 키 1회 · 결과 확인'}
        self.save();r.tap('e');r.wait(.5);after=r.state()
        changed=after.get('activation')!=before
        self.record['toys'][name].update(phase='prompt_changed' if changed else 'unconfirmed',message='사용 후 표시 변경' if changed else '결과 미확인 · 재입력 보류')
        self.save();self.scan_at=0
        return changed

    def balloon_step(self,state):
        r=self.r;job=self.record['balloon'];now=time.time()
        view=state['advanced'].get('balloons',{})
        if not view.get('verified'):
            self.update('balloon',phase='waiting',retry_at=now+120,message='내 풍선 수치 확인 대기');return
        remaining=view.get('pollen') or 0
        if remaining<=0:
            self.update('balloon',phase='done',last_completed_at=now,message='가방·벌집 풍선 변환 완료 확인');r.planner.converting=False;return
        if not self.move_to(state,state['hive']['position']):return
        if job.get('phase')!='converting':
            self.update('balloon',phase='converting',started_at=now,initial_pollen=remaining,last_pollen=remaining,progress_at=now,message='벌집 풍선 변환 중')
        if state.get('pollen',0)>1:
            if now-job['started_at']>300:
                self.update('balloon',phase='deferred',retry_at=now+300,last_completed_at=now,message='가방 변환 대기 제한 · 일반 복구에 인계');return
            job['progress_at']=now;job['balloon_started_at']=now
        elif remaining<job.get('last_pollen',remaining)-max(100,job.get('initial_pollen',remaining)*.001):
            job.update(last_pollen=remaining,progress_at=now)
        if state.get('pollen',0)<=1 and (now-job.get('balloon_started_at',job['started_at'])>r.settings.get('balloon_timeout',180) or now-job.get('progress_at',now)>45):
            self.update('balloon',phase='deferred',last_completed_at=now,retry_at=now+120,message='풍선 변환 정체/시간 제한 · 채집 복귀');r.planner.converting=False;return
        text=state.get('activation','').lower()
        if ('make honey' in text or '꿀 만들' in text) and 'stop' not in text and now-job.get('toggle_at',0)>=5:
            self.update('balloon',toggle_at=now);r.tap('e')
        r.wait(.4);self.scan_at=0

    def ant_step(self,state):
        r=self.r;job=self.record['ant'];now=time.time();field=state['fields'].get('Ant Field')
        if state.get('ant_reward'):return self.ant_reward_step(state)
        if not field:return self.update('ant',phase='unavailable',retry_at=now+600,message='개미밭 위치 미확인')
        if job.get('phase') not in ('entering','fighting'):
            if not state.get('quest_panel_ready'):return
            inv=r.activity.record.get('inventory') or {};passes=inv.get('items',{}).get('Ant Pass')
            if passes is None or now-inv.get('observed_at',0)>300:
                r.refresh_inventory_status();return
            if passes<1:
                ready_at=self.record['toys'].get('Free Ant Pass Dispenser',{}).get('next_at',0)
                if now<ready_at:
                    self.update('ant',phase='waiting_pass',retry_at=ready_at,message='무료 통행권 쿨타임 대기 · 다른 퀘스트 진행');return
                result=self.use_toy(state,'Free Ant Pass Dispenser')
                if result is not None:r.inventory_scan_at=0;self.update('ant',phase='waiting_pass',retry_at=now+60,message='무료 통행권 수령/대기 · 티켓 구매 안 함')
                return
            if state['advanced'].get('ant',{}).get('busy'):
                return self.update('ant',phase='busy',retry_at=now+60,message='다른 개미 챌린지 진행 중 · 입장 보류')
            toy=state['advanced'].get('toys',{}).get('Ant Challenge')
            if not toy or not self.move_to(state,toy['position']):return
            self.update('ant',phase='submitting',started_at=now,job_id=r.settings['private_server_job_id'],passes_before=passes,
                        close_tries=0,observed_score=0,jump_at=0,reward={},message='통행권 1장 입장 키 · 중복 사용 금지')
            result=self.use_toy(r.state(),'Ant Challenge',allow_ant=True)
            fresh=self.observe(r.state(),True)
            entered=contains(field,fresh['position'],margin=-2) and fresh['advanced'].get('ant',{}).get('busy') is True
            self.update('ant',phase='entering' if result or entered else 'uncertain',deadline=now+335,message='개미 챌린지 입장 결과 확인')
            self.scan_at=0;return
        inside=contains(field,state['position'],margin=-2)
        for text in state['advanced'].get('ant',{}).get('labels',[]):
            match=re.search(r'Score:\s*([0-9]+)',text)
            if match:job['observed_score']=max(job.get('observed_score',0),int(match[1]))
        if now>job.get('deadline',now+1) or state.get('health',0)<state.get('max_health',100)*.2:
            self.update('ant',phase='timeout',retry_at=now+900,message='개미 챌린지 시간/체력 제한 · 새 통행권 사용 없이 복귀')
            r.teleport(state['hive']['position']);r.inventory_scan_at=0;return
        if not inside:
            if job['phase']=='entering' and now-job['started_at']<8:r.wait(.3);self.scan_at=0;return
            self.update('ant',phase='interrupted',retry_at=now+600,message='개미밭 이탈/부활 · 재입장 보류');return
        if job['phase']=='entering':
            self.update('ant',phase='fighting',message='개미 챌린지 채집·몬스터 회피 중')
            r.tap('1');self.ant_walker.bind('Ant Field')
        mobs=state.get('monsters',[])+state['advanced'].get('ant',{}).get('obstacles',[])
        target=r.avoidance.target('Ant Field',field,state['position'],mobs,state['health'],state.get('max_health',100),time.monotonic())
        if not target:target=self.ant_walker.next_target(field,state['position'],r.reader.field_tokens(field),time.monotonic())
        if state['advanced'].get('ant',{}).get('obstacles') and now-job.get('jump_at',0)>2:
            from bss_survival import clearance
            if min(clearance(state['position'],m,.4) for m in mobs)<25:
                job['jump_at']=now;r.tap('space')
        self.walk(state,target.position,field);self.attack(state)

    def ant_reward_step(self,state):
        r=self.r;job=self.record['ant'];offer=state.get('ant_reward');now=time.time()
        if not offer:return
        reward=job.get('reward',{})
        if reward.get('signature')!=offer['signature']:
            reward={'signature':offer['signature'],'phase':'comparing','attempts':0,
                    'comparison':compare_amulets(offer['old_text'],offer['new_text'],r.settings),
                    'title':offer['title'],'old_text':offer['old_text'],'new_text':offer['new_text']}
            job['reward']=reward
        comparison=reward['comparison'];choice=comparison['choice']
        label='새 아뮬렛' if choice=='replace' else '기존 아뮬렛'
        summary=f"{label} 선택 · 채집 점수 기존 {comparison['old_score']:.2f} / 신규 {comparison['new_score']:.2f}"
        if offer.get('error') or reward['attempts']>=3:
            reward['phase']='blocked'
            message=offer.get('error') or '개미 아뮬렛 창 닫기 3회 실패'
            self.update('ant',phase='reward_blocked',message=message+' · 추가 클릭 중단 / 직접 확인 필요')
            r.controls.release();r.notify(job['message'])
            raise RewardNeedsAttention(job['message'])
        # Observe the same offer again after aiming, before committing an input.
        button=offer['buttons'][choice]
        r.controls.aim(button['point'],button['viewport']);r.wait(.12)
        fresh=r.state().get('ant_reward')
        if not fresh:
            if reward_modal_visible(r.reader):return
            reward['phase']='closed'
            self.update('ant',phase='finished',finished_at=now,retry_at=now+30,message='보상창 이미 닫힘 · 퀘스트 복귀');return
        if fresh['signature']!=offer['signature'] or fresh.get('error'):return
        reward.update(phase='submitted',attempts=reward['attempts']+1,choice=choice,submitted_at=now)
        self.update('ant',phase='reward_selecting',message=summary+' · 창 닫힘 확인 중')
        r.click(fresh['buttons'][choice])
        for _ in range(10):
            r.wait(.15)
            after=read_ant_reward(r.reader)
            if not after and not reward_modal_visible(r.reader):
                reward.update(phase='closed',closed_at=time.time())
                match=re.search(r'Score:\s*([0-9]+)',offer.get('header',''))
                self.update('ant',phase='finished',last_score=int(match[1]) if match else job.get('observed_score'),
                            finished_at=now,retry_at=now+30,message=summary+' · 보상창 닫힘 확인')
                r.inventory_scan_at=0;self.scan_at=0;r.notify(job['message']);return
            if after and after['signature']!=offer['signature']:return
        reward['phase']='unconfirmed'
        self.update('ant',phase='reward_selecting',message=summary+f" · 닫힘 미확인 {reward['attempts']}/3회")

    def planter_step(self,state):
        r=self.r;job=self.record['planter'];now=time.time()
        if job.get('phase')=='reconcile':
            row=job['target'];point=(row['position'][0],state['fields'][row['field']]['position'][1]+3,row['position'][2])
            if not self.move_to(state,point):return
            text=r.state().get('activation','').lower()
            if 'harvest' in text and row['type'].lower() in text:
                job.setdefault('placement_proofs',{})[str(row['id'])]={'job_id':r.settings['private_server_job_id'],'item':row['type'],'field':row['field'],'at':now,'evidence':'live_own_harvest_prompt_at_recorded_placement'}
                self.update('planter',phase='growing',world_id=row['id'],retry_at=now+30,message='이전 화분·수확 표시 확인 · 성장 후 회수');self.scan_at=0
            else:self.update('planter',phase='uncertain',retry_at=now+300,message='이전 화분 소유 표시 미확인 · 사용/회수 보류')
            return
        if job.get('phase')=='loot':
            if not self.loot(state,job['field'],job['loot_until']):
                self.update('planter',phase='growing',retry_at=now+30,message='화분 드롭 수집 구간 종료 · 퀘스트 복귀');r.inventory_scan_at=0
            return
        if job.get('phase')=='harvest_ready':
            target=job['target'];current=next((x for x in state['advanced'].get('planters',{}).get('rows',[]) if x['id']==target['id']),None)
            if not current or current.get('growth',0)<100:
                return self.update('planter',phase='growing',retry_at=now+60,message='회수 직전 성장/소유 재확인 필요')
            point=(current['position'][0],state['fields'][current['field']]['position'][1]+3,current['position'][2])
            if not self.move_to(state,point):return
            text=r.state().get('activation','').lower()
            if 'harvest' not in text and 'collect' not in text:return self.update('planter',phase='growing',retry_at=now+120,message='화분 수확 표시 미확인')
            self.update('planter',phase='submitting',message='내 성장 완료 화분 수확 1회');r.tap('e');r.wait(.4)
            prompt=r.reader.item_prompt()
            if prompt:
                if any(x in prompt['text'].lower() for x in ('harvest','collect')) and not any(x in prompt['text'].lower() for x in ('robux','buy','purchase')):r.click(prompt['yes'])
                else:r.click(prompt['no']);return self.update('planter',phase='uncertain',message='수확 확인창 불일치')
            removed=False
            for _ in range(12):
                r.wait(.25);self.scan_at=0;after=self.observe(r.state(),True)
                if not any(x['id']==target['id'] for x in after['advanced']['planters']['rows']+after['advanced']['planters'].get('unbound',[])):
                    removed=True;break
            if not removed:
                return self.update('planter',phase='uncertain',message='화분 회수 결과 미확인 · 반복 회수 안 함')
            self.update('planter',phase='loot',field=current['field'],loot_until=now+20,message='화분 소멸 확인 · 보상 도보 수집');return
        if job.get('phase')!='place_ready':return
        target=job['target'];field=state['fields'][target['field']]
        center=tuple(field['position'][i]+(3 if i==1 else 0) for i in range(3))
        if not contains(field,state['position'],margin=5):r.teleport(center);return
        from bss_item_io import ItemIO
        io=ItemIO(r);inv=io.inventory();item=target['item']
        if inv.get(item,0)<1:return self.update('planter',phase='waiting_owned',retry_at=now+300,message='보유 화분이 없어 대기 · 자동 구매 없음')
        before={x['id'] for k in ('rows','unbound') for x in state['advanced']['planters'].get(k,[])}
        io.open_inventory();src=io.source(item);vw,vh=src['viewport']
        self.update('planter',phase='submitting',field=target['field'],item=item,placed_at=now,
                    before_count=inv[item],before_ids=list(before),job_id=r.settings['private_server_job_id'],
                    last_consumable_at=now if item in CONSUMABLE else job.get('last_consumable_at',0),message='보유 화분 1개 배치 · 중복 사용 금지')
        r.controls.drag(src['point'],(vw*.75,vh*.72),src['viewport'],check=r.check)
        r.wait(.4);prompt=r.reader.item_prompt()
        if prompt:
            if item.lower() in prompt['text'].lower() and not any(x in prompt['text'].lower() for x in ('buy','robux')):r.click(prompt['yes'])
            else:r.click(prompt['no']);return self.update('planter',phase='uncertain',message='화분 배치 확인창 불일치')
        r.open_quests()
        for _ in range(12):
            r.wait(.3);after=self.observe(r.state(),True)
            rows=[x for x in after['advanced']['planters'].get('unbound',[])+after['advanced']['planters']['rows']
                  if x['id'] not in before and x['field']==target['field'] and x['type']==item and flat(x['position'],state['position'])<8]
            if len(rows)==1:
                self.record['planter'].setdefault('placement_proofs',{})[str(rows[0]['id'])]={'job_id':r.settings['private_server_job_id'],'item':item,'field':target['field'],'at':now}
                return self.update('planter',phase='growing',retry_at=now+30,world_id=rows[0]['id'],message=item+' 배치 확인 · '+target['nectar']+' 넥타 성장 대기')
        self.update('planter',phase='uncertain',message='화분 설치 결과 미확인 · 같은 화분 추가 사용 안 함')

    def boss_step(self,state):
        r=self.r;job=self.record['boss'];now=time.time();field=state['fields'][job['field']]
        if job['phase']=='approach':
            if state['health']<state.get('max_health',100)*.5:
                self.update('boss',phase='deferred',retry_at=now+600,message='크랩 출현 확인 중 피격 · 안전 복귀');r.teleport(state['hive']['position']);return
            from bss_gathering import local_point
            if not contains(field,state['position'],margin=0):
                r.teleport(local_point(field,field['size'][0]*.35,field['size'][2]*.32));return
            mob=next((m for m in state.get('monsters',[]) if job['name'] in m['name'].lower() and m.get('health')!=0),None)
            if mob:
                self.update('boss',phase='fighting',id=mob['id'],deadline=now+r.settings.get('field_boss_timeout',600),
                            initial_health=mob.get('health'),last_health=mob.get('health'),last_damage_at=now,last_seen_at=now,damage=False,drop_ids=[]);return
            timers=r.reader.field_spawn_timers(field)
            safe=any('crab' in (v.get('name','')+' '+str(v.get('monster_type',''))).lower() and (v.get('remaining') or 0)>120 for v in timers)
            if safe:
                r.coconut_safe=True;r.coconut_check_at=time.monotonic()+5
                self.update('boss',phase='safe',retry_at=now+60,message='크랩 재생성 대기 확인 · 코코넛밭 퀘스트 진행');return
            if now>job['deadline']:
                self.update('boss',phase='unverified',retry_at=now+600,message='크랩 출현/안전 상태 미확인 · 다른 목표 진행');r.teleport(state['hive']['position']);return
            r.wait(.3);return
        if job['phase']=='loot':
            if not self.loot(state,job['field'],job['loot_until']):
                self.update('boss',phase='done',retry_at=now+300,message='보스 드롭 수집 구간 종료 · 퀘스트 복귀');r.inventory_scan_at=0;self.scan_at=0
            return
        mob=next((m for m in state.get('monsters',[]) if m['id']==job['id']),None)
        drops=r.reader.field_tokens(field);ids={x['id'] for x in drops}
        explicit=job['id'] in state.get('dead_monster_ids',[]) or mob is not None and mob.get('health')==0
        corroborated=bool(job.get('damage') and now-job.get('last_seen_at',0)<8 and len(ids-set(job.get('drop_ids',[])))>=5)
        if explicit or mob is None and corroborated:
            r.activity.kill(job['name'],str(job['id'])+':'+str(job['started_at']),now,'health_zero' if explicit else 'damage_then_fresh_drops')
            self.update('boss',phase='loot',loot_until=now+25,message='보스 처치 근거 확인 · 드롭 수집');return
        if not mob:
            if now-job.get('last_seen_at',now)>8:self.update('boss',phase='missing',retry_at=now+600,message='보스 사라짐 · 처치로 세지 않고 퀘스트 복귀')
            return
        hp=mob.get('health');job['last_seen_at']=now;job['drop_ids']=list(ids)
        if hp is not None and job.get('last_health') is not None and hp<job['last_health']:job.update(damage=True,last_damage_at=now)
        job['last_health']=hp
        if now>job['deadline'] or now-job.get('last_damage_at',now)>60 or state['health']<state.get('max_health',100)*.35:
            self.update('boss',phase='deferred',retry_at=now+1800,message='전투 시간/진행/체력 제한 · 무리한 재시도 보류')
            r.planner.blocked[job['field']]=time.monotonic()+300;r.teleport(state['hive']['position']);return
        if not contains(field,state['position'],margin=0):
            from bss_gathering import local_point
            r.teleport(local_point(field,field['size'][0]*.32,field['size'][2]*.3));return
        from bss_mondo_fight import fight_waypoint
        target=fight_waypoint(field,state['position'],mob,state.get('monsters',[]),distance=25)
        if target:self.walk(state,target,field)
        self.attack(state)
        if now-job.get('saved_at',0)>5:job['saved_at']=now;self.save()

    def sprout_step(self,state):
        r=self.r;job=self.record['sprout'];now=time.time()
        if job.get('phase')=='loot':
            if not self.loot(state,job['field'],job['loot_until']):
                self.update('sprout',phase='done',retry_at=now+300,message='새싹 주변 수집 종료 · 퀘스트 복귀');r.inventory_scan_at=0
            return
        if now-job.get('started_at',now)>120:
            self.update('sprout',phase='deferred',retry_at=now+300,message='새싹 방문 2분 제한 · 퀘스트 계속');return
        r.gather(state,job['field'])

    def on_death(self):
        now=time.time()
        for key in ('ant','boss'):
            if self.record[key].get('phase') in ('entering','fighting'):
                self.update(key,phase='died',retry_at=now+600,message='사망/부활 · 추가 입장/전투 재시도 보류')
        self.update('balloon',phase='waiting',message='부활 후 내 풍선 다시 확인')
