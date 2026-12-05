"""Combat geometry recovered from ARC, plus dungeon-only recovery policy.

No Roblox process access or input occurs in this module.
"""
from dataclasses import dataclass
from enum import Enum
import math
import threading

IDENTITY = (1., 0., 0., 0., 1., 0., 0., 0., 1.)
POSITION_MODES = ("Above", "Behind", "Below")


def dungeon_run_result(*, highest_floor, final_empty, start_gems, end_gems,
                       elapsed, died=False, target_seconds=480):
    """UI disappearance alone is not completion; require final-floor reward."""
    reward_known=(type(start_gems) in (int,float) and type(end_gems) in (int,float)
                  and math.isfinite(start_gems) and math.isfinite(end_gems))
    gem_gain=end_gems-start_gems if reward_known else None
    cleared=highest_floor==5 and final_empty and gem_gain is not None and gem_gain>0
    return dict(outcome='verified_clear' if cleared else 'died' if died else 'unconfirmed',
                highest_floor=highest_floor, final_empty=bool(final_empty), gem_gain=gem_gain,
                elapsed_seconds=round(elapsed,1), target_seconds=target_seconds,
                within_target=elapsed<=target_seconds if cleared else None)


def upright_rotation(rotation):
    rotation = rotation_matrix(rotation)
    bx, bz = rotation[2], rotation[8]
    length = math.hypot(bx, bz)
    if length < 1e-6:
        bx, bz = -rotation[6], rotation[0]
        length = math.hypot(bx, bz)
    bx, bz = bx/length, bz/length
    return (bz, 0., bx, 0., 1., 0., -bx, 0., bz)


def sea_combat_pose(pose, water_height, clearance=12.):
    if not math.isfinite(water_height) or not 1 <= clearance <= 50:
        raise ValueError('해수면 높이를 확인할 수 없습니다.')
    x, y, z = position(pose.position)
    return Pose((x, max(y, water_height+clearance), z), upright_rotation(pose.rotation))


class SeaHoldLost(RuntimeError):
    pass


class SeaCombatSafety:
    def __init__(self, water_height, timeout=2.):
        self.minimum = water_height+5.
        self.timeout = timeout
        self.unsafe_since = None

    def can_attack(self, actual, now):
        if position(actual)[1] >= self.minimum:
            self.unsafe_since = None
            return True
        if self.unsafe_since is None:
            self.unsafe_since = now
        elif now-self.unsafe_since >= self.timeout:
            raise SeaHoldLost('해수면 위 고도를 2초 안에 복구하지 못했습니다.')
        return False


def rotation_matrix(values):
    values = tuple(values)
    if len(values) != 9 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
        raise ValueError("회전 행렬을 읽지 못했습니다.")
    rows = [values[i:i + 3] for i in (0, 3, 6)]
    if any(abs(sum(v * v for v in row) - 1) > .02 for row in rows):
        raise ValueError("회전 행렬의 축 길이가 잘못되었습니다.")
    if any(abs(sum(rows[i][k] * rows[j][k] for k in range(3))) > .02
           for i, j in ((0, 1), (0, 2), (1, 2))):
        raise ValueError("회전 행렬의 축이 직교하지 않습니다.")
    determinant = (values[0] * (values[4] * values[8] - values[5] * values[7])
                   - values[1] * (values[3] * values[8] - values[5] * values[6])
                   + values[2] * (values[3] * values[7] - values[4] * values[6]))
    if abs(determinant - 1) > .03:
        raise ValueError("회전 행렬의 방향을 검증하지 못했습니다.")
    return values


def position(values):
    values = tuple(values)
    if len(values) != 3 or not all(type(v) in (int, float) and math.isfinite(v) and abs(v) <= 1e6
                                  for v in values):
        raise ValueError("유효하지 않은 위치입니다.")
    return values


@dataclass(frozen=True)
class Pose:
    position: tuple
    rotation: tuple


