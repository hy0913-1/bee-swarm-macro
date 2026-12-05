"""Build a portable source ZIP from an explicit allowlist; never copy runtime data."""
import hashlib
import json
from pathlib import Path
import shutil
import zipfile
from datetime import datetime

ROOT=Path(__file__).resolve().parent
BUNDLED_PROFILES=('version-2c6fd5e09aaf4cfa','version-a6be0dc9d0dd480e')
SOURCES=(
    'bss_continuous_walk.py',
    'bss_quest_selection.py',
    'bss_github.py','bss_update.py','bss_publish.py','bss_install_lock.py','bss_distribution.json',
    'bss_advanced.py','bss_advanced_reader.py','bss_ant_amulet.py','bss_token_policy.py',
    'bss_observability.py','bss_mythic.py','bss_sprinkler.py',
    'bss_item_actions.py','bss_item_io.py','bss_post35.py',
    'bss_gui.py','bss_macro.py','bss_reader.py','bss_progression.py','bss_gathering.py',
    'bss_survival.py','bss_position_hold.py','bss_mondo.py','bss_phone.py','bss_session.py',
    'bss_input.py','bss_pc_setup.py','bss_version_manager.py','bss_compat.py','bss_ui_profiles.json','bss_mondo_fight.py','bss_repeat.py','bss_mob_hover.py','bss_corner_kite.py',
    'bss_gear_catalog.py','bss_manual_gear.py','bss_activity.py','bss_commando.py','bss_remote.py','bss_phone_ui.py','bss_flowers.py','bss_navigation.py','bss_equipment.py','bss_runtime.py','bss_connection.py',
    'bss_strategy.py','bss_growth_knowledge.json','bss_color_fields.py','bss_reconnect.py','bss_resilience.py','bss_wealth_clock.py','bss_quest_refresh.py','bss_quest_balance.py','벌떼_폰조작.bat',
    'kl_coordinates.py','kl_compat_updates.py','kl_combat.py','kl_ui.py','kl_atomic.py','kl_screen_view.py',
    'kl_coordinate_offsets.json','kl_leveling_offsets.json',
    'kl_offsets_f0ea5da9412f4e35.json','kl_offsets_4ea8e85481e34f46.json',
    'package_bss_friend.py','README_BSS_FRIEND.ko.md','BSS_VERSION_GUIDE.ko.md',
    '벌떼_매크로_실행.bat','벌떼_매크로_중지.bat','벌떼_폰보기.bat','벌떼_폰보기_중지.bat',
)
CONFIG_KEYS=(
    'token_hive_profile',
    'ant_amulet_stat_weights',
    'advanced_progression_enabled','balloon_conversion_enabled','balloon_interval_seconds','balloon_timeout',
    'ant_automation_enabled','planter_automation_enabled','planter_consumable_interval','quest_boosters_enabled',
    'free_dispenser_enabled','field_bosses_enabled','field_boss_timeout','sprout_automation_enabled','token_priority_enabled',
    'sprinkler_enabled','quest_watchdog_seconds','boss_efficiency_enabled','mythic_priority_enabled',
    'full_ratio','physics_move','token_walk_radius','field_edge_margin','monster_avoidance',
    'monster_safe_distance','monster_evade_trigger','retreat_health_ratio','resume_health_ratio',
    'fallback_field','honey_reserve','shop_check_seconds','quest_npcs','initial_quest_npc',
    'excluded_fields','minimum_bees','hunt_monsters','monster_fields','navigation_timeout',
    'no_progress_seconds','shop_names','mondo_loot_enabled','passive_avoid_fields','repeat_quest_npcs',
    'preferred_color_fields','mob_hover_fields','mob_hover_height',
    'color_routing_mode','color_field_candidates',
    'compare_35_fields_enabled','wealth_clock_enabled','commando_enabled','commando_interval','commando_timeout',
    'quest_auto_refresh_enabled',
    'mondo_gather_enabled','mondo_gather_clearance',
    'mob_hover_heights',
    'priority_quest_npc',
    'quest_balance_enabled','quest_balance_mode','brown_quest_slice_seconds','black_quest_slice_seconds',
    'corner_kite_fields','corner_kite_trigger','corner_kite_margin','auto_recover_enabled','auto_reconnect_enabled','prevent_system_sleep',
)


