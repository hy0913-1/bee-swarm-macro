"""Roblox coordinate panel. Running --read only opens a read-only process handle."""
from __future__ import annotations

import argparse
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import struct
import sys
import time

HERE = Path(__file__).resolve().parent
BUILD = "version-bc1bf755618240e8"
SUPPORTED_BUILDS = (BUILD, "version-f0ea5da9412f4e35", "version-4ea8e85481e34f46")
EXTRA_PROFILE_FILES = {
    'version-f0ea5da9412f4e35': 'kl_offsets_f0ea5da9412f4e35.json',
    'version-4ea8e85481e34f46': 'kl_offsets_4ea8e85481e34f46.json',
}
_DYNAMIC_PROFILES = {}
OFFSET_FILE = HERE / "kl_coordinate_offsets.json"
PRESET_FILE = HERE / "kl_coordinate_presets.json"
SOURCE = "https://rbxoffsets.com/archive/windows/" + BUILD
MOVE_LOG = HERE / "artifacts" / "kl_coordinate_moves.jsonl"
OBSERVE_MS = (0, 50, 100, 250, 500, 1000, 2000, 3000)
WRITE_WINDOW = 1.0
MAX_WRITES = 100
WRITE_INTERVAL = 0.004


class CoordinateError(RuntimeError):
    pass


class MemoryReadError(CoordinateError):
    def __init__(self,winerror,requested,received):
        self.winerror,self.requested,self.received=winerror,requested,received
        super().__init__(f'메모리 읽기 실패: WinError {winerror} ({received}/{requested} bytes)')

    @property
    def transient(self):
        return self.winerror in (299,487,998) or (self.winerror==0 and self.received<self.requested)


class InvalidPosition(CoordinateError):
    pass


class InvalidMotion(CoordinateError):
    pass


class UnsupportedBuild(CoordinateError):
    pass


def load_build_offsets(build, *, leveling=False):
    if build not in SUPPORTED_BUILDS:
        if build not in _DYNAMIC_PROFILES:
            from kl_compat_updates import load_profile, UpdateError
            try:
                profile = load_profile(build)
            except (UpdateError, OSError, ValueError, KeyError, TypeError) as exc:
                raise UnsupportedBuild(f'호환 파일 검증 실패: {build}') from exc
            if profile is None:
                raise UnsupportedBuild(
                    f"현재 Roblox 버전: {build}\n검증된 호환 파일 대기 중입니다.")
            _DYNAMIC_PROFILES[build] = profile
        return _DYNAMIC_PROFILES[build]['leveling' if leveling else 'coordinates']
    if build == BUILD:
        filename = HERE / "kl_leveling_offsets.json" if leveling else OFFSET_FILE
        data = json.loads(filename.read_text(encoding="utf-8"))
        if data.get("build" if leveling else "Roblox Version") != build:
            raise UnsupportedBuild("설정 파일의 Roblox 버전이 맞지 않습니다.")
        offsets = data["offsets" if leveling else "Offsets"]
    else:
        data = json.loads((HERE / EXTRA_PROFILE_FILES[build]).read_text(encoding="utf-8"))
        if data.get("build") != build:
            raise UnsupportedBuild("추가 설정 파일의 Roblox 버전이 맞지 않습니다.")
        offsets = data["leveling" if leveling else "coordinates"]
    if not offsets or any(type(value) is not int or not 0 < value < 0x40000000
                          for values in offsets.values() for value in values.values()):
        raise UnsupportedBuild("버전별 메모리 구조 설정이 잘못되었습니다.")
    return offsets


def supports_physics_hold(build):
    if not isinstance(build,str):return False
    profile=load_build_offsets(build)
    return ('PhysicsState' in profile and 'SimBody' in profile.get('Primitive',{}))


@dataclass(frozen=True)
class BossTarget:
    address: int
    name: str
    container: str
    position: tuple[float, float, float]
    health: float

    @property
    def identity(self):
        return self.address, self.name, self.container


@dataclass
class MovementAttempt:
    pid: int
    address: int
    origin: tuple[float, float, float]
    target: tuple[float, float, float]
    started: float = field(default_factory=time.monotonic)
    samples: list = field(default_factory=list)
    error: str | None = None
    finished: bool = False
    writes: int = 0
    write_seconds: float = 0.0
    build: str | None = None
    physics: bool = False


def movement_result(attempt):
    """Report observations only; local reads cannot establish server acceptance."""
    if attempt.error:
        return "unverified", f"이동 결과 확인 중단: {attempt.error}"
    if not attempt.samples:
        return "unverified", "이동 후 좌표를 읽지 못해 결과를 확인할 수 없습니다."
    requested = math.dist(attempt.origin, attempt.target)
    if requested <= 0.05:
        return "too_short", "요청 거리가 0.05 studs 이하라 위치 변화를 구분하기 어렵습니다."
    tolerance = min(2.0, requested * 0.2)
    last = attempt.samples[-1][1]
    reached = any(math.dist(xyz, attempt.target) <= tolerance for _, xyz in attempt.samples)
    if math.dist(last, attempt.origin) <= tolerance:
        if reached:
            return "returned", "원위치 복귀 감지: 목적지 좌표가 관찰된 뒤 출발점 근처로 돌아왔습니다."
        return "not_retained", "좌표 변경 유지 실패: 현재 출발점 근처입니다. 일시 이동은 기록에서 확인되지 않았습니다."
    distance = math.dist(last, attempt.target)
    if distance <= tolerance:
        return "local_destination", "3초 뒤 로컬 좌표는 목적지 근처입니다. 서버 반영 여부는 확인되지 않았습니다."
    return "different_position", f"3초 뒤 목적지와 {distance:.2f} studs 차이입니다. 이동 성공은 확인되지 않았습니다."


