"""Continuous walking, isolated from slow quest/inventory snapshots.

The worker owns its sensor and keyboard state. A separate watchdog can release
keys even if a sensor blocks. Plans expire; neither thread writes game memory.
"""
from copy import deepcopy
import threading
import time

from bss_flowers import FlowerMap
from bss_gathering import FieldWalker, contains, flat_distance
from bss_input import movement_keys
from bss_navigation import WalkingRoutes
from bss_survival import MonsterAvoidance, path_clearance


class ContinuousWalk:
    def __init__(self, backend_factory, *, lease=4., sensor_timeout=.25):
        self.factory = backend_factory
        self.lease, self.sensor_timeout = lease, sensor_timeout
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.input_lock = threading.Lock()
        self.plan = None
        self.generation = 0
        self.plan_at = 0.
        self.last_tick = time.monotonic()
        self.keys = set()
        self.backend = None
        self.failure = None
        self.report = {'mode': 'continuous', 'reason': 'starting', 'key_changes': 0}
        self.worker = threading.Thread(target=self._run, name='bss-walk', daemon=True)
        self.watchdog = threading.Thread(target=self._watch, name='bss-walk-watch', daemon=True)
        self.worker.start()
        self.watchdog.start()

    def submit(self, plan):
        # Never pass the planner's mutable reader/walker/flower caches to a thread.
        prepared = deepcopy(plan)
        with self.lock:
            self.plan = prepared
            self.generation += 1
            self.plan_at = time.monotonic()

    def status(self):
        with self.lock:
            return dict(self.report, plan_age=round(time.monotonic()-self.plan_at, 3),
                        sensor_age=round(time.monotonic()-self.last_tick, 3))

    def raise_if_failed(self):
        with self.lock:
            failure = self.failure
        if failure is not None:
            raise failure

    def _move(self, keys):
        with self.input_lock:
            if self.stop_event.is_set():
                keys = set()
            if keys != self.keys and self.backend is not None:
                self.keys = set(keys)
                self.backend.move(keys)
                with self.lock:
                    self.report['key_changes'] += 1

    def _fail(self, exc):
        with self.lock:
            if self.failure is None:
                self.failure = exc
            self.report['reason'] = str(exc)
        self.stop_event.set()
        self._move(set())

    def _watch(self):
        while not self.stop_event.wait(.025):
            with self.lock:
                stale = time.monotonic()-self.last_tick > self.sensor_timeout
            if stale and self.keys:
                from bss_reader import TransientObservation
                self._fail(TransientObservation('도보 위치 감시 지연 · 이동키 해제', 'read'))
                return

    def _reason(self, reason):
        self._move(set())
        with self.lock:
            self.report['reason'] = reason

    def _run(self):
        backend = None
        try:
            backend = self.factory()
            with self.input_lock:
                self.backend = backend
            walker, generation, root = None, -1, None
            tokens, monsters, refreshed = [], [], 0.
            last_health = None
            while not self.stop_event.is_set():
                started = time.monotonic()
                with self.lock:
                    plan, current, age = self.plan, self.generation, started-self.plan_at
                if plan is None or age > self.lease:
                    self._reason('waiting_plan' if plan is None else 'plan_expired')
                    self.stop_event.wait(.04)
                    with self.lock:
                        self.last_tick = time.monotonic()
                    continue
                if current != generation:
                    field = plan['field']
                    if walker is None or walker.field_name != plan['name']:
                        walker = FieldWalker(token_radius=plan['token_radius'])
                        walker.bind(plan['name'])
                        root, last_health = None, None
                    walker.token_radius = plan['token_radius']
                    route = WalkingRoutes(field, plan['obstacles']) if plan['obstacles'] is not None else None
                    flowers = FlowerMap(plan['flowers']) if plan['flowers'] else None
                    avoidance = MonsterAvoidance(plan['safe_distance'], plan['evade_trigger'])
                    tokens, monsters = plan['tokens'], plan['monsters']
                    generation, refreshed = current, 0.
                sample = backend.observe()
                now = time.monotonic()
                # A late result must not re-enable keys released by the watchdog.
                if self.stop_event.is_set():
                    break
                if now-started > self.sensor_timeout:
                    from bss_reader import TransientObservation
                    raise TransientObservation('도보 위치 읽기 지연 · 이동키 해제', 'read')
                with self.lock:
                    self.last_tick = now
                    self.report['max_read_seconds'] = round(max(self.report.get('max_read_seconds', 0), now-started), 4)
                reason = None
                if sample['health'] <= 0:
                    reason = 'dead'
                elif sample.get('blocked'):
                    reason = 'ui'
                elif root is not None and sample['root'] != root:
                    reason = 'respawn'
                elif not contains(field, sample['position'], margin=-12):
                    reason = 'outside'
                elif sample['health'] < plan['max_health']*plan['retreat_ratio']:
                    reason = 'low_health'
                elif last_health is not None and sample['health'] < last_health:
                    reason = 'damage'
                if reason:
                    if reason in ('dead','respawn'):
                        from bss_reader import Respawning
                        raise Respawning('도보 중 사망/캐릭터 변경 · 이동키 해제')
                    if reason == 'outside':
                        from bss_gathering import WalkingBlocked
                        raise WalkingBlocked('도보 중 꽃밭 이탈 · 이동키 해제')
                    last_health = sample['health']
                    self._reason(reason)
                    # Require a new planner observation before resuming a hazard.
                    self._wait_new_plan(current)
                    continue
                root, last_health = sample['root'], sample['health']
                if now-refreshed >= .25:
                    tokens = backend.tokens(tokens)
                    monsters = backend.monsters(monsters) if plan['avoid_monsters'] else []
                    refreshed = now
                active = avoidance.relevant(field, sample['position'], monsters) if plan['avoid_monsters'] else []
                if active and min(flat_distance(sample['position'], m['position']) for m in active) < plan['evade_trigger']:
                    self._reason('monster')
                    self._wait_new_plan(current)
                    continue
                target = walker.next_target(field, sample['position'], tokens, now, flowers=flowers, route=route)
                if (not contains(field, target.position, margin=0) or
                        route is not None and not route(sample['position'], target.position) or
                        active and path_clearance(sample['position'], target.position, active) < plan['safe_distance']):
                    self._reason('unsafe_route')
                else:
                    keys = movement_keys(sample['position'], target.position, sample['camera']['rotation'], self.keys)
                    if flat_distance(sample['position'], target.position) <= 1.6:
                        keys = set()
                    # Refreshes/planning also count toward the watchdog deadline.
                    if time.monotonic()-started > self.sensor_timeout:
                        from bss_reader import TransientObservation
                        raise TransientObservation('도보 경로 판단 지연 · 이동키 해제', 'read')
                    self._move(keys)
                    with self.lock:
                        self.report.update(reason='walking', target_kind=target.kind,
                                           target=target.position, field=plan['name'],
                                           flowers=deepcopy(walker.flower_info),
                                           token_selection=deepcopy(walker.token_selection))
                self.stop_event.wait(.04)
        except Exception as exc:
            self._fail(exc)
        finally:
            self._move(set())
            if backend is not None:
                backend.close()

    def _wait_new_plan(self, generation):
        while not self.stop_event.wait(.025):
            with self.lock:
                self.last_tick = time.monotonic()
                if self.generation != generation:
                    return

    def close(self):
        self.stop_event.set()
        self._move(set())
        self.worker.join(timeout=.6)
        self.watchdog.join(timeout=.1)


