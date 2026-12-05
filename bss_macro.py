"""Bee Swarm progression runner, sharing King Legacy's guarded infrastructure.

--inspect is read-only. Only --run/the GUI Start button enables game input and
bounded writes to the selected account's living character position.
"""
import argparse
import ctypes
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time

import kl_coordinates as coord
from kl_atomic import write_text
from bss_progression import Decision, Planner, has_equipment, purchase_allowed, upgrades, selectable_fields, pending_purchase_goal, goal_purchase_allowed, npc_quests, required_pollen_fields
from bss_reader import Reader, ObservationError, TransientObservation, Respawning, PARTS, serializable
from bss_gathering import FieldWalker, contains, WalkingBlocked
from bss_flowers import FlowerMap
from bss_navigation import WalkingRoutes
from bss_survival import MonsterAvoidance, path_clearance, FieldRisk, FieldRetreat, supported_escape,guarded_collection_route
from bss_position_hold import HoldMonitor
from bss_mondo import burst_pickup, evidence, MondoLootTracker
from bss_mondo_fight import MondoFight, live_mondo, fight_waypoint, mondo_decision
from bss_repeat import RepeatQuests
from bss_mob_hover import MobHover, field_monsters
from bss_corner_kite import CornerKite
from bss_resilience import RecoveryBudget
from bss_quest_refresh import QuestDisplayRefresh
from bss_quest_balance import QuestBalance
from bss_runtime import SystemAwake
from bss_activity import Activity
from bss_commando import Commando,live_commando
from bss_manual_gear import ManualGear
from bss_item_actions import ItemActions
from bss_observability import Efficiency,QuestWatchdog,Diagnostics
from bss_sprinkler import Sprinkler
from bss_advanced import AdvancedJobs
from bss_ant_amulet import read_ant_reward,RewardNeedsAttention
from bss_quest_selection import apply_selection,selection_spec,quest_giver

HERE = Path(__file__).resolve().parent
DATA = HERE/'artifacts'/'bss'
STOP = DATA/'STOP'
CONFIG = HERE/'bss_config.json'


class Stopped(RuntimeError):
    pass


def load_settings():
    settings = json.loads(CONFIG.read_text(encoding='utf-8'))
    if not .5 <= settings['full_ratio'] <= 1 or settings['honey_reserve'] < 0:
        raise ValueError('가방 복귀 비율 또는 남겨둘 꿀 설정을 확인하세요.')
    if not 0 < settings.get('retreat_health_ratio', .25) < settings.get('resume_health_ratio', .85) <= 1:
        raise ValueError('후퇴 체력은 회복 후 재개 체력보다 낮아야 합니다.')
    if not 0 < settings.get('monster_safe_distance',12) < settings.get('monster_evade_trigger',25) <= 100:
        raise ValueError('몬스터 회피 거리 설정을 확인하세요.')
    if not 10 <= settings.get('ui_click_delay_ms',40) <= 500 or not 10 <= settings.get('npc_hover_delay_ms',35) <= 500:
        raise ValueError('클릭/마우스 대기 시간은 10~500ms 범위로 설정하세요.')
    if not .1 <= settings.get('gather_click_interval',.3) <= 5:
        raise ValueError('채집 클릭 간격은 0.1~5초 범위로 설정하세요.')
    if not 12 <= settings.get('mondo_attack_distance',22) <= 40:
        raise ValueError('몬도 사냥 거리는 12~40스터드로 설정하세요.')
    if not 30 <= settings.get('mondo_fight_timeout',600) <= 1200 or not 15 <= settings.get('mondo_no_damage_seconds',90) <= 300:
        raise ValueError('몬도 전투 제한 시간 또는 진행 확인 시간을 확인하세요.')
    if not 6 <= settings.get('mob_hover_height',9) <= 20:
        raise ValueError('몹 대응 공중 유지 높이는 6~20스터드로 설정하세요.')
    if not 60<=settings.get('commando_timeout',120)<=120 or not 1800<=settings.get('commando_interval',1800)<=86400:
        raise ValueError('코만도 사냥은 최대 120초, 방문 간격은 최소 30분입니다.')
    if any(type(height) not in (int,float) or not 2<=height<=20 for height in settings.get('mob_hover_heights',{}).values()):
        raise ValueError('꽃밭별 공중 유지 높이는 2~20스터드로 설정하세요.')
    if not 12<=settings.get('corner_kite_trigger',22)<=40 or not 5<=settings.get('corner_kite_margin',10)<=20:
        raise ValueError('모서리 이동 거리와 가장자리 여유 설정을 확인하세요.')
    if settings.get('token_hive_profile','mixed') not in ('mixed','blue','red','blue-eco'):
        raise ValueError('채집 벌집 설정은 mixed, blue, red, blue-eco 중 선택하세요.')
    selected=settings.get('quest_selection',{})
    if not isinstance(selected,dict) or selected.get('mode','auto') not in ('auto','npc','quest'):
        raise ValueError('퀘스트 선택 설정을 확인하세요.')
    if any(not isinstance(selected.get(k,''),str) or len(selected.get(k,''))>250 for k in ('npc','title','account')):
        raise ValueError('퀘스트 이름 또는 NPC 설정을 확인하세요.')
    return settings


def flat_distance(a, b):
    return math.hypot(a[0]-b[0], a[2]-b[2])


def validate_target(target):
    coord.validate_xyz(target)
    if not (-650 <= target[0] <= 700 and -10 <= target[1] <= 250 and -650 <= target[2] <= 700):
        raise ObservationError('일반 맵 범위를 벗어난 목적지라 이동을 보류합니다.')


def verify_arrival(samples, target):
    return len(samples) >= 3 and all(flat_distance(x, target) <= 6 and abs(x[1]-target[1]) <= 8 for x in samples[-3:])


