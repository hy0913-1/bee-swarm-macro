"""Field-local walking targets. No game connection, input, or coordinate writes."""
from dataclasses import dataclass
import math
from bss_token_policy import token_cost


class WalkingBlocked(RuntimeError):
    pass


def flat_distance(a, b):
    return math.hypot(a[0]-b[0], a[2]-b[2])


def basis(field):
    r = field.get('rotation', (1, 0, 0, 0, 1, 0, 0, 0, 1))
    right, back = (r[0], r[6]), (r[2], r[8])
    rn, bn = math.hypot(*right), math.hypot(*back)
    if min(rn, bn) < .9:
        raise WalkingBlocked('꽃밭 경사가 커서 도보 경계를 확인할 수 없습니다.')
    return (right[0]/rn, right[1]/rn), (back[0]/bn, back[1]/bn)


def contains(field, point, margin=3, height=12):
    center, size = field['position'], field['size']
    right, back = basis(field)
    dx, dz = point[0]-center[0], point[2]-center[2]
    return (abs(dx*right[0]+dz*right[1]) <= max(0, size[0]/2-margin)
            and abs(dx*back[0]+dz*back[1]) <= max(0, size[2]/2-margin)
            and abs(point[1]-(center[1]+3)) <= height)


def local_point(field, x, z):
    right, back = basis(field)
    center = field['position']
    return center[0]+right[0]*x+back[0]*z, center[1]+3, center[2]+right[1]*x+back[1]*z


@dataclass(frozen=True)
class WalkTarget:
    position: tuple
    kind: str
    token_id: int | None = None


