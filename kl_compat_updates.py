"""Install data-only, publisher-reviewed profiles for this macro's supported ABI."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
LOCAL = Path(os.environ.get('LOCALAPPDATA', str(ROOT))) / 'KingLegacyStatus' / 'compat'
LOCK = threading.RLock()
LAST_CHECK = {}
FEATURES = {'coordinates', 'quest_ui', 'combat_hold', 'sea_hold'}
PHYSICS_LAYOUTS = {'version-a6be0dc9d0dd480e': (124,196,268)}


def physics_state_offsets(build):
    """Code-reviewed layouts only; a JSON file cannot select arbitrary write spans."""
    return PHYSICS_LAYOUTS.get(build,(116,188,260))


class UpdateError(ValueError):
    pass


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f'.{os.getpid()}.{threading.get_ident()}.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def validate_profile(data, build):
    if not re.fullmatch(r'version-[0-9a-f]{16}', build or '') or data.get('build') != build:
        raise UpdateError('호환 파일의 Roblox 버전이 다릅니다.')
    template = json.loads((ROOT / 'kl_offsets_4ea8e85481e34f46.json').read_text('utf-8'))
    for section in ('coordinates', 'leveling'):
        values = data.get(section)
        if not isinstance(values, dict):
            raise UpdateError('호환 파일의 구조가 잘못되었습니다.')
        for group, fields in template[section].items():
            if not isinstance(values.get(group), dict) or not fields.keys() <= values[group].keys():
                raise UpdateError(f'호환 파일 필드 누락: {section}.{group}')
        if any(type(v) is not int or not 0 < v < 0x40000000
               for fields in values.values() if isinstance(fields, dict) for v in fields.values()):
            raise UpdateError('유효하지 않은 메모리 구조 값입니다.')
    primitive = data['coordinates']['Primitive']
    position = primitive['Position']
    if (primitive['Rotation'] != position-36 or primitive['AssemblyLinearVelocity'] != position+12
            or primitive['AssemblyAngularVelocity'] != position+24
            or data['coordinates']['PhysicsState'] != dict(zip(('Pose0','Pose1','Pose2'),physics_state_offsets(build)))):
        raise UpdateError('새 물리 구조에는 매크로 코드 업데이트가 필요합니다.')
    return data


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def download(url, expected_host=None):
    parsed = urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise UpdateError('호환 파일 배포 주소는 HTTPS여야 합니다.')
    if expected_host and parsed.hostname != expected_host:
        raise UpdateError('호환 파일은 설정한 배포 서버에서만 받습니다.')
    with urlopen(Request(url, headers={'User-Agent':'KingLegacyCompat/1'}), timeout=4) as response:
        final = urlparse(response.geturl())
        if final.scheme != 'https' or final.hostname != parsed.hostname:
            raise UpdateError('다른 배포 서버로의 이동을 차단했습니다.')
        raw = response.read(1024*1024+1)
    if len(raw) > 1024*1024:
        raise UpdateError('호환 파일 용량이 너무 큽니다.')
    return raw


def status(message, build=None):
    atomic_json(LOCAL/'status.json', {'build':build, 'message':message, 'updated':time.time()})


def summary():
    try:
        config = json.loads((ROOT/'kl_update_config.json').read_text('utf-8'))
        if not config.get('enabled', True):
            return '자동 호환 업데이트 꺼짐'
        if not config.get('manifest_url'):
            return '자동 호환 업데이트 · 원격 배포 주소 미설정'
        return json.loads((LOCAL/'status.json').read_text('utf-8'))['message']
    except (OSError, ValueError, KeyError, TypeError):
        return '자동 호환 업데이트 · 확인 대기'


def load_profile(build, *, fetch=True):
    """Never execute downloaded code; cache only complete, hash-checked JSON profiles."""
    if not re.fullmatch(r'version-[0-9a-f]{16}', build or ''):
        return None
    with LOCK:
        # Portable, data-only source distribution. An exact-build local profile
        # is validated with the same complete schema as the existing cache.
        portable = ROOT/'compat_profiles'/(build+'.json')
        if portable.is_file():
            return validate_profile(json.loads(portable.read_text('utf-8')), build)
        cached = LOCAL/(build+'.json')
        if cached.is_file():
            envelope = json.loads(cached.read_text('utf-8'))
            raw = envelope['json'].encode('utf-8')
            if digest(raw) != envelope['sha256']:
                raise UpdateError('저장된 호환 파일 검증에 실패했습니다.')
            return validate_profile(json.loads(raw), build)
        if not fetch or time.monotonic()-LAST_CHECK.get(build, -1e9) < 60:
            return None
        LAST_CHECK[build] = time.monotonic()
        try:
            config = json.loads((ROOT/'kl_update_config.json').read_text('utf-8'))
            if not config.get('enabled', True):
                return None
            url = config.get('manifest_url')
            if not url:
                status('호환 업데이트 대기 · 원격 배포 주소 미설정', build)
                return None
            manifest = json.loads(download(url))
            if manifest.get('schema') != 1:
                raise UpdateError('지원하지 않는 배포 목록입니다.')
            entry = manifest.get('builds', {}).get(build)
            if not entry:
                status('새 Roblox 버전 · 검증된 호환 파일 배포 대기', build)
                return None
            if (entry.get('abi') != 1 or entry.get('reviewed') is not True
                    or not FEATURES <= set(entry.get('tested_features', []))):
                raise UpdateError('필수 기능 검증 기록이 없는 호환 파일입니다.')
            raw = download(entry['url'], urlparse(url).hostname)
            if digest(raw) != entry.get('sha256'):
                raise UpdateError('다운로드한 호환 파일의 SHA-256이 다릅니다.')
            profile = validate_profile(json.loads(raw), build)
            atomic_json(cached, {'sha256':digest(raw), 'json':raw.decode('utf-8'), 'source':url})
            status('호환 파일 설치 완료 · 게임 상태 검증 후 재개', build)
            return profile
        except (OSError, ValueError, KeyError, TypeError) as exc:
            status('호환 업데이트 보류 · '+str(exc)[:150], build)
            return None
