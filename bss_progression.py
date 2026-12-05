"""Pure Bee Swarm decisions. This module never opens a process or sends input."""
from dataclasses import dataclass, field
import math
import re
from bss_color_fields import ColorRouter,adaptive,options,available_fields
from bss_quest_balance import QuestBalance


def plain(text):
    return re.sub(r'<[^>]*>', '', text).strip()


def shop_commit_action(text):
    """Recognize the observed commit label, never owned/equip/Robux text."""
    label=' '.join(plain(text).split()).casefold()
    if label in ('buy','buy item','구매','구매하기','아이템 구매'):return 'buy'
    if label.startswith('buy for ') and (honey_price(label[8:]) or 0)>0:return 'buy'
    if label in ('craft','craft item','제작','제작하기','아이템 제작'):return 'craft'
    return ''


def amount(text):
    match = re.fullmatch(r'\s*([\d,]+(?:\.\d+)?)\s*([KMBT]?)\s*', text, re.I)
    if not match:
        raise ValueError(f'수량을 확인할 수 없습니다: {text!r}')
    return float(match[1].replace(',', '')) * 1000 ** ('KMBT'.find(match[2].upper()) + 1 if match[2] else 0)


@dataclass(frozen=True)
class Task:
    text: str
    done: bool
    kind: str
    target: str = ''
    current: float = 0
    total: float = 0


def parse_task(text, fields):
    text = plain(text)
    done = bool(re.search(r'Complete!|완료', text, re.I))
    progress = re.search(r'([\d,.]+)\s*/\s*([\d,.]+)', text)
    cur, total = (amount(progress[1]), amount(progress[2])) if progress else (0, 0)
    # A progress fraction is evidence too; a green fill alone is not.
    done = done or (total > 0 and cur >= total)
    target = next((f for f in sorted(fields, key=len, reverse=True) if f.casefold() in text.casefold()), '')
    if re.match(r'Collect .*(?:Pollen|꽃가루)', text, re.I):
        color = next((c for c in ('Red', 'Blue', 'White') if re.search(rf'\b{c} Pollen\b', text, re.I)), '')
        return Task(text, done, 'pollen', target or color, cur, total)
    if re.match(r'Collect .*Honey Tokens', text, re.I):
        return Task(text, done, 'tokens', 'Honey', cur, total)
    if re.match(r'Defeat ', text, re.I):
        mob = re.sub(r'^Defeat\s+[\d,]+\s+', '', text.split('\n')[0], flags=re.I).rstrip('.')
        return Task(text, done, 'monster', mob, cur, total)
    return Task(text, done, 'manual', '', cur, total)


@dataclass(frozen=True)
class Quest:
    title: str
    tasks: tuple

    @property
    def done(self):
        return bool(self.tasks) and all(t.done for t in self.tasks)

    @property
    def giver(self):
        for task in self.tasks:
            match = re.search(r'Talk to ([A-Za-z ]+?)(?:[.!\n]|$)', task.text)
            if match:
                return match[1].strip()
        if self.title.casefold().startswith('brown bear:'):
            return 'Brown Bear'
        return ''


@dataclass(frozen=True)
class Decision:
    kind: str
    target: str = ''
    reason: str = ''


def npc_quests(quests,name,known=()):
    return [q for q in quests if q.giver==name or q.title in known
            or q.title.casefold().startswith((name.casefold()+':',name.casefold()+"'s"))]


def task_can_progress(task,fields,available,settings):
    if task.done:return False
    if task.kind=='pollen':
        if task.target in fields:return task.target in available
        if adaptive(settings) and task.target in ('Red','Blue','White'):
            return bool(options(task.target,{'fields':fields,'hive':{'bees':999}},settings,available))
        preferred=settings.get('preferred_color_fields',{}).get(task.target)
        choices=[preferred] if preferred else [f for f in available if f not in settings.get('passive_avoid_fields',['Stump Field'])]
        return any(f in available and (task.target not in ('Red','Blue','White') or fields[f].get('colors',{}).get(task.target,0)>0) for f in choices)
    if task.kind=='monster' and settings.get('hunt_monsters'):
        return any(f in available for f in settings.get('monster_fields',{}).get(task.target,[]))
    return task.kind=='tokens' and settings.get('fallback_field') in available