def combat_pose(target, rotation=IDENTITY, *, mode="Above", distance=7., ghost_ship=False):
    """ARC prototype 59; Ghost Ship's world-Y offset follows prototype 444."""
    target, rotation = position(target), rotation_matrix(rotation)
    if mode not in POSITION_MODES or not math.isfinite(distance) or not 1 <= distance <= 20:
        raise ValueError("전투 위치는 Above/Behind/Below, 거리는 1~20이어야 합니다.")
    if ghost_ship:
        mode = "Above"
        offset = (0., 10., 0.)
    else:
        axis, sign = (2, 1) if mode == "Behind" else (1, 1 if mode == "Above" else -1)
        offset = tuple(rotation[i * 3 + axis] * sign * distance for i in range(3))
    point = position(tuple(target[i] + offset[i] for i in range(3)))
    if mode == "Behind":
        facing = rotation
    else:
        # R_target * R_x(-90 degrees above, +90 degrees below).
        sine = -1 if mode == "Above" else 1
        facing = tuple(value for i in range(3) for value in
                       (rotation[i * 3], rotation[i * 3 + 2] * sine, -rotation[i * 3 + 1] * sine))
    return Pose(point, rotation_matrix(facing))


class CombatPoseLock:
    """Hold a world-space pose until the target moves beyond the drift limit.

    Enemy turning, tilting and small animation jitter do not move the anchor.
    Reacquisition uses world up so a ragdolled enemy cannot tilt an Above/Below
    offset sideways. A new target/mode/distance always starts a fresh lock.
    """
    def __init__(self, max_drift=2.):
        if not math.isfinite(max_drift) or max_drift <= 0:
            raise ValueError("전투 좌표 고정 허용 거리가 잘못되었습니다.")
        self.max_drift = max_drift
        self.reset()

    def reset(self):
        self.key = self.origin = self.pose = None

    def resolve(self, identity, target, rotation, *, mode="Above", distance=7., ghost_ship=False):
        target, rotation = position(target), rotation_matrix(rotation)
        key = identity, mode, distance, ghost_ship
        if key == self.key and self.pose is not None and math.dist(target, self.origin) <= self.max_drift:
            return self.pose
        upright = upright_rotation(rotation)
        pose = combat_pose(target, upright, mode=mode, distance=distance, ghost_ship=ghost_ship)
        self.key, self.origin, self.pose = key, target, pose
        return pose


class RecoveryAction(str, Enum):
    ATTACK = "attack"
    RETREAT = "retreat"
    RECOVER = "recover"
    REACQUIRE = "reacquire"
    RESPAWN = "respawn"


class DungeonSessionChanged(RuntimeError):
    pass


class DungeonRetreatBlocked(RuntimeError):
    pass


@dataclass(frozen=True)
class RecoveryDecision:
    action: RecoveryAction
    destination: tuple | None = None


