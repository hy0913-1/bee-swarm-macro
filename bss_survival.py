"""Pure field-local monster avoidance. It never moves game objects."""
import math
from bss_gathering import WalkTarget, contains, flat_distance, local_point


class FieldRetreat(RuntimeError):
    pass


def guarded_collection_route(field,monsters,distance,base_route):
    def allowed(start,end):
        return (contains(field,end,margin=8) and base_route(start,end)
                and path_clearance(start,end,monsters)>=distance
                and all(clearance(end,m,.5)>=distance for m in monsters))
    return allowed


def supported_escape(field,start,end,geometry):
    """Require floor along the whole route; reject walls and unknown ledges."""
    if not contains(field,end,margin=-12):
        return False
    floor=field['position'][1]
    count=max(2,math.ceil(flat_distance(start,end)/1.5))
    for i in range(count+1):
        point=tuple(start[j]+(end[j]-start[j])*i/count for j in range(3))
        supported=contains(field,point,margin=1)
        for box in geometry:
            x,y,z=box['position'];sx,sy,sz=box['size']
            if abs(point[0]-x)<=sx/2-1 and abs(point[2]-z)<=sz/2-1 and abs(y+sy/2-floor)<1.5:
                supported=True
            if (abs(point[0]-x)<sx/2+1 and abs(point[2]-z)<sz/2+1
                    and y-sy/2<floor+5 and y+sy/2>floor+1.5):
                return False
        if not supported:
            return False
    return True


class FieldRisk:
    def __init__(self):
        self.samples={}

    def observe(self,name,health,maximum,now):
        previous=self.samples.get(name)
        if previous is None or now-previous['at']>5:
            previous={'at':now,'health':health,'damage':[]}
        damage=[(t,d) for t,d in previous['damage'] if now-t<=5]
        if health<previous['health']:
            damage.append((now,previous['health']-health))
        self.samples[name]={'at':now,'health':health,'damage':damage}
        return maximum>0 and (health/maximum<=.45 or sum(d for _,d in damage)>=maximum*.2)


def prediction(monster, seconds=.5):
    pos, velocity = monster['position'], monster.get('velocity', (0, 0, 0))
    # Reject absurd extrapolation (teleports/despawns are not velocity).
    vx, vz = velocity[0], velocity[2]
    speed = math.hypot(vx, vz)
    if speed > 60:
        vx, vz = vx*60/speed, vz*60/speed
    return pos[0]+vx*seconds, pos[1], pos[2]+vz*seconds


def clearance(point, monster, seconds=0):
    return flat_distance(point, prediction(monster, seconds))-monster.get('radius', 3)


def path_clearance(start, end, monsters):
    if not monsters:
        return math.inf
    return min(clearance(tuple(start[j]+(end[j]-start[j])*t for j in range(3)), mob, t*.5)
               for t in (.2, .4, .6, .8, 1.) for mob in monsters)


class MonsterAvoidance:
    def __init__(self, distance=12, trigger=25):
        self.distance, self.trigger = distance, trigger
        self.reset()

    def reset(self):
        self.field_name = None
        self.last_direction = None
        self.last_health = None
        self.hurt_until = -1
        self.mode = 'gather'

    def relevant(self, field, position, monsters):
        return [m for m in monsters if m.get('health') != 0
                and abs(m['position'][1]-position[1]) < 14
                and (contains(field, m['position'], margin=-14) or flat_distance(position, m['position']) < 35)]

    def safe_tokens(self, position, tokens, monsters):
        return [t for t in tokens if path_clearance(position, t['position'], monsters) >= self.distance]

    def target(self, name, field, position, monsters, health, maximum, now, force=False, can_step=None):
        if self.field_name != name:
            self.reset()
            self.field_name = name
        if self.last_health is not None and health < self.last_health:
            self.hurt_until = now+3
        self.last_health = health
        active = self.relevant(field, position, monsters)
        close = [m for m in active if min(clearance(position, m), clearance(position, m, .5)) < self.trigger]
        if not close and not (active and (now < self.hurt_until or force)):
            self.mode = 'gather'
            return None
        self.mode = 'evade'
        # Use short local paths, not a far corner that could cross a monster.
        candidates = []
        for radius in (7, 11):
            for i in range(24):
                angle = i*math.tau/24
                point = (position[0]+radius*math.cos(angle), field['position'][1]+3,
                         position[2]+radius*math.sin(angle))
                inside=contains(field,point,margin=4)
                if (inside and (can_step is None or can_step(position,point))) or (not inside and can_step is not None and can_step(position,point)):
                    candidates.append(point)
        if contains(field, local_point(field, 0, 0), margin=4) and (can_step is None or can_step(position,local_point(field,0,0))):
            candidates.append(local_point(field, 0, 0))
        if not candidates:
            raise FieldRetreat('지면과 벽을 확인한 회피 경로가 없어 꽃밭을 잠시 제외합니다.')
        def score(point):
            travel = flat_distance(position, point)
            if travel < 2:
                return -math.inf
            end = min(clearance(point, mob, .5) for mob in active)
            path = path_clearance(position, point, active)
            continuity = 0
            if self.last_direction:
                continuity = ((point[0]-position[0])*self.last_direction[0]
                              +(point[2]-position[2])*self.last_direction[1])/travel
            # Safety along the whole step dominates direction continuity.
            return min(path, self.distance)*4 + min(end, 35)*2 + continuity*1.5
        best = max(candidates, key=score)
        distance = flat_distance(position, best)
        if distance < 2:
            raise ValueError('회피 방향이 막혀 이동을 보류합니다.')
        self.last_direction = (best[0]-position[0])/distance, (best[2]-position[2])/distance
        return WalkTarget(best, 'evade')