def observe_movement(attempt):
    with Process(attempt.pid) as proc:
        address, xyz = Character(proc).resolve()
        if address != attempt.address:
            raise CoordinateError("확인 중 캐릭터가 바뀌었습니다. 부활이나 재접속 여부를 확인해 주세요.")
        attempt.samples.append((time.monotonic() - attempt.started, xyz))
        return xyz


def save_movement_log(attempt):
    code, message = movement_result(attempt)
    record = {
        "time_utc": datetime.now(timezone.utc).isoformat(),
        "build": attempt.build, "pid": attempt.pid,
        "origin": attempt.origin, "target": attempt.target,
        "result": code, "message": message, "error": attempt.error,
        "writes": attempt.writes, "write_seconds": attempt.write_seconds, "physics": attempt.physics,
        "samples": [{"seconds": round(elapsed, 4), "position": xyz,
                     "distance_from_origin": math.dist(xyz, attempt.origin),
                     "distance_to_target": math.dist(xyz, attempt.target)}
                    for elapsed, xyz in attempt.samples],
    }
    MOVE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with MOVE_LOG.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def write_movement(proc, address, origin, target, *, resolve=None, check_cancel=None, physics=False):
    validate_xyz(target)
    resolve = resolve or Character(proc).resolve
    build = getattr(proc, "build", None)
    attempt = MovementAttempt(proc.pid, address, origin, target, build=build if isinstance(build, str) else None, physics=physics)
    began = time.monotonic()
    deadline = began + WRITE_WINDOW
    try:
        for _ in range(MAX_WRITES):
            if check_cancel:
                check_cancel()
            current_address, _ = resolve()
            if current_address != address:
                raise CoordinateError("캐릭터가 바뀌어 이동을 중단했습니다.")
            if time.monotonic() >= deadline:
                break
            if physics:proc.write_physics_hold(address,target)
            else:proc.write_position(address, target)
            attempt.writes += 1
            time.sleep(WRITE_INTERVAL)
        if not attempt.writes:
            raise CoordinateError("제한 시간 안에 캐릭터를 확인하지 못했습니다.")
    except Exception as exc:
        if attempt.writes:
            attempt.write_seconds = time.monotonic() - began
            attempt.error = str(exc)
            try:
                save_movement_log(attempt)
            except OSError:
                pass
        raise
    # All verification times are measured after the writes have stopped.
    attempt.started = time.monotonic()
    attempt.write_seconds = attempt.started - began
    return attempt