def required_pollen_fields(quests, settings):
    """Fields which cannot be substituted for an active pollen objective."""
    from bss_quest_selection import apply_selection
    observed,settings,_=apply_selection({'quests':quests,'account':settings.get('account')},settings)
    quests=observed['quests']
    npc = settings.get('priority_quest_npc')
    priority = [q for q in npc_quests(quests,npc,settings.get('priority_quest_titles',())) if not q.done] if npc else []
    result = set()
    for quest in priority or quests:
        for task in quest.tasks:
            if task.done or task.kind!='pollen' or not task.target:continue
            if task.target in ('Red','Blue','White'):
                if adaptive(settings):
                    result.update(settings.get('color_field_candidates',{}).get(task.target,[]));continue
                pinned = settings.get('preferred_color_fields',{}).get(task.target)
                if pinned:result.add(pinned)
            else:result.add(task.target)
    return result


@dataclass
class Planner:
    full_ratio: float = .95
    converting: bool = False
    visited: dict = field(default_factory=dict)
    blocked: dict = field(default_factory=dict)
    last_shop: float = -100000
    initial_npc_checked: bool = False
    recovering: bool = False
    goal_check_at: float = 0
    color_router: ColorRouter = field(default_factory=ColorRouter,repr=False)
    quest_balance: QuestBalance = field(default_factory=QuestBalance,repr=False)
    work_settings: dict = field(default_factory=dict,repr=False)

    def choose(self, state, now, settings):
        self.work_settings=settings
        self.quest_selection_report={'mode':'auto','phase':'automatic'}
        if state.get('health', 0) <= 0:
            return Decision('wait', reason='캐릭터 부활 대기')
        maximum = state.get('max_health', 0)
        if settings.get('monster_avoidance', True) and maximum > 0:
            ratio = state['health']/maximum
            if ratio <= settings.get('retreat_health_ratio', .25):
                self.recovering = True
            if self.recovering and ratio < settings.get('resume_health_ratio', .85):
                return Decision('recover', reason='체력 부족 · 벌집에서 회복 후 채집 재개')
            self.recovering = False
        if state.get('dialogue'):
            return Decision('dialogue', reason='NPC 대화를 마친 뒤 다음 작업')
        if state.get('blender'):
            return Decision('close_blender',reason='블렌더 화면을 닫은 뒤 채집 재개')
        if not state.get('quest_panel_ready'):
            return Decision('open_quests', reason='퀘스트 목록을 다시 읽습니다')
        capacity, pollen = state['capacity'], state['pollen']
        if capacity <= 0:
            return Decision('wait', reason='가방 용량 확인 대기')
        if pollen >= capacity * self.full_ratio:
            self.converting = True
        if self.converting:
            # Stay at the hive until empty. A one-tick decrease is not completion.
            if pollen > 1:
                return Decision('convert', reason='벌집으로 돌아가 꽃가루를 꿀로 변환')
            self.converting = False
        from bss_quest_selection import apply_selection
        state,settings,selection=apply_selection(state,settings,self.quest_balance.known)
        self.quest_selection_report=selection
        settings=self.quest_balance.settings(state,settings,now,self.blocked)
        self.work_settings=settings
        if selection['mode']!='auto' and selection['phase']!='working':
            npc=selection['npc']
            if selection['phase'] in ('need_quest','complete') and npc and npc in state.get('npcs',{}):
                if selection['phase']=='need_quest' and npc in self.visited and npc not in state.get('alerts',()):
                    return Decision('wait',npc,'선택한 NPC의 퀘스트 수락 대기 · 이미 받은 퀘스트는 이름으로 직접 선택할 수 있습니다.')
                if now-self.visited.get(npc,-100000)>120:
                    return Decision('npc',npc,'선택한 NPC의 보상 수령/다음 퀘스트 확인' if selection['mode']=='npc' else '선택한 퀘스트 완료 · 보상 수령 후 대기')
                return Decision('wait',npc,'선택한 NPC의 보상/다음 퀘스트 확인 대기')
            reason={'missing':'선택한 퀘스트가 목록에 없습니다. 보상 수령 후에는 새 퀘스트 또는 자동 선택을 지정하세요.',
                    'complete':'선택한 퀘스트 완료 · 보상 받을 NPC를 확인해 선택하세요.',
                    'invalid':'선택한 퀘스트와 NPC 설정을 다시 확인하세요.',
                    'ambiguous':'같은 이름의 퀘스트가 여러 개여서 자동 선택을 보류합니다.',
                    'need_quest':'선택한 NPC의 위치 또는 수락한 퀘스트를 확인하세요.'}[selection['phase']]
            return Decision('wait',npc,reason)
        priority_npc=settings.get('priority_quest_npc')
        priority=npc_quests(state['quests'],priority_npc,settings.get('priority_quest_titles',())) if priority_npc else []
        fields=state['fields']
        bees=state.get('hive',{}).get('bees',0)
        available=available_fields(state,settings,self.blocked,now)
        pending_priority=[q for q in priority if not q.done]
        priority_actionable=any(task_can_progress(t,fields,available,settings) for q in pending_priority for t in q.tasks)
        for npc in sorted(settings['quest_npcs'],key=lambda n:n!=priority_npc):
            if pending_priority and npc!=priority_npc and not settings.get('quest_balance_enabled'):
                continue
            if npc in state.get('alerts', ()) and now - self.visited.get(npc, -100000) > 120:
                return Decision('npc', npc, '퀘스트 알림 확인 · 보상 수령/다음 퀘스트')
        if (settings.get('quest_balance_mode')=='black_primary' and self.quest_balance.report.get('main_quest_missing')
                and not self.initial_npc_checked and settings.get('initial_quest_npc')=='Black Bear'):
            return Decision('npc','Black Bear','검은곰 주력 · 시작 시 메인 퀘스트 수락 상태 확인')
        if settings.get('initial_quest_npc') and not self.initial_npc_checked and not priority and not settings.get('quest_balance_enabled'):
            return Decision('npc', settings['initial_quest_npc'], '시작 시 메인 퀘스트 수락 상태 확인')
        goal = pending_purchase_goal(state,settings)
        if goal and now >= self.goal_check_at:
            return Decision('purchase_goal',goal['item'],'요청한 도구 한정 구매 · 실제 가격/장착 확인')
        if settings.get('auto_buy') and now - self.last_shop >= settings['shop_check_seconds']:
            return Decision('shop', reason='꿀 전용 장비 업그레이드 확인')
        quests=state['quests']
        if pending_priority:
            if priority_actionable:
                quests=pending_priority
            else:
                targets=sorted({t.target or t.text.split('\n')[0] for q in pending_priority for t in q.tasks if not t.done})
                return Decision('wait',priority_npc,'갈색곰 미완료 목표 대기 · 검정곰으로 전환하지 않음: '+', '.join(targets))
        scores = {}
        pollen_scores = {}
        reasons = {}
        explicit_fields, explicit_pending, explicit_reasons = set(),set(),{}
        pollen_fields, pollen_reasons, color_pending = set(),{},set()
        preferred_requests,preferred_ready=set(),set()
        general_pollen = False
        for quest in quests:
            for task in quest.tasks:
                if task.done:
                    continue
                if task.kind == 'pollen':
                    if task.target in ('Red','Blue','White'):
                        color_pending.add(task.target)
                    if task.target in fields:
                        explicit_pending.add(task.target)
                        if task.target in available:
                            explicit_fields.add(task.target)
                            explicit_reasons[task.target] = quest.title
                    else:
                        general_pollen = True
                    color_adaptive=adaptive(settings) and task.target in ('Red','Blue','White')
                    preferred=None if color_adaptive else settings.get('preferred_color_fields',{}).get(task.target)
                    if preferred:
                        preferred_requests.add(preferred)
                        if preferred in available:preferred_ready.add(preferred)
                    if task.target in fields:
                        candidates=[task.target]
                    elif color_adaptive:
                        picked=self.color_router.pick(task.target,state,settings,available,now)
                        candidates=[picked] if picked else []
                    elif preferred:
                        candidates=[preferred] if preferred in available else []
                    else:
                        candidates=[f for f in available if f not in settings.get('passive_avoid_fields',['Stump Field'])]
                    for name in candidates:
                        if name not in available:
                            continue
                        data = fields[name]
                        color = data.get('colors', {}).get(task.target, 0) if task.target else 1
                        if task.target in ('Red', 'Blue', 'White') and color <= 0:
                            continue
                        pollen_fields.add(name)
                        color_name={'Red':'빨간','Blue':'파란','White':'하얀'}.get(task.target)
                        pollen_reasons[name]=quest.title+(f' · {color_name} 꽃가루' if color_name else '')
                        # Both legacy 0..100 percentages and live 0..1 ratios
                        # describe the same distribution, not different priorities.
                        if task.target in ('Red','Blue','White') and any(v>1 for v in data.get('colors',{}).values()):
                            color/=100
                        score = 10 if task.target in fields else 2 * color
                        pollen_scores[name] = pollen_scores.get(name,0)+score
                        scores[name] = scores.get(name, 0) + score
                        reasons[name] = quest.title
                elif task.kind == 'monster' and settings.get('hunt_monsters'):
                    for name in settings['monster_fields'].get(task.target, []):
                        if name in available:
                            scores[name] = scores.get(name, 0) + 4
                            reasons[name] = quest.title + ' · ' + task.target
        if explicit_pending and not explicit_fields and not general_pollen:
            cooling = [f for f in explicit_pending if f in fields and self.blocked.get(f,0)>now
                       and f not in settings.get('excluded_fields',())
                       and bees>=settings.get('minimum_bees',{}).get(f,0)]
            if cooling:
                next_field = min(cooling,key=lambda f:(self.blocked[f],f))
                seconds = math.ceil((self.blocked[next_field]-now)/10)*10
                return Decision('wait',next_field,f'퀘스트 꽃밭 회피 후 재진입 대기 · {next_field} 약 {seconds}초 · 벌집에서 변환/회복')
            return Decision('wait',reason='퀘스트 꽃밭 접근/제외 설정 확인 필요: '+', '.join(sorted(explicit_pending)))
        if color_pending and not pollen_fields:
            return Decision('wait',reason='퀘스트 색깔 꽃밭 접근/색상 정보 확인 필요: '+', '.join(sorted(color_pending)))
        if preferred_requests and not preferred_ready:
            return Decision('wait',reason='지정한 색깔 꽃밭 확인/재진입 대기: '+', '.join(sorted(preferred_requests)))
        if scores:
            if settings.get('quest_balance_focus'):
                # Only rank destinations that advance the current focus;
                # overlapping objectives improve their rank, never replace it.
                for name in scores:
                    for q in state['quests']:
                        if q in quests:continue
                        for t in q.tasks:
                            if not t.done and t.kind=='pollen' and (t.target==name or not t.target or
                                    t.target in ('Red','Blue','White') and fields[name].get('colors',{}).get(t.target,0)>0):
                                pollen_scores[name]=pollen_scores.get(name,0)+2
            # Progress and shared objectives outrank travel distance; prevent
            # switching on tiny distance fluctuations by deterministic tie order.
            buffs=state.get('advanced',{}).get('buffs',{})
            boosted=set(buffs.get('values',{})) if buffs.get('verified') else set()
            # A live field boost breaks equivalent quest scores only. It never
            # redirects an explicit objective or bypasses measured colour routing.
            target = max(sorted(preferred_ready or explicit_fields or pollen_fields or scores),
                         key=lambda f: (pollen_scores.get(f,0),scores[f],f in boosted))
            reason=explicit_reasons.get(target,pollen_reasons.get(target,reasons[target]))
            if target in boosted:reason+=' · 현재 필드 부스트 확인'
            if adaptive(settings) and target in explicit_fields:reason+=' · 퀘스트 지정 꽃밭 수집'
            return Decision('gather', target, reason)
        if settings.get('manual_quest_selection') and not any(t.kind=='tokens' and not t.done for q in quests for t in q.tasks):
            return Decision('wait',selection['npc'],'선택한 퀘스트의 자동 진행 가능한 목표가 없습니다. 직접 진행 항목 또는 몬스터/꽃밭 접근 상태를 확인하세요.')
        fallback = settings['fallback_field']
        if fallback in available:
            return Decision('gather', fallback, '진행 가능한 채집 목표가 없어 기본 꽃밭에서 꿀 수집')
        return Decision('wait', reason='이동 가능한 꽃밭 확인 필요')


