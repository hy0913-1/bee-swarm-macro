"""Local, data-only compatibility workflow. Never sends input or writes game memory."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import uuid

import kl_compat_updates as compat

ROOT = Path(__file__).resolve().parent
REFERENCE = ROOT/'compat_profiles'/'version-2c6fd5e09aaf4cfa.json'
UI_KINDS = ('TextLabel','TextButton','TextBox')
MAX_SIZE = 1024*1024


def build_name(value):
    if not isinstance(value,str) or not re.fullmatch(r'version-[0-9a-f]{16}',value):
        raise ValueError('Roblox 버전은 version- 뒤에 소문자 16진수 16자리여야 합니다.')
    return value


def unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ValueError('중복 JSON 키: '+key)
        result[key]=value
    return result


def read_json(path):
    raw=Path(path).read_bytes()
    if len(raw)>MAX_SIZE:raise ValueError('호환 파일은 1MB 이하여야 합니다.')
    return json.loads(raw.decode('utf-8-sig'),object_pairs_hook=unique_object)


def make_template(build):
    build_name(build)
    reference=read_json(REFERENCE)
    # A new build starts empty. Never relabel old addresses as compatible.
    result={'build':build,'notes':'해당 빌드에서 검증한 값만 입력하세요. null은 미확인이며 적용되지 않습니다.'}
    for section in ('coordinates','leveling'):
        result[section]={group:{key:None for key in fields}
                         for group,fields in reference[section].items()}
    result['ui']={kind:None for kind in UI_KINDS}
    return result


def validate_bundle(data,expected_build):
    build_name(expected_build)
    if not isinstance(data,dict) or data.get('build')!=expected_build:
        raise ValueError('현재 선택한 Roblox 버전과 호환 파일의 build가 다릅니다.')
    reference=read_json(REFERENCE)
    for section in ('coordinates','leveling'):
        groups=data.get(section)
        if not isinstance(groups,dict):raise ValueError(section+' 항목이 없습니다.')
        for group,fields in reference[section].items():
            values=groups.get(group)
            if not isinstance(values,dict) or not fields.keys()<=values.keys():
                raise ValueError(f'필수 항목 누락: {section}.{group}')
        for group,fields in groups.items():
            if not isinstance(fields,dict):raise ValueError(f'{section}.{group}: 객체가 필요합니다.')
            for key,value in fields.items():
                if type(value) is not int or not 0<value<0x40000000:
                    raise ValueError(f'미확인 또는 잘못된 값: {section}.{group}.{key}')
    ui=data.get('ui')
    if not isinstance(ui,dict):raise ValueError('ui에 TextLabel·TextButton·TextBox가 모두 필요합니다.')
    for kind in UI_KINDS:
        if type(ui.get(kind)) is not int or not 0<ui[kind]<65536:
            raise ValueError('미확인 또는 잘못된 UI 값: '+kind)
    if data['leveling']['TextLabel']['ContentText']!=ui['TextLabel']:
        raise ValueError('leveling.TextLabel.ContentText와 ui.TextLabel 값이 서로 다릅니다.')
    # Retain the macro's existing ABI/physics constraints. Passing this is a
    # format check, never proof that new offsets work in the live game.
    return compat.validate_profile(data,expected_build)


def installed_ui_conflicts(data,root):
    path=root/'bss_ui_profiles.json'
    if not path.exists():return []
    config=read_json(path)
    if not isinstance(config,dict) or config.get('schema')!=1 or not isinstance(config.get('builds'),dict):
        raise ValueError('기존 bss_ui_profiles.json 구조를 먼저 확인하세요. 덮어쓰지 않았습니다.')
    existing=config['builds'].get(data['build'],{})
    if not isinstance(existing,dict):raise ValueError('기존 빌드의 UI 설정 구조가 잘못되었습니다.')
    return [kind for kind in UI_KINDS if kind in existing and existing[kind]!=data['ui'][kind]]


def check_file(source,expected_build,root=ROOT):
    root=Path(root)
    data=validate_bundle(read_json(source),expected_build)
    conflicts=installed_ui_conflicts(data,root)
    if conflicts:
        raise ValueError('기존 UI 설정과 충돌: '+', '.join(conflicts)+
                         '. bss_ui_profiles.json을 보존했습니다. 제작자에게 두 파일을 함께 확인받으세요.')
    import kl_coordinates as coord
    if expected_build in coord.SUPPORTED_BUILDS:
        raise ValueError('이 빌드는 내장 호환값을 사용합니다. 별도 프로필로 덮을 수 없습니다.')
    return data


def install_file(source,expected_build,root=ROOT):
    root=Path(root)
    data=check_file(source,expected_build,root)
    folder=root/'compat_profiles';folder.mkdir(exist_ok=True,parents=True)
    destination=folder/(expected_build+'.json')
    raw=(json.dumps(data,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    checksum=hashlib.sha256(raw).hexdigest()
    if destination.exists() and destination.read_bytes()==raw:
        return {'build':expected_build,'path':str(destination),'sha256':checksum,'changed':False,'backup':None}
    backup=None
    if destination.exists():
        backups=folder/'backups';backups.mkdir(exist_ok=True)
        backup=backups/(expected_build+'_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:8]+'.json')
        shutil.copy2(destination,backup)
    temporary=folder/('.profile_'+uuid.uuid4().hex+'.tmp')
    try:
        temporary.write_bytes(raw)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {'build':expected_build,'path':str(destination),'sha256':checksum,'changed':True,
            'backup':str(backup) if backup else None}


def status(root=ROOT):
    """Only process executable metadata and local JSON; no memory layout needed."""
    import kl_coordinates as coord
    root=Path(root)
    profiles=sorted(p.stem for p in (root/'compat_profiles').glob('version-*.json')
                    if re.fullmatch(r'version-[0-9a-f]{16}',p.stem))
    result={'mode':'metadata_only','input_sent':False,'memory_written':False,
            'bundled_profiles':profiles,'build':None,'profile_present':False}
    try:
        pid=coord.find_pid();build=build_name(coord.process_build(pid))
        result['build']=build
        result['profile_present']=build in profiles or build in coord.SUPPORTED_BUILDS
        if not result['profile_present']:
            result['message']='이 버전의 로컬 호환 데이터가 없습니다. 빈 템플릿을 제작자에게 전달하세요.'
        else:
            result['message']='로컬 데이터가 있습니다. 실제 판독 여부는 02_버전_해상도_진단.bat으로 확인하세요.'
            profile=root/'compat_profiles'/(build+'.json')
            if profile.exists():result['validation']=read_json(profile).get('verification',{})
    except Exception as exc:result.update(message=str(exc),error_type=type(exc).__name__)
    return result


def save_json(path,data):
    path=Path(path);path.parent.mkdir(exist_ok=True,parents=True)
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def window():
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    app=tk.Tk();app.title('벌떼 · 친구 PC 버전 관리');app.geometry('790x660')
    frame=ttk.Frame(app,padding=16);frame.pack(fill='both',expand=True)
    ttk.Label(frame,text='현재 Roblox 버전 확인 · 호환 파일 적용',font=('',13,'bold')).pack(anchor='w')
    ttk.Label(frame,text='게임 입력·매크로 실행 없이 확인합니다. 적용 전 매크로와 폰 연결은 중지하세요.\n버전명만 바꾸는 자동 변환은 아닙니다. 해당 버전의 검증된 구조 값이 필요합니다.',wraplength=750).pack(anchor='w',pady=8)
    build=tk.StringVar();report={};pending={}
    row=ttk.Frame(frame);row.pack(fill='x')
    ttk.Label(row,text='Roblox 빌드: ').pack(side='left')
    ttk.Entry(row,textvariable=build,width=43).pack(side='left')
    box=tk.Text(frame,height=19,wrap='word');box.pack(fill='both',expand=True,pady=10)
    def show(text):
        box.configure(state='normal');box.delete('1.0','end');box.insert('1.0',text);box.configure(state='disabled')
    def clear_pending(*_):
        pending.clear();apply.configure(state='disabled')
    def refresh():
        clear_pending();report.clear();report.update(status());build.set(report.get('build') or '')
        show(json.dumps(report,ensure_ascii=False,indent=2)+'\n\n호환 데이터 존재는 실제 동작 검증을 뜻하지 않습니다.')
    def export_report():
        path=filedialog.asksaveasfilename(parent=app,initialfile='bss_version_report.json',defaultextension='.json')
        if path:save_json(path,report);messagebox.showinfo('저장 완료','이 진단 파일을 제작자에게 전달하세요.',parent=app)
    def export_template():
        try:data=make_template(build.get().strip())
        except Exception as exc:messagebox.showerror('버전 확인',str(exc),parent=app);return
        path=filedialog.asksaveasfilename(parent=app,initialfile=data['build']+'.template.json',defaultextension='.json')
        if path:save_json(path,data);messagebox.showinfo('빈 템플릿 저장','값이 전부 null인 작성용 파일입니다. 이 상태로는 적용할 수 없습니다.\n해당 빌드의 구조를 확인할 수 있는 제작자에게 전달하세요.',parent=app)
    def choose():
        clear_pending()
        path=filedialog.askopenfilename(parent=app,filetypes=[('호환 JSON','*.json')])
        if not path:return
        try:
            expected=build_name(build.get().strip());data=check_file(path,expected)
            raw=Path(path).read_bytes()
            pending.update(path=path,build=expected,sha256=hashlib.sha256(raw).hexdigest())
            show('파일: '+path+'\n빌드: '+expected+'\nSHA-256: '+pending['sha256']+
                 '\n\n형식 검사 통과. 실제 게임에서의 정확성은 아직 확인하지 않았습니다.'+
                 '\n적용 시 이 빌드의 compat_profiles JSON 하나만 저장합니다. 기존 파일은 백업합니다.'+
                 '\n설정·UI 사용자 설정·라이선스·구매/활동 기록은 변경하지 않습니다.'+
                 '\n\n적용 후 모든 매크로/폰 프로그램을 다시 열고 02번 읽기 진단부터 실행하세요.')
            apply.configure(state='normal')
        except Exception as exc:messagebox.showerror('적용 불가',str(exc),parent=app)
    def commit():
        if not pending:return
        selected=dict(pending);clear_pending()
        try:
            if selected['build']!=build.get().strip():raise ValueError('선택한 빌드가 변경됐습니다. 다시 검사하세요.')
            if hashlib.sha256(Path(selected['path']).read_bytes()).hexdigest()!=selected['sha256']:
                raise ValueError('검사 후 파일이 변경됐습니다. 다시 검사하세요.')
            result=install_file(selected['path'],selected['build'])
            show(json.dumps(result,ensure_ascii=False,indent=2)+'\n\n저장 완료. 실행 중인 매크로/폰 프로그램을 다시 열고 02번 읽기 진단부터 실행하세요.\n이 도구는 매크로를 시작하지 않습니다.')
        except Exception as exc:messagebox.showerror('적용 실패',str(exc),parent=app)
    buttons=ttk.Frame(frame);buttons.pack(fill='x',pady=4)
    ttk.Button(buttons,text='현재 버전 다시 확인',command=refresh).pack(side='left',padx=3)
    ttk.Button(buttons,text='진단 파일 저장',command=export_report).pack(side='left',padx=3)
    ttk.Button(buttons,text='빈 호환 템플릿 저장',command=export_template).pack(side='left',padx=3)
    buttons2=ttk.Frame(frame);buttons2.pack(fill='x',pady=4)
    ttk.Button(buttons2,text='호환 파일 선택·검사',command=choose).pack(side='left',padx=3)
    apply=ttk.Button(buttons2,text='검사한 파일 적용',command=commit,state='disabled');apply.pack(side='left',padx=3)
    build.trace_add('write',clear_pending)
    refresh();app.mainloop()


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--status',action='store_true');modes.add_argument('--template',type=Path)
    modes.add_argument('--check',type=Path);modes.add_argument('--install',type=Path)
    parser.add_argument('--build',help='Exact Roblox build; otherwise detect running player metadata')
    args=parser.parse_args(argv)
    try:
        if args.status:print(json.dumps(status(),ensure_ascii=False,indent=2));return 0
        if args.template or args.check or args.install:
            expected=build_name(args.build or status().get('build'))
            if args.template:
                if args.template.exists():raise ValueError('이미 있는 템플릿 파일은 덮어쓰지 않습니다.')
                save_json(args.template,make_template(expected));print(args.template)
            elif args.check:
                check_file(args.check,expected);print('형식 검사 통과. 실제 게임 검증은 별도 필요합니다.')
            else:print(json.dumps(install_file(args.install,expected),ensure_ascii=False,indent=2))
        else:window()
        return 0
    except Exception as exc:
        print('버전 관리 실패: '+str(exc),file=sys.stderr);return 1


if __name__=='__main__':raise SystemExit(main())