class Process:
    """A bounded Win32 memory reader; writes are enabled only when requested."""

    def __init__(self, pid: int, *, writable: bool = False):
        if sys.platform != "win32" or C.sizeof(C.c_void_p) != 8:
            raise CoordinateError("64비트 Windows Python이 필요합니다.")
        self.k = C.WinDLL("kernel32", use_last_error=True)
        self.p = C.WinDLL("psapi", use_last_error=True)
        self.k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        self.k.OpenProcess.restype = W.HANDLE
        self.k.CloseHandle.argtypes = [W.HANDLE]
        self.k.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
        self.k.ReadProcessMemory.argtypes = [W.HANDLE, C.c_void_p, C.c_void_p, C.c_size_t, C.POINTER(C.c_size_t)]
        self.k.WriteProcessMemory.argtypes = [W.HANDLE, C.c_void_p, C.c_void_p, C.c_size_t, C.POINTER(C.c_size_t)]
        self.p.EnumProcessModulesEx.argtypes = [W.HANDLE, C.POINTER(W.HMODULE), W.DWORD, C.POINTER(W.DWORD), W.DWORD]
        self.pid = pid
        self.writable = writable
        self.handle = self.k.OpenProcess(0x410 | (0x28 if writable else 0), False, pid)
        if not self.handle:
            raise CoordinateError(f"프로세스 접근 실패: WinError {C.get_last_error()}")

    def close(self):
        if self.handle:
            self.k.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def path(self) -> Path:
        text = C.create_unicode_buffer(32768)
        size = W.DWORD(len(text))
        if not self.k.QueryFullProcessImageNameW(self.handle, 0, text, C.byref(size)):
            raise CoordinateError("프로세스 경로를 읽을 수 없습니다.")
        return Path(text.value)

    def base(self) -> int:
        modules = (W.HMODULE * 1024)()
        needed = W.DWORD()
        if not self.p.EnumProcessModulesEx(self.handle, modules, C.sizeof(modules), C.byref(needed), 3) or not needed.value:
            raise CoordinateError("실행 파일의 시작 주소를 읽을 수 없습니다.")
        return int(modules[0])

    @staticmethod
    def check_address(address: int, size: int):
        if not 0x10000 <= address < 0x0000800000000000 or not 0 < size <= 1024 * 1024:
            raise CoordinateError("유효하지 않은 메모리 주소 또는 크기입니다.")

    def read(self, address: int, size: int) -> bytes:
        self.check_address(address, size)
        data = C.create_string_buffer(size)
        count = C.c_size_t()
        C.set_last_error(0)
        if not self.k.ReadProcessMemory(self.handle, address, data, size, C.byref(count)) or count.value != size:
            raise MemoryReadError(C.get_last_error(),size,count.value)
        return data.raw

    def ptr(self, address: int) -> int:
        return struct.unpack("<Q", self.read(address, 8))[0]

    def string(self, address: int) -> str:
        head = self.read(address, 32)
        length, capacity = struct.unpack_from("<QQ", head, 16)
        if length > 128 or capacity < length or capacity > 65536:
            raise CoordinateError("문자열 구조가 예상과 다릅니다.")
        if not length:
            return ""
        raw = head[:length] if capacity < 16 else self.read(struct.unpack_from("<Q", head)[0], length)
        return raw.decode("utf-8", errors="strict")

    def write_position(self, address: int, xyz: tuple[float, float, float]):
        if not self.writable:
            raise CoordinateError("읽기 전용 연결에서는 좌표를 변경할 수 없습니다.")
        validate_xyz(xyz)
        self.check_address(address, 12)
        data = C.create_string_buffer(struct.pack("<fff", *xyz))
        count = C.c_size_t()
        if not self.k.WriteProcessMemory(self.handle, address, data, 12, C.byref(count)) or count.value != 12:
            raise CoordinateError(f"좌표 쓰기 실패: WinError {C.get_last_error()}")

    def write_pose(self, address, pose):
        """Write the adjacent rotation/position block after checking its layout."""
        from kl_combat import rotation_matrix
        if not self.writable:
            raise CoordinateError("읽기 전용 연결에서는 방향을 변경할 수 없습니다.")
        validate_xyz(pose.position)
        try:
            rotation_matrix(struct.unpack("<9f", self.read(address - 36, 36)))
            rotation = rotation_matrix(pose.rotation)
        except ValueError as exc:
            raise CoordinateError(str(exc)) from exc
        self.check_address(address - 36, 48)
        data = C.create_string_buffer(struct.pack("<12f", *rotation, *pose.position))
        count = C.c_size_t()
        if not self.k.WriteProcessMemory(self.handle, address - 36, data, 48, C.byref(count)) or count.value != 48:
            raise CoordinateError(f"위치·방향 쓰기 실패: WinError {C.get_last_error()}")

    def write_hold(self, address, xyz, rotation=None):
        """Pin this root's pose and cancel accumulated linear/angular motion.

        No Anchored flag or global gravity changes are made. Ending the writer
        therefore leaves no permanent physics setting to undo.
        """
        from kl_combat import rotation_matrix
        if not self.writable:
            raise CoordinateError("읽기 전용 연결에서는 공중 고정을 사용할 수 없습니다.")
        build = getattr(self, "build", None)
        if build not in SUPPORTED_BUILDS and build not in _DYNAMIC_PROFILES:
            raise UnsupportedBuild("공중 고정에 지원하는 Roblox 버전 확인이 필요합니다.")
        if getattr(self, "_hold_layout_build", None) != build:
            primitive = load_build_offsets(build)["Primitive"]
            try:
                offset = primitive["Position"]
                valid = (primitive["Rotation"] == offset-36 and
                         primitive["AssemblyLinearVelocity"] == offset+12 and
                         primitive["AssemblyAngularVelocity"] == offset+24)
            except KeyError as exc:
                raise UnsupportedBuild("공중 고정용 물리 구조 정보가 없습니다.") from exc
            if not valid:
                raise UnsupportedBuild("공중 고정용 위치·속도 메모리 배치가 일치하지 않습니다.")
            self._hold_layout_build = build
        validate_xyz(xyz)
        current = struct.unpack("<18f", self.read(address-36, 72))
        try:
            existing = rotation_matrix(current[:9])
            facing = existing if rotation is None else rotation_matrix(rotation)
        except ValueError as exc:
            raise CoordinateError(str(exc)) from exc
        validate_xyz(current[9:12])
        if not all(math.isfinite(v) and abs(v) <= 1e6 for v in current[12:]):
            raise InvalidMotion("낙하·회전 속도 값을 검증하지 못했습니다.")
        data = C.create_string_buffer(struct.pack("<18f", *facing, *xyz, *([0.]*6)))
        count = C.c_size_t()
        if not self.k.WriteProcessMemory(self.handle, address-36, data, 72, C.byref(count)) or count.value != 72:
            raise CoordinateError(f"공중 좌표 고정 쓰기 실패: WinError {C.get_last_error()}")
        self.last_hold_sample = {"actual": current[9:12], "velocity": current[12:15]}

    def write_physics_hold(self, address, xyz, rotation=None):
        """Update the living root's physics state as well as its published PV.

        The SimBody COM offset is retained in root-local coordinates. All three
        verified PV states are updated; gravity and persistent flags are untouched.
        The caller must revalidate the own character/root before every call.
        """
        from kl_combat import rotation_matrix
        if not self.writable:
            raise CoordinateError('읽기 전용 연결에서는 바다 물리 고정을 사용할 수 없습니다.')
        profile = load_build_offsets(self.build)
        try:
            primitive = profile['Primitive']
            physics = profile['PhysicsState']
            offsets = [physics[key] for key in ('Pose0','Pose1','Pose2')]
            from kl_compat_updates import physics_state_offsets
            if tuple(offsets) != physics_state_offsets(self.build) or primitive['Rotation'] != primitive['Position']-36:
                raise UnsupportedBuild('바다 물리 상태 배치가 검증된 구조와 다릅니다.')
            base = address-primitive['Position']
            body = self.ptr(base+primitive['SimBody'])
        except KeyError as exc:
            raise UnsupportedBuild('현재 빌드는 바다 물리 상태 오프셋의 추가 검증이 필요합니다.') from exc
        current = struct.unpack('<36f',self.read(address-36,144))
        states = struct.unpack('<54f',self.read(body+offsets[0],216))
        try:
            root_rotation = rotation_matrix(current[:9])
            rotation_matrix(current[18:27])
            facing = rotation_matrix(rotation if rotation is not None else root_rotation)
            for off in (0,18,36):
                rotation_matrix(states[off:off+9])
                validate_xyz(states[off+9:off+12])
                if not all(math.isfinite(v) and abs(v) <= 1e6 for v in states[off+12:off+18]):
                    raise InvalidMotion('물리 상태의 속도를 검증하지 못했습니다.')
        except ValueError as exc:
            raise CoordinateError(str(exc)) from exc
        validate_xyz(current[9:12])
        validate_xyz(current[27:30])
        validate_xyz(xyz)
        cache = getattr(self,'_physics_hold_cache',None)
        if cache is None or cache[:2] != (address,body):
            delta = tuple(states[9+i]-current[9+i] for i in range(3))
            if math.sqrt(sum(v*v for v in delta)) > 10:
                raise CoordinateError('자기 루트와 물리 중심의 관계를 검증하지 못했습니다.')
            local_delta = tuple(sum(root_rotation[j*3+i]*delta[j] for j in range(3)) for i in range(3))
            relative = tuple(sum(root_rotation[k*3+i]*states[k*3+j] for k in range(3))
                             for i in range(3) for j in range(3))
            cache = self._physics_hold_cache = address,body,local_delta,rotation_matrix(relative)
        local_delta,relative = cache[2:]
        center = tuple(xyz[i]+sum(facing[i*3+j]*local_delta[j] for j in range(3)) for i in range(3))
        body_rotation = tuple(sum(facing[i*3+k]*relative[k*3+j] for k in range(3))
                              for i in range(3) for j in range(3))
        rotation_matrix(body_rotation)
        validate_xyz(center)
        pv = (*body_rotation,*center,0.,0.,0.,0.,0.,0.)
        published = (*facing,*xyz,0.,0.,0.,0.,0.,0.)
        # All validation completes before either block is changed.
        for destination,values in ((body+offsets[0],pv*3),(address-36,published*2)):
            raw = struct.pack('<'+'f'*len(values),*values)
            self.check_address(destination,len(raw))
            data,count = C.create_string_buffer(raw),C.c_size_t()
            if not self.k.WriteProcessMemory(self.handle,destination,data,len(raw),C.byref(count)) or count.value != len(raw):
                raise CoordinateError(f'바다 물리 고정 쓰기 실패: WinError {C.get_last_error()}')
        self.last_hold_sample = {'actual':current[9:12],'velocity':states[12:15],
                                 'physics_center':states[9:12]}

    def _anchor_field(self, position_address):
        build = getattr(self, "build", None)
        if build not in SUPPORTED_BUILDS and build not in _DYNAMIC_PROFILES:
            raise UnsupportedBuild("물리 고정에 지원하는 Roblox 버전 확인이 필요합니다.")
        if getattr(self, "_anchor_layout_build", None) != build:
            offsets = load_build_offsets(build)
            try:
                delta = offsets["Primitive"]["Flags"]-offsets["Primitive"]["Position"]
                mask = offsets["PrimitiveFlags"]["Anchored"]
            except KeyError as exc:
                raise UnsupportedBuild("물리 고정용 Anchored 구조 정보가 없습니다.") from exc
            if not 72 <= delta < 4096 or not 0 < mask <= 128 or mask & (mask-1):
                raise UnsupportedBuild("물리 고정용 플래그 배치를 검증하지 못했습니다.")
            self._anchor_layout_build, self._anchor_delta, self._anchor_mask = build, delta, mask
        return position_address+self._anchor_delta, self._anchor_mask

    def anchored(self, position_address):
        address, mask = self._anchor_field(position_address)
        return bool(self.read(address, 1)[0] & mask)

    def set_anchored(self, position_address, enabled):
        if not self.writable:
            raise CoordinateError("읽기 전용 연결에서는 물리 고정을 변경할 수 없습니다.")
        if type(enabled) is not bool:
            raise ValueError("Anchored 상태는 True 또는 False여야 합니다.")
        address, mask = self._anchor_field(position_address)
        before = self.read(address, 1)[0]
        after = before | mask if enabled else before & ~mask
        if after != before:
            data = C.create_string_buffer(bytes([after]))
            count = C.c_size_t()
            if not self.k.WriteProcessMemory(self.handle, address, data, 1, C.byref(count)) or count.value != 1:
                raise CoordinateError(f"물리 고정 플래그 쓰기 실패: WinError {C.get_last_error()}")
        return bool(before & mask)

    def hip_height(self, humanoid):
        offset = load_build_offsets(self.build)['Humanoid']['HipHeight']
        value = struct.unpack('<f', self.read(humanoid+offset, 4))[0]
        if not math.isfinite(value) or not 0 <= value <= 40:
            raise CoordinateError('지면 기준 높이 값을 검증하지 못했습니다.')
        return value

    def set_hip_height(self, humanoid, value):
        if not self.writable:
            raise CoordinateError('읽기 전용 연결에서는 부양 높이를 변경할 수 없습니다.')
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 40:
            raise CoordinateError('부양 높이는 0~40 studs여야 합니다.')
        self.hip_height(humanoid)
        address = humanoid+load_build_offsets(self.build)['Humanoid']['HipHeight']
        data, count = C.create_string_buffer(struct.pack('<f', value)), C.c_size_t()
        if not self.k.WriteProcessMemory(self.handle, address, data, 4, C.byref(count)) or count.value != 4:
            raise CoordinateError(f'부양 높이 쓰기 실패: WinError {C.get_last_error()}')