def selectable_fields(state, settings):
    # Manual selection is independent of auto-farming progression limits.
    return sorted(state['fields'])


def pending_purchase_goal(state,settings):
    for goal in settings.get('purchase_goals',[]):
        if (goal.get('enabled') and goal.get('item') not in settings.get('completed_purchase_goals',[])
                and not has_equipment(state['equipment'],goal['item'])
                and state.get('hive',{}).get('bees',0) >= goal.get('minimum_bees',25)
                and state['honey'] >= goal['price']):
            return goal
    return None


def goal_purchase_allowed(shop,state,goal):
    return (goal['item']=='Golden Rake' and goal['price']==20000000 and goal['shop']=='Mountaintop'
            and shop.get('name')==goal['item'] and honey_price(shop.get('cost',''))==goal['price']
            and state['honey']>=goal['price'] and shop.get('can_buy') is True
            and not shop.get('ingredients_visible'))


GEAR_GROUPS = {
    'boots': ['Basic Boots', 'Hiking Boots', "Beekeeper's Boots"],
    'bag': ['Pouch', 'Jar', 'Backpack', 'Canister', 'Mega-Jug', 'Compressor', 'Elite Barrel', 'Port-O-Hive', 'Porcelain Port-O-Hive'],
    'belt': ['Belt Pocket', 'Belt Bag', 'Mondo Belt Bag'],
    'hat': ['Helmet', 'Propeller Hat', "Beekeeper's Mask"],
    'tool': ['Scooper', 'Rake', 'Clippers', 'Magnet', 'Vacuum', 'Super-Scooper', 'Pulsar', 'Electro-Magnet', 'Scissors', 'Honey Dipper', 'Golden Rake', 'Porcelain Dipper'],
}