def friend_config(original):
    result={key:original[key] for key in CONFIG_KEYS if key in original}
    result.update(account='',private_server_url='',private_server_only=True,private_server_job_id='',
                  auto_buy=False,purchase_goals=[],ui_click_delay_ms=40,npc_hover_delay_ms=35,
                  gather_click_interval=.3,notes='친구 PC에서 현재 계정과 브섭을 직접 등록하세요. 장비 구매 꺼짐.')
    result.update(auto_recover_enabled=True,auto_reconnect_enabled=True,prevent_system_sleep=True,
                  mondo_fight_enabled=True,mondo_loot_enabled=True,mondo_attack_distance=22,
                  mondo_fight_timeout=600,mondo_no_damage_seconds=90)
    return result


def seal(folder):
    files=[p for p in sorted(folder.rglob('*')) if p.is_file() and '__pycache__' not in p.parts
           and 'artifacts' not in p.relative_to(folder).parts and p.name!='source_manifest.json']
    manifest={str(p.relative_to(folder)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    (folder/'source_manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    archive=folder.with_suffix('.zip')
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for p in files+[folder/'source_manifest.json']:
            z.write(p,str(Path(folder.name)/p.relative_to(folder)))
    return archive


def update_archive(folder):
    """Extract INTO the old folder: never replace settings, licenses or journals."""
    protected={'bss_config.json','bss_ui_profiles.json','kl_update_config.json','source_manifest.json',
               'bss_distribution.json','bss_installed_release.json'}
    archive=folder.with_name(folder.name+'_UpdateOnly.zip')
    manifest={}
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(folder.rglob('*')):
            if not p.is_file():continue
            relative=p.relative_to(folder)
            new_profile=relative.as_posix()=='version_imports/version-a6be0dc9d0dd480e.json'
            if (p.name in protected or p.suffix.lower()=='.json' and p.name!='bss_growth_knowledge.json' and not new_profile
                    or any(part in ('__pycache__','artifacts','compat_profiles','tools') for part in relative.parts)):
                continue
            # Source pack itself is an allowlist; no owner runtime files exist.
            if 'license' in p.name.casefold():continue
            z.write(p,str(relative))
            manifest[str(relative).replace('\\','/')]=hashlib.sha256(p.read_bytes()).hexdigest()
        z.writestr('업데이트_먼저읽기.txt','매크로와 폰 연결을 모두 중지하고 기존 폴더 전체를 백업하세요.\n이 ZIP 내용물을 기존 매크로 폴더 안에 덮어씁니다.\n설정·UI 호환값·버전 프로필·라이선스·artifacts 기록은 ZIP에 없으므로 유지됩니다.\n05_복구기능_켜기.bat을 한 번 실행하고 기존 실행 BAT으로 시작하세요.\n폰 연결을 다시 켜고 조작 주소 복사로 새 주소를 여세요. /view 주소는 보기 전용입니다.\n사진과 같은 version-a6be0dc9d0dd480e이면 Roblox를 한 개 켠 뒤 07_현재버전_호환적용.bat을 실행하세요. 기존 프로필은 백업 후 적용합니다. 실제 벌떼 이동/퀘스트는 별도 확인이 필요합니다.\n버전 오류가 있으면 06_버전관리.bat에서 현재 빌드 확인 → 진단/빈 템플릿 저장 → 제작자가 완성한 JSON 검사·적용을 진행하세요.\n적용 후 매크로/폰 프로그램을 다시 열고 02번 읽기 진단부터 실행하세요.\n다른 Roblox 빌드의 호환값을 추측해서 바꾸는 업데이트가 아닙니다.\n새로 설치하는 PC에는 전체 소스 ZIP을 사용하세요.\n')
        z.writestr('update_manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
    return archive


def build():
    label='BeeSwarm_Friend_Source_'+datetime.now().strftime('%Y%m%d_%H%M%S')
    folder=ROOT/'artifacts'/label;folder.mkdir(parents=True,exist_ok=False)
    for name in SOURCES:
        shutil.copy2(ROOT/name,folder/name)
    for path in sorted(ROOT.glob('test_bss*.py')):
        shutil.copy2(path,folder/path.name)
    shutil.copy2(ROOT/'README_BSS_FRIEND.ko.md',folder/'먼저_읽어주세요.md')
    (folder/'compat_profiles').mkdir()
    for build in BUNDLED_PROFILES:
        profile=ROOT/'compat_profiles'/(build+'.json')
        shutil.copy2(profile,folder/'compat_profiles'/profile.name)
    (folder/'version_imports').mkdir()
    shutil.copy2(ROOT/'compat_profiles'/'version-a6be0dc9d0dd480e.json',folder/'version_imports'/'version-a6be0dc9d0dd480e.json')
    (folder/'tools').mkdir()
    (folder/'tools'/'README.txt').write_text('선택 사항: Cloudflare 공식 Windows 64비트 실행 파일을 cloudflared.exe라는 이름으로 여기에 둡니다.\n',encoding='utf-8')
    config=json.loads((ROOT/'bss_config.json').read_text(encoding='utf-8'))
    (folder/'bss_config.json').write_text(json.dumps(friend_config(config),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (folder/'kl_update_config.json').write_text('{"enabled": false, "manifest_url": ""}\n',encoding='utf-8')
    (folder/'requirements.txt').write_text('Pillow==13.0.0\n',encoding='utf-8')
    tests=' '.join(p.stem for p in sorted(folder.glob('test_bss*.py')))
    commands={
        '01_필요패키지_설치.bat':'python -m pip install -r requirements.txt',
        '02_버전_해상도_진단.bat':'python -X utf8 bss_pc_setup.py --diagnose',
        '03_친구PC_입력설정.bat':'python -X utf8 bss_pc_setup.py',
        '04_오프라인_검증.bat':'python -X utf8 -m unittest '+tests+' -q',
        '05_복구기능_켜기.bat':'python -X utf8 bss_pc_setup.py --enable-recovery',
        '06_버전관리.bat':'python -X utf8 bss_version_manager.py',
        '07_현재버전_호환적용.bat':'python -X utf8 bss_version_manager.py --install "version_imports\\version-a6be0dc9d0dd480e.json"',
        '08_GitHub_로그인.bat':'python -X utf8 bss_update.py --login',
        '업데이트.bat':'python -X utf8 bss_update.py',
        '업데이트_확인.bat':'python -X utf8 bss_update.py --check',
        '이전버전_복구.bat':'python -X utf8 bss_update.py --restore',
        '개발자_배포.bat':'python -X utf8 bss_publish.py',
    }
    for name,command in commands.items():
        (folder/name).write_bytes(('@echo off\r\nchcp 65001 >nul\r\ncd /d "%~dp0"\r\n'+command+'\r\npause\r\n').encode('utf-8'))
    from bss_github import configuration
    access=('이 배포 채널은 공개입니다. 다운로드·업데이트에 GitHub 가입·로그인·친구 초대·CLI 설치가 필요하지 않습니다.\n'
            if not configuration()['private'] else '비공개 배포: 초대를 수락한 뒤 08_GitHub_로그인.bat으로 자신의 계정에 로그인하세요.\n')
    (folder/'GitHub_업데이트_안내.txt').write_text(access+'처음 설치는 BeeSwarm_Full.zip을 사용하세요.\n다음부터는 매크로·실행창·폰 연결을 모두 종료하고 업데이트.bat을 실행하세요.\n업데이트_확인.bat은 새 버전만 확인합니다. 이전버전_복구.bat은 마지막 업데이트 백업을 되돌립니다.\n퀘스트 선택: 게임 퀘스트 목록을 열고 현재 계정 확인 → 자동/NPC 지정/퀘스트 지정 중 선택 → 시작.\nNPC 지정은 같은 NPC의 다음 퀘스트까지 이어갑니다. 퀘스트 지정은 해당 보상을 받은 뒤 대기합니다.\n목록에 없거나 직접 진행해야 하는 목표는 다른 퀘스트로 바꾸지 않고 대기합니다. 선택 변경은 중지 후 적용하세요.\n설정·라이선스·아이템 사용 기록·호환 프로필은 덮어쓰지 않습니다. 직접 고친 소스는 업데이트 백업에 남습니다.\n공유판에는 제작자 인증 토큰을 넣지 않습니다.\n개발자_배포.bat은 저장소 소유자 전용이며 배포할 때는 소유자 GitHub 로그인이 필요합니다.\nGitHub 소프트웨어 업데이트와 Roblox 빌드 호환 검증은 별개입니다.\n',encoding='utf-8')
    return folder,seal(folder)


if __name__=='__main__':
    folder,archive=build();print(folder);print(archive)
