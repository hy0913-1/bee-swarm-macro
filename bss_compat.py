"""Editable, exact-build UI layouts; no process access or automatic updates."""
import json
from functools import lru_cache
from pathlib import Path

UI_PROFILES = Path(__file__).resolve().parent/'bss_ui_profiles.json'


@lru_cache(maxsize=8)
def _load(path, modified_ns, size):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def text_offset(build, kind, label_default=None, path=UI_PROFILES):
    stat=path.stat()
    data=_load(str(path),stat.st_mtime_ns,stat.st_size)
    if data.get('schema') != 1 or not isinstance(data.get('builds'),dict):
        raise ValueError('UI 호환 파일 구조를 확인하세요.')
    layout=data['builds'].get(build,{})
    value=layout.get(kind)
    if value is None:
        # Friend imports can carry all three UI layouts in one exact-build
        # profile. Existing per-PC UI overrides always take precedence.
        from kl_compat_updates import load_profile
        profile=load_profile(build,fetch=False)
        if profile is not None:
            value=profile.get('ui',{}).get(kind)
    if value is None and kind=='TextLabel':
        value=label_default
    if type(value) is not int or not 0 < value < 65536:
        raise ValueError(f'UI 호환 설정 미확인: {build} / {kind}. bss_ui_profiles.json을 확인하세요.')
    return value