def upgrades(equipment):
    equipment = set(equipment)
    for fragment, item in (('Basic Boot', 'Basic Boots'), ('Hiking Boot', 'Hiking Boots'), ('Beekeeper Boot', "Beekeeper's Boots")):
        if any(fragment in name for name in equipment):
            equipment.add(item)
    result = []
    for group, tiers in GEAR_GROUPS.items():
        rank = max((i for i, name in enumerate(tiers) if name in equipment), default=-1)
        # Colored wands/specialized tools must not be silently replaced with
        # early-game tools just because they aren't in this progression list.
        if group == 'tool' and any(x in equipment for x in ('Bubble Wand', 'Scythe')):
            rank = tiers.index('Honey Dipper')
        if group == 'tool' and any(x in equipment for x in ('Petal Wand', 'Tide Popper', 'Dark Scythe', 'Gummyballer')):
            continue
        if rank < 0 and group != 'tool':
            continue  # Unknown equipment category: don't assume a downgrade.
        result.extend(tiers[rank + 1:])
    return result


def has_equipment(equipment, wanted):
    if wanted in equipment:
        return True
    fragment = {'Basic Boots':'Basic Boot','Hiking Boots':'Hiking Boot',"Beekeeper's Boots":'Beekeeper Boot',
                'Gummy Boots':'Gummy Boot','Coconut Clogs':'Coconut Clog'}.get(wanted)
    return bool(fragment and any(fragment in name.replace("'s",'').replace('’s','') for name in equipment))


def honey_price(text):
    text = plain(text)
    match = re.fullmatch(r'([\d,.]+\s*[KMBT]?)\s+Honey', text, re.I)
    return amount(match[1]) if match else None


def purchase_allowed(shop, state, candidates, reserve):
    price = honey_price(shop.get('cost', ''))
    return (shop.get('name') in candidates and price is not None and price > 0
            and state['honey'] >= price + reserve and not shop.get('ingredients_visible')
            and bool(shop.get('can_buy')))