class HumanoidHeightLease:
    """Restore the original height only on the same character and Humanoid."""
    def __init__(self, proc):
        self.proc = proc
        self.character = self.humanoid = self.original = None
        self.changed = False

    def bind(self, character, humanoid):
        if self.character is None:
            self.original = self.proc.hip_height(humanoid)
            self.character, self.humanoid = character, humanoid
        elif (character, humanoid) != (self.character, self.humanoid):
            raise CoordinateError('캐릭터가 바뀌어 이전 부양 설정을 사용하지 않습니다.')

    def apply(self, value):
        requested = self.original if value is None else value
        if type(requested) not in (int, float) or not math.isfinite(requested) or not 0 <= requested <= 40:
            raise CoordinateError('부양 높이는 0~40 studs여야 합니다.')
        requested = struct.unpack('<f', struct.pack('<f', requested))[0]
        if self.proc.hip_height(self.humanoid) != requested:
            self.changed = True
            self.proc.set_hip_height(self.humanoid, requested)

    def restore(self, character, humanoid):
        if not self.changed or (character, humanoid) != (self.character, self.humanoid):
            return False
        self.proc.set_hip_height(humanoid, self.original)
        self.changed = False
        return True


class RootAnchorLease:
    """Own only this living character's temporary native Anchored bit.

    Other flag bits are never restored from an old snapshot. If the primitive
    is rebuilt within the same character, preserve the original intention so
    an inherited 'on' bit is still cleared when this lease ends.
    """
    def __init__(self, proc):
        self.proc = proc
        self.character = self.address = self.original = None
        self.changed = False

    def bind(self, character, address):
        if self.character is None:
            self.original = self.proc.anchored(address)
            self.character = character
        elif character != self.character:
            raise CoordinateError("캐릭터가 바뀌어 이전 물리 고정을 사용하지 않습니다.")
        self.address = address

    def freeze(self):
        # Mark intent before writing: a partial/failed write also needs cleanup.
        self.changed = not self.original
        self.proc.set_anchored(self.address, True)

    def allow_motion(self):
        if self.changed:
            self.proc.set_anchored(self.address, self.original)
            self.changed = False

    def restore(self, character, current_address):
        if not self.changed or character != self.character:
            return False
        self.proc.set_anchored(current_address, self.original)
        self.changed = False
        return True