class DungeonRecovery:
    """One dungeon run, with a spawn captured before any combat movement.

    Construct only after the caller has verified dungeon entry and its safe
    spawn. A new instance/run requires a new controller; stale spawn coordinates
    must never be reused across runs. No leveling/world-boss path constructs it.
    """
    def __init__(self, instance, spawn, *, retreat_at=.20, return_at=.85, quiet_seconds=3.):
        if (not instance or not all(math.isfinite(v) for v in (retreat_at, return_at, quiet_seconds))
                or not 0 < retreat_at < return_at <= 1 or quiet_seconds < 0):
            raise ValueError("던전 회복 설정이 잘못되었습니다.")
        self.instance, self.spawn = instance, position(spawn)
        self.retreat_at, self.return_at, self.quiet_seconds = retreat_at, return_at, quiet_seconds
        self.recovering = False
        self.last_ratio = None
        self.quiet_since = None
        # Per run, not per enemy: target changes must not reset the R interval.
        # First use is immediate once there is an attackable target. Recovery
        # pauses use; resuming sends at most one R, never a backlog of presses.
        self.next_r_at = 0.
        self._lock = threading.RLock()
        self.retreat_started = None
        self.spawn_seen = False
        self.outside_since = None
        self.last_max = None
        self.trigger_health = None
        self.trigger_max_health = None
        self.resume_reason = None

    def set_refuge(self,instance,spawn,*,allow_recovering=False,now=None):
        with self._lock:
            if instance!=self.instance:raise DungeonSessionChanged('다른 던전의 회복 좌표를 사용하지 않습니다.')
            if self.recovering and not allow_recovering:raise DungeonSessionChanged('회복 중에는 목표 안전지대를 바꾸지 않습니다.')
            if self.recovering:
                if now is None or not math.isfinite(now):raise ValueError('회복 위치 갱신 시각이 필요합니다.')
                self.retreat_started=now;self.quiet_since=None;self.spawn_seen=False
                self.outside_since=None
            self.spawn=position(spawn)

    def observe_health(self, *, health, max_health, now):
        """Fast writer may request a genuine low-HP retreat, never a respawn."""
        if not all(math.isfinite(v) for v in (health, max_health, now)) or max_health <= 0:
            raise ValueError("던전 체력 정보를 검증하지 못했습니다.")
        with self._lock:
            if health/max_health <= self.retreat_at and not self.recovering:
                self.recovering = True
                self.quiet_since = None
                self.retreat_started = now
                self.spawn_seen = False
                self.outside_since = None
                self.trigger_health, self.trigger_max_health = health, max_health
                self.resume_reason = None
            return self.recovering

    def character_ready(self, *, health, max_health, now):
        """An alive character/root replacement must not manufacture low HP."""
        with self._lock:
            if self.observe_health(health=health, max_health=max_health, now=now):
                if health/max_health >= self.return_at:
                    self._resume("캐릭터 재연결 후 체력 회복 확인")
            return self.recovering

    def movement_target(self, point, rotation=None):
        with self._lock:
            return (self.spawn, None) if self.recovering else (point, rotation)

    def _resume(self, reason):
        self.recovering = False
        self.quiet_since = None
        self.retreat_started = None
        self.spawn_seen = False
        self.outside_since = None
        self.resume_reason = reason
        return RecoveryDecision(RecoveryAction.REACQUIRE)

    def r_due(self, now):
        return not self.recovering and now >= self.next_r_at

    def resume_after_emergency_heal(self, *, health, max_health, now):
        if not all(math.isfinite(v) for v in (health,max_health,now)) or max_health <= 0:
            raise ValueError('응급 회복 후 체력을 확인하지 못했습니다.')
        with self._lock:
            if self.recovering and health/max_health >= self.return_at:
                self._resume('응급 스킬 시도 후 실제 체력 회복 확인 · 전투 재개')
                return True
            return False

    def r_sent(self, now):
        self.next_r_at = now + 60.

    @classmethod
    def at_entry_spawn(cls, state):
        """Admission hook for the future dungeon entry/scene adapter.

        An adapter must positively identify the entry safe zone, private
        instance, and run identity. A character merely standing still is not
        sufficient evidence to register a safe point.
        """
        if state.get("dungeon_at_spawn") is not True or not state.get("dungeon_instance"):
            raise DungeonSessionChanged("던전 입장 안전지대와 실행 식별자를 먼저 확인해야 합니다.")
        return cls(state["dungeon_instance"], state["position"])

    def update(self, *, instance, own_position, health, max_health, now):
        with self._lock:
            return self._update(instance=instance, own_position=own_position, health=health,
                                max_health=max_health, now=now)

    def _update(self, *, instance, own_position, health, max_health, now):
        if instance != self.instance:
            raise DungeonSessionChanged("던전 인스턴스가 바뀌어 이전 안전 좌표를 폐기합니다.")
        if not all(math.isfinite(v) for v in (health, max_health, now)) or max_health <= 0:
            raise ValueError("던전 체력 정보를 검증하지 못했습니다.")
        if health <= 0:
            self.observe_health(health=health, max_health=max_health, now=now)
            self.last_ratio = self.quiet_since = None
            return RecoveryDecision(RecoveryAction.RESPAWN)
        ratio = min(1., health / max_health)
        if not self.recovering and ratio > self.retreat_at:
            self.last_ratio, self.last_max = ratio, max_health
            return RecoveryDecision(RecoveryAction.ATTACK)
        first = not self.recovering
        self.observe_health(health=health, max_health=max_health, now=now)
        arrived = math.dist(position(own_position), self.spawn) <= 8
        if self.retreat_started is None:
            self.retreat_started = now
        # The server can return a character from the external portal to its
        # dungeon. Once healed, do not force it outside again just to finish a
        # quiet timer. Bound unsuccessful low-HP escape attempts as well.
        # A brief correction after successful arrival is not five continuous
        # seconds of failed escape. The runner bounds total recovery time.
        if arrived:
            self.outside_since = None
        elif self.outside_since is None:
            self.outside_since = now
        timed_out = self.outside_since is not None and now-self.outside_since >= 5
        if not arrived and ratio >= self.return_at and (self.spawn_seen or timed_out):
            return self._resume("체력 회복 확인 · 후퇴 반복 없이 현재 층에서 재개")
        if not arrived and timed_out:
            raise DungeonRetreatBlocked("회복 위치를 5초 동안 유지하지 못해 왕복 이동을 중지합니다.")
        self.spawn_seen = self.spawn_seen or arrived
        damaged = self.last_ratio is not None and self.last_max == max_health and ratio < self.last_ratio - .001
        self.last_ratio, self.last_max = ratio, max_health
        if first or not arrived or damaged:
            self.quiet_since = None
        elif self.quiet_since is None:
            self.quiet_since = now
        if (arrived and ratio >= self.return_at and self.quiet_since is not None
                and now - self.quiet_since >= self.quiet_seconds):
            return self._resume("안전지대에서 회복 완료")
        return RecoveryDecision(RecoveryAction.RETREAT if first or not arrived else RecoveryAction.RECOVER,
                                self.spawn)


