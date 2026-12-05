"""GitHub CLI transport: credentials stay in each user's own gh login store."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.request import Request,urlopen,build_opener,HTTPRedirectHandler
from urllib.parse import urlsplit
from urllib.error import HTTPError
import zipfile

ROOT=Path(__file__).resolve().parent
DEFAULT_REPOSITORY='hy0913-1/bee-swarm-macro'
GH_VERSION='2.106.1'
GH_URL=f'https://github.com/cli/cli/releases/download/v{GH_VERSION}/gh_{GH_VERSION}_windows_amd64.zip'
GH_SHA256='13a7ffb0aee8d0a172a6749916dd6d7b6b5013d4c3b08ef0533c6be769f61425'


class DistributionError(RuntimeError):pass


def configuration(root=ROOT):
    path=Path(root)/'bss_distribution.json'
    data=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'schema':1,'repository':DEFAULT_REPOSITORY,'private':False}
    if data.get('schema')!=1 or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}',data.get('repository','')):
        raise DistributionError('bss_distribution.json의 저장소 설정을 확인하세요.')
    if type(data.get('private')) is not bool:raise DistributionError('저장소 공개 범위 설정이 올바르지 않습니다.')
    return data


def anonymous_channel(config):
    # The owner's channel is now public. Old installations keep their personal
    # distribution JSON, so recognize its previous private flag without login.
    return config['private'] is False or config['repository']==DEFAULT_REPOSITORY


def public_url(url):
    parsed=urlsplit(url);host=parsed.hostname or ''
    if parsed.scheme!='https' or parsed.username or parsed.password or parsed.port not in (None,443) or not (
            host in ('github.com','api.github.com') or host.endswith('.githubusercontent.com')):
        raise DistributionError('GitHub 공식 다운로드 주소가 아닙니다.')
    return url


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self,request,fp,code,msg,headers,newurl):
        public_url(newurl)
        return super().redirect_request(request,fp,code,msg,headers,newurl)


def public_bytes(url,limit):
    public_url(url)
    request=Request(url,headers={'User-Agent':'BeeSwarm-Public-Updater','Accept':'application/vnd.github+json' if urlsplit(url).hostname=='api.github.com' else 'application/octet-stream'})
    try:
        with build_opener(GitHubRedirect()).open(request,timeout=45) as response:
            public_url(response.geturl());data=response.read(limit+1)
    except HTTPError as error:
        message='GitHub 요청 한도에 도달했습니다. 잠시 후 다시 시도하세요.' if error.code in (403,429) else '공개 배포 파일을 받지 못했습니다. 네트워크와 배포 주소를 확인하세요.'
        raise DistributionError(message) from error
    if len(data)>limit:raise DistributionError('다운로드 크기가 예상 범위를 초과했습니다.')
    return data


def public_json(url):return json.loads(public_bytes(url,2*1024*1024))


def download_public(url,path,limit):
    Path(path).write_bytes(public_bytes(url,limit))


def install_cli(root=ROOT):
    target=Path(root)/'tools'/'github'/'gh.exe'
    if target.is_file():return target
    target.parent.mkdir(parents=True,exist_ok=True)
    # Download a pinned official release, check its published SHA256, extract
    # only the one executable. Never execute code from an unverified archive.
    with tempfile.TemporaryDirectory(prefix='bss-gh-') as folder:
        archive=Path(folder)/'gh.zip';digest=hashlib.sha256();size=0
        request=Request(GH_URL,headers={'User-Agent':'BeeSwarm-Distribution'})
        with urlopen(request,timeout=45) as response,archive.open('wb') as stream:
            while chunk:=response.read(65536):
                size+=len(chunk)
                if size>32*1024*1024:raise DistributionError('GitHub CLI 다운로드 크기가 예상 범위를 초과했습니다.')
                digest.update(chunk);stream.write(chunk)
        if digest.hexdigest()!=GH_SHA256:raise DistributionError('GitHub CLI 파일 해시가 다릅니다. 실행하지 않습니다.')
        with zipfile.ZipFile(archive) as z:
            matches=[n for n in z.namelist() if n.replace('\\','/').endswith('bin/gh.exe')]
            if len(matches)!=1:raise DistributionError('GitHub CLI ZIP 구조를 확인하지 못했습니다.')
            staged=Path(folder)/'gh.exe';staged.write_bytes(z.read(matches[0]))
        temporary=target.with_suffix('.download');shutil.copy2(staged,temporary);temporary.replace(target)
    return target


def cli(root=ROOT):
    local=Path(root)/'tools'/'github'/'gh.exe'
    found=local if local.is_file() else shutil.which('gh')
    if not found:raise DistributionError('먼저 08_GitHub_로그인.bat을 실행하세요. GitHub CLI 최초 준비와 로그인이 필요합니다.')
    return str(found)


def gh(args,root=ROOT,*,timeout=90,json_result=False):
    env=dict(os.environ,GH_PROMPT_DISABLED='1',GH_HOST='github.com')
    # Ignore cross-service tokens inherited from a terminal. Each PC signs in
    # through gh; no token is copied into configs, source, ZIPs or command lines.
    for name in ('GH_TOKEN','GITHUB_TOKEN','GH_ENTERPRISE_TOKEN','GITHUB_ENTERPRISE_TOKEN'):env.pop(name,None)
    try:result=subprocess.run([cli(root),*args],cwd=root,env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=timeout)
    except subprocess.TimeoutExpired as error:raise DistributionError('GitHub 요청 시간이 초과됐습니다. 네트워크를 확인하세요.') from error
    if result.returncode:
        # Do not echo arbitrary command output, credentials, private links or tokens.
        raise DistributionError('GitHub 요청 실패. 로그인·저장소 초대 수락·네트워크를 확인하세요. 명령: '+' '.join(args[:2]))
    return json.loads(result.stdout) if json_result else result.stdout.strip()


def login(root=ROOT):
    executable=install_cli(root)
    env=dict(os.environ)
    for name in ('GH_TOKEN','GITHUB_TOKEN','GH_ENTERPRISE_TOKEN','GITHUB_ENTERPRISE_TOKEN'):env.pop(name,None)
    # Interactive device flow; the user approves their own account in a browser.
    return subprocess.call([str(executable),'auth','login','--hostname','github.com','--git-protocol','https','--web','--skip-ssh-key'],cwd=root,env=env)
