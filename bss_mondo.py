"""Bounded experimental pickup and conservative reward evidence."""
import math
import re
import time

from bss_gathering import contains, flat_distance


class MondoLootTracker:
    """Pure lifecycle; disappearance alone never means a kill or a reward."""
    def __init__(self):
        self.boss_id = None
        self.last_alive = None
        self.baseline = set()
        self.pending_until = 0
        self.started = None
        self.empty_since = None
        self.handled = set()
        self.phase = 'watching'
        self.was_alive = False

    def observe(self, boss, tokens, now):
        ids = {t['id'] for t in tokens}
        if boss and boss.get('alive'):
            if not self.was_alive:
                self.handled.discard(boss['id'])
            self.was_alive = True
            self.boss_id = boss['id']
            self.last_alive = now
            self.baseline = ids
            self.finish('boss_alive')
            return False
        self.was_alive = False
        death = bool(boss and not boss.get('alive') and boss['id'] == self.boss_id)
        fresh_drop = len(ids-self.baseline) >= 5
        if (self.boss_id is not None and self.boss_id not in self.handled
                and self.last_alive is not None and now-self.last_alive <= 10
                and (death or fresh_drop)):
            self.handled.add(self.boss_id)
            self.pending_until = now+60
            self.phase = 'drops_detected'
        if self.started is not None:
            if not tokens:
                if self.empty_since is None:
                    self.empty_since = now
            else:
                self.empty_since = None
            if now-self.started >= 40 or (self.empty_since is not None and now-self.empty_since >= 3):
                self.finish('finished')
        if self.started is None and self.pending_until and now > self.pending_until:
            self.finish('expired')
        return bool(tokens and self.pending_until > now or self.started is not None)

    def begin(self, now):
        if self.started is None:
            self.started = now
            self.phase = 'walking_loot'

    def finish(self, phase):
        self.pending_until = 0
        self.started = self.empty_since = None
        self.phase = phase


class BurstAborted(RuntimeError):
    pass


def inventory_rows(rows):
    """Parse explicit item/count labels; never infer zero from a missing row."""
    result, ambiguous = {}, set()
    generic = {'frame','item','slot','row','button','imagebutton','textbutton'}
    for row in rows:
        name = row.get('item', '').strip()
        if not name or name.casefold() in generic:
            continue
        quantity = re.sub(r'<[^>]*>', '', row.get('count','')).strip()
        match = re.fullmatch(r'[x×]?\s*((?:\d{1,3}(?:,\d{3})+)|\d+)(?:\s*/\s*((?:\d{1,3}(?:,\d{3})+)|\d+))?', quantity, re.I)
        if not match:
            continue
        value = int(match[1].replace(',',''))
        if match[2] and (int(match[2].replace(',',''))<=0 or value>int(match[2].replace(',',''))):continue
        if name in result and result[name] != value:
            ambiguous.add(name)
        result[name] = value
    return {k:v for k,v in result.items() if k not in ambiguous}


def evidence(before_items, after_items, before_honey, after_honey):
    known = sorted(set(before_items or {}) & set(after_items or {}))
    increases = {k:after_items[k]-before_items[k] for k in known if after_items[k] > before_items[k]}
    return {'item_increases': increases, 'compared_items': len(known),
            'honey_change': after_honey-before_honey,
            'result': 'item_increase_observed' if increases else 'no_item_increase_observed' if known else 'inventory_unverified',
            'mondo_attribution': 'unverified'}


def burst_pickup(field, read_tokens, refresh_token, read_root, write_root, guard,
                 report, clock=time.monotonic, sleep=time.sleep):
    """At most five seconds/400 own-root writes; callbacks are testable offline.

    A vanished token and a locally reached position are diagnostics, not reward
    evidence. Server corrections are counted but never treated as acceptance.
    """
    started = clock()
    deadline = started+5
    guard()
    bound_root, origin = read_root()
    attempts, targets = {}, set()
    tokens = read_tokens()
    report.update(writes=0, attempted_tokens=0, observed_returns=0, elapsed=0,
                  candidate_tokens=len(tokens), phase='burst', origin=origin,bound_root=bound_root)
    if not tokens:
        report['phase'] = 'no_tokens'
        return
    scan_at, selected_until = started+.12, started
    current, last_target, far_episode = None, None, False
    try:
        while clock() < deadline and report['writes'] < 400:
            guard()
            now = clock()
            address, actual = read_root()
            if address != bound_root:
                raise BurstAborted('캐릭터가 바뀌어 수집을 중지했습니다.')
            if last_target:
                far = flat_distance(actual,last_target) > 50
                if far and not far_episode:
                    report['observed_returns'] += 1
                far_episode = far
            if now >= scan_at:
                tokens = read_tokens()
                scan_at = clock()+.12
            if current is None or now >= selected_until:
                available = [t for t in tokens if attempts.get(t['id'],0) < 2 and contains(field,t['position'],margin=0,height=10)]
                if not available:
                    if not tokens:
                        break
                    sleep(min(.02,max(0,deadline-clock())))
                    continue
                current = min(available,key=lambda t:(attempts.get(t['id'],0),flat_distance(actual,t['position']),t['id']))
                attempts[current['id']] = attempts.get(current['id'],0)+1
                selected_until = now+.1
            live = refresh_token(current['id'])
            if not live or not contains(field,live['position'],margin=0,height=10):
                current = None
                continue
            pos = live['position']
            target = (pos[0],field['position'][1]+3,pos[2])
            if not all(math.isfinite(v) for v in target):
                raise BurstAborted('드롭 위치를 검증하지 못했습니다.')
            # Reads/callbacks can consume the budget. Recheck both cancellation
            # and time immediately before every write.
            guard()
            if clock() >= deadline:
                break
            if read_root()[0] != bound_root:
                raise BurstAborted('캐릭터가 바뀌어 수집을 중지했습니다.')
            write_root(bound_root,target)
            report['writes'] += 1
            targets.add(current['id'])
            report['attempted_tokens'] = len(targets)
            last_target = target
            sleep(min(.01,max(0,deadline-clock())))
        report['phase'] = 'burst_finished'
    finally:
        report['elapsed'] = round(clock()-started,3)