class DungeonSustain(DungeonRecovery):
    """Stay at combat targets at low HP; recovery comes from combat abilities."""
    def observe_health(self, *, health, max_health, now):
        if not all(math.isfinite(v) for v in (health,max_health,now)) or max_health<=0:
            raise ValueError('던전 체력 정보를 검증하지 못했습니다.')
        with self._lock:
            if self.recovering:
                self._resume('지속 전투 · 포탈 후퇴 없음')
            self.last_ratio,self.last_max=health/max_health,max_health
            return False

    def movement_target(self, point, rotation=None):
        # The fast anchor uses this too, independently of the combat loop.
        return point,rotation

    def update(self, *, instance, own_position, health, max_health, now):
        if instance!=self.instance:
            raise DungeonSessionChanged('던전 인스턴스가 바뀌어 이전 전투 상태를 폐기합니다.')
        self.observe_health(health=health,max_health=max_health,now=now)
        return RecoveryDecision(RecoveryAction.RESPAWN if health<=0 else RecoveryAction.ATTACK)


@dataclass(frozen=True)
class PackDecision:
    phase: str
    enemy: object | None = None
    gathered: int = 0


class DungeonPack:
    """Tag several living mobs, wait for convergence, then cleave the pack.

    Inputs are fresh Enemy snapshots. A mouse press alone never counts as a
    successful tag: health must decrease after tag_sent(). Ranged enemies may
    refuse to converge, so gathering has a bounded timeout.
    """
    def __init__(self, *, batch_size=5, tag_timeout=2., gather_seconds=5., radius=18., focus_weakest=False):
        if not 2 <= batch_size <= 12 or min(tag_timeout, gather_seconds, radius) <= 0:
            raise ValueError("던전 몰이 설정이 잘못되었습니다.")
        self.focus_weakest=focus_weakest
        self.batch_size, self.tag_timeout = batch_size, tag_timeout
        self.gather_seconds, self.radius = gather_seconds, radius
        self.reset()

    @staticmethod
    def key(enemy):
        return enemy.address, enemy.name

    def reset(self):
        self.batch = []
        self.tagged = set()
        self.attempts = {}
        self.pending = None
        self.phase = "tag"
        self.gather_started = None

    def tag_sent(self, enemy, now):
        key = self.key(enemy)
        if self.pending is None:
            self.pending = key, enemy.health, now
            self.attempts[key] = self.attempts.get(key, 0) + 1

    def choose(self, enemies, *, center, now):
        live = {self.key(e): e for e in enemies if e.health > 0}
        if not live:
            self.reset()
            return PackDecision("wait")
        # A boss needs no tag/gather pass. Dense packs are already gathered;
        # do not hold skills while waiting to tag each member one by one.
        def neighbors(enemy):
            return sum(math.dist(enemy.position,other.position)<=self.radius for other in live.values())
        dense=max(live.values(),key=lambda enemy:(neighbors(enemy),-enemy.health))
        if len(live)==1 or neighbors(dense)>=3:
            self.pending=None
            return PackDecision("cleave",dense,neighbors(dense))
        # Ranged enemies keep shooting while melee mobs chase the player.
        if self.focus_weakest:
            self.pending=None
            weakest=min(live.values(),key=lambda enemy:(enemy.health,math.dist(enemy.position,center)))
            return PackDecision("cleave",weakest,neighbors(weakest))
        ranged=[enemy for enemy in live.values() if any(word in enemy.name.casefold() for word in ('gunner','sniper','rifle'))]
        if ranged:
            self.pending=None
            target=min(ranged,key=lambda enemy:(enemy.health,math.dist(enemy.position,center)))
            return PackDecision("cleave",target,neighbors(target))
        if self.pending:
            key, hp, sent = self.pending
            enemy = live.get(key)
            if enemy is None or enemy.health < hp:
                if enemy is not None:
                    self.tagged.add(key)
                self.pending = None
            elif now - sent < self.tag_timeout:
                return PackDecision("confirm", enemy)
            else:
                self.pending = None
        self.batch = [key for key in self.batch if key in live]
        self.tagged.intersection_update(live)
        if not self.batch:
            self.reset()
            self.batch = [self.key(e) for e in sorted(live.values(),
                          key=lambda e: math.dist(e.position, center))[:self.batch_size]]
        if self.phase == "tag":
            candidates = [live[k] for k in self.batch if k not in self.tagged and self.attempts.get(k, 0) < 2]
            if candidates:
                return PackDecision("tag", candidates[0])
            if not self.tagged:
                raise RuntimeError("던전 평타 명중을 확인하지 못했습니다. 위치·공격 범위를 확인하세요.")
            self.phase, self.gather_started = "gather", now
        active = [live[k] for k in self.batch if k in self.tagged]
        if not active:
            self.reset()
            return PackDecision("wait")
        if self.phase == "gather":
            near = sum(math.dist(e.position, center) <= self.radius for e in active)
            if near < len(active) and now - self.gather_started < self.gather_seconds:
                return PackDecision("gather", gathered=near)
            self.phase = "cleave"
        # Aim at the densest surviving cluster, recalculated after knockback.
        def neighbors(enemy):
            return sum(math.dist(enemy.position, e.position) <= self.radius for e in active)
        target = max(active, key=neighbors)
        return PackDecision("cleave", target, neighbors(target))