class Runner:
    def __init__(self, pid, settings, notify=print, cancel=None, reader=None, controls=None):
        self.pid, self.settings, self.notify = pid, settings, notify
        self.cancel = cancel or threading.Event()
        self.reader = reader or Reader(pid)
        if controls is None:
            from bss_input import Controls
            controls = Controls(pid, click_delay_ms=settings.get('ui_click_delay_ms',40))
        self.controls = controls
        self.planner = Planner(full_ratio=settings['full_ratio'])
        try:
            self.quest_balance_records=json.loads((DATA/'quest_balance.json').read_text(encoding='utf-8'))
        except (OSError,ValueError):self.quest_balance_records={}
        self.planner.quest_balance=QuestBalance(self.quest_balance_records.get(settings['account']))
        self.quest_balance_saved_at=-100000;self.quest_balance_saved_phase=None
        self.last_click = 0
        self.walker = FieldWalker(settings.get('token_walk_radius', 25), settings.get('field_edge_margin', 4))
        self.avoidance = MonsterAvoidance(settings.get('monster_safe_distance', 12), settings.get('monster_evade_trigger', 25))
        self.survival_mode = 'gather'
        self.token_scan_at = -100000
        self.token_scan_cache = []
        self.flower_scan = None
        self.last_progress = None
        self.progress_at = time.monotonic()
        self.convert_since = None
        self.last_convert_toggle = -100000
        self.last_decision = None
        self.recovery_budget=RecoveryBudget()
        self.quest_refresh=QuestDisplayRefresh()
        self.writer = None
        self.gear_goals = None
        self.wealth_clock=None
        if settings.get('wealth_clock_enabled'):
            from bss_wealth_clock import WealthClock
            self.wealth_clock=WealthClock(self,DATA)
        if settings.get('beekeeper_upgrades_enabled'):
            from bss_equipment import EquipmentGoals
            self.gear_goals = EquipmentGoals(self,DATA)
            self.gear_goals.strategy.color_router=self.planner.color_router
        self.recover_since = None
        self.mondo_tracker = MondoLootTracker()
        self.mondo_walker = FieldWalker(150, 0)
        self.mondo_ready = False
        self.mondo_tokens = []
        self.mondo_fighter = MondoFight()
        self.activity=Activity(DATA,settings['account'],f'{settings.get("private_server_job_id","")}:{pid}')
        self.commando=Commando(self.activity)
        self.commando_walker=FieldWalker(90,5)
        self.inventory_scan_at=0
        self.manual_gear=ManualGear(self,DATA)
        self.item_actions=ItemActions(self,DATA)
        self.efficiency=Efficiency(DATA,settings['account'])
        self.quest_watchdog=QuestWatchdog()
        self.diagnostics=Diagnostics(DATA,settings['account'],pid)
        self.sprinkler=Sprinkler(self)
        self.advanced=AdvancedJobs(self,DATA)
        self.last_diagnostic=None
        self.boss_policy_report={}
        self.field_risk=FieldRisk()
        self.repeat_quests=RepeatQuests(settings['account'],DATA/'repeat_quests.json')
        try:
            self.field_risk_records=json.loads((DATA/'field_risks.json').read_text(encoding='utf-8'))
        except (OSError,ValueError):
            self.field_risk_records={}
        for name,record in self.field_risk_records.get(settings['account'],{}).items():
            remaining=record.get('until',0)-time.time()
            if remaining>0:
                self.planner.blocked[name]=time.monotonic()+min(1800,remaining)
        try:
            records = json.loads((DATA/'purchase_receipts.json').read_text(encoding='utf-8'))
        except (OSError,ValueError):
            records = {}
        self.settings['completed_purchase_goals'] = list(records.get(self.settings['account'],{}))

    def check_stop(self):
        if self.cancel.is_set() or STOP.exists():
            raise Stopped('사용자가 중지했습니다.')
        if self.controls.u.GetAsyncKeyState(0x75) & 0x8000 or self.controls.u.GetAsyncKeyState(0x1B) & 0x8000:
            self.cancel.set()
            raise Stopped('F6/ESC 중지')
        if time.monotonic()>=getattr(self,'phone_reconnect_check_at',0):
            self.phone_reconnect_check_at=time.monotonic()+1
            request_path=DATA/'RECONNECT_REQUEST.json'
            try:request=json.loads(request_path.read_text(encoding='utf-8'))
            except (OSError,ValueError):request=None
            if isinstance(request,dict) and request:
                request_path.unlink(missing_ok=True)
                if (request.get('account')==self.settings['account'] and
                        request.get('job_id')==self.settings.get('private_server_job_id') and
                        type(request.get('at')) in (int,float) and
                        0<=time.time()-request.get('at',0)<=120):
                    from bss_reconnect import ReconnectRequested
                    raise ReconnectRequested('폰 리모콘에서 등록 브섭 재접속 요청')

    def check(self):
        self.check_stop()
        motion=getattr(self,'continuous_walk',None)
        if motion is not None:motion.raise_if_failed()
        if self.settings.get('auto_reconnect_enabled') and time.monotonic()>=getattr(self,'connection_check_at',0):
            self.connection_check_at=time.monotonic()+1
            if notice:=self.reader.disconnection():
                from bss_reconnect import Disconnected,disconnect_kind
                if disconnect_kind(notice)=='retry':raise Disconnected(notice)
                raise ObservationError('재접속하지 않는 연결 오류 · '+notice)
        self.controls.guard()
        self.assert_session()
        if self.reader.tree.name(self.reader.player()) != self.settings['account']:
            raise Stopped('계정이 바뀌어 중지했습니다.')

    def assert_session(self):
        self.reader.assert_place()
        if self.settings.get('private_server_only'):
            expected = self.settings.get('private_server_job_id')
            actual = self.reader.proc.string(self.reader.tree.model+self.reader.off('DataModel','JobId'))
            if not expected or actual != expected:
                raise Stopped('현재 서버가 아직 등록되지 않았습니다. 실행창에서 「현재 서버는 내 브섭 (등록)」을 눌러 확인해주세요.')

    def wait(self, seconds):
        until = time.monotonic()+seconds
        while time.monotonic() < until:
            self.check()
            time.sleep(min(.04, max(0, until-time.monotonic())))

    def tap(self, key):
        self.stop_continuous_walk()
        self.check()
        self.controls.key(key, True)
        try:
            self.wait(.06)
        finally:
            self.controls.key(key, False)

    def click(self, button):
        self.stop_continuous_walk()
        if not button:
            raise TransientObservation('클릭할 버튼이 현재 화면에 없습니다.','ui')
        self.check()
        # Refresh from the path immediately before input, after hover has had
        # a chance to change layout. Reuse KL's DPI and window-ownership checks.
        latest = self.reader.button(*button['path'])
        if not latest:
            raise TransientObservation('클릭 전에 버튼이 사라졌습니다.','ui')
        if button['path'][0] in ('NPC','Blender','Shop') or button['path'][:2] == ['Menus','ChildTabs']:
            # Repeated absolute clicks at one pixel may never refresh Roblox's
            # hover target. Move a few pixels INSIDE the observed button first.
            x,y,w,h = latest['rect']
            hover = (latest['point'][0]+min(6,w*.15), latest['point'][1]-min(3,h*.15))
            self.controls.aim(hover,latest['viewport'])
            self.wait(self.settings.get('npc_hover_delay_ms',35)/1000)
            latest = self.reader.button(*button['path'])
            if not latest:
                raise TransientObservation('마우스 이동 중 대화 버튼이 사라졌습니다.','ui')
            self.controls.aim(latest['point'],latest['viewport'])
            self.wait(self.settings.get('npc_hover_delay_ms',35)/1000)
            latest = self.reader.button(*button['path'])
            if not latest:
                raise TransientObservation('클릭 전에 대화 버튼이 바뀌었습니다.','ui')
        if not self.controls.click(latest['point'], latest['viewport'],
                                   valid=lambda: self.reader.button(*latest['path']) == latest):
            raise TransientObservation('버튼 입력을 확인하지 못했습니다.','ui')
        self.wait(.28)

    def state(self, allow_dead=False):
        snapshot_started=time.monotonic()
        self.check()
        state = self.reader.snapshot()
        state['ant_reward']=read_ant_reward(self.reader)
        if state['account'] != self.settings['account']:
            raise Stopped('설정한 계정과 현재 계정이 다릅니다.')
        if not allow_dead and state['health'] <= 0:
            raise Respawning('캐릭터 부활 대기')
        if hasattr(self,'advanced'):
            try:self.advanced.observe(state)
            except (ObservationError,coord.CoordinateError) as error:
                state['advanced']={'error':str(error),'observed_at':time.time()}
                self.advanced.view=state['advanced'];self.advanced.scan_at=time.monotonic()+30
            state['progression_capabilities']={'ant':bool(self.settings.get('advanced_progression_enabled',True) and self.settings.get('ant_automation_enabled',True)),
                                             'field_bosses':bool(self.settings.get('advanced_progression_enabled',True) and self.settings.get('field_bosses_enabled',True))}
        if self.settings.get('compare_35_fields_enabled'):
            from bss_post35 import apply_routes
            route_state=state
            if state.get('hive',{}).get('bees',0)>=35 and not self.settings.get('compare_35_fields_applied'):
                cells=self.reader.hive_cells()
                actual_bees=sum(not c['locked'] and c['type']!='Empty' for c in cells)
                route_state=dict(state,hive=dict(state['hive'],bees=actual_bees))
            if apply_routes(self.settings,route_state,CONFIG):
                self.planner.color_router=type(self.planner.color_router)()
                if getattr(self,'gear_goals',None):self.gear_goals.strategy.color_router=self.planner.color_router
                self.notify('35마리 확인 · 흰 꽃가루 호박/코코넛, 빨간 꽃가루 장미/고추밭 실측 비교 시작')
            if state.get('hive',{}).get('bees',0)>=35 and 'Coconut Field' in state.get('fields',{}):
                if time.monotonic()>=getattr(self,'coconut_check_at',0):
                    timers=self.reader.field_spawn_timers(state['fields']['Coconut Field'])
                    self.coconut_safe=any('crab' in (v.get('name','')+' '+str(v.get('monster_type',''))).casefold()
                                         and (v.get('remaining') or 0)>=120 for v in timers)
                    self.coconut_check_at=time.monotonic()+5
                state['coconut_crab_ready']=self.coconut_safe
        if self.settings.get('priority_quest_npc') and hasattr(self,'repeat_quests'):
            self.settings['priority_quest_titles']=self.repeat_quests.records.get(self.settings['priority_quest_npc'],{}).get('active_titles',[])
        if self.settings.get('mythic_priority_enabled',True):
            from bss_mythic import identify
            main=[q.title for q in state.get('quests',()) if identify(q.title) is not None]
            if main:
                self.settings.update(priority_quest_npc='Black Bear',priority_quest_titles=main)
                self.planner.quest_balance.known['Black Bear']=sorted(set(self.planner.quest_balance.known['Black Bear'])|set(main))
        if hasattr(self,'activity'):
            from bss_gear_catalog import CATALOG
            owned=set(self.activity.record.get('owned_equipment',[]))
            observed={item for item in CATALOG if has_equipment(state['equipment'],item)}
            if not observed<=owned:
                self.activity.record['owned_equipment']=sorted(owned|observed);self.activity.save()
        field = state.get('fields', {}).get('Mountain Top Field')
        if (self.settings.get('mondo_loot_enabled') or self.settings.get('mondo_fight_enabled')) and field and state['hive']['bees'] >= 25:
            self.mondo_tokens = self.reader.field_tokens(field)
            self.mondo_ready = self.mondo_tracker.observe(state.get('mondo'), self.mondo_tokens, time.monotonic())
            if hasattr(self,'activity'):self.activity.observe_mondo(state,self.mondo_tokens,time.time())
        self.last_snapshot_seconds=round(time.monotonic()-snapshot_started,4)
        return state

    def ensure_writer(self):
        if self.writer is None:
            self.writer = coord.Process(self.pid, writable=True)
            self.write_tree = coord.Character(self.writer)
            if self.write_tree.model != self.reader.tree.model:
                raise Stopped('연결 중 서버/게임 세션이 바뀌었습니다.')

    def teleport(self, destination):
        self.stop_walking()
        validate_target(destination)
        self.check()
        self.ensure_writer()
        for attempt_number in range(2):
            self.check()
            address, origin = self.write_tree.resolve()
            # Freshly bind before each write, including respawns. No saved
            # character addresses, global gravity writes, or enemy writes.
            def movement_check():
                self.check()
                if self.reader.health() <= 0:
                    raise Respawning('이동 중 사망 · 부활 후 새 캐릭터에서 재개')
            try:
                attempt = coord.write_movement(self.writer, address, origin, tuple(destination),
                                               resolve=self.write_tree.resolve, check_cancel=movement_check,
                                               physics=self.settings.get('physics_move', True))
            except coord.CoordinateError:
                if self.reader.health() <= 0 or self.write_tree.resolve()[0] != address:
                    raise Respawning('캐릭터가 바뀌어 부활 위치를 다시 확인합니다.')
                raise
            samples = []
            for _ in range(3):
                self.wait(.25)
                current_address, position = self.write_tree.resolve()
                if current_address != address:
                    raise Respawning('이동 중 부활해서 위치 확인을 다시 해야 합니다.')
                samples.append(position)
                attempt.samples.append((time.monotonic()-attempt.started, position))
            coord.save_movement_log(attempt)
            if verify_arrival(samples, destination):
                return
            self.notify(f'좌표 이동 복귀 감지 · 재확인 {attempt_number+1}/2')
        raise TransientObservation('목적지에 유지되지 않아 이동을 보류했습니다. 좌표 기록을 확인하세요.','travel')

    def open_quests(self):
        state=self.state()
        if state['quest_panel_ready']:return
        if state.get('quest_panel_open'):
            # An open but rebuilding menu needs time, not a toggle that closes
            # it. Only reopen once if bounded rereads fail to complete it.
            for _ in range(8):
                self.wait(.25);state=self.state()
                if state['quest_panel_ready']:return
                if not state.get('quest_panel_open'):break
            if state.get('quest_panel_open'):
                self.click(self.reader.button('Menus','ChildTabs','Quests Tab'))
                self.wait(.25);state=self.state()
                if state['quest_panel_ready']:return
                if state.get('quest_panel_open'):
                    raise TransientObservation('갱신 중인 퀘스트 창의 닫힘을 확인하지 못했습니다.','ui')
        self.click(self.reader.button('Menus', 'ChildTabs', 'Quests Tab'))
        for _ in range(8):
            state = self.state()
            if state['quest_panel_ready']:
                return
            self.wait(.25)
        raise TransientObservation('퀘스트 목록이 열리지 않았습니다.','ui')

    def refresh_quests(self):
        self.stop_walking()
        before=self.state()
        if before.get('quest_panel_open'):
            self.click(self.reader.button('Menus','ChildTabs','Quests Tab'))
            self.wait(.2)
            if self.state().get('quest_panel_open'):
                raise TransientObservation('퀘스트 창 새로 읽기 전 닫힘을 확인하지 못했습니다.','ui')
        self.open_quests()
        after=self.state()
        if not after['quest_panel_ready']:raise TransientObservation('퀘스트 새 목록을 확인하지 못했습니다.','ui')
        self.notify('퀘스트 창 새로 읽기 완료 · 실제 표시 수치 재확인')
        return before,after

    def dialogue(self, expected=None):
        # Every page gets a new observation. A hidden/expired overlay can never
        # turn into a click on a different menu at its previous coordinates.
        last_page, page_attempts = None, 0
        for _ in range(60):
            state = self.state()
            dialog = state['dialogue']
            if not dialog:
                return state
            name = dialog['name']
            if name=='Brown Bear' and hasattr(self,'repeat_dialogue_pages'):
                self.repeat_dialogue_pages.append(dialog['text'])
            known=getattr(getattr(getattr(self,'planner',None),'quest_balance',None),'known',{})
            _,work_settings,_=apply_selection(state,self.settings,known)
            if name not in work_settings['quest_npcs'] or (expected and name != expected):
                raise ObservationError('예상한 퀘스트 NPC의 대화가 아니어서 중지했습니다.')
            page = name,dialog['text'],bool(dialog['options']),bool(dialog['yes']),bool(dialog['no'])
            if page != last_page:
                last_page,page_attempts = page,0
            if page_attempts >= 3:
                raise ObservationError('마우스를 움직여 3회 클릭했지만 같은 대화가 남아 있어 중지했습니다.')
            if page_attempts:
                self.notify(f'대화 진행 미확인 · 마우스 이동 후 재시도 {page_attempts+1}/3')
                self.wait(.2)
            if dialog['options']:
                raise ObservationError('선택지가 있는 특수 퀘스트는 직접 선택해야 합니다.')
            if dialog['yes'] or dialog['no']:
                safe = re.search(r'(accept|start|another|new).*quest|quest.*(accept|start)', dialog['text'], re.I)
                cost = re.search(r'\d[\d,]*\s*(Honey|Tickets?|Robux)|donat|spend|purchase', dialog['text'], re.I)
                if not safe or cost:
                    raise ObservationError('재화 사용 또는 특수 확인 대화라 자동 선택을 보류했습니다.')
                self.click(dialog['yes'])
            else:
                self.click(dialog['continue'])
            page_attempts += 1
        raise ObservationError('NPC 대화가 60회 안에 끝나지 않아 중지했습니다.')

    def visit_npc(self, name):
        state = self.state()
        before_quests=state['quests']
        self.repeat_dialogue_pages=[]
        before = {q.title for q in state['quests']}
        completed = {q.title for q in state['quests'] if q.done and quest_giver(q,self.planner.quest_balance.known)==name}
        point = state['npcs'].get(name)
        if not point:
            raise ObservationError('NPC 위치를 읽지 못했습니다: ' + name)
        self.teleport((point[0], point[1]+3, point[2]))
        self.wait(.5)
        for stage in range(3):
            state = self.state()
            if not state['dialogue']:
                if name.casefold() not in state['activation'].casefold():
                    raise TransientObservation(f'{name} 대화 시작 버튼을 확인하지 못했습니다.','ui')
                self.tap('e')
                self.wait(.4)
            state = self.dialogue(name)
            if not state['quest_panel_ready']:
                self.open_quests()
                state = self.state()
            after = {q.title for q in state['quests']}
            if not completed <= after:
                self.notify(f'{name}: 완료 퀘스트가 목록에서 제거됨 · 보상 처리 확인')
            chosen=selection_spec(self.settings,state.get('account',self.settings.get('account')))
            if chosen.get('mode')=='quest' and chosen.get('title') in before and chosen['title'] not in after:
                self.notify('선택한 퀘스트의 보상 처리 확인 · 다른 퀘스트로 전환하지 않고 대기')
                break
            if after-before:
                self.notify(f'{name}: 새 퀘스트 ' + ', '.join(sorted(after-before)))
                break
            # A second interaction requests the next quest after reward pages.
            # Stop after three interactions even if a timed NPC has no new one.
            self.wait(.4)
        self.planner.visited[name] = time.monotonic()
        self.planner.quest_balance.remember(name,before_quests,state['quests'])
        spec=selection_spec(self.settings,state.get('account',self.settings.get('account')))
        if spec.get('mode')=='npc' and spec.get('npc')==name:
            spec['known_titles']=self.planner.quest_balance.known.get(name,[])
        if hasattr(self,'efficiency'):self.efficiency.quest_visit(name,before_quests,state['quests'],time.time())
        if name in self.settings.get('repeat_quest_npcs',['Brown Bear']):
            record=self.repeat_quests.after_visit(name,before_quests,state['quests'],time.time(),self.repeat_dialogue_pages)
            self.notify(f'{name}: 반복 퀘스트 상태 저장 · 다음 수락 확인까지 {max(0,record.get("next_at",0)-time.time())/60:.0f}분 · 대기 중 다른 목표 진행')
        if name == self.settings.get('initial_quest_npc'):
            self.planner.initial_npc_checked = True

    def convert(self, state):
        if self.convert_since is None:
            self.convert_since = time.monotonic()
        hive = state['hive']['position']
        if flat_distance(state['position'], hive) > 6 or abs(state['position'][1]-hive[1]) > 8:
            self.teleport(hive)
            self.wait(.4)
            state = self.state()
        activation = state['activation'].casefold()
        now = time.monotonic()
        if ('make honey' in activation or '꿀 만들' in activation) and now-self.last_convert_toggle > 3:
            self.tap('e')
            self.last_convert_toggle = now
        elif not any(x in activation for x in ('stop', '꿀 만들', 'make honey', '중지', 'converting')):
            if now-self.convert_since > 10:
                raise ObservationError('벌집 꿀 변환 버튼을 확인하지 못했습니다.')
        # Stop is never pressed while converting. Pollen itself determines the
        # exit, not a guessed duration, a button click, or a honey delta.
        if now-self.convert_since > 300:
            raise ObservationError('5분 안에 가방이 비워지지 않아 변환을 중지했습니다.')
        self.wait(.5)

    def close_shop(self):
        state = self.state()
        # Bee Swarm exits its shop when leaving the shop zone. Returning to
        # the assigned hive avoids relying on a guessed close-button location.
        if state['shop']:
            self.teleport(state['hive']['position'])
            for _ in range(8):
                self.wait(.25)
                if not self.state()['shop']:
                    return
            raise TransientObservation('상점 화면이 닫히지 않았습니다. 채집 입력을 보류합니다.','ui_close')

    def purchase_goal(self,state):
        goal = pending_purchase_goal(state,self.settings)
        if goal is None:
            return
        item = goal['item']
        entry = state.get('shop_entries',{}).get(goal['shop'])
        if not entry:
            raise ObservationError('요청한 상점의 입장 위치를 확인하지 못했습니다.')
        self.planner.goal_check_at = time.monotonic()+60
        self.teleport(entry)
        self.wait(.5)
        current = self.state()
        if not current['shop']:
            if 'shop' not in current['activation'].casefold() and '상점' not in current['activation']:
                raise ObservationError('산 꼭대기 상점 입장 버튼을 확인하지 못했습니다.')
            self.tap('e');self.wait(.5)
        seen = set()
        bought = False
        for _ in range(len(state['shops'].get(goal['shop'],[]))+2):
            current = self.state()
            shop = current['shop']
            if not shop or shop['name'] in seen:
                break
            seen.add(shop['name'])
            if shop['name']==item:
                if not goal_purchase_allowed(shop,current,goal):
                    raise ObservationError('Golden Rake의 이름·2,000만 꿀 가격·구매 버튼이 일치하지 않아 구매를 보류했습니다.')
                before_honey = current['honey']
                self.notify('요청한 Golden Rake 구매 · 20,000,000 Honey · 다른 장비는 구매하지 않음')
                self.click(shop['buy'])
                for _ in range(20):
                    self.wait(.25)
                    after = self.state()
                    if has_equipment(after['equipment'],item):
                        try:receipts=json.loads((DATA/'purchase_receipts.json').read_text(encoding='utf-8'))
                        except (OSError,ValueError):receipts={}
                        receipts.setdefault(after['account'],{})[item] = {'verified_at':time.time(),'price':goal['price'],
                                                                       'before_honey':before_honey,'after_honey':after['honey'],'equipped':True}
                        write_text(DATA/'purchase_receipts.json',json.dumps(receipts,ensure_ascii=False,indent=2))
                        self.settings.setdefault('completed_purchase_goals',[]).append(item)
                        self.notify('Golden Rake 장착 확인 · 한정 구매 완료')
                        bought = True
                        break
                if not bought:
                    raise ObservationError('갈퀴 구매 후 장착을 확인하지 못했습니다. 중복 구매를 막기 위해 중지합니다.')
                break
            self.click(shop['next'])
            for _ in range(8):
                self.wait(.15)
                fresh = self.state()['shop']
                if fresh and fresh['name']!=shop['name']:
                    break
            else:
                raise ObservationError('상점의 다음 장비로 넘어가지 않아 구매를 중지했습니다.')
        if not bought:
            raise ObservationError('상점에서 Golden Rake를 확인하지 못했습니다.')
        self.close_shop()

    def shop(self, state):
        candidates = upgrades(state['equipment'])
        for shop_name in self.settings['shop_names']:
            if shop_name == 'Mountaintop' and state['hive']['bees'] < 25:
                continue
            items = state['shops'].get(shop_name, [])
            eligible = [item for item in items if item['name'] in candidates]
            if not eligible:
                continue
            point = eligible[0]['position']
            self.teleport((point[0], point[1]+1, point[2]))
            self.wait(.5)
            current = self.state()
            if not current['shop']:
                if 'shop' not in current['activation'].casefold() and '상점' not in current['activation']:
                    self.notify(shop_name + ': 상점 입장 버튼 미확인 · 다음 확인 때 재시도')
                    continue
                self.tap('e')
                self.wait(.5)
            seen = set()
            for _ in range(len(items)+2):
                current = self.state()
                shop = current['shop']
                if not shop or shop['name'] in seen:
                    break
                seen.add(shop['name'])
                if purchase_allowed(shop, current, candidates, self.settings['honey_reserve']):
                    wanted = shop['name']
                    self.notify(f'장비 구매 시도: {wanted} · {shop["cost"]}')
                    self.click(shop['buy'])
                    verified = False
                    for _ in range(12):
                        self.wait(.25)
                        after = self.state()
                        if has_equipment(after['equipment'], wanted):
                            verified = True
                            state = after
                            candidates = upgrades(after['equipment'])
                            self.notify('장비 장착 확인: ' + wanted)
                            break
                    if not verified:
                        raise ObservationError('장비 구매 후 장착을 확인하지 못했습니다. 중복 구매를 멈춥니다.')
                if not shop['next']:
                    break
                old_name = shop['name']
                self.click(shop['next'])
                for _ in range(6):
                    after = self.state()
                    if after['shop'] and after['shop']['name'] != old_name:
                        break
                    self.wait(.15)
                else:
                    break
            self.close_shop()
        self.planner.last_shop = time.monotonic()

    def stop_walking(self):
        self.stop_continuous_walk()
        self.controls.movement(set())
        self.walker.reset()
        self.token_scan_at = -100000
        self.token_scan_cache = []
        self.flower_scan = None
        self.avoidance.reset()

    def stop_continuous_walk(self):
        motion=getattr(self,'continuous_walk',None)
        if motion is not None:
            motion.close()
            self.walk_feedback=motion.status()
            self.continuous_walk=None

    def continuous_gather(self,state,name,field,tokens,flowers,obstacles):
        from bss_continuous_walk import ContinuousWalk,GameWalkBackend
        motion=getattr(self,'continuous_walk',None)
        if motion is None:
            factory=getattr(self,'motion_factory',None)
            if factory is None:
                settings=dict(self.settings)
                factory=lambda:GameWalkBackend(self.pid,settings,self.cancel,STOP)
            motion=self.continuous_walk=ContinuousWalk(factory)
        motion.raise_if_failed()
        candidates=sorted(tokens,key=lambda t:flat_distance(state['position'],t['position']))[:24]
        monsters=sorted(state.get('monsters',[]),key=lambda m:flat_distance(state['position'],m['position']))[:32]
        motion.submit(dict(name=name,field=field,tokens=candidates,monsters=monsters,
                           flowers=flowers.samples if flowers is not None else None,obstacles=obstacles,
                           token_radius=self.walker.token_radius,max_health=state.get('max_health',100),
                           retreat_ratio=self.settings.get('retreat_health_ratio',.25),
                           safe_distance=self.avoidance.distance,evade_trigger=self.avoidance.trigger,
                           avoid_monsters=self.settings.get('monster_avoidance',True)))
        self.walk_feedback=motion.status()
        self.gather_click(state)
        self.wait(.04)

    def move_to_field(self, name):
        state = self.state()
        if name not in selectable_fields(state, self.settings):
            raise ObservationError('선택한 꽃밭을 현재 게임에서 찾지 못했습니다.')
        point = state['fields'][name]['position']
        self.teleport((point[0], point[1]+3, point[2]))
        if not contains(state['fields'][name], self.state()['position'], margin=0):
            raise ObservationError('선택 꽃밭 도착을 확인하지 못했습니다.')
        self.notify(name+' 이동 완료 · 자동채집은 중지 상태')

    def hold_field(self, name):
        self.stop_walking()
        state = self.state()
        if name not in selectable_fields(state, self.settings):
            raise ObservationError('선택한 꽃밭을 현재 게임에서 찾지 못했습니다.')
        point = state['fields'][name]['position']
        target = point[0], point[1]+3, point[2]
        validate_target(target)
        self.ensure_writer()
        bound_root, _ = self.write_tree.resolve()
        monitor = HoldMonitor(target, time.monotonic())
        publish_at = -100000
        last_corrections = 0
        self.notify(name+' 로컬 좌표 유지 시작 · 자동채집 별도 · F6/ESC 해제')
        while True:
            self.check()
            if self.reader.health() <= 0:
                raise Stopped('사망을 감지해 좌표 고정을 해제했습니다.')
            address, position = self.write_tree.resolve()
            if address != bound_root:
                raise Stopped('캐릭터가 바뀌어 좌표 고정을 해제했습니다.')
            now = time.monotonic()
            monitor.observe(position, now)
            if len(monitor.corrections) > last_corrections:
                self.notify(f'좌표 유지 중 복귀 감지 · 최근 10초 {len(monitor.corrections)}회 · 목적지 차이 {monitor.distance:.1f} 스터드')
            last_corrections = len(monitor.corrections)
            # Same validated own-root pose writer as KL. No Anchored/global
            # flags are left behind when this bounded loop stops.
            if self.settings.get('physics_move', True):
                self.writer.write_physics_hold(address, target)
            else:
                self.writer.write_hold(address, target)
            if now >= publish_at:
                snapshot = self.state()
                snapshot['position_hold'] = {'target': target, 'local_only': True,
                                            'observed_distance': monitor.distance,
                                            'recent_corrections': len(monitor.corrections)}
                self.publish(snapshot, Decision('hold', name, '로컬 좌표 유지 중 · F6/ESC 해제'))
                publish_at = now+.5
            self.wait(.04)

    def recover(self, state):
        if self.recover_since is None:
            self.recover_since = time.monotonic()
        hive = state['hive']['position']
        if flat_distance(state['position'], hive) > 6 or abs(state['position'][1]-hive[1]) > 8:
            self.teleport(hive)
            state=self.state()
        if time.monotonic()-self.recover_since > 180:
            raise ObservationError('3분 안에 체력이 회복되지 않아 중지했습니다.')
        if state.get('pollen',0)>1:
            self.planner.converting=True
            self.convert(state)
        else:
            self.wait(.5)

    def leave_danger_field(self,state,name,reason):
        self.stop_walking()
        records=self.field_risk_records.setdefault(self.settings['account'],{})
        failures=min(3,records.get(name,{}).get('failures',0)+1)
        seconds=min(1800,600*2**(failures-1))
        required_field=name in required_pollen_fields(state.get('quests',()),self.planner.work_settings or self.settings)
        if required_field:
            seconds=60
        records[name]={'until':time.time()+seconds,'failures':failures,'reason':reason}
        self.planner.blocked[name]=time.monotonic()+seconds
        DATA.mkdir(parents=True,exist_ok=True)
        write_text(DATA/'field_risks.json',json.dumps(self.field_risk_records,ensure_ascii=False,indent=2))
        self.planner.recovering=state['health']<state.get('max_health',100)*self.settings.get('resume_health_ratio',.85)
        self.notify(f'{name}: {reason} · {seconds//60}분 재진입 대기 · '+('회복 후 필수 퀘스트 꽃밭 재시도' if required_field else '다른 목표 꽃밭 사용'))
        self.teleport(state['hive']['position'])

    def refresh_required_field_retries(self,state):
        """Old persisted long exclusions must not strand a newly required goal."""
        records=self.field_risk_records.get(self.settings['account'],{})
        wall,mono=time.time(),time.monotonic();changed=False
        for name in required_pollen_fields(state['quests'],self.planner.work_settings or self.settings):
            record=records.get(name)
            if record and record.get('until',0)>wall+60:
                record['until']=wall+60
                self.planner.blocked[name]=mono+60
                self.notify(name+': 필수 퀘스트 꽃밭의 이전 제외 시간을 1분으로 조정 · 회복 후 재시도')
                changed=True
        if changed:
            write_text(DATA/'field_risks.json',json.dumps(self.field_risk_records,ensure_ascii=False,indent=2))

    def wait_for_required_field(self,state):
        required=required_pollen_fields(state['quests'],self.planner.work_settings or self.settings)
        cooling=any(name in state['fields'] and self.planner.blocked.get(name,0)>time.monotonic() for name in required)
        if cooling:
            hive=state['hive']['position']
            if flat_distance(state['position'],hive)>6 or abs(state['position'][1]-hive[1])>8:
                self.teleport(hive)
                return
            if state.get('pollen',0)>1:
                self.planner.converting=True
                self.convert(state)
                return
        self.wait(.5)

    def evade_walk(self,state,name,field,first_target,can_step):
        """Short, fast feedback while moving; do not pause for full quest/UI scans."""
        from bss_input import movement_keys
        if not hasattr(self.reader,'health') or not hasattr(self.reader,'tree'):
            self.controls.movement(movement_keys(state['position'],first_target.position,state['camera']['rotation']))
            try:self.wait(.2)
            finally:self.controls.movement(set())
            return
        deadline=time.monotonic()+.8
        target=first_target
        try:
            while time.monotonic()<deadline:
                self.check()
                hp=self.reader.health()
                if hp<=0:
                    raise Respawning('회피 중 부활 대기')
                if self.field_risk.observe(name,hp,state.get('max_health',100),time.monotonic()):
                    raise FieldRetreat('짧은 시간에 반복 피격')
                position=self.reader.tree.resolve()[1]
                monsters=self.reader.monsters()
                target=self.avoidance.target(name,field,position,monsters,hp,state.get('max_health',100),time.monotonic(),can_step=can_step)
                if target is None:
                    break
                self.controls.movement(movement_keys(position,target.position,self.reader.camera()['rotation']))
                self.wait(.08)
        finally:
            self.controls.movement(set())

    def capture_inventory(self):
        """Read fresh visible inventory labels; never click an inventory item."""
        self.state()
        # Inactive menu shells can remain Visible=true with no item rows.
        # Only a populated, readable inventory proves that this tab is open.
        already_open = self.reader.inventory_counts() is not None
        if not already_open:
            self.click(self.reader.button('Menus','ChildTabs','Eggs Tab'))
        counts, previous = None, None
        try:
            for _ in range(6):
                self.check()
                counts = self.reader.inventory_counts()
                if counts and counts == previous:
                    self.remember_inventory(counts)
                    return counts
                previous = counts
                self.wait(.12)
            return None
        finally:
            if not already_open:
                self.open_quests()
                if self.reader.inventory_counts() is not None or not self.state()['quest_panel_ready']:
                    raise TransientObservation('아이템 현황 확인 후 퀘스트 목록 복원에 실패했습니다.','ui_close')

    def remember_inventory(self, counts):
        if hasattr(self,'activity'):
            self.activity.inventory(counts,time.time())
            self.inventory_scan_at=time.monotonic()+120
            record=self.commando.record
            if record.get('reward_check_pending') and not self.commando.active:
                before=record.get('items_before',{});common=set(before)&set(counts)
                increases={k:counts[k]-before[k] for k in common if counts[k]>before[k]}
                record.update(reward_check_pending=False,reward_check={'at':time.time(),
                    'item_increases':increases,'compared_items':len(common),'attribution':'unverified'})
                self.activity.save()

    def refresh_inventory_status(self):
        self.stop_walking();self.inventory_scan_at=time.monotonic()+120
        try:
            if not self.capture_inventory():
                self.activity.record['inventory_error']='수량이 안정되지 않아 이전 확인값 유지'
        except TransientObservation as exc:
            if exc.category=='ui_close':raise
            self.check();self.activity.record['inventory_error']=str(exc)
        self.activity.save()

    def commando_step(self,state):
        c=self.commando;self.check()
        arena=self.reader.commando_arena()
        if arena is None:
            c.finish('unavailable',time.time(),'코만도 전투 구역 미확인 · 퀘스트 복귀');return
        if not c.entered:
            self.walker.reset();self.commando_walker.bind('Commando Chick')
            self.teleport(tuple(v+(3 if i==1 else 0) for i,v in enumerate(arena['position'])))
            c.entered=True;return
        if not contains(arena,state['position'],margin=-2,height=15):
            c.finish('left_arena',time.time(),'전투 구역 이탈 · 반복 이동 없이 퀘스트 복귀');return
        tokens=self.reader.field_tokens(arena)
        boss=c.observe(state,arena,tokens,time.time(),time.monotonic())
        if not c.active:
            self.inventory_scan_at=0;return
        target=None
        if boss:
            target=fight_waypoint(arena,state['position'],boss,state.get('monsters',[]),22)
            if target is None:
                c.finish('no_position',time.time(),'안전한 코만도 접근 위치 미확인 · 퀘스트 복귀');return
        elif c.loot_at is not None and tokens:
            try:target=self.commando_walker.next_target(arena,state['position'],tokens,time.monotonic()).position
            except WalkingBlocked:
                c.finish('loot_blocked',time.time(),'보상 도보 경로 막힘 · 퀘스트 복귀');return
        if target:
            from bss_input import movement_keys
            self.controls.movement(movement_keys(state['position'],target,state['camera']['rotation']))
            try:self.wait(min(.12,max(0,c.deadline-time.monotonic())))
            finally:self.controls.movement(set())
        else:self.wait(min(.2,max(0,c.deadline-time.monotonic())))

    def mondo_loot(self):
        self.stop_walking()
        report = {'started_at':time.time(),'experimental':True,'mondo_attribution':'unverified',
                  'phase':'prepare','outcome':'unverified','writes':0,'attempted_tokens':0}
        try:
            before = self.state()
            if before['dialogue'] or before['shop']:
                raise ObservationError('대화/상점 화면을 닫고 몬도 드롭 수집을 눌러주세요.')
            if any('mondo chick' in m['name'].casefold() for m in before['monsters']):
                report['outcome'] = 'boss_alive'
                self.notify('몬도가 아직 살아 있어 수집 이동을 시작하지 않았습니다. 처치 직후 눌러주세요.')
                return
            field = before['fields'].get('Mountain Top Field')
            if not field:
                raise ObservationError('몬도 꽃밭을 읽지 못했습니다.')
            if not self.reader.field_tokens(field):
                report['outcome'] = 'no_tokens'
                self.notify('몬도 꽃밭에 읽히는 토큰이 없어 이동하지 않았습니다.')
                return
            report['before_items'] = self.capture_inventory()
            before = self.state()
            if any('mondo chick' in m['name'].casefold() for m in before['monsters']):
                report['outcome'] = 'boss_alive'
                self.notify('준비 중 몬도가 감지되어 수집 이동을 시작하지 않았습니다.')
                return
            report['before_honey'] = before['honey']
            self.ensure_writer()
            self.publish(before,Decision('mondo','Mountain Top Field','드롭 연속 이동 수집 실험 · 최대 5초'))
            def guard():
                self.check()
                if self.reader.health() <= 0:
                    raise Stopped('사망을 감지해 몬도 수집을 중지했습니다.')
            def write(address,point):
                validate_target(point)
                if self.settings.get('physics_move',True):
                    self.writer.write_physics_hold(address,point)
                else:
                    self.writer.write_hold(address,point)
            self.notify('몬도 꽃밭 토큰 수집 실험 시작 · 최대 5초/400회 쓰기 · F6/ESC 중지')
            burst_pickup(field,lambda:self.reader.field_tokens(field),
                         lambda key:self.reader.field_token(field,key),self.write_tree.resolve,
                         write,guard,report,sleep=self.wait)
            if not report['writes']:
                report['outcome'] = 'no_pickup_writes'
                self.notify('준비 후 수집 가능한 드롭이 없어 좌표 쓰기 없이 종료했습니다.')
                return
            guard()
            if self.write_tree.resolve()[0] != report['bound_root']:
                raise Stopped('캐릭터가 바뀌어 수집 후 입력을 중지했습니다.')
            # Return before UI verification; inventory clicks never occur
            # during the burst or while another automation owns the input.
            self.teleport(before['hive']['position'])
            self.wait(.6)
            report['after_items'] = self.capture_inventory()
            after = self.state()
            report.update(evidence(report['before_items'],report['after_items'],report['before_honey'],after['honey']))
            report['outcome'] = report['result']
            self.notify(f'수집 시도 종료 · {report["writes"]}회 쓰기 · 토큰 {report["attempted_tokens"]}개 위치 시도 · 복귀 감지 {report.get("observed_returns",0)}회')
            if report['item_increases']:
                self.notify('실제 재료 수량 증가 관찰: '+', '.join(f'{k} +{v}' for k,v in report['item_increases'].items())+' · 몬도 유래는 미확인')
            else:
                self.notify(f'몬도 보상 획득 미확인 · 비교한 재료 {report["compared_items"]}종 · 꿀 변화 {report["honey_change"]:+,.0f} (꿀 변화만으로 성공 판정하지 않음)')
        except Exception as exc:
            report['outcome'] = 'interrupted_or_error'
            report['error'] = str(exc)
            raise
        finally:
            report['finished_at'] = time.time()
            DATA.mkdir(parents=True,exist_ok=True)
            write_text(DATA/'mondo_loot_result.json',json.dumps(report,ensure_ascii=False,indent=2))

    def nearby_tokens(self, state, field):
        now = time.monotonic()
        if now-self.token_scan_at < .25:
            return self.token_scan_cache
        root = self.reader.child(self.reader.ws, 'Collectibles')
        candidates = []
        for obj in self.reader.tree.children(root)[:500]:
            if self.reader.tree.class_name(obj) not in PARTS:
                continue
            try:
                pos = self.reader.part(obj)['position']
                if contains(field, pos, margin=self.walker.margin) and flat_distance(pos, state['position']) <= self.walker.token_radius:
                    token={'id': obj, 'position': pos}
                    if hasattr(self,'advanced'):token.update(self.advanced.enrich_token(obj))
                    candidates.append(token)
            except (coord.CoordinateError, ObservationError):
                continue  # Tokens may disappear between reads.
        self.token_scan_at, self.token_scan_cache = now, candidates
        return candidates

    def nearby_flowers(self, field):
        if not hasattr(self.reader,'field_flowers'):return None
        now = time.monotonic()
        key = field['address']
        cached = getattr(self,'flower_scan',None)
        if cached and cached[0]==key and now-cached[1]<.75:return cached[2]
        samples = self.reader.field_flowers(field)
        flowers = FlowerMap(samples) if samples else None
        self.flower_scan = (key,now,flowers)
        if flowers is None and getattr(self,'flower_warning',None)!=key:
            self.notify('꽃 분포를 읽지 못해 일반 도보 순회로 진행합니다.')
            self.flower_warning = key
        return flowers

    def hover_field_monsters(self,state,name):
        self.stop_walking()
        field=state['fields'][name]
        height=self.settings.get('mob_hover_heights',{}).get(name,self.settings.get('mob_hover_height',9))
        hover=MobHover(field,state['position'],time.monotonic(),height)
        validate_target(hover.target)
        self.ensure_writer()
        root,_=self.write_tree.resolve()
        monitor=HoldMonitor(hover.target,time.monotonic())
        initial_health=state['health']
        scan_at=publish_at=0
        held_target=hover.target
        self.survival_mode='mob_hover'
        self.notify(name+': 공중 전투 준비 · '+', '.join(m['name'] for m in field_monsters(state,name)))
        while True:
            self.check()
            now=time.monotonic()
            if now>=scan_at:
                state=self.state()
                if state['dialogue'] or state['shop']:
                    raise FieldRetreat('공중 유지 중 메뉴 열림')
                if state['health']<=state['max_health']*.25 or initial_health-state['health']>=state['max_health']*.2:
                    raise FieldRetreat('공중 유지 중에도 피격 감지 · 안전한 벌집으로 복귀')
                work_settings=self.planner.work_settings or self.settings
                priority_npc=work_settings.get('priority_quest_npc')
                priority=npc_quests(state['quests'],priority_npc,work_settings.get('priority_quest_titles',())) if priority_npc else []
                if priority and all(q.done for q in priority):
                    self.notify('갈색곰 목표 완료 확인 · 공중 유지를 끝내고 보상 수령으로 전환')
                    self.teleport(state['hive']['position'])
                    self.survival_mode='gather'
                    return
                if state.get('capacity',0)>0 and state['pollen']>=state['capacity']*self.settings.get('full_ratio',.95):
                    self.planner.converting=True
                    self.teleport(state['hive']['position'])
                    self.survival_mode='gather'
                    return
                timers=self.reader.field_spawn_timers(field)
                mobs=field_monsters(state,name)
                phase=hover.observe(mobs,now,timers,state.get('dead_monster_ids',()))
                held_target=hover.pose(mobs,timers,now)
                if held_target!=monitor.target:
                    monitor=HoldMonitor(held_target,now)
                    if held_target==hover.landing:self.notify(name+': 몹 출현 유도를 위해 잠깐 낮춤 · 최대 두 번')
                if phase=='land':
                    self.notify(name+': 몹 소멸과 재출현 대기 타이머 확인 · 착지 후 도보 채집 재개')
                    self.teleport(hover.landing)
                    self.walker.bind(name)
                    self.survival_mode='gather'
                    return
                if phase in ('no_damage','timeout'):
                    raise FieldRetreat('공중 유지 중 몹 체력 변화 없음/제한 시간 초과')
                if now-self.last_click>=.5:
                    vw,vh=state['camera']['viewport']
                    self.controls.click((vw*.61,vh*.56),(vw,vh),combat=True,
                                        valid=lambda:not self.reader.visible(self.reader.child(self.reader.sg,'NPC'))
                                        and not self.reader.visible(self.reader.child(self.reader.sg,'Shop')))
                    self.last_click=now
                scan_at=now+.25
                if now>=publish_at:
                    state['mob_hover']={'target':held_target,'landing':hover.landing,'activation_attempts':hover.activation_attempts,
                                        'monsters':[(m['name'],m.get('health')) for m in field_monsters(state,name)],
                                        'spawn_timers':timers}
                    self.publish(state,Decision('mob_hover',name,'공중 위치 유지 · 몹이 사라지면 착지 채집'))
                    if self.planner.quest_balance.slice_finished():
                        self.survival_mode='gather';return
                    write_text(DATA/'mob_hover_latest.json',json.dumps({'observed_at':time.time(),'health':state['health'],
                               'position':state['position'],**state['mob_hover']},ensure_ascii=False,indent=2))
                    publish_at=now+1
            address,position=self.write_tree.resolve()
            if address!=root:
                raise Respawning('공중 유지 중 캐릭터가 바뀌었습니다.')
            monitor.observe(position,now)
            self.check()
            if self.settings.get('physics_move',True):
                self.writer.write_physics_hold(address,held_target)
            else:
                self.writer.write_hold(address,held_target)
            self.wait(.04)

    def corner_kite(self,state,name,respect_priority=True,limit=180,mondo_gather=False):
        self.stop_walking()
        field=state['fields'][name]
        kite=CornerKite(field,10 if mondo_gather else self.settings.get('corner_kite_margin',10),
                        self.settings.get('mondo_gather_clearance',36) if mondo_gather else self.settings.get('corner_kite_trigger',22))
        if not kite.corners:
            raise FieldRetreat('모서리 대기 공간을 확인하지 못했습니다.')
        started=time.monotonic();empty_since=None;publish_at=0;seen_enemy=False
        initial_health=state['health']
        initial_objectives={(q.title,t.kind,t.target) for q in state['quests'] for t in q.tasks if not t.done}
        self.survival_mode='corner_kite'
        self.notify(name+': 모서리 교대 대응 시작 · 접근하는 몹과 반대쪽으로 이동')
        if not contains(field,state['position'],margin=0):
            arrival=kite.destination(state['position'],field_monsters(state,name),time.monotonic()) if mondo_gather else kite.corners[0]
            if arrival is None:raise FieldRetreat('몬도에서 충분히 떨어진 진입 위치 없음')
            self.teleport(arrival);state=self.state()
        if mondo_gather:self.walker.bind(name)
        while time.monotonic()-started<limit:
            self.check();state=self.state();now=time.monotonic()
            if state['dialogue'] or state['shop']:
                return
            objectives={(q.title,t.kind,t.target) for q in state['quests'] for t in q.tasks if not t.done}
            if objectives!=initial_objectives:
                self.survival_mode='gather';self.walker.bind(name)
                self.notify('퀘스트 목표 변경/완료 · 회피 채집 종료 후 새 목표 판단');return
            if mondo_gather:
                if (state['health']<state['max_health']*.65
                        or initial_health-state['health']>=state['max_health']*.2):
                    raise FieldRetreat('몬도 회피 채집 중 피격 · 벌집 후퇴 후 재시도')
            if state['health']<=state['max_health']*self.settings.get('retreat_health_ratio',.25):
                self.planner.recovering=True
                self.teleport(state['hive']['position']);return
            work_settings=self.planner.work_settings or self.settings
            priority_npc=work_settings.get('priority_quest_npc')
            priority=npc_quests(state['quests'],priority_npc,work_settings.get('priority_quest_titles',())) if priority_npc else []
            if respect_priority and priority and all(q.done for q in priority):
                self.notify('갈색곰 목표 완료 · 모서리 이동 종료 후 보상 수령')
                self.teleport(state['hive']['position']);return
            if state.get('capacity',0)>0 and state['pollen']>=state['capacity']*self.settings.get('full_ratio',.95):
                self.planner.converting=True
                self.teleport(state['hive']['position']);return
            if not contains(field,state['position'],margin=-6):
                raise FieldRetreat('모서리 대응 중 꽃밭 이탈')
            mobs=field_monsters(state,name)
            if mondo_gather and (state.get('mondo') or {}).get('alive') and not mobs:
                raise FieldRetreat('살아 있는 몬도의 위치를 확인하지 못해 회피 채집 보류')
            if not mobs:
                if empty_since is None:empty_since=now
                if now-empty_since>=(1.5 if seen_enemy else 3):
                    self.survival_mode='gather';self.walker.bind(name)
                    if getattr(self,'gear_goals',None) and seen_enemy:
                        self.material_loot=(name,now+30)
                    self.notify(name+': 몹 감지 해제 · 도보 채집 재개 (처치 여부는 별도 확인)')
                    return
            else:
                seen_enemy=True
                empty_since=None
                destination=kite.destination(state['position'],mobs,now)
                if destination is not None:
                    self.notify(f'{name}: 모서리 {kite.index+1}로 이동 · 교대 {kite.switches}회')
                    self.teleport(destination);state=self.state()
                    if mondo_gather:self.walker.bind(name)
                elif kite.threatened(state['position'],mobs) and now-kite.last_switch>=kite.minimum_interval:
                    raise FieldRetreat('몹과 충분히 떨어진 모서리가 없음')
                elif mondo_gather:
                    self.mondo_collection_step(state,name,mobs,kite.trigger)
            if now-self.last_click>=self.settings.get('gather_click_interval',.3):
                vw,vh=state['camera']['viewport']
                self.controls.click((vw*.61,vh*.56),(vw,vh),combat=True,
                                    valid=lambda:not self.reader.visible(self.reader.child(self.reader.sg,'NPC'))
                                    and not self.reader.visible(self.reader.child(self.reader.sg,'Shop')))
                self.last_click=now
            if now>=publish_at:
                state['corner_kite']={'corner':kite.index,'switches':kite.switches,'corners':kite.corners,
                                      'enemies':[(m['name'],m.get('health'),m['position']) for m in mobs]}
                self.publish(state,Decision('corner_kite',name,
                    '몬도 회피 채집 · 먼 모서리에서 채집하고 접근하면 위치 변경' if mondo_gather else
                    '모서리 대기 · 몹이 접근하면 반대편 안전한 모서리 이동'))
                publish_at=now+.5
                if self.planner.quest_balance.slice_finished():
                    self.survival_mode='gather';self.walker.bind(name);return
                if self.settings.get('quest_auto_refresh_enabled',True) and self.quest_refresh.due(state,Decision('gather',name),now):
                    self.survival_mode='gather';self.walker.bind(name);return
            self.wait(.1)
        self.survival_mode='gather';self.walker.bind(name)
        self.notify(name+': 모서리 시험 제한 시간 종료 · 상태 재확인')

    def mondo_collection_step(self,state,name,monsters,distance):
        field=state['fields'][name]
        obstacles=self.reader.walking_obstacles(field)
        if obstacles is None:return
        route=guarded_collection_route(field,monsters,distance,WalkingRoutes(field,obstacles))
        tokens=[t for t in self.nearby_tokens(state,field) if route(state['position'],t['position'])]
        try:
            target=self.walker.next_target(field,state['position'],tokens,time.monotonic(),
                                           flowers=self.nearby_flowers(field),route=route)
        except WalkingBlocked:
            self.walker.bind(name);return
        # Geometry/flower scans can take time. Recheck live boss and own
        # position immediately before issuing the short walking pulse.
        position=self.reader.tree.resolve()[1]
        fresh=dict(state,position=position,monsters=self.reader.monsters())
        active=field_monsters(fresh,name)
        if not active:return
        route=guarded_collection_route(field,active,distance,WalkingRoutes(field,obstacles))
        if not route(position,target.position):return
        from bss_input import movement_keys
        self.controls.movement(movement_keys(position,target.position,state['camera']['rotation']))
        try:self.wait(min(.08,max(.02,flat_distance(position,target.position)/70)))
        finally:self.controls.movement(set())

    def gather_click(self,state):
        now=time.monotonic()
        if now-self.last_click<self.settings.get('gather_click_interval',.3):return
        vw,vh=state['camera']['viewport']
        if self.controls.click((vw*.61,vh*.56),(vw,vh),combat=True,
                valid=lambda:not self.reader.visible(self.reader.child(self.reader.sg,'NPC'))
                and not self.reader.visible(self.reader.child(self.reader.sg,'Shop'))):
            self.last_click=time.monotonic()

    def walk_gather(self,state,field,target,route,tokens=(),flowers=None):
        from bss_navigation import walk_segment
        # Full snapshots, collectible scans and flower maps happen with keys up.
        # Only lightweight pose/UI feedback runs while walking keys stay down.
        monsters=state.get('monsters',[]);scanned=time.monotonic()
        candidates=sorted(tokens,key=lambda t:flat_distance(state['position'],t['position']))[:24]
        current=next((t for t in tokens if t['id']==target.token_id),None)
        if current and not any(t['id']==current['id'] for t in candidates):candidates=candidates[:23]+[current]
        refreshed=scanned;chained=0
        def observe():
            nonlocal monsters,scanned,candidates,refreshed
            sample=self.reader.walking_observation()
            if sample['health']>0 and not sample.get('blocked') and time.monotonic()-refreshed>=.25:
                if hasattr(self.reader,'walking_tokens'):candidates=self.reader.walking_tokens(candidates)
                refreshed=time.monotonic()
            if sample['health']>0 and not sample.get('blocked') and self.settings.get('monster_avoidance',True):
                now=time.monotonic()
                if now-scanned>=.2:
                    monsters=self.reader.monsters();scanned=now
            return sample
        def allowed(sample,point):
            if sample['health']<state.get('max_health',100)*self.settings.get('retreat_health_ratio',.25):return False
            if sample['health']<state['health']:return False
            if route is not None and not route(sample['position'],point):return False
            if self.settings.get('monster_avoidance',True):
                active=self.avoidance.relevant(field,sample['position'],monsters)
                if active and path_clearance(sample['position'],point,active)<self.avoidance.distance:return False
            return True
        def target_valid():
            chosen=self.walker.target
            return bool(chosen and (chosen.kind!='token' or any(t['id']==chosen.token_id for t in candidates)))
        def retarget(sample):
            nonlocal chained
            active=self.avoidance.relevant(field,sample['position'],monsters) if self.settings.get('monster_avoidance',True) else []
            safe=self.avoidance.safe_tokens(sample['position'],candidates,active) if active else candidates
            chosen=self.walker.next_target(field,sample['position'],safe,time.monotonic(),flowers=flowers,route=route)
            chained+=1
            return chosen.position
        self.check()
        self.gather_click(state)
        reason=walk_segment(field,target.position,observe=observe,move=self.controls.movement,
                            wait=self.wait,check=self.check,allowed=allowed,
                            on_tick=lambda sample:self.gather_click(sample),duration=1.6,
                            retarget=retarget,target_valid=target_valid)
        self.walk_feedback={'mode':'feedback','result':reason,'segment_limit_seconds':1.6,
                            'chained_targets':chained,'token_selection':self.walker.token_selection,
                            'hive_profile':self.settings.get('token_hive_profile','mixed')}
        if reason in ('dead','respawn'):raise Respawning('도보 이동 중 사망/캐릭터 변경 · 입력 해제')
        if reason=='outside':raise WalkingBlocked('도보 이동 중 꽃밭 이탈 · 입력 해제')

    def gather(self, state, name):
        if state['dialogue'] or state['shop']:
            self.stop_walking()
            raise TransientObservation('대화/상점 화면이 남아 있어 채집을 보류합니다.','ui')
        field = state['fields'][name]
        if name=='Mountain Top Field' and self.settings.get('mondo_gather_enabled') and (state.get('mondo') or {}).get('alive'):
            if state['health']<state.get('max_health',100)*.85:
                self.planner.recovering=True;self.recover(state);return
            try:self.corner_kite(state,name,limit=30,mondo_gather=True)
            except FieldRetreat as exc:self.leave_danger_field(self.state(),name,str(exc))
            return
        center, size = field['position'], field['size']
        validate_target((center[0], center[1]+3, center[2]))
        if self.walker.field_name != name:
            self.stop_walking()
            if not contains(field, state['position'], margin=0):
                if name in self.settings.get('mob_hover_fields',[]):
                    if field_monsters(state,name):
                        try:
                            self.hover_field_monsters(state,name)
                        except FieldRetreat as exc:
                            self.leave_danger_field(self.state(),name,str(exc))
                        return
                self.teleport((center[0], center[1]+3, center[2]))
                state = self.state()
            if not contains(field, state['position'], margin=0):
                raise TransientObservation('꽃밭 도착을 확인하지 못했습니다.','travel')
            self.walker.bind(name)
            self.progress_at = time.monotonic()
        # Clicking is allowed only after a fresh frame confirms no blocking UI.
        if state['dialogue'] or state['shop']:
            self.stop_walking()
            return
        if hasattr(self,'sprinkler'):
            try:self.sprinkler.ensure(state,name)
            except ObservationError as exc:
                if isinstance(exc,TransientObservation):raise
                self.sprinkler.retry[name]=time.monotonic()+120
                self.sprinkler.report={'phase':'unavailable','field':name,'message':'스프링클러 확인 보류 · 퀘스트 채집 계속: '+str(exc)}
                self.open_quests()
        now = time.monotonic()
        progress = (name, state['honey'], state['pollen'], tuple((q.title, tuple(t.text for t in q.tasks)) for q in state['quests']))
        if progress != self.last_progress:
            self.last_progress, self.progress_at = progress, now
        if now-self.progress_at > self.settings['no_progress_seconds']:
            raise TransientObservation('채집량과 퀘스트가 변하지 않습니다. 장비/이동 상태 확인이 필요합니다.','stalled')
        try:
            if name in self.settings.get('corner_kite_fields',[]) and field_monsters(state,name):
                self.corner_kite(state,name)
                return
            if name in self.settings.get('mob_hover_fields',[]) and field_monsters(state,name):
                self.hover_field_monsters(state,name)
                return
            monsters = state.get('monsters', [])
            target = None
            can_step=None
            if hasattr(self.reader,'evasion_geometry'):
                geometry=self.reader.evasion_geometry(field)
                can_step=lambda start,end:supported_escape(field,start,end,geometry)
            if self.settings.get('monster_avoidance', True):
                target = self.avoidance.target(name, field, state['position'], monsters, state['health'], state.get('max_health', 100), now,can_step=can_step)
            if target:
                self.walker.target = None
            else:
                loot=getattr(self,'material_loot',None)
                collecting_drops=bool(loot and loot[0]==name and now<loot[1])
                self.walker.token_radius=150 if collecting_drops else self.settings.get('token_walk_radius',25)
                tokens = self.nearby_tokens(state, field)
                if self.settings.get('monster_avoidance', True):
                    tokens = self.avoidance.safe_tokens(state['position'], tokens, self.avoidance.relevant(field, state['position'], monsters))
                flowers = None if collecting_drops else self.nearby_flowers(field)
                was_relocating = self.walker.flower_destination is not None
                obstacles = self.reader.walking_obstacles(field) if hasattr(self.reader,'walking_obstacles') else None
                route = WalkingRoutes(field,obstacles) if obstacles is not None else None
                if (getattr(self.reader,'supports_continuous_motion',False) is True or
                        getattr(self,'motion_factory',None) is not None):
                    self.continuous_gather(state,name,field,tokens,flowers,obstacles)
                    return
                target = self.walker.next_target(field, state['position'], tokens, now, flowers=flowers, route=route)
                if self.walker.flower_destination is not None and not was_relocating:
                    self.notify(name+': 주변 꽃이 부족해 꽃이 많은 쪽으로 도보 이동 · 경로 근처 토큰 수집')
                if self.settings.get('monster_avoidance', True):
                    active = self.avoidance.relevant(field, state['position'], monsters)
                    if active and path_clearance(state['position'], target.position, active) < self.avoidance.distance:
                        target = self.avoidance.target(name, field, state['position'], active, state['health'], state.get('max_health', 100), now, force=True,can_step=can_step)
                        self.walker.target = None
            mode = 'evade' if target.kind == 'evade' else 'gather'
            if mode != self.survival_mode:
                self.notify('몬스터 회피 우선 · 토큰 추적 보류' if mode == 'evade' else '위험 거리 해제 · 도보 채집 재개')
                self.survival_mode = mode
            from bss_input import movement_keys
            if mode=='evade':
                self.stop_continuous_walk()
                self.evade_walk(state,name,field,target,can_step)
                return
            if hasattr(self.reader,'walking_observation'):
                self.walk_gather(state,field,target,route,tokens,flowers)
                return
            keys = movement_keys(state['position'], target.position, state['camera']['rotation'])
            self.controls.movement(keys)
            try:
                # Bounded walking pulses prevent a held direction from carrying
                # the character past a token while UI/status reads take time.
                distance = flat_distance(state['position'], target.position)
                self.wait(.2 if mode == 'evade' else min(.12, max(.02, distance/70)))
            finally:
                self.controls.movement(set())
        except FieldRetreat as exc:
            current=self.state()
            self.leave_danger_field(current,name,str(exc))
            return
        except Exception:
            self.stop_walking()
            raise
        if mode != 'evade' and now-self.last_click >= self.settings.get('gather_click_interval',.3):
            vw, vh = state['camera']['viewport']
            # Stay away from the left quest panel, top menu, and bottom hotbar.
            point = vw*.61, vh*.56
            self.controls.click(point, (vw, vh), combat=True,
                                valid=lambda: not self.reader.visible(self.reader.child(self.reader.sg, 'NPC'))
                                and not self.reader.visible(self.reader.child(self.reader.sg, 'Shop')))
            self.last_click = now
        self.wait(.04)

    def walk_mondo_loot(self, state, tokens):
        """One arrival teleport; every pickup thereafter uses ordinary walking."""
        self.check()
        if state['dialogue'] or state['shop']:
            return
        field = state['fields']['Mountain Top Field']
        if self.mondo_tracker.started is None:
            self.mondo_walker.bind('Mountain Top Field')
            if not contains(field,state['position'],margin=0):
                x,y,z = field['position']
                self.teleport((x,y+3,z))
                state = self.state()
            self.mondo_tracker.begin(time.monotonic())
        if not contains(field,state['position'],margin=-5):
            self.mondo_tracker.finish('left_field')
            self.notify('몬도 수집 중 꽃밭을 벗어나 퀘스트로 복귀합니다.')
            return
        if not tokens:
            self.wait(.2)
            return
        try:
            target = self.mondo_walker.next_target(field,state['position'],tokens,time.monotonic())
        except WalkingBlocked:
            self.mondo_tracker.finish('walking_blocked')
            self.notify('몬도 보상 도보 경로가 막혀 퀘스트로 복귀합니다. 보상 획득은 미확인입니다.')
            return
        from bss_input import movement_keys
        self.controls.movement(movement_keys(state['position'],target.position,state['camera']['rotation']))
        try:
            self.wait(min(.15,max(.025,flat_distance(state['position'],target.position)/70)))
        finally:
            self.controls.movement(set())

    def fight_mondo(self, state):
        self.check()
        if state['dialogue'] or state['shop']:
            return
        boss=live_mondo(state)
        if boss is None:
            return
        if state['health']<=state['max_health']*self.settings.get('retreat_health_ratio',.25):
            return
        field=state['fields']['Mountain Top Field']
        if self.mondo_fighter.entered and not contains(field,state['position'],margin=-5):
            self.mondo_fighter.skip('left_field')
            self.notify('몬도 사냥 중 꽃밭 이탈 감지 · 반복 이동 없이 이번 개체를 건너뜁니다.')
            return
        target=fight_waypoint(field,state['position'],boss,state.get('monsters',[]),self.settings.get('mondo_attack_distance',22))
        if target is None:
            self.mondo_fighter.skip('no_safe_position')
            self.notify('몬도 주변의 사냥 위치를 찾지 못해 이번 개체를 건너뜁니다.')
            return
        if not self.mondo_fighter.entered:
            if not contains(field,state['position'],margin=0):
                self.teleport(target)
                state=self.state()
                if state['dialogue'] or state['shop'] or live_mondo(state) is None:
                    return
                if state['health']<=state['max_health']*self.settings.get('retreat_health_ratio',.25):
                    return
                boss=live_mondo(state)
                target=fight_waypoint(field,state['position'],boss,state.get('monsters',[]),self.settings.get('mondo_attack_distance',22))
                if target is None:
                    self.mondo_fighter.skip('no_safe_position')
                    return
            self.mondo_fighter.entered=True
        from bss_input import movement_keys
        self.controls.movement(movement_keys(state['position'],target,state['camera']['rotation']))
        try:
            self.wait(.12)
        finally:
            self.controls.movement(set())
        now=time.monotonic()
        if now-self.last_click>=self.settings.get('gather_click_interval',.3):
            vw,vh=state['camera']['viewport']
            self.controls.click((vw*.61,vh*.56),(vw,vh),combat=True,
                                valid=lambda: not self.reader.visible(self.reader.child(self.reader.sg,'NPC'))
                                and not self.reader.visible(self.reader.child(self.reader.sg,'Shop')))
            self.last_click=now

    def publish(self, state, decision):
        DATA.mkdir(parents=True, exist_ok=True)
        if self.settings.get('color_routing_mode')=='adaptive':
            active=decision.kind in ('gather','corner_kite','evade','hover','refresh_quests','gear_inventory')
            self.planner.color_router.observe(state,self.walker.field_name if active else None,time.monotonic())
        if decision.kind in ('gather','corner_kite','refresh_quests','gear_inventory'):
            self.quest_refresh.observe(state,self.walker.field_name,time.monotonic())
        data = serializable(state)
        data['decision'] = asdict(decision)
        data['running'] = True
        data['paused']=False;data['observation_stale']=False
        data['worker_pid']=os.getpid()
        data['game_pid']=self.pid
        data['auto_reconnect_enabled']=bool(self.settings.get('auto_reconnect_enabled'))
        data['auto_recover_enabled']=bool(self.settings.get('auto_recover_enabled'))
        data['honey_reserve']=self.settings.get('honey_reserve',100000)
        data['error_recovery']=getattr(getattr(self,'recovery_budget',None),'last',{})
        data['color_routing']=self.planner.color_router.reports
        data['quest_refresh']=self.quest_refresh.report
        if hasattr(self,'advanced'):
            data['advanced_jobs']=self.advanced.record
            data['advanced_enabled']=bool(self.settings.get('advanced_progression_enabled',True))
            data['token_classification']={'known_assets':len(self.advanced.observer.assets.names),
                                          'calibrated_classes':list(self.advanced.observer.assets.offsets)}
        if hasattr(self,'efficiency'):
            self.efficiency.stock(self.activity.record.get('bosses',{}),self.activity.record.get('inventory'))
            measured_field='Ant Field' if decision.kind=='advanced' and decision.target=='ant' else self.walker.field_name
            self.efficiency.observe(state,decision,measured_field,time.monotonic())
            data.update(self.efficiency.dashboard(state,decision,self.planner.blocked,time.monotonic()))
            data['quest_watchdog']=self.quest_watchdog.report
            data['sprinkler']=self.sprinkler.report
            data['boss_policy']=self.boss_policy_report
            data['last_diagnostic']=self.last_diagnostic
        if self.settings.get('quest_balance_enabled') or selection_spec(self.settings,state.get('account')).get('mode','auto')!='auto':
            balance=self.planner.quest_balance;now=time.monotonic()
            balance.observe(state,decision,self.walker.field_name,now)
            data['quest_balance']=balance.report
            if now-self.quest_balance_saved_at>=30 or balance.phase!=self.quest_balance_saved_phase:
                self.quest_balance_records[self.settings['account']]=balance.record()
                write_text(DATA/'quest_balance.json',json.dumps(self.quest_balance_records,ensure_ascii=False,indent=2))
                self.quest_balance_saved_at=now;self.quest_balance_saved_phase=balance.phase
        if self.wealth_clock:data['wealth_clock']=self.wealth_clock.record
        if self.gear_goals:data['equipment_goals']=self.gear_goals.progress(state)
        data['survival_mode'] = self.survival_mode
        if decision.kind=='gather' and self.walker.field_name==decision.target:
            data['gathering'] = self.walker.flower_info
            motion=getattr(self,'continuous_walk',None)
            data['walking_feedback']=motion.status() if motion is not None else getattr(self,'walk_feedback',{})
            data['walking_feedback']['snapshot_seconds']=getattr(self,'last_snapshot_seconds',None)
            if motion is not None:data['gathering']=data['walking_feedback'].get('flowers')
        data['mondo_loot_phase'] = self.mondo_tracker.phase
        data['mondo_fight_phase'] = self.mondo_fighter.phase
        if hasattr(self,'activity'):
            data['inventory']=self.activity.record.get('inventory')
            data['inventory_error']=self.activity.record.get('inventory_error','')
            data['boss_stats']=self.activity.record.get('bosses',{})
            data['commando']=self.commando.record
            data['boss_tracking_since']=self.activity.record.get('tracking_since')
        data['repeat_quests'] = self.repeat_quests.records
        data['quest_selection']=getattr(self.planner,'quest_selection_report',{'mode':'auto'})
        data['field_cooldowns'] = {name:record['until'] for name,record in self.field_risk_records.get(self.settings['account'],{}).items() if record.get('until',0)>time.time()}
        data['manual_tasks'] = [{'quest': q.title, 'task': t.text} for q in state['quests'] for t in q.tasks if not t.done and t.kind == 'manual']
        write_text(DATA/'status.json', json.dumps(data, ensure_ascii=False, indent=2))
        self.last_published_status = data
        key = decision.kind, decision.target, decision.reason
        if key != self.last_decision:
            self.notify(f'{decision.kind}: {decision.target} · {decision.reason}')
            self.last_decision = key

    def recovery_wait(self,seconds):
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            self.check_stop()
            time.sleep(min(.1,max(0,until-time.monotonic())))
        self.check_stop()

    def save_recovery(self):
        report=dict(self.recovery_budget.last,account=self.settings['account'],updated=time.time())
        write_text(DATA/'error_recovery.json',json.dumps(report,ensure_ascii=False,indent=2))

    def publish_runtime_pause(self,message):
        data=dict(getattr(self,'last_published_status',{}),account=self.settings['account'],
                  running=True,paused=True,observation_stale=True,observed_at=time.time(),
                  worker_pid=os.getpid(),game_pid=self.pid,
                  decision={'kind':'pause','target':'','reason':message},error_recovery=self.recovery_budget.last)
        DATA.mkdir(parents=True,exist_ok=True)
        write_text(DATA/'status.json',json.dumps(data,ensure_ascii=False,indent=2))

    def wait_for_desktop(self,exc):
        category='display' if isinstance(exc,TransientObservation) else 'focus'
        self.controls.release()
        self.recovery_budget.last={'phase':'paused','category':category,'message':str(exc),'total':self.recovery_budget.total}
        self.notify('화면/입력 대기 · 종료하지 않고 대기 · 잠금 해제/화면 복구 후 재확인')
        focus_at=publish_at=0
        while True:
            self.check_stop();now=time.monotonic()
            if now>=publish_at:
                self.publish_runtime_pause('화면/입력 대기 · 복구 후 자동 재개 · F6/ESC/중지 우선')
                self.save_recovery();publish_at=now+2
            ready=getattr(self.controls,'interactive_desktop',lambda:True)()
            if ready:
                # Validate the real session before attempting to focus it.
                self.assert_session()
                if self.reader.tree.name(self.reader.player())!=self.settings['account']:
                    raise Stopped('화면 복구 대기 중 계정이 바뀌었습니다.')
                if category=='display':
                    try:self.reader.camera()
                    except TransientObservation as error:
                        if error.category!='display':raise
                        ready=False
                if ready and getattr(exc,'point',None) is not None and self.controls.foreground():
                    ready=self.controls.mapping_ready(exc.point,exc.viewport)
                if ready and self.controls.foreground():break
                if ready and self.controls.desktop_idle_seconds()>=15 and now>=focus_at:
                    from bss_input import Retryable
                    focus_at=now+10
                    try:self.controls.focus()
                    except Retryable:pass
            self.recovery_wait(.25)
        self.recovery_budget.recovered()
        self.save_recovery();self.notify('화면/계정·브섭 확인 완료 · 새 관측으로 재개')

    def reopen_reader(self):
        fresh=Reader(self.pid)
        try:
            fresh.assert_place()
            if fresh.tree.name(fresh.player())!=self.settings['account']:
                raise Stopped('메모리 재연결 중 계정이 바뀌었습니다.')
            if self.settings.get('private_server_only'):
                actual=fresh.proc.string(fresh.tree.model+fresh.off('DataModel','JobId'))
                if actual!=self.settings.get('private_server_job_id'):
                    raise Stopped('메모리 재연결 중 등록 브섭과 달라졌습니다.')
        except BaseException:
            fresh.close();raise
        old=self.reader;self.reader=fresh;old.close()
        if hasattr(self,'advanced'):
            from bss_advanced_reader import AdvancedReader
            self.advanced.observer=AdvancedReader(fresh);self.advanced.scan_at=0
            fresh.token_enricher=self.advanced.enrich_token
        if self.writer:
            self.writer.__exit__(None,None,None);self.writer=None

    def recover_transient(self,exc,decision):
        self.stop_continuous_walk()
        if hasattr(self,'diagnostics') and not isinstance(exc,Stopped):
            try:self.last_diagnostic=self.diagnostics.capture(exc,self.efficiency.trace) or self.last_diagnostic
            except Exception:pass
        if not self.settings.get('auto_recover_enabled'):return False
        from bss_input import Retryable,DesktopUnavailable
        pausable=(isinstance(exc,DesktopUnavailable) or isinstance(exc,Retryable) and '전면' in str(exc)
                  or isinstance(exc,TransientObservation) and exc.category=='display')
        # Never bypass a transaction's commit journal by replaying its input.
        spending=getattr(decision,'kind','') in ('shop','purchase_goal','gear_purchase','gear_blender')
        if pausable and not spending:
            try:self.wait_for_desktop(exc)
            except coord.MemoryReadError as error:
                if not error.transient:raise
                return self.recover_transient(error,decision)
            except TransientObservation as error:
                return self.recover_transient(error,decision)
            plan=None
        else:
            while True:
                plan=self.recovery_budget.plan(exc,decision,time.monotonic())
                if plan is None:
                    if self.recovery_budget.last.get('phase')=='exhausted':
                        self.save_recovery();self.notify('일시 오류 복구 횟수 초과 · 원인 기록 후 중지합니다.')
                    return False
                self.controls.release()
                self.notify(f'일시 오류 자동 복구 {plan.attempt}/3 · {plan.category} · {exc}')
                self.save_recovery();self.recovery_wait(plan.delay)
                try:
                    if plan.category=='memory':self.reopen_reader()
                    self.assert_session()
                    if self.reader.tree.name(self.reader.player())!=self.settings['account']:
                        raise Stopped('자동 복구 중 계정이 바뀌었습니다.')
                    break
                except coord.MemoryReadError as error:
                    if not error.transient:raise
                    exc=error
        self.walker.reset()
        self.flower_scan=None;self.token_scan_at=-100000;self.token_scan_cache=[]
        self.last_progress=None;self.progress_at=time.monotonic()
        # Only refresh observations; no payment, crafting, quest-accept or
        # attack button is replayed here. The next decision uses fresh UI.
        self.reader.world=None
        if plan and plan.field and plan.category in ('walk','travel','stalled'):
            self.planner.blocked[plan.field]=time.monotonic()+60
            self.notify(plan.field+': 이동/진행 오류로 1분 제외 · 다른 목표 또는 벌집 변환 후 재시도')
        return True

    def prepare_reconnected_hive(self):
        self.assert_session()
        if self.reader.tree.name(self.reader.player())!=self.settings['account']:
            raise Stopped('복귀 계정이 달라 벌집 선택을 중지했습니다.')
        try:
            self.reader.own_hive(self.settings['account']);return
        except ObservationError as exc:
            if '먼저 벌집을 선택' not in str(exc):raise
        for hive in self.reader.vacant_hives():
            self.teleport(hive['position']);self.wait(.5)
            text=self.reader.activation_text()
            if not re.search(r'claim\s+(?:a\s+)?hive|벌집\s*(?:차지|선택|획득)',text,re.I):continue
            self.tap('e')
            for _ in range(12):
                self.wait(.5)
                try:
                    owned=self.reader.own_hive(self.settings['account'])
                    if owned['name']==hive['name'] and owned['bees']>0:
                        self.notify('브섭 복귀 후 내 벌집 배정 확인');return
                except ObservationError:pass
            raise ObservationError('벌집 선택 후 내 계정 배정을 확인하지 못했습니다.')
        raise ObservationError('선택 가능한 빈 벌집/벌집 선택 버튼을 확인하지 못했습니다.')

    def run(self, goto=None, hold=None, mondo=False,reconnected=False,wealth_clock_once=False,refresh_quests_once=False):
        awake=None
        try:
            if self.cancel.is_set() or STOP.exists():
                raise Stopped('시작 전 중지 요청을 확인했습니다.')
            awake=SystemAwake(self.settings.get('prevent_system_sleep',True),self.notify);awake.start()
            try:self.controls.focus()
            except Exception as exc:
                if isinstance(exc,Stopped) or not self.recover_transient(exc,None):raise
            self.controls.server_guard = self.assert_session
            if reconnected or self.settings.get('auto_reconnect_enabled'):
                self.prepare_reconnected_hive()
                from bss_phone import SESSION,identity
                try:selected=json.loads(SESSION.read_text(encoding='utf-8'))
                except (OSError,ValueError):selected={}
                if selected.get('account')==self.settings['account']:
                    current=identity(self.pid)
                    if current['account']!=self.settings['account']:raise Stopped('폰 보기 복귀 계정이 바뀌었습니다.')
                    write_text(SESSION,json.dumps(current,ensure_ascii=False))
            if mondo:
                self.mondo_loot()
                return
            if wealth_clock_once:
                if not self.wealth_clock:
                    from bss_wealth_clock import WealthClock
                    self.wealth_clock=WealthClock(self,DATA)
                self.wealth_clock.collect();return
            if refresh_quests_once:
                before,after=self.refresh_quests()
                write_text(DATA/'quest_refresh_once.json',json.dumps({'before':serializable(before),'after':serializable(after)},ensure_ascii=False,indent=2))
                self.publish(after,Decision('wait',reason='퀘스트 수치 새로 읽기 확인'));return
            if hold is not None:
                self.hold_field(hold)
                return
            if goto is not None:
                self.move_to_field(goto)
                return
            respawn_since = None
            while True:
                decision=None
                try:
                    state = self.state()
                    respawn_since = None
                    # Process a blocking reward before quests, travel or combat,
                    # including late rewards and after restarting the macro.
                    if state.get('ant_reward'):
                        self.stop_walking()
                        decision=Decision('advanced','ant_reward','개미 아뮬렛 비교 · 선택/창 닫힘 확인')
                        self.publish(state,decision)
                        try:self.advanced.ant_reward_step(state)
                        except RewardNeedsAttention as error:raise Stopped(str(error)) from error
                        continue
                    self.refresh_required_field_retries(state)
                    field_name=self.walker.field_name
                    if field_name and field_name not in self.settings.get('mob_hover_fields',[]) and self.field_risk.observe(field_name,state['health'],state.get('max_health',100),time.monotonic()):
                        self.leave_danger_field(state,field_name,'반복 피격/체력 부족')
                        state=self.state()
                    decision = self.planner.choose(state, time.monotonic(), self.settings)
                    known=getattr(getattr(self.planner,'quest_balance',None),'known',{})
                    quest_state,quest_settings,selected=apply_selection(state,self.settings,known)
                    decision=self.quest_watchdog.choose(quest_state,decision,time.monotonic(),self.settings.get('quest_watchdog_seconds',90))
                    if decision.kind in ('gather','wait'):
                        repeat_npc=self.repeat_quests.due(quest_state,time.time(),quest_settings)
                        if repeat_npc:
                            decision=Decision('npc',repeat_npc,'반복 퀘스트 수락 가능 여부 확인')
                    if self.gear_goals and selected['mode']=='auto':
                        decision=self.gear_goals.choose(state,time.monotonic(),decision,self.planner.blocked)
                    previous_fight_phase=self.mondo_fighter.phase
                    previous_fight_retries=getattr(self.mondo_fighter,'retries',0)
                    boss_settings,self.boss_policy_report=self.efficiency.boss_policy(self.settings,time.time())
                    decision=mondo_decision(decision,state,time.monotonic(),boss_settings,self.mondo_fighter,self.mondo_ready)
                    if getattr(self.mondo_fighter,'retries',0)>previous_fight_retries:
                        self.efficiency.finish_encounter(self.mondo_fighter.retry_reason,time.time())
                    old_commando_phase=self.commando.record.get('phase')
                    decision=self.commando.choose(decision,state,boss_settings,time.time(),time.monotonic())
                    if old_commando_phase!=self.commando.record.get('phase') and self.commando.record.get('phase') in ('timeout','low_health'):
                        self.efficiency.finish_encounter(self.commando.record['phase'],time.time())
                    decision=self.manual_gear.choose(decision,state)
                    decision=self.item_actions.choose(decision,state)
                    if decision.kind in ('gather','wait') and time.monotonic()>=self.inventory_scan_at:
                        decision=Decision('inventory_status',reason='폰 리모콘 아이템 수량 확인')
                    if self.wealth_clock:
                        decision=self.wealth_clock.choose(state,decision,time.time())
                    if self.settings.get('quest_auto_refresh_enabled',True) and self.quest_refresh.due(quest_state,decision,time.monotonic()):
                        decision=Decision('refresh_quests',self.quest_refresh.field,'꽃가루는 증가하고 목표 표시는 고정 · 퀘스트 수치 새로 읽기')
                    if hasattr(self,'advanced') and (selected['mode']=='auto' or decision.kind!='wait'):
                        decision=self.advanced.choose(quest_state,decision,time.time())
                    if self.mondo_fighter.phase!=previous_fight_phase and self.mondo_fighter.phase in ('timeout','no_health_progress'):
                        self.efficiency.finish_encounter(self.mondo_fighter.phase,time.time())
                        self.notify('몬도 전투 중 시간 초과/체력 변화 없음 · 이번 개체를 건너뛰고 퀘스트로 복귀합니다.')
                    if decision.kind != 'gather':
                        self.stop_walking()
                    self.publish(state, decision)
                    if decision.kind != 'recover':
                        self.recover_since = None
                    if decision.kind != 'convert':
                        self.convert_since = None
                    if decision.kind == 'open_quests':
                        self.open_quests()
                    elif decision.kind == 'dialogue':
                        self.dialogue()
                    elif state['shop'] and decision.kind != 'shop':
                        self.close_shop()
                    elif decision.kind == 'npc':
                        self.visit_npc(decision.target)
                    elif decision.kind == 'convert':
                        self.convert(state)
                    elif decision.kind == 'recover':
                        self.recover(state)
                    elif decision.kind == 'shop':
                        self.shop(state)
                    elif decision.kind == 'purchase_goal':
                        self.purchase_goal(state)
                    elif decision.kind == 'gear_inventory':
                        self.gear_goals.scan_inventory()
                    elif decision.kind == 'inventory_status':
                        self.refresh_inventory_status()
                    elif decision.kind == 'commando':
                        self.commando_step(state)
                    elif decision.kind == 'advanced':
                        try:self.advanced.step(state,decision.target)
                        except ObservationError as error:
                            if isinstance(error,TransientObservation):raise
                            name=decision.target.split(':',1)[0]
                            if name in self.advanced.record:
                                job=self.advanced.record[name]
                                self.advanced.update(name,phase='uncertain' if job.get('phase')=='submitting' else 'deferred',
                                                     retry_at=time.time()+300,message=str(error)+' · 일반 퀘스트 계속')
                            self.controls.release();self.open_quests();self.notify(str(error))
                    elif decision.kind == 'manual_equipment':
                        self.manual_gear.execute()
                    elif decision.kind == 'item_action':
                        self.item_actions.execute(decision.target)
                    elif decision.kind == 'gear_blender':
                        self.gear_goals.blender()
                    elif decision.kind == 'gear_purchase':
                        self.gear_goals.purchase(decision.target)
                    elif decision.kind == 'close_blender':
                        if self.gear_goals:self.gear_goals.close_blender()
                        else:
                            self.click(self.reader.button('Blender','Box','CloseButton'))
                            self.wait(.25)
                            if self.reader.blender():raise TransientObservation('블렌더 창이 닫히지 않았습니다.','ui_close')
                    elif decision.kind == 'gather':
                        self.gather(state, decision.target)
                    elif decision.kind == 'wealth_clock':
                        self.wealth_clock.collect()
                    elif decision.kind == 'refresh_quests':
                        field=decision.target or self.quest_refresh.field
                        before,after=self.refresh_quests()
                        if self.quest_refresh.field is None:self.quest_refresh.field=field
                        if self.quest_refresh.needs_baseline:self.planner.color_router.previous=None
                        self.planner.color_router.observe(after,field,time.monotonic())
                        retry_field=self.quest_refresh.refreshed(after,time.monotonic())
                        watchdog_block=self.quest_watchdog.refreshed(after,field)
                        write_text(DATA/'quest_refresh.json',json.dumps(self.quest_refresh.report,ensure_ascii=False,indent=2))
                        if retry_field or watchdog_block:
                            self.notify(field+': 새 목록 2회에도 목표 증가 미확인 · 벌집에서 위치/도구 재확인 후 재진입')
                            self.planner.blocked[field]=time.monotonic()+(300 if watchdog_block else 60)
                            if watchdog_block:
                                self.last_diagnostic=self.diagnostics.capture('퀘스트 목표 3회 재확인 실패 · '+field,self.efficiency.trace) or self.last_diagnostic
                                self.notify(field+': 목표 확인 3회 실패 · 5분 제외하고 다른 가능한 퀘스트 진행')
                            self.walker.reset();self.teleport(after['hive']['position'])
                    elif decision.kind == 'mondo_walk':
                        self.walk_mondo_loot(state, self.mondo_tokens)
                    elif decision.kind == 'mondo_fight':
                        self.fight_mondo(state)
                    elif decision.kind == 'wait':
                        self.wait_for_required_field(state)
                    else:
                        self.wait(.5)
                    if self.recovery_budget.last.get('phase')=='recovering':
                        self.recovery_budget.recovered();self.save_recovery()
                        self.notify('일시 오류 후 새 화면 확인 · 작업 재개 확인')
                except Respawning:
                    if hasattr(self,'advanced'):self.advanced.on_death()
                    self.sprinkler.reset()
                    self.efficiency.finish_encounter('died',time.time())
                    if self.commando.active:self.commando.finish('died',time.time(),'사망/부활 · 이번 코만도 시도 종료')
                    self.mondo_fighter.entered=False
                    self.mondo_fighter.damage_at=time.monotonic()
                    self.stop_walking()
                    self.controls.release()
                    if respawn_since is None:
                        respawn_since = time.monotonic()
                        self.notify('사망/부활 대기 · 입력 해제 · 새 캐릭터에서 재개 예정')
                    if time.monotonic()-respawn_since > 90:
                        raise ObservationError('90초 안에 캐릭터가 돌아오지 않아 중지했습니다.')
                    self.wait(1)
                except Exception as exc:
                    if isinstance(exc,Stopped) or not self.recover_transient(exc,decision):raise
        finally:
            self.stop_continuous_walk()
            if hasattr(self,'efficiency'):
                self.efficiency.finish_encounter('interrupted',time.time())
                self.efficiency.save()
            if (error:=sys.exception()) and not isinstance(error,(Stopped,KeyboardInterrupt,SystemExit)) and hasattr(self,'diagnostics'):
                try:self.last_diagnostic=self.diagnostics.capture(error,self.efficiency.trace) or self.last_diagnostic
                except Exception:pass
            if awake:awake.close()
            self.controls.release()
            self.reader.close()
            if self.writer:
                self.writer.__exit__(None, None, None)
            DATA.mkdir(parents=True, exist_ok=True)
            stopped = dict(getattr(self,'last_published_status',{}),running=False,observed_at=time.time())
            if hasattr(self,'recovery_budget'):stopped['error_recovery']=self.recovery_budget.last
            if hasattr(self,'last_diagnostic'):stopped['last_diagnostic']=self.last_diagnostic
            if sys_exception := sys.exception():stopped['stop_reason']=str(sys_exception)
            from bss_connection import connection_event
            settings=getattr(self,'settings',{})
            connection_event(DATA,settings,'macro_stopped',stopped.get('stop_reason','실행 종료'))
            write_text(DATA/'status.json', json.dumps(stopped, ensure_ascii=False,indent=2))


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--run', action='store_true')
    mode.add_argument('--reconnect',action='store_true')
    mode.add_argument('--inspect', action='store_true')
    mode.add_argument('--stop', action='store_true')
    parser.add_argument('--pid', type=int)
    parser.add_argument('--respect-stop-file',action='store_true')
    mode.add_argument('--goto', metavar='FLOWER_FIELD')
    mode.add_argument('--hold-field', metavar='FLOWER_FIELD')
    mode.add_argument('--mondo-loot', action='store_true')
    mode.add_argument('--wealth-clock-once',action='store_true')
    mode.add_argument('--refresh-quests-once',action='store_true')
    args = parser.parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    if args.stop:
        STOP.touch()
        print('벌떼 매크로 중지 요청')
        return
    if not args.run and not args.reconnect and not args.goto and not args.hold_field and not args.mondo_loot and not args.wealth_clock_once and not args.refresh_quests_once:
        reader = Reader(args.pid or coord.find_pid())
        try:
            state = reader.snapshot()
            decision = Planner(full_ratio=load_settings()['full_ratio']).choose(state, time.monotonic(), load_settings())
            write_text(DATA/'inspection.json', json.dumps(serializable(state), ensure_ascii=False, indent=2))
            print(json.dumps({'account': state['account'], 'honey': state['honey'], 'pollen': state['pollen'],
                              'capacity': state['capacity'], 'hive': state['hive'], 'next': asdict(decision)}, ensure_ascii=False))
        finally:
            reader.close()
        return
    # An OS mutex disappears when the process exits, including crashes.
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, 'Local\\BssProgressionMacro')
    if not handle or ctypes.get_last_error() == 183:
        if handle:
            kernel.CloseHandle(handle)
        raise SystemExit('벌떼 매크로가 이미 실행 중입니다.')
    try:
        if not args.respect_stop_file:
            STOP.unlink(missing_ok=True)
        def notify(message):
            text = time.strftime('%Y-%m-%d %H:%M:%S')+' '+message
            print(text, flush=True)
            with (DATA/'macro.log').open('a', encoding='utf-8') as stream:
                stream.write(text+'\n')
        try:
            settings=load_settings()
            pid=None if args.reconnect else args.pid or coord.find_pid()
            if args.reconnect or args.run:
                from bss_reconnect import run_supervised
                def check_recovery_stop():
                    user=ctypes.WinDLL('user32',use_last_error=True)
                    if STOP.exists() or any(user.GetAsyncKeyState(key)&0x8000 for key in (0x75,0x1B)):
                        raise Stopped('자동 복귀 중 사용자 중지 요청')
                run_supervised(pid,settings,DATA,notify,Runner,check_recovery_stop,stop_type=Stopped,force_reconnect=args.reconnect)
            else:
                Runner(pid,settings,notify).run(goto=args.goto, hold=args.hold_field, mondo=args.mondo_loot,wealth_clock_once=args.wealth_clock_once,refresh_quests_once=args.refresh_quests_once)
        except Stopped as exc:
            notify(str(exc))
        except Exception as exc:
            notify('중지 · '+str(exc))
            raise
    finally:
        kernel.CloseHandle(handle)


if __name__ == '__main__':
    from bss_install_lock import InstallationLock
    with InstallationLock(HERE):main()