def find_pid() -> int:
    psapi = C.WinDLL("psapi", use_last_error=True)
    psapi.EnumProcesses.argtypes = [C.POINTER(W.DWORD), W.DWORD, C.POINTER(W.DWORD)]
    pids = (W.DWORD * 16384)()
    needed = W.DWORD()
    if not psapi.EnumProcesses(pids, C.sizeof(pids), C.byref(needed)) or needed.value == C.sizeof(pids):
        raise CoordinateError("프로세스 목록을 읽을 수 없습니다. --pid로 지정해 주세요.")
    found = []
    for pid in pids[:needed.value // C.sizeof(W.DWORD)]:
        if not pid:
            continue
        try:
            with Process(pid) as proc:
                if proc.path().name.lower() == "robloxplayerbeta.exe":
                    found.append(pid)
        except CoordinateError:
            continue
    if len(found) != 1:
        raise CoordinateError(f"실행 중인 Roblox가 {len(found)}개입니다. 하나만 실행하거나 --pid로 지정해 주세요.")
    return found[0]


def validate_xyz(xyz):
    if len(xyz) != 3 or not all(math.isfinite(v) and abs(v) <= 1_000_000 for v in xyz):
        raise InvalidPosition("좌표는 각각 -1000000~1000000 범위의 유한한 숫자여야 합니다.")


def process_build(pid):
    with Process(pid) as proc:
        return proc.path().parent.name


class Character:
    def __init__(self, proc: Process):
        self.proc = proc
        path = proc.path()
        if path.name.lower() != "robloxplayerbeta.exe":
            raise UnsupportedBuild("Roblox Player 실행 파일을 확인하지 못했습니다.")
        self.build = path.parent.name
        self.o = load_build_offsets(self.build)
        proc.build = self.build
        fake = proc.ptr(proc.base() + self.off("FakeDataModel", "Pointer"))
        self.model = proc.ptr(fake + self.off("FakeDataModel", "RealDataModel"))
        if self.class_name(self.model) != "DataModel":
            raise CoordinateError("DataModel을 검증하지 못했습니다. 메모리 구조가 변경되었을 수 있습니다.")

    def off(self, group: str, key: str) -> int:
        value = self.o[group][key]
        if not isinstance(value, int) or value <= 0:
            raise CoordinateError(f"검증할 수 없는 구조 정보: {group}.{key}")
        return value

    def class_name(self, obj: int) -> str:
        descriptor = self.proc.ptr(obj + self.off("Instance", "ClassDescriptor"))
        name = self.proc.ptr(descriptor + self.off("Instance", "ClassName"))
        return self.proc.string(name)

    def name(self, obj: int) -> str:
        return self.proc.string(self.proc.ptr(obj + self.off("Instance", "NameContainer")))

    def children(self, obj: int) -> list[int]:
        vector = self.proc.ptr(obj + self.off("Instance", "ChildrenStart"))
        if not vector:
            return []
        start = self.proc.ptr(vector)
        end = self.proc.ptr(vector + self.off("Instance", "ChildrenEnd"))
        if start == end:
            return []
        if end < start or (end - start) % 16 or end - start > 16 * 20000:
            raise CoordinateError("자식 객체 목록의 구조가 예상과 다릅니다.")
        raw = self.proc.read(start, end - start)
        return [struct.unpack_from("<Q", raw, i)[0] for i in range(0, len(raw), 16)]

    def child_class(self, obj: int, name: str) -> int:
        matches = [child for child in self.children(obj) if self.class_name(child) == name]
        if len(matches) != 1:
            raise CoordinateError(f"{name} 객체를 하나로 식별하지 못했습니다. 게임에 접속한 상태인지 확인해 주세요.")
        return matches[0]

    def model_position(self, model: int) -> tuple[int, tuple[float, float, float]]:
        root = self.proc.ptr(model + self.off("Model", "PrimaryPart"))
        if self.class_name(root) not in {"Part", "MeshPart"}:
            raise CoordinateError("모델의 기준 파트를 검증하지 못했습니다.")
        if self.name(root) != "HumanoidRootPart":
            raise CoordinateError("모델의 PrimaryPart가 HumanoidRootPart가 아닙니다.")
        if self.proc.ptr(root + self.off("Instance", "Parent")) != model:
            raise CoordinateError("기준 파트가 해당 모델에 속하지 않습니다.")
        primitive = self.proc.ptr(root + self.off("BasePart", "Primitive"))
        address = primitive + self.off("Primitive", "Position")
        xyz = struct.unpack("<fff", self.proc.read(address, 12))
        validate_xyz(xyz)
        return address, xyz

    def resolve(self) -> tuple[int, tuple[float, float, float]]:
        players = self.child_class(self.model, "Players")
        player = self.proc.ptr(players + self.off("Player", "LocalPlayer"))
        if self.class_name(player) != "Player":
            raise CoordinateError("내 플레이어 객체를 검증하지 못했습니다.")
        character = self.proc.ptr(player + self.off("Player", "ModelInstance"))
        if self.class_name(character) != "Model":
            raise CoordinateError("캐릭터가 없습니다. 부활 또는 게임 로딩 후 다시 시도해 주세요.")
        self.child_class(character, "Humanoid")
        return self.model_position(character)

    def bosses(self) -> list[BossTarget]:
        workspace = self.child_class(self.model, "Workspace")
        containers = []
        for obj in self.children(workspace):
            try:
                name = self.name(obj)
                if self.class_name(obj) != "Folder":
                    continue
                if name == "SeaMonster":
                    containers.append((obj, "SeaMonster"))
                elif name == "Monster":
                    for child in self.children(obj):
                        if self.class_name(child) == "Folder" and self.name(child) == "Boss":
                            containers.append((child, "Monster/Boss"))
            except CoordinateError:
                continue  # Objects can despawn while a snapshot is being read.
        if not containers:
            raise CoordinateError("King Legacy의 보스 목록을 찾지 못했습니다. 게임 로딩 후 다시 시도해 주세요.")
        result = []
        for folder, path in containers:
            for obj in self.children(folder):
                try:
                    if self.class_name(obj) != "Model":
                        continue
                    if self.proc.ptr(obj + self.off("Instance", "Parent")) != folder:
                        continue
                    humanoid = self.child_class(obj, "Humanoid")
                    health = struct.unpack("<f", self.proc.read(humanoid + self.off("Humanoid", "Health"), 4))[0]
                    if not math.isfinite(health) or health <= 0:
                        continue
                    _, xyz = self.model_position(obj)
                    result.append(BossTarget(obj, self.name(obj), path, xyz, health))
                except (CoordinateError, UnicodeError):
                    continue
        return result

    def live_boss(self, selected: BossTarget) -> BossTarget:
        matches = [boss for boss in self.bosses() if boss.identity == selected.identity]
        if len(matches) != 1:
            raise CoordinateError("선택한 보스가 사라졌거나 처치되었습니다. 보스 목록을 새로고침해 주세요.")
        return matches[0]


def read_coordinates(pid=None):
    pid = pid or find_pid()
    with Process(pid) as proc:
        _, xyz = Character(proc).resolve()
        return pid, xyz


def scan_bosses(pid=None):
    pid = pid or find_pid()
    with Process(pid) as proc:
        character = Character(proc)
        _, xyz = character.resolve()
        bosses = sorted(character.bosses(), key=lambda boss: math.dist(xyz, boss.position))
        return pid, xyz, bosses


def boss_destination(player, boss, stand_off=15.0, height=5.0):
    validate_xyz(player)
    validate_xyz(boss)
    if not all(math.isfinite(v) and 0 <= v <= 500 for v in (stand_off, height)):
        raise CoordinateError("보스와의 거리와 높이는 0~500 범위의 숫자여야 합니다.")
    dx, dz = player[0] - boss[0], player[2] - boss[2]
    length = math.hypot(dx, dz)
    dx, dz = (dx / length, dz / length) if length > 0.001 else (0.0, 1.0)
    target = (boss[0] + dx * stand_off, boss[1] + height, boss[2] + dz * stand_off)
    validate_xyz(target)
    return target


def boss_action(pid, selected: BossTarget, stand_off=15.0, height=5.0, *, move=False):
    # Rebuild all references and refresh the boss location for every button press.
    with Process(pid, writable=move) as proc:
        character = Character(proc)
        own_address, own_position = character.resolve()
        latest = character.live_boss(selected)
        target = boss_destination(own_position, latest.position, stand_off, height)
        if move:
            return write_movement(proc, own_address, own_position, target, resolve=character.resolve)
        return target


def gui(pid=None):
    import tkinter as tk
    from tkinter import messagebox, simpledialog, ttk

    window = tk.Tk()
    window.title("King Legacy 좌표")
    window.geometry("780x710")
    window.resizable(False, False)
    body = ttk.Frame(window, padding=18)
    body.pack(fill="both", expand=True)
    current = tk.StringVar(value="현재 좌표: 읽기 버튼을 눌러 주세요.")
    status = tk.StringVar(value="메모리 쓰기는 이동 버튼을 누를 때만 시도합니다.")
    movement_status = tk.StringVar(value="이동 결과: 아직 이동을 요청하지 않았습니다.")
    active_attempt = None
    ttk.Label(body, textvariable=current).pack(anchor="w", pady=(0, 14))
    row = ttk.Frame(body)
    row.pack(fill="x")
    fields = [tk.StringVar(value="0") for _ in range(3)]
    for label, value in zip("XYZ", fields):
        ttk.Label(row, text=label).pack(side="left", padx=(0, 5))
        ttk.Entry(row, textvariable=value, width=15).pack(side="left", padx=(0, 12))
    presets = {}
    try:
        presets = json.loads(PRESET_FILE.read_text(encoding="utf-8"))
        if not isinstance(presets, dict):
            raise ValueError("저장 형식 오류")
        for xyz in presets.values():
            validate_xyz(xyz)
    except FileNotFoundError:
        pass
    except (ValueError, TypeError, CoordinateError) as exc:
        messagebox.showerror("저장 좌표 파일 오류", str(exc))
        window.destroy()
        return
    selection = tk.StringVar()
    combo = ttk.Combobox(body, textvariable=selection, values=sorted(presets), state="readonly")
    combo.pack(fill="x", pady=(20, 10))

    def show_error(exc):
        status.set(str(exc))
        messagebox.showerror("좌표 도구", str(exc), parent=window)

    def refresh():
        try:
            actual_pid, xyz = read_coordinates(pid)
            for field, value in zip(fields, xyz):
                field.set(f"{value:.6f}")
            current.set("현재 좌표: X %.3f / Y %.3f / Z %.3f" % xyz)
            status.set(f"읽기 성공 · PID {actual_pid} · {process_build(actual_pid)}")
        except (OSError, KeyError, ValueError, CoordinateError) as exc:
            show_error(exc)

    def save():
        try:
            _, xyz = read_coordinates(pid)
            name = simpledialog.askstring("좌표 저장", "현재 위치의 이름", parent=window)
            if name and name.strip():
                updated = dict(presets)
                updated[name.strip()] = list(xyz)
                temp = PRESET_FILE.with_suffix(".tmp")
                temp.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
                temp.replace(PRESET_FILE)
                presets.clear()
                presets.update(updated)
                combo["values"] = sorted(presets)
                selection.set(name.strip())
                status.set("현재 실제 위치를 저장했습니다.")
        except (OSError, KeyError, ValueError, CoordinateError) as exc:
            show_error(exc)

    def load(_event=None):
        if selection.get() in presets:
            for field, value in zip(fields, presets[selection.get()]):
                field.set(str(value))

    def move():
        try:
            require_idle()
            target = tuple(float(field.get()) for field in fields)
            validate_xyz(target)
            actual_pid = pid or find_pid()
            with Process(actual_pid, writable=True) as proc:
                character = Character(proc)
                address, origin = character.resolve()
                attempt = write_movement(proc, address, origin, target, resolve=character.resolve)
            begin_verification(attempt)
        except (OSError, KeyError, ValueError, CoordinateError) as exc:
            show_error(exc)

    def require_idle():
        if active_attempt is not None and not active_attempt.finished:
            raise CoordinateError("이전 이동의 결과를 확인 중입니다. 3초 확인이 끝난 뒤 다시 시도해 주세요.")

    def begin_verification(attempt):
        nonlocal active_attempt
        active_attempt = attempt
        movement_status.set("이동 결과 확인 중: 3초 동안 좌표 변화를 기록합니다.")
        for delay in OBSERVE_MS:
            window.after(delay, lambda last=(delay == OBSERVE_MS[-1]): verify(attempt, last))

    def verify(attempt, last):
        if attempt.finished:
            return
        try:
            xyz = observe_movement(attempt)
            current.set("요청 후 좌표: X %.3f / Y %.3f / Z %.3f" % xyz)
            distance = math.dist(xyz, attempt.target)
            movement_status.set(f"이동 확인 중 ({time.monotonic() - attempt.started:.1f}초): 목적지와 {distance:.2f} studs 차이")
        except (OSError, KeyError, ValueError, CoordinateError) as exc:
            attempt.error = str(exc)
        if last or attempt.error:
            attempt.finished = True
            _, message = movement_result(attempt)
            movement_status.set(message)
            try:
                save_movement_log(attempt)
                status.set("이동 기록 저장: artifacts/kl_coordinate_moves.jsonl")
            except OSError as exc:
                status.set(f"이동 기록 저장 실패: {exc}")

    combo.bind("<<ComboboxSelected>>", load)
    controls = ttk.Frame(body)
    controls.pack(fill="x", pady=8)
    ttk.Button(controls, text="현재 좌표 읽기", command=refresh).pack(side="left", padx=(0, 8))
    ttk.Button(controls, text="현재 위치 저장", command=save).pack(side="left", padx=(0, 8))
    ttk.Button(controls, text="입력 좌표로 이동", command=move).pack(side="left")
    boss_frame = ttk.LabelFrame(body, text="출현 중인 보스", padding=10)
    boss_frame.pack(fill="x", pady=(18, 0))
    tree_holder = ttk.Frame(boss_frame)
    tree_holder.pack(fill="x")
    boss_tree = ttk.Treeview(tree_holder, columns=("name", "health", "distance", "position"), show="headings", height=7, selectmode="browse")
    for key, label, width in [("name", "보스", 255), ("health", "체력", 90), ("distance", "거리", 75), ("position", "XYZ 좌표", 245)]:
        boss_tree.heading(key, text=label)
        boss_tree.column(key, width=width, minwidth=60)
    boss_tree.pack(side="left", fill="x", expand=True)
    scrollbar = ttk.Scrollbar(tree_holder, orient="vertical", command=boss_tree.yview)
    scrollbar.pack(side="right", fill="y")
    boss_tree.configure(yscrollcommand=scrollbar.set)
    spacing = ttk.Frame(boss_frame)
    spacing.pack(fill="x", pady=10)
    stand_off = tk.StringVar(value="15")
    height = tk.StringVar(value="5")
    ttk.Label(spacing, text="보스와의 수평 거리").pack(side="left")
    ttk.Entry(spacing, textvariable=stand_off, width=7).pack(side="left", padx=(6, 16))
    ttk.Label(spacing, text="보스 위 높이").pack(side="left")
    ttk.Entry(spacing, textvariable=height, width=7).pack(side="left", padx=6)
    ttk.Label(spacing, text="단위: studs · 둘 다 0이면 보스 좌표 그대로").pack(side="left", padx=10)
    boss_items = {}
    boss_pid = None

    def refresh_bosses():
        nonlocal boss_pid
        previous = boss_tree.selection()
        try:
            actual_pid, own, bosses = scan_bosses(pid)
            boss_tree.delete(*boss_tree.get_children())
            boss_items.clear()
            boss_pid = actual_pid
            for boss in bosses:
                key = str(boss.address)
                boss_items[key] = boss
                boss_tree.insert("", "end", iid=key, values=(boss.name, f"{boss.health:,.0f}", f"{math.dist(own, boss.position):,.0f}", " / ".join(f"{v:.1f}" for v in boss.position)))
            if previous and previous[0] in boss_items:
                boss_tree.selection_set(previous[0])
            status.set(f"현재 보스 {len(bosses)}종을 찾았습니다. 출현하지 않았거나 클라이언트에 로딩되지 않은 보스는 표시되지 않습니다.")
        except (OSError, KeyError, ValueError, CoordinateError) as exc:
            boss_pid = None
            boss_items.clear()
            boss_tree.delete(*boss_tree.get_children())
            show_error(exc)

    def selected_boss_action(move=False):
        try:
            if move:
                require_idle()
            selected = boss_tree.selection()
            if not selected or selected[0] not in boss_items or boss_pid is None:
                raise CoordinateError("목록에서 이동할 보스를 선택해 주세요.")
            boss = boss_items[selected[0]]
            result = boss_action(boss_pid, boss, float(stand_off.get()), float(height.get()), move=move)
            target = result.target if move else result
            for field, value in zip(fields, target):
                field.set(f"{value:.6f}")
            if move:
                begin_verification(result)
            else:
                status.set(f"{boss.name}의 최신 좌표로 목적지를 계산했습니다. 아직 이동하지 않았습니다.")
        except (OSError, KeyError, ValueError, CoordinateError) as exc:
            show_error(exc)

    boss_controls = ttk.Frame(boss_frame)
    boss_controls.pack(fill="x")
    ttk.Button(boss_controls, text="보스 새로고침", command=refresh_bosses).pack(side="left", padx=(0, 8))
    ttk.Button(boss_controls, text="보스 좌표 불러오기", command=selected_boss_action).pack(side="left", padx=(0, 8))
    ttk.Button(boss_controls, text="선택 보스 근처로 이동", command=lambda: selected_boss_action(move=True)).pack(side="left")
    ttk.Label(body, textvariable=movement_status, wraplength=730).pack(anchor="w", pady=(15, 5))
    ttk.Label(body, textvariable=status, wraplength=730).pack(anchor="w", pady=(0, 10))
    ttk.Label(body, text="버튼을 누르면 최대 1초 동안 이동을 적용하고, 쓰기가 끝난 뒤 3초 동안 위치를 확인합니다.", wraplength=730).pack(anchor="w")
    window.after(0, refresh)
    window.after(100, refresh_bosses)
    window.mainloop()


def main():
    parser = argparse.ArgumentParser(description="Roblox 현재 좌표 읽기 및 좌표 입력 도구")
    parser.add_argument("--pid", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--read", action="store_true", help="읽기 전용으로 현재 좌표를 출력하고 종료")
    mode.add_argument("--bosses", action="store_true", help="읽기 전용으로 현재 보스 목록과 좌표를 출력하고 종료")
    args = parser.parse_args()
    try:
        if args.bosses:
            pid, own, bosses = scan_bosses(args.pid)
            print(json.dumps({"pid": pid, "build": process_build(pid), "bosses": [{"name": b.name, "health": b.health, "position": dict(zip("xyz", b.position)), "distance": math.dist(own, b.position), "container": b.container} for b in bosses]}, ensure_ascii=False))
        elif args.read:
            pid, xyz = read_coordinates(args.pid)
            print(json.dumps({"pid": pid, "build": process_build(pid), "position": dict(zip("xyz", xyz))}))
        else:
            gui(args.pid)
    except (OSError, KeyError, ValueError, CoordinateError) as exc:
        print(f"연결 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
