"""Small user launcher. Opening it never starts gameplay automatically."""
import json
from pathlib import Path
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox
import time

from bss_macro import CONFIG, DATA, HERE, STOP, load_settings
from kl_atomic import write_text
from bss_progression import selectable_fields
import bss_phone
from bss_session import read_session, register_confirmed_session
from bss_remote import macro_running
from bss_quest_selection import NPCS,selection_spec,quest_choices
from bss_quest_balance import QuestBalance


def main(resume=False):
    root = tk.Tk()
    root.title('벌떼 · 퀘스트와 장비 성장 매크로')
    root.geometry('820x880')
    body = ttk.Frame(root, padding=18)
    body.pack(fill='both', expand=True)
    ttk.Label(body, text='벌떼 자동 성장', font=('', 17, 'bold')).pack(anchor='w')
    ttk.Label(body, text='꽃밭까지 좌표 이동 → 도보 채집·토큰 수집 → 보상·다음 퀘스트 → 꿀 변환').pack(anchor='w', pady=(8, 12))
    status = tk.StringVar(value='현재 계정 확인을 눌러 정보를 불러오세요. 시작 버튼을 누르기 전에는 입력하지 않습니다.')
    account = tk.StringVar()
    details = tk.StringVar()
    settings = load_settings()
    mondo_fight = tk.BooleanVar(value=settings.get('mondo_fight_enabled',False))
    auto_buy = tk.BooleanVar(value=False)
    ttk.Label(body, textvariable=status, wraplength=710).pack(anchor='w', pady=6)
    ttk.Label(body, textvariable=account, font=('', 11, 'bold')).pack(anchor='w', pady=4)
    ttk.Label(body, textvariable=details, wraplength=710, justify='left').pack(anchor='w', pady=4)
    ttk.Checkbutton(body, text='장비 자동 구매 꺼짐 · 황금 갈퀴 구매 완료', variable=auto_buy, state='disabled').pack(anchor='w', pady=8)
    ttk.Checkbutton(body,text='몬도 직접 사냥 → 처치 후 도보 보상 수집 (벌 25마리 이상)',variable=mondo_fight).pack(anchor='w',pady=(0,6))
    gather_row=ttk.Frame(body);gather_row.pack(fill='x',pady=(0,6))
    ttk.Label(gather_row,text='채집 벌집 설정').pack(side='left')
    profile_labels={'혼합':'mixed','청색':'blue','적색':'red','청색 절약':'blue-eco'}
    hive_profile=tk.StringVar(value=next((k for k,v in profile_labels.items() if v==settings.get('token_hive_profile','mixed')),'혼합'))
    ttk.Combobox(gather_row,textvariable=hive_profile,values=list(profile_labels),state='readonly',width=12).pack(side='left',padx=8)
    ttk.Label(gather_row,text='버프·토큰 군집·이동거리 평가 · 다음 시작부터 적용').pack(side='left')
    quest_frame=ttk.LabelFrame(body,text='진행할 퀘스트 선택',padding=6);quest_frame.pack(fill='x',pady=(0,6))
    quest_modes={'자동 (기존 설정)':'auto','NPC 지정':'npc','퀘스트 지정':'quest'}
    saved_selection=selection_spec(settings,settings.get('account'));quest_mode=tk.StringVar(value=next((k for k,v in quest_modes.items() if v==saved_selection.get('mode','auto')),'자동 (기존 설정)'))
    selected_npc=tk.StringVar(value=saved_selection.get('npc') or '자동 확인');selected_quest=tk.StringVar(value=saved_selection.get('title',''))
    quest_row=ttk.Frame(quest_frame);quest_row.pack(fill='x')
    mode_box=ttk.Combobox(quest_row,textvariable=quest_mode,values=list(quest_modes),state='readonly',width=22);mode_box.pack(side='left')
    npc_box=ttk.Combobox(quest_row,textvariable=selected_npc,values=['자동 확인'],state='disabled',width=20);npc_box.pack(side='left',padx=8)
    quest_box=ttk.Combobox(quest_frame,textvariable=selected_quest,state='disabled');quest_box.pack(fill='x',pady=(4,0))
    ttk.Label(quest_frame,text='NPC 지정: 다음 퀘스트 계속 · 퀘스트 지정: 보상 수령 후 대기 · 목록은 현재 계정 확인으로 갱신').pack(anchor='w')
    ttk.Label(body, text='F6 / ESC 중지 · Roblox 창이 전면에 있어야 함\n먹이·벌 육성·특수 아이템 퀘스트는 아래에 직접 진행 항목으로 표시합니다.', wraplength=710).pack(anchor='w', pady=6)
    row = ttk.Frame(body)
    row.pack(anchor='w', pady=10)
    server_row = ttk.Frame(body)
    server_row.pack(fill='x',pady=(0,8))
    server_status = tk.StringVar(value='브섭 재접속 후 시작이 막히면 아래 버튼으로 현재 서버를 등록하세요.')
    ttk.Label(server_row,textvariable=server_status,wraplength=510).pack(side='right',padx=8)
    field_row = ttk.LabelFrame(body, text='원하는 꽃밭으로 바로 이동', padding=8)
    field_row.pack(fill='x', pady=(0, 10))
    selected_field = tk.StringVar()
    field_box = ttk.Combobox(field_row, textvariable=selected_field, state='readonly', width=30)
    field_box.pack(side='left', padx=(0, 8))
    mondo_row = ttk.Frame(body)
    mondo_row.pack(fill='x',pady=(0,8))
    ttk.Label(mondo_row,text='처치 직후 수동 실행 · 보상 획득은 미검증').pack(side='right')
    ttk.Label(body, text='선택 이동/좌표 유지는 자동채집과 별도입니다. 좌표 유지는 F6/ESC로 해제합니다.\n반복 위치 복귀·사망·캐릭터 변경 시 고정 해제 · 일반 채집은 도보 이동', wraplength=730).pack(anchor='w', pady=(0, 8))
    phone_row = ttk.LabelFrame(body,text='폰에서 시작·중지·화면 보기',padding=8)
    phone_row.pack(fill='x',pady=(0,8))
    phone_url = tk.StringVar(value='폰 보기 켜기를 누르면 외부 접속 주소가 표시됩니다.')
    ttk.Entry(phone_row,textvariable=phone_url,state='readonly').pack(fill='x')
    control_url=tk.StringVar(value='조작 주소는 본인용입니다. 다른 사람에게는 보기 주소를 공유하세요.')
    ttk.Entry(phone_row,textvariable=control_url,state='readonly').pack(fill='x',pady=(4,0))
    phone_buttons = ttk.Frame(phone_row)
    phone_buttons.pack(anchor='w',pady=(6,0))
    panel = tk.Text(body, height=17, wrap='word', state='disabled')
    panel.pack(fill='both', expand=True)
    state = {'process': None, 'pid': None, 'account': None, 'closing': False,
             'operation': None, 'pending_goto': None, 'resume_requested':resume,'external_running':False,
             'selection_account':saved_selection.get('account',settings.get('account')),'quest_choices':[],'quest_npcs':[]}

    def selection_mode_changed(*_):
        manual=quest_modes[quest_mode.get()]!='auto'
        npc_box.configure(state='readonly' if manual else 'disabled')
        quest_box.configure(state='readonly' if quest_modes[quest_mode.get()]=='quest' else 'disabled')
    quest_mode.trace_add('write',selection_mode_changed);selection_mode_changed()

    def selected_title_changed(*_):
        item=next((q for q in state['quest_choices'] if q['title']==selected_quest.get()),None)
        if item:selected_npc.set(item['npc'] or '자동 확인')
    quest_box.bind('<<ComboboxSelected>>',selected_title_changed)

    def show(text):
        panel.configure(state='normal')
        panel.delete('1.0', 'end')
        panel.insert('end', text)
        panel.configure(state='disabled')

    def inspect():
        if state['process'] and state['process'].poll() is None:
            return
        status.set('현재 게임 정보를 읽는 중…')
        def work():
            try:
                import kl_coordinates as coord
                from bss_reader import Reader
                pid = coord.find_pid()
                reader = Reader(pid)
                try:
                    snapshot = reader.snapshot()
                finally:
                    reader.close()
                def update():
                    if state['selection_account'] and state['selection_account']!=snapshot['account']:
                        quest_mode.set('자동 (기존 설정)');selected_npc.set('자동 확인');selected_quest.set('')
                    state['selection_account']=snapshot['account']
                    try:records=json.loads((DATA/'quest_balance.json').read_text('utf-8'))
                    except (OSError,ValueError):records={}
                    known=QuestBalance(records.get(snapshot['account'],{})).known
                    choices_for_quest=quest_choices(snapshot,known)
                    state['quest_choices']=choices_for_quest
                    state['quest_npcs']=sorted(n for n in snapshot.get('npcs',{}) if n in NPCS or n in settings.get('quest_npcs',()))
                    npc_box.configure(values=['자동 확인']+state['quest_npcs'])
                    quest_box.configure(values=[q['title'] for q in choices_for_quest])
                    state.update(pid=pid, account=snapshot['account'])
                    choices = selectable_fields(snapshot, load_settings())
                    field_box.configure(values=choices)
                    if selected_field.get() not in choices:
                        selected_field.set('Spider Field' if 'Spider Field' in choices else choices[0] if choices else '')
                    account.set(f'{snapshot["account"]} · {snapshot["hive"]["name"]} · 벌 {snapshot["hive"]["bees"]}마리')
                    details.set(f'꿀 {snapshot["honey"]:,.0f} · 꽃가루 {snapshot["pollen"]:,.0f}/{snapshot["capacity"]:,.0f}\n장비: '+', '.join(snapshot['equipment']))
                    lines = []
                    for q in snapshot['quests']:
                        lines.append(q.title + (' [완료 → '+q.giver+']' if q.done else ''))
                        lines.extend('  '+t.text.replace('\n', ' ') + (' [직접 진행]' if not t.done and t.kind == 'manual' else '') for t in q.tasks)
                    show('\n'.join(lines) or '퀘스트 목록을 열어두면 세부 내용을 읽을 수 있습니다.')
                    status.set('읽기 완료 · 시작을 누르면 이 계정에서 자동화를 시작합니다.')
                    if state['resume_requested']:
                        state['resume_requested']=False
                        if snapshot['account']!=settings['account']:
                            status.set('계정이 달라 자동 재개를 보류합니다. 현재 계정을 직접 확인해주세요.')
                        else:
                            root.after(100,start)
                root.after(0, update)
            except Exception as exc:
                message = str(exc)
                root.after(0, lambda: status.set('확인 실패 · '+message))
        threading.Thread(target=work, daemon=True).start()

    def launch(operation, field=None):
        if state['process'] and state['process'].poll() is None:
            return
        if macro_running():
            status.set('매크로가 이미 실행 중입니다. 중지 후 다시 시작해주세요.')
            return
        if not state['pid'] or not state['account']:
            status.set('먼저 현재 계정 확인을 눌러주세요.')
            return
        try:
            session = read_session(state['pid'])
            current = load_settings()
            if session['account'] != state['account']:
                status.set('계정이 바뀌었습니다. 현재 계정 확인을 다시 눌러주세요.')
                return
            if current.get('private_server_only') and current.get('private_server_job_id') != session['job_id']:
                status.set('현재 서버가 아직 등록되지 않았습니다. 「현재 서버는 내 브섭」 버튼을 눌러 확인해주세요.')
                return
        except Exception as exc:
            status.set('서버 확인 실패 · '+str(exc))
            return
        current['account'] = state['account']
        current['auto_buy'] = False
        current['mondo_fight_enabled'] = mondo_fight.get()
        current['token_hive_profile']=profile_labels[hive_profile.get()]
        chosen_mode=quest_modes[quest_mode.get()]
        npc='' if selected_npc.get()=='자동 확인' else selected_npc.get()
        if operation=='macro' and chosen_mode=='npc' and npc not in state['quest_npcs']:
            status.set('진행할 퀘스트 NPC를 선택해주세요.');return
        if operation=='macro' and chosen_mode=='quest' and not any(q['title']==selected_quest.get() for q in state['quest_choices']):
            status.set('현재 계정 확인으로 목록을 읽고 진행할 퀘스트를 선택해주세요.');return
        current['quest_selection']={'mode':chosen_mode,'npc':npc,'title':selected_quest.get() if chosen_mode=='quest' else '',
                                    'account':state['account'],
                                    'known_titles':[q['title'] for q in state['quest_choices'] if q['npc']==npc]}
        write_text(CONFIG, json.dumps(current, ensure_ascii=False, indent=2)+'\n')
        DATA.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, '-u', '-X', 'utf8', str(HERE/'bss_macro.py'), '--pid', str(state['pid'])]
        command += ['--mondo-loot'] if operation == 'mondo' else ['--hold-field', field] if operation == 'hold' else ['--goto', field] if operation == 'goto' else ['--run']
        with (DATA/'console.log').open('a', encoding='utf-8') as log:
            state['process'] = subprocess.Popen(command,
                                                cwd=HERE, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
        state['operation'] = operation
        status.set('몬도 드롭 수집 실험 · 최대 5초 · F6/ESC 중지' if operation == 'mondo' else field+' 좌표 유지 중 · F6/ESC 해제' if operation == 'hold' else field+' 이동 중 · F6/ESC 중지' if operation == 'goto' else '실행 시작 · F6/ESC 또는 중지 버튼으로 멈출 수 있습니다.')

    def start():
        state['pending_goto'] = None
        launch('macro')

    def confirm_private_server():
        if state['process'] and state['process'].poll() is None:
            status.set('현재 작업을 중지한 뒤 서버를 등록해주세요.')
            return
        try:
            session = read_session()
            if not messagebox.askyesno('내 브섭 확인',
                    f'계정: {session["account"]}\n현재 서버: {session["job_id"][:8]}…\n\n'
                    '지금 접속한 곳이 내 브섭이 맞나요?\n확인하면 이 서버만 허용하며, 자동으로 시작하지 않습니다.',parent=root):
                return
            register_confirmed_session(session)
            state.update(pid=session['pid'],account=session['account'])
            account.set(session['account'])
            server_status.set('내 브섭 등록 완료 · 서버가 바뀌면 다시 확인해주세요.')
            status.set('현재 브섭을 등록했습니다. 시작을 누르면 실행합니다.')
        except Exception as exc:
            status.set('브섭 등록 실패 · '+str(exc))

    def goto(operation='goto'):
        field = 'Mountain Top Field' if operation == 'mondo' else selected_field.get()
        if not field or not state['pid']:
            status.set('먼저 현재 계정을 확인하고 꽃밭을 선택하세요.')
            return
        proc = state['process']
        if (proc and proc.poll() is None) or state['external_running']:
            state['pending_goto'] = operation, field
            DATA.mkdir(parents=True, exist_ok=True)
            STOP.touch()
            status.set('기존 작업 중지 후 몬도 수집 실험 예정' if operation == 'mondo' else '기존 작업을 중지한 뒤 '+field+(' 좌표 유지 예정' if operation == 'hold' else ' 이동 예정'))
            return
        launch(operation, field)

    def stop():
        state['pending_goto'] = None
        DATA.mkdir(parents=True, exist_ok=True)
        STOP.touch()
        status.set('중지 요청 중…')

    def start_phone():
        phone_url.set('폰 보기 연결 중…')
        def work():
            try:
                bss_phone.start(state['pid'])
            except Exception as exc:
                message = str(exc)
                root.after(0,lambda:phone_url.set('연결 실패 · '+message))
        threading.Thread(target=work,daemon=True).start()

    def copy_phone():
        info = bss_phone.phone_info()
        if info and info.get('ready') and info.get('url'):
            root.clipboard_clear();root.clipboard_append(info['url'])
            status.set('폰 보기 주소 복사 완료 · 폰 브라우저에서 열어주세요.')

    def copy_control():
        info=bss_phone.phone_info()
        if info and info.get('ready') and info.get('control_url'):
            root.clipboard_clear();root.clipboard_append(info['control_url'])
            status.set('폰 조작 주소 복사 완료 · 이 주소에서 시작·중지할 수 있습니다.')

    def stop_phone():
        bss_phone.LOCAL.mkdir(parents=True,exist_ok=True)
        bss_phone.STOP.touch()
        phone_url.set('폰 보기 종료 요청 · 매크로는 계속 실행됩니다.')

    def show_macro_status():
        try:
            snap=json.loads((DATA/'status.json').read_text(encoding='utf-8'))
            if not snap.get('running') or time.time()-snap.get('observed_at',0)>10 or snap.get('account')!=load_settings()['account']:
                return
            state.update(pid=snap.get('game_pid',state['pid']),account=snap['account'])
            account.set(snap['account']+' · '+snap.get('hive',{}).get('name',''))
            choices=selectable_fields(snap,settings);field_box.configure(values=choices)
            if selected_field.get() not in choices and choices:selected_field.set(choices[0])
            d=snap['decision']
            status.set(d['target']+' · '+d['reason'])
            details.set(f'꿀 {snap["honey"]:,.0f} · 꽃가루 {snap["pollen"]:,.0f}/{snap["capacity"]:,.0f}')
            notes=['직접 진행이 필요한 목표:']+[x['quest']+': '+x['task'].replace('\n',' ') for x in snap['manual_tasks']]
            show('\n'.join(notes)+'\n\n'+(DATA/'macro.log').read_text(encoding='utf-8')[-7000:])
        except (OSError,ValueError,KeyError):pass

    def poll():
        info = bss_phone.phone_info()
        if info:
            phone_url.set(info['url'] if info.get('ready') and info.get('url') else '외부 연결 준비/재연결 중…' if info.get('url') else '폰 보기 정지')
            control_url.set(info.get('control_url') or '폰 조작 주소 준비 중…')
        proc = state['process']
        if proc:
            if proc.poll() is not None:
                operation = state['operation']
                status.set('수집 시도 종료 · 아래 보상 검증 결과를 확인하세요.' if operation == 'mondo' else '이동 작업 종료 · 자동채집은 중지 상태' if operation == 'goto' and proc.returncode == 0 else '중지됨 · 아래 기록에서 결과를 확인하세요.')
                state['process'] = None
                try:
                    show((DATA/'macro.log').read_text(encoding='utf-8')[-14000:])
                except OSError:
                    pass
                if state['pending_goto'] and not state['closing']:
                    next_operation, field = state['pending_goto']
                    state['pending_goto'] = None
                    launch(next_operation, field)
            else:show_macro_status()
        state['external_running']=not state['process'] and macro_running()
        if state['external_running']:
            show_macro_status()
        elif not state['process'] and state['pending_goto'] and not state['closing']:
            next_operation,field=state['pending_goto'];state['pending_goto']=None
            launch(next_operation,field)
        if state['closing']:
            if not state['process']:
                root.destroy()
                return
        root.after(1000, poll)

    def close():
        if state['process'] and state['process'].poll() is None:
            state['closing'] = True
            stop()
            return
        root.destroy()

    ttk.Button(row, text='현재 계정 확인', command=inspect).pack(side='left', padx=(0, 8))
    ttk.Button(row, text='시작', command=start).pack(side='left', padx=8)
    ttk.Button(row, text='중지', command=stop).pack(side='left', padx=8)
    ttk.Button(server_row,text='현재 서버는 내 브섭 (등록)',command=confirm_private_server).pack(side='left')
    ttk.Button(field_row, text='선택 꽃밭으로 이동', command=goto).pack(side='left', padx=4)
    ttk.Button(field_row, text='선택 밭 좌표 유지', command=lambda: goto('hold')).pack(side='left', padx=4)
    ttk.Button(mondo_row,text='몬도 드롭 5초 줍기 (실험)',command=lambda:goto('mondo')).pack(side='left')
    ttk.Button(phone_buttons,text='폰 연결 켜기',command=start_phone).pack(side='left',padx=(0,8))
    ttk.Button(phone_buttons,text='보기 주소 복사',command=copy_phone).pack(side='left',padx=4)
    ttk.Button(phone_buttons,text='조작 주소 복사',command=copy_control).pack(side='left',padx=4)
    ttk.Button(phone_buttons,text='폰 보기 끄기',command=stop_phone).pack(side='left',padx=4)
    root.protocol('WM_DELETE_WINDOW', close)
    root.after(1000, poll)
    if resume:
        root.after(100,inspect)
    root.mainloop()


if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--resume',action='store_true',help='명시적으로 요청한 업데이트 후 현재 계정·브섭을 확인해 재개')
    from bss_install_lock import InstallationLock
    with InstallationLock(HERE):main(resume=parser.parse_args().resume)