class FieldWalker:
    def __init__(self, token_radius=25, margin=4):
        self.token_radius, self.margin = token_radius, margin
        self.reset()

    def reset(self):
        self.field_name = None
        self.target = None
        self.ignored = {}
        self.phase = 0
        self.since = self.progress_at = 0
        self.best_distance = math.inf
        self.roam_failures = 0
        self.flower_destination = None
        self.recent_flowers = []
        self.flower_info = None
        self.blocked_positions = []
        self.token_selection = {}

    def bind(self, name):
        self.reset()
        self.field_name = name

    def select(self, target, position, now):
        self.target = target
        self.since = self.progress_at = now
        self.best_distance = flat_distance(position, target.position)

    def next_target(self, field, position, tokens, now, flowers=None, route=None):
        if not contains(field, position, margin=-12):
            raise WalkingBlocked('꽃밭에서 멀리 벗어나거나 아래로 떨어져 도보 채집을 중지했습니다.')
        if not contains(field, position, margin=self.margin):
            target = WalkTarget(local_point(field, 0, 0), 'return')
            if not self.target or self.target.kind != 'return':
                self.select(target, position, now)
            else:
                self.watch_progress(position, now)
            return self.target
        if self.target and self.target.kind == 'return':
            self.target = None
        self.blocked_positions = [(p,until) for p,until in self.blocked_positions if until>now]
        route_cache={}
        def reachable(point):
            key=tuple(point)
            if any(flat_distance(point,p)<6 for p,_ in self.blocked_positions):return False
            if key not in route_cache:
                route_cache[key]=route is None or route(position,point)
            return route_cache[key]
        if self.target and not reachable(self.target.position):
            self.target = None
        if self.flower_destination is not None and not reachable(self.flower_destination):
            self.flower_destination = None
        self.ignored = {key: until for key, until in self.ignored.items() if until > now}
        available = {token['id']: tuple(token['position']) for token in tokens
                     if token['id'] not in self.ignored
                     and token.get('collect',True)
                     and contains(field, token['position'], self.margin)
                     and reachable(token['position'])
                     and flat_distance(position, token['position']) <= self.token_radius}
        if self.target and self.target.kind == 'token':
            arrived = available.get(self.target.token_id)
            if arrived is not None and flat_distance(position,arrived) <= 1.6:
                self.ignored[self.target.token_id] = now+3
                available.pop(self.target.token_id,None)
                self.target = None
                self.roam_failures = 0
        best = None
        if flowers is not None:
            self.recent_flowers = [(p, until) for p, until in self.recent_flowers if until > now]
            current_density = flowers.density(position)
            best = flowers.best_patch(field, position, self.margin, [p for p,_ in self.recent_flowers], reachable=reachable)
            if self.flower_destination is not None:
                destination = self.flower_destination
                if (flat_distance(position,destination) <= 3
                        or (flowers.density(destination) < .25 and best and best[1] > flowers.density(destination)+.2)):
                    self.recent_flowers.append((destination,now+8))
                    self.flower_destination = None
                    if self.target and self.target.kind == 'flowers':self.target = None
            if self.flower_destination is None and current_density < .4 and best and best[1] >= max(.45,current_density+.2):
                self.flower_destination = best[0]
            if self.flower_destination is not None:
                destination = self.flower_destination
                distance = flat_distance(position,destination)
                # Pick up tokens while advancing toward flowers. A stream of
                # new nearby tokens cannot keep us circling a depleted patch.
                available = {key:p for key,p in available.items()
                             if flat_distance(p,destination) <= distance-1
                             and flat_distance(position,p)+flat_distance(p,destination)-distance <= 4
                             and (flowers.density(p) >= .25 or flat_distance(position,p) <= 3)}
            else:
                available = {key:p for key,p in available.items()
                             if flowers.density(p) >= .25 or flat_distance(position,p) <= 3}
            if self.target and self.target.kind in ('roam','flowers'):
                if (self.target.kind == 'roam'
                        or (self.flower_destination is not None and flat_distance(self.target.position,self.flower_destination)>1)
                        or (best and flowers.density(self.target.position) < .25 and best[1] > flowers.density(self.target.position)+.2)):
                    self.target = None
            self.flower_info = {'density':round(current_density,3),'samples':len(flowers.samples),
                                'relocating':self.flower_destination is not None}
        else:
            self.flower_info = None
            self.flower_destination = None
            if self.target and self.target.kind == 'flowers':self.target = None
        if self.target:
            if self.target.kind == 'token':
                pos = available.get(self.target.token_id)
                if pos is None:
                    self.target = None
                else:
                    self.target = WalkTarget(pos, 'token', self.target.token_id)
            if self.target:
                distance = flat_distance(position, self.target.position)
                if distance <= 1.6:
                    if self.target.kind == 'flowers':
                        self.recent_flowers.append((self.target.position,now+8))
                    if self.target.token_id is not None:
                        self.ignored[self.target.token_id] = now+3
                        available.pop(self.target.token_id, None)
                    self.target = None
                    self.roam_failures = 0
                elif self.target.kind == 'token' and (now-self.since >= 8 or now-self.progress_at >= 2.5):
                    self.ignored[self.target.token_id] = now+10
                    available.pop(self.target.token_id, None)
                    self.target = None
                else:
                    self.watch_progress(position, now)
        if best is not None and not reachable(best[0]):
            best = flowers.best_patch(field, position, self.margin, [p for p,_ in self.recent_flowers], reachable=reachable)
        available = {key:p for key,p in available.items() if reachable(p)}
        rows={t['id']:dict(t,position=available[t['id']]) for t in tokens if t['id'] in available}
        costs={key:token_cost(t,position,list(rows.values()),flowers.density(t['position']) if flowers is not None else 0)
               for key,t in rows.items()}
        available={key:p for key,p in available.items() if math.isfinite(costs[key])}
        if self.target and self.target.kind=='token' and self.target.token_id not in available:self.target=None
        # Keep a token target until reached/disappeared/blocked. Nearby tokens
        # interrupt roaming, but tiny distance changes never cause target jitter.
        if available and (self.target is None or self.target.kind != 'token'):
            key = min(available, key=lambda x:(costs[x],x))
            self.select(WalkTarget(available[key], 'token', key), position, now)
        self.token_selection={'candidates':len(available),'target_id':self.target.token_id if self.target else None,
                              'target_cost':round(costs[self.target.token_id],3) if self.target and self.target.token_id in costs else None}
        if self.target is None and flowers is not None:
            destination = self.flower_destination or (best[0] if best else None)
            if destination is not None:
                self.select(WalkTarget(tuple(destination), 'flowers'), position, now)
        if self.target is None:
            self.phase += 1
            angle = self.phase*math.pi/3
            rx = max(0, min(14, field['size'][0]/2-self.margin-2))
            rz = max(0, min(14, field['size'][2]/2-self.margin-2))
            point = local_point(field, rx*math.cos(angle), rz*math.sin(angle))
            if route is not None or self.blocked_positions:
                # A bounded local sidestep can escape a corner without crossing
                # the whole field or reselecting the same failed destination.
                choices = [point]+[(position[0]+8*math.cos(angle+i*math.pi/6),field['position'][1]+3,
                                   position[2]+8*math.sin(angle+i*math.pi/6)) for i in range(12)]
                point = next((p for p in choices if contains(field,p,self.margin) and reachable(p)),None)
                if point is None:raise WalkingBlocked('장애물을 피할 도보 경로가 없어 입력을 해제했습니다.')
            self.select(WalkTarget(point, 'roam'), position, now)
        if self.flower_info is not None:
            self.flower_info.update(target_density=round(flowers.density(self.target.position),3),
                                    kind=self.target.kind, target=self.target.position)
        return self.target

    def watch_progress(self, position, now):
        distance = flat_distance(position, self.target.position)
        if distance < self.best_distance-.35:
            self.best_distance, self.progress_at = distance, now
            self.roam_failures = 0
        elif now-self.progress_at >= 3:
            self.roam_failures += 1
            self.blocked_positions.append((self.target.position,now+30))
            if self.target.token_id is not None:self.ignored[self.target.token_id]=now+30
            self.flower_destination = None
            if self.target.kind == 'return' or self.roam_failures >= 3:
                raise WalkingBlocked('도보 이동이 막혀 키 입력을 해제했습니다. 꽃밭 위치를 확인하세요.')
            self.target = None
