"""Owner-side tested source publication with an explicit visibility setting."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

from bss_github import ROOT,DistributionError,configuration,cli,gh
from package_bss_friend import build,seal,update_archive


def prepare(root=ROOT):
    root=Path(root)
    # Never start a game or import its runner here; run the offline test suite.
    checked=subprocess.run([sys.executable,'-X','utf8','-m','unittest','discover','-s',str(root),'-p','test_bss*.py','-q'],cwd=root)
    if checked.returncode:raise DistributionError('오프라인 검사가 실패하여 배포하지 않았습니다.')
    repo=configuration(root)['repository'];tag='v'+datetime.now().strftime('%Y.%m.%d.%H%M%S')
    folder,_=build()
    state={'schema':1,'tag':tag,'repository':repo}
    (folder/'bss_installed_release.json').write_text(json.dumps(state,indent=2),encoding='utf-8')
    full=seal(folder);update=update_archive(folder)
    from bss_update import validate_archive
    with tempfile.TemporaryDirectory(prefix='bss-package-validation-') as check_root:
        validate_archive(update,check_root)
    release_dir=root/'artifacts'/'github_releases'/tag;release_dir.mkdir(parents=True,exist_ok=False)
    shutil.copy2(full,release_dir/'BeeSwarm_Full.zip');shutil.copy2(update,release_dir/'BeeSwarm_Update.zip')
    raw=update.read_bytes()
    meta=dict(state,update_sha256=hashlib.sha256(raw).hexdigest(),update_bytes=len(raw))
    (release_dir/'bss_release.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
    files=json.loads((folder/'source_manifest.json').read_text('utf-8'))
    files['source_manifest.json']=hashlib.sha256((folder/'source_manifest.json').read_bytes()).hexdigest()
    plan=dict(state,source=str(folder.resolve()),files=files,
              asset_hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in release_dir.iterdir() if p.is_file()},tests_passed=True)
    path=release_dir/'publish_plan.json';path.write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8')
    print('배포 준비 완료:',path)
    return path


def git(args,folder,identity=None):
    env=dict(os.environ,GIT_TERMINAL_PROMPT='0',GCM_INTERACTIVE='Never',GH_PROMPT_DISABLED='1')
    for name in ('GH_TOKEN','GITHUB_TOKEN'):env.pop(name,None)
    prefix=[]
    if identity:
        prefix=['-c','user.name='+identity['login'],'-c','user.email='+str(identity['id'])+'+'+identity['login']+'@users.noreply.github.com']
    helper='!'+shlex.quote(str(Path(cli()).resolve()).replace('\\','/'))+' auth git-credential'
    result=subprocess.run(['git',*prefix,'-c','credential.helper=','-c','credential.helper='+helper,*args],cwd=folder,env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=180)
    if result.returncode:raise DistributionError('Git 배포 단계 실패: '+' '.join(args[:2]))
    return result.stdout.strip()


def publish(plan_path,root=ROOT):
    from bss_update import safe_relative
    root=Path(root);path=Path(plan_path);plan=json.loads(path.read_text('utf-8'));config=configuration(root);repo=config['repository']
    if plan.get('repository')!=repo or not plan.get('tests_passed'):raise DistributionError('검사 완료한 배포 계획이 아닙니다.')
    source=Path(plan['source']);release_dir=path.parent
    for name,digest in plan['files'].items():
        relative=safe_relative(name)
        if hashlib.sha256(source.joinpath(*relative.parts).read_bytes()).hexdigest()!=digest:raise DistributionError('검사 후 배포 소스가 변경됐습니다. 다시 준비하세요.')
    if set(plan['asset_hashes'])!={'BeeSwarm_Full.zip','BeeSwarm_Update.zip','bss_release.json'}:raise DistributionError('배포 자산 목록이 다릅니다.')
    for name,digest in plan['asset_hashes'].items():
        if hashlib.sha256((release_dir/name).read_bytes()).hexdigest()!=digest:raise DistributionError('배포 ZIP이 변경됐습니다.')
    user=gh(['api','user'],root,json_result=True)
    if user.get('login','').casefold()!=repo.split('/')[0].casefold():raise DistributionError('저장소 소유자 계정으로 로그인해야 배포할 수 있습니다.')
    try:info=gh(['repo','view',repo,'--json','isPrivate,nameWithOwner'],root,json_result=True)
    except DistributionError:
        gh(['repo','create',repo,'--private' if config['private'] else '--public','--description','Bee Swarm macro source and updates'],root)
        info=gh(['repo','view',repo,'--json','isPrivate,nameWithOwner'],root,json_result=True)
    if info.get('isPrivate') is not config['private']:raise DistributionError('저장소 공개 범위와 배포 설정이 다릅니다. 자동으로 공개 범위를 바꾸지 않습니다.')
    staging=root/'artifacts'/'bss_github_repo';staging.mkdir(parents=True,exist_ok=True)
    remote='https://github.com/'+repo+'.git'
    if not (staging/'.git').exists():
        git(['init','-b','main'],staging);git(['remote','add','origin',remote],staging)
    elif git(['remote','get-url','origin'],staging)!=remote:raise DistributionError('배포 작업 폴더의 GitHub 대상이 다릅니다.')
    for name in plan['files']:
        target=staging/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source/name,target)
    (staging/'.gitignore').write_text('__pycache__/\nartifacts/\ntools/github/\n.bss-runtime.lock\n*.key\nlicense*\n.env*\n',encoding='utf-8')
    git(['add','--',*plan['files'].keys(),'.gitignore'],staging)
    git(['commit','-m','Release '+plan['tag']],staging,user)
    git(['push','-u','origin','main'],staging)
    commit=git(['rev-parse','HEAD'],staging)
    notes=release_dir/'release_notes.txt'
    notes.write_text(('비공개 업데이트.\n' if config['private'] else '공개 업데이트 · 다운로드와 업데이트에 GitHub 로그인이 필요하지 않습니다.\n')+'기존 설치는 업데이트.bat, 처음 설치는 BeeSwarm_Full.zip을 사용하세요.\n설정·라이선스·기록은 보존합니다. 업데이트 전에 매크로·실행창·폰 연결을 종료하세요.\n오프라인 검사 통과. 실제 게임 동작은 PC별 확인이 필요합니다.\n',encoding='utf-8')
    assets=[str(release_dir/name) for name in plan['asset_hashes']]
    gh(['release','create',plan['tag'],*assets,'--repo',repo,'--target',commit,'--draft','--title',plan['tag'],'--notes-file',str(notes)],root,timeout=180)
    # A draft need not have a published git tag yet. The tag endpoint can
    # return 404 here even though the authenticated release list contains it.
    releases=gh(['api',f'repos/{repo}/releases?per_page=100'],root,json_result=True)
    matching=[r for r in releases if r.get('tag_name')==plan['tag'] and r.get('draft')]
    if len(matching)!=1:raise DistributionError('업로드한 배포 초안을 하나로 확인하지 못했습니다.')
    remote_release=matching[0]
    uploaded={x['name']:x for x in remote_release.get('assets',[])}
    for name,digest in plan['asset_hashes'].items():
        asset=uploaded.get(name,{})
        if asset.get('size')!=(release_dir/name).stat().st_size or asset.get('digest')!='sha256:'+digest:
            raise DistributionError('업로드 검증 실패. 초안 상태로 남겨 두었습니다.')
    gh(['release','edit',plan['tag'],'--repo',repo,'--draft=false','--latest'],root)
    verified=gh(['api',f'repos/{repo}/releases/latest'],root,json_result=True)
    if verified.get('tag_name')!=plan['tag'] or verified.get('draft'):raise DistributionError('최신 배포 상태를 확인하지 못했습니다.')
    print('배포 완료: https://github.com/'+repo+'/releases/latest')
    return verified['html_url']


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--prepare',action='store_true');parser.add_argument('--publish-prepared',type=Path);args=parser.parse_args()
    try:
        path=args.publish_prepared or prepare()
        if not args.prepare:publish(path)
    except (DistributionError,OSError,ValueError) as error:print('배포 중지:',error);raise SystemExit(1)


if __name__=='__main__':main()
