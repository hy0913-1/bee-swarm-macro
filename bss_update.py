"""Versioned private GitHub releases; validate, back up, apply, roll back.

No game input, no automatic restart and no modifications to personal settings.
"""
import argparse
from contextlib import nullcontext
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import re
import shutil
import stat
import tempfile
import zipfile

from bss_github import ROOT,DistributionError,configuration,gh,login,anonymous_channel,public_json,download_public
from bss_install_lock import InstallationLock,InstallationBusy

PROTECTED={'bss_config.json','bss_ui_profiles.json','kl_update_config.json','source_manifest.json',
           'bss_distribution.json','bss_installed_release.json','.bss-runtime.lock'}
PROTECTED_DIRS={'artifacts','compat_profiles','tools','.git','.ssh','__pycache__'}
MAX_ZIP=32*1024*1024;MAX_UNPACKED=64*1024*1024
STATE='bss_installed_release.json'


def safe_relative(name):
    if not isinstance(name,str) or not name or '\\' in name or ':' in name or '\x00' in name:raise DistributionError('업데이트 파일 경로가 잘못되었습니다.')
    p=PurePosixPath(name)
    if p.is_absolute() or any(part in ('','.','..') for part in name.split('/')):raise DistributionError('업데이트 경로가 설치 폴더를 벗어납니다.')
    for part in p.parts:
        if part.rstrip(' .')!=part or re.match(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)',part,re.I):raise DistributionError('Windows에서 사용할 수 없는 업데이트 경로입니다.')
    return p


def protected(name):
    p=safe_relative(name);parts=[s.casefold() for s in p.parts];base=parts[-1]
    return (base in PROTECTED or any(s in PROTECTED_DIRS for s in parts)
            or any('license' in s for s in parts) or base.startswith('.env')
            or base.endswith(('.key','.pem')) or base.endswith('_config.json'))


def destination(root,name):
    relative=safe_relative(name);root=Path(root).resolve();target=root.joinpath(*relative.parts)
    current=root
    for part in relative.parts:
        current=current/part
        if current.is_symlink() or getattr(current,'is_junction',lambda:False)():raise DistributionError('설치 경로에 링크가 있어 업데이트를 중지했습니다.')
    if not target.resolve().is_relative_to(root):raise DistributionError('업데이트 경로가 설치 폴더를 벗어납니다.')
    return target


def validate_archive(archive,root):
    if Path(archive).stat().st_size>MAX_ZIP:raise DistributionError('업데이트 ZIP이 너무 큽니다.')
    with zipfile.ZipFile(archive) as z:
        entries=z.infolist()
        if len(entries)>600 or sum(x.file_size for x in entries)>MAX_UNPACKED:raise DistributionError('업데이트 압축 해제 크기가 예상 범위를 초과했습니다.')
        seen=set();index={}
        for entry in entries:
            safe_relative(entry.filename)
            lower=entry.filename.casefold()
            if lower in seen or entry.is_dir() or stat.S_ISLNK(entry.external_attr>>16):raise DistributionError('중복 경로 또는 링크가 포함된 업데이트입니다.')
            seen.add(lower);index[entry.filename]=entry
        if any(str(parent).casefold() in seen for name in index for parent in PurePosixPath(name).parents if str(parent)!='.'):
            raise DistributionError('파일 경로와 하위 폴더 경로가 충돌합니다.')
        info=index.get('update_manifest.json')
        if info is None or info.file_size>512*1024:raise DistributionError('업데이트 해시 목록이 없습니다.')
        manifest=json.loads(z.read(info))
        if not isinstance(manifest,dict) or not manifest:raise DistributionError('업데이트 해시 목록이 비어 있습니다.')
        if set(index)-set(manifest)-{'update_manifest.json','업데이트_먼저읽기.txt'}:raise DistributionError('해시 목록에 없는 파일이 포함돼 있습니다.')
        payload={}
        for name,digest in manifest.items():
            if protected(name):raise DistributionError('개인 설정·라이선스·기록을 바꾸는 업데이트를 거부했습니다: '+name)
            if name not in index or not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest):raise DistributionError('업데이트 해시 목록이 잘못되었습니다.')
            destination(root,name)
            data=z.read(name)
            if hashlib.sha256(data).hexdigest()!=digest:raise DistributionError('업데이트 파일 해시 불일치: '+name)
            payload[name]=data
    return payload