class ErebusCycle:
    """50% dragon -> sword heal -> 85% sword -> dragon; retreat is separate."""
    def __init__(self):
        self.stage = "erebus"
        self.sword_since = None
        self.heal_skill_at = None
        self.dragon_grace_until = 0.
        self.last_hp = self.last_max = self.last_seen = None
        self.burst_until = 0.

    def update(self, *, transformed, sword_equipped, health, maximum, now, recovering=False, allow_low_health=False):
        if maximum <= 0 or not all(math.isfinite(v) for v in (health, maximum, now)):
            raise ValueError("Erebus 체력 상태를 검증하지 못했습니다.")
        ratio = health/maximum
        if (self.last_max == maximum and self.last_hp is not None and
                now-self.last_seen <= 3 and self.last_hp-health >= maximum*.10):
            self.burst_until = now + 2
        self.last_hp, self.last_max, self.last_seen = health, maximum, now
        if recovering or ratio <= .20 and not allow_low_health:
            return self.stage  # The independent recovery controller wins.
        if (self.stage == "erebus" and transformed and ratio <= .50 and
                now >= self.dragon_grace_until):
            self.stage = "sword"
            self.sword_since = self.heal_skill_at = None
        if self.stage == "sword" and not transformed and sword_equipped:
            if self.sword_since is None:
                self.sword_since = now
            if (ratio >= .85 and self.heal_skill_at is not None and
                    now-self.heal_skill_at >= 1 and now-self.sword_since >= 3):
                self.stage = "erebus"
                self.dragon_grace_until = now+3
                self.sword_since = self.heal_skill_at = None
        return self.stage

    def heal_skill_sent(self, now):
        if self.stage == "sword":
            self.heal_skill_at = now

    def needs_c(self, *, transformed, health, maximum, now):
        return (self.stage == "erebus" and transformed and health/maximum > .20 and
                (health/maximum <= .65 or now < self.burst_until))
