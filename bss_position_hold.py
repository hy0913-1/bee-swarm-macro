"""Observe local position retention without claiming server acceptance."""
from collections import deque
import math


class HoldRejected(RuntimeError):
    pass


class HoldMonitor:
    def __init__(self, target, started):
        self.target, self.started = target, started
        self.arrived = False
        self.off_since = None
        self.far_episode = False
        self.corrections = deque()
        self.distance = math.inf

    def observe(self, position, now):
        self.distance = math.dist(position, self.target)
        flat = math.hypot(position[0]-self.target[0], position[2]-self.target[2])
        near = flat <= 6 and abs(position[1]-self.target[1]) <= 8
        while self.corrections and now-self.corrections[0] > 10:
            self.corrections.popleft()
        if near:
            self.arrived = True
            self.off_since = None
            self.far_episode = False
            return 'local_hold'
        if self.off_since is None:
            self.off_since = now
        if not self.arrived:
            if now-self.started >= 3:
                raise HoldRejected('3초 안에 목적지 위치를 확인하지 못해 고정을 해제했습니다.')
            return 'arriving'
        if flat > 25 and not self.far_episode:
            self.far_episode = True
            self.corrections.append(now)
        if len(self.corrections) >= 3:
            raise HoldRejected('10초 안에 3회 강한 위치 복귀를 감지해 고정을 해제했습니다. 서버 입장 제한일 수 있습니다.')
        if now-self.off_since >= 2:
            raise HoldRejected('2초 동안 목적지에 머무르지 못해 고정을 해제했습니다.')
        return 'correcting'