def atomic_bytes(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    descriptor,name=tempfile.mkstemp(prefix='.bss-new-',dir=path.parent);temporary=Path(name)
    try:
        with os.fdopen(descriptor,'wb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:
        if temporary.exists():temporary.unlink()


def apply_archive(archive,root=ROOT,*,release=None,lock=True,replace=atomic_bytes):
    root=Path(root).resolve()
    with InstallationLock(root,exclusive=True) if lock else nullcontext():
        # Old running versions did not have the shared gate: retain their mutex check.
        if lock:
            from bss_remote import macro_running
            if macro_running():raise InstallationBusy('실행 중인 매크로를 먼저 중지하세요.')
            try:
                phone=json.loads((Path(os.environ['LOCALAPPDATA'])/'BeeSwarmStatus'/'phone-state.json').read_text('utf-8'))
                from bss_reconnect import process_alive
                if phone.get('supervisor') and process_alive(phone['supervisor']):raise InstallationBusy('폰 연결을 종료한 뒤 업데이트하세요.')
            except (FileNotFoundError,KeyError,json.JSONDecodeError):pass
        for journal in (root/'artifacts'/'bss_updates').glob('backup_*/journal.json'):
            prior=json.loads(journal.read_text('utf-8'))
            if prior.get('phase') in ('prepared','rollback_incomplete','restoring'):
                raise DistributionError('이전 업데이트가 중단됐습니다. 이 백업을 확인한 뒤 복구해야 합니다: '+str(journal.parent))
        payload=validate_archive(archive,root)
        if release is not None:payload[STATE]=json.dumps(release,ensure_ascii=False,indent=2).encode('utf-8')
        backup=root/'artifacts'/'bss_updates'/('backup_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        backup.mkdir(parents=True,exist_ok=False);originals={};applied=[]
        for name in payload:
            target=destination(root,name)
            originals[name]=target.read_bytes() if target.exists() else None
            if originals[name] is not None:
                saved=backup/name;saved.parent.mkdir(parents=True,exist_ok=True);saved.write_bytes(originals[name])
        record={'phase':'prepared','files':list(payload),'new_files':[n for n,v in originals.items() if v is None],
                'installed_sha256':{n:hashlib.sha256(v).hexdigest() for n,v in payload.items()},
                'previous_sha256':{n:hashlib.sha256(v).hexdigest() if v is not None else None for n,v in originals.items()}}
        atomic_bytes(backup/'journal.json',json.dumps(record).encode())
        try:
            for name,data in payload.items():
                applied.append(name);replace(destination(root,name),data)
        except Exception as error:
            failures=[]
            for name in reversed(applied):
                try:
                    target=destination(root,name)
                    if originals[name] is None:target.unlink(missing_ok=True)
                    else:atomic_bytes(target,originals[name])
                except OSError:failures.append(name)
            atomic_bytes(backup/'journal.json',json.dumps(dict(record,phase='rollback_incomplete' if failures else 'rolled_back',restore_failed=failures)).encode())
            raise DistributionError('업데이트 실패 · '+('일부 복구 실패. 백업 확인: ' if failures else '이전 파일로 복구했습니다. 백업: ')+str(backup)) from error
        atomic_bytes(backup/'journal.json',json.dumps(dict(record,phase='complete')).encode())
        return backup


def latest(root=ROOT):
    config=configuration(root);repo=config['repository']
    record=public_json(f'https://api.github.com/repos/{repo}/releases/latest') if anonymous_channel(config) else gh(['api',f'repos/{repo}/releases/latest'],root,json_result=True)
    tag=record.get('tag_name','')
    if record.get('draft') or record.get('prerelease') or not re.fullmatch(r'v[0-9][0-9A-Za-z._-]{0,79}',tag):raise DistributionError('안정 배포 버전을 확인하지 못했습니다.')
    names=[a.get('name') for a in record.get('assets',[])]
    if names.count('bss_release.json')!=1 or names.count('BeeSwarm_Update.zip')!=1:raise DistributionError('배포 파일이 아직 준비되지 않았습니다.')
    return repo,tag


def download_asset(repo,tag,name,folder,root):
    limit=65536 if name=='bss_release.json' else MAX_ZIP
    if anonymous_channel(configuration(root)):
        download_public(f'https://github.com/{repo}/releases/download/{tag}/{name}',Path(folder)/name,limit)
    else:gh(['release','download',tag,'--repo',repo,'--pattern',name,'--dir',str(folder)],root)


def update(root=ROOT,check_only=False):
    root=Path(root);repo,tag=latest(root)
    try:installed=json.loads((root/STATE).read_text('utf-8')).get('tag')
    except (FileNotFoundError,json.JSONDecodeError):installed=None
    if installed==tag:return '이미 최신 버전입니다: '+tag
    if check_only:return '새 버전: '+tag+' · 업데이트.bat으로 적용하세요.'
    with tempfile.TemporaryDirectory(prefix='bss-release-') as folder:
        download_asset(repo,tag,'bss_release.json',folder,root)
        path=Path(folder)/'bss_release.json'
        if path.stat().st_size>65536:raise DistributionError('배포 설명 파일이 너무 큽니다.')
        meta=json.loads(path.read_text('utf-8'))
        digest=meta.get('update_sha256','')
        if meta.get('schema')!=1 or meta.get('repository')!=repo or meta.get('tag')!=tag or not re.fullmatch('[0-9a-f]{64}',digest):raise DistributionError('배포 버전과 파일 정보가 일치하지 않습니다.')
        download_asset(repo,tag,'BeeSwarm_Update.zip',folder,root)
        archive=Path(folder)/'BeeSwarm_Update.zip'
        if archive.stat().st_size>MAX_ZIP or archive.stat().st_size!=meta.get('update_bytes') or hashlib.sha256(archive.read_bytes()).hexdigest()!=digest:raise DistributionError('배포 ZIP 크기 또는 해시가 다릅니다. 적용하지 않았습니다.')
        backup=apply_archive(archive,root,release={'schema':1,'tag':tag,'repository':repo})
    return '업데이트 완료: '+tag+'\n백업: '+str(backup)+'\n기존 실행 BAT으로 다시 시작하세요.'


def restore_previous(root=ROOT,*,lock=True):
    root=Path(root).resolve();folder=root/'artifacts'/'bss_updates'
    with InstallationLock(root,exclusive=True) if lock else nullcontext():
        if lock:
            from bss_remote import macro_running
            if macro_running():raise InstallationBusy('실행 중인 매크로를 먼저 중지하세요.')
        journals=sorted(folder.glob('backup_*/journal.json'),reverse=True)
        choices=[(p,json.loads(p.read_text('utf-8'))) for p in journals]
        chosen=next(((p,j) for p,j in choices if j.get('phase') in ('prepared','rollback_incomplete','restoring')),
                    next(((p,j) for p,j in choices if j.get('phase')=='complete'),None))
        if chosen is None:raise DistributionError('복구할 이전 업데이트 백업이 없습니다.')
        journal,record=chosen;payload={}
        for name in record['files']:
            if name!=STATE and protected(name):raise DistributionError('백업에 개인 설정 경로가 있어 복구를 중지했습니다.')
            target=destination(root,name);previous=record['previous_sha256'][name]
            saved=journal.parent/name
            data=saved.read_bytes() if previous is not None else None
            if data is not None and hashlib.sha256(data).hexdigest()!=previous:raise DistributionError('백업 파일 해시가 다릅니다: '+name)
            current=hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else None
            if current not in (previous,record['installed_sha256'][name]):raise DistributionError('업데이트 이후 직접 수정된 파일이 있어 자동 복구를 보류했습니다: '+name)
            payload[name]=data
        record['phase']='restoring';atomic_bytes(journal,json.dumps(record).encode())
        for name,data in payload.items():
            target=destination(root,name)
            if data is None:target.unlink(missing_ok=True)
            else:atomic_bytes(target,data)
        record['phase']='restored';atomic_bytes(journal,json.dumps(record).encode())
    return '이전 버전 복구 완료. 기존 실행 BAT으로 다시 시작하세요.'


def main():
    parser=argparse.ArgumentParser();mode=parser.add_mutually_exclusive_group();mode.add_argument('--login',action='store_true');mode.add_argument('--check',action='store_true');mode.add_argument('--restore',action='store_true');args=parser.parse_args()
    try:
        if args.login:raise SystemExit(login())
        if args.restore:print(restore_previous());return
        print(update(check_only=args.check))
    except (DistributionError,InstallationBusy,OSError,ValueError,zipfile.BadZipFile) as error:print('업데이트 중지:',error);raise SystemExit(1)


if __name__=='__main__':main()