class GameWalkBackend:
    """Thread-local read-only process handle and keyboard bookkeeping."""
    def __init__(self, pid, settings, cancel, stop_path):
        from bss_reader import Reader
        from bss_input import Controls
        self.reader = Reader(pid)
        try:
            self.reader.sg = self.reader.path(self.reader.player(), 'PlayerGui', 'ScreenGui')
            self.controls = Controls(pid)
            self.settings, self.cancel, self.stop_path = dict(settings), cancel, stop_path
            self.identity_at = 0.
        except Exception:
            self.reader.close()
            raise

    def observe(self):
        if (self.cancel.is_set() or self.stop_path.exists() or
                self.controls.u.GetAsyncKeyState(0x75) & 0x8000 or
                self.controls.u.GetAsyncKeyState(0x1B) & 0x8000):
            self.cancel.set()
            raise RuntimeError('도보 입력 중지 요청')
        self.controls.guard()
        self.reader.assert_place()
        if time.monotonic() >= self.identity_at:
            if self.reader.tree.name(self.reader.player()) != self.settings['account']:
                raise RuntimeError('도보 계정이 바뀌었습니다.')
            if self.settings.get('private_server_only'):
                actual = self.reader.proc.string(self.reader.tree.model+self.reader.off('DataModel', 'JobId'))
                if not self.settings.get('private_server_job_id') or actual != self.settings['private_server_job_id']:
                    raise RuntimeError('도보 서버가 등록된 브섭과 다릅니다.')
            self.identity_at = time.monotonic()+.5
        return self.reader.walking_observation()

    def tokens(self, tokens):
        return self.reader.walking_tokens(tokens)

    def monsters(self, monsters):
        return self.reader.walking_monsters(monsters)

    def move(self, keys):
        self.controls.movement(keys)

    def close(self):
        try:
            self.controls.release()
        finally:
            self.reader.close()
