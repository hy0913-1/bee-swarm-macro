"""Friend-PC settings and opt-in read-only compatibility diagnostics."""
import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import platform
import struct
import sys
import time

from bss_macro import CONFIG, DATA, load_settings
from kl_atomic import write_text
from kl_ui import physical_pixels

LIMITS = {'ui_click_delay_ms':(10,500,40), 'npc_hover_delay_ms':(10,500,35),
          'gather_click_interval':(.1,5,.3)}


def save_input_settings(values, config=CONFIG):
    updated={}
    for key,(low,high,default) in LIMITS.items():
        value=float(values[key])
        if not low <= value <= high:
            raise ValueError(f'{key}: {low}~{high} 범위로 설정하세요.')
        updated[key]=value
    settings=json.loads(config.read_text(encoding='utf-8'))
    settings.update(updated)
    write_text(config,json.dumps(settings,ensure_ascii=False,indent=2)+'\n')


def enable_recovery(config=CONFIG):
    """Explicit upgrade action: preserve identity, preferences and all journals."""
    import shutil
    config=Path(config)
    settings=json.loads(config.read_text(encoding='utf-8'))
    backup=config.with_name(config.stem+'.before_recovery_'+time.strftime('%Y%m%d_%H%M%S')+'_'+str(time.time_ns())+config.suffix)
    shutil.copy2(config,backup)
    settings.update(auto_recover_enabled=True,auto_reconnect_enabled=True,prevent_system_sleep=True)
    write_text(config,json.dumps(settings,ensure_ascii=False,indent=2)+'\n')
    return backup


def display_info(pid=None):
    user=ctypes.WinDLL('user32',use_last_error=True)
    with physical_pixels(user):
        from bss_runtime import interactive_desktop
        info={'interactive_desktop':interactive_desktop(user),'primary_size':[user.GetSystemMetrics(0),user.GetSystemMetrics(1)],
              'virtual_desktop':[user.GetSystemMetrics(n) for n in (76,77,78,79)]}
        if pid is None:
            return info
        callback=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
        user.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
        user.GetClientRect.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
        user.IsWindowVisible.argtypes=[wintypes.HWND]
        windows=[]
        def visit(hwnd,_):
            owner=wintypes.DWORD();rect=wintypes.RECT()
            user.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
            if owner.value==pid and user.IsWindowVisible(hwnd) and user.GetClientRect(hwnd,ctypes.byref(rect)) and rect.right>300 and rect.bottom>200:
                size=[rect.right,rect.bottom]
                dpi_fn=getattr(user,'GetDpiForWindow',None)
                if dpi_fn:
                    dpi_fn.argtypes=[wintypes.HWND];dpi_fn.restype=wintypes.UINT
                dpi=dpi_fn(hwnd) if dpi_fn else None
                windows.append({'client_size':size,'dpi':dpi,'scale_percent':round(dpi/96*100) if dpi else None})
            return True
        user.EnumWindows.argtypes=[callback,wintypes.LPARAM]
        user.EnumWindows(callback(visit),0)
        info['game_windows']=windows
        return info


def diagnose():
    import kl_coordinates as coord
    from bss_compat import text_offset
    from bss_reader import Reader
    report={'time':time.time(),'python':platform.python_version(),'python_bits':struct.calcsize('P')*8,
            'mode':'read_only','display':display_info(),'input_sent':False,'memory_written':False}
    try:
        pid=coord.find_pid()
        build=coord.process_build(pid)
        report.update(roblox_build=build,display=display_info(pid))
        coord.load_build_offsets(build)
        coord.load_build_offsets(build,leveling=True)
        for kind in ('TextLabel','TextButton','TextBox'):
            text_offset(build,kind)
        reader=Reader(pid)
        try:
            report['viewport']=reader.camera()['viewport']
            report['reader_ready']=True
        finally:
            reader.close()
    except Exception as exc:
        report.update(reader_ready=False,error=str(exc),error_type=type(exc).__name__,winerror=getattr(exc,'winerror',None))
    DATA.mkdir(parents=True,exist_ok=True)
    write_text(DATA/'pc_diagnostics.json',json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    return report


def settings_window():
    import tkinter as tk
    from tkinter import ttk,messagebox
    root=tk.Tk();root.title('벌떼 · 친구 PC 입력 설정');root.geometry('650x350')
    frame=ttk.Frame(root,padding=18);frame.pack(fill='both',expand=True)
    ttk.Label(frame,text='해상도·화면 배율은 자동 반영합니다.',font=('',12,'bold')).pack(anchor='w')
    ttk.Label(frame,text='게임 버튼의 실제 위치를 읽습니다. 1920×1080 전용 좌표로 고정하지 않습니다.\n대화가 늦게 반응하면 대기 시간을 조금 늘린 뒤 매크로를 다시 시작하세요.',wraplength=610).pack(anchor='w',pady=10)
    settings=load_settings();entries={}
    labels={'ui_click_delay_ms':'클릭 전 대기 (ms)', 'npc_hover_delay_ms':'대화 마우스 이동 후 대기 (ms)',
            'gather_click_interval':'채집 클릭 간격 (초)'}
    for key,(low,high,default) in LIMITS.items():
        row=ttk.Frame(frame);row.pack(fill='x',pady=4)
        ttk.Label(row,text=labels[key],width=32).pack(side='left')
        variable=tk.StringVar(value=str(settings.get(key,default)));entries[key]=variable
        ttk.Entry(row,textvariable=variable,width=10).pack(side='left')
        ttk.Label(row,text=f'  {low}~{high}').pack(side='left')
    def save():
        try:
            save_input_settings({key:value.get() for key,value in entries.items()})
            messagebox.showinfo('저장 완료','설정을 저장했습니다. 매크로를 중지한 뒤 다시 시작하면 반영됩니다.',parent=root)
        except Exception as exc:messagebox.showerror('설정 확인',str(exc),parent=root)
    ttk.Button(frame,text='설정 저장',command=save).pack(anchor='w',pady=12)
    root.mainloop()


if __name__=='__main__':
    parser=argparse.ArgumentParser();mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--diagnose',action='store_true');mode.add_argument('--enable-recovery',action='store_true')
    args=parser.parse_args()
    if args.enable_recovery:
        print('기존 설정 백업: '+str(enable_recovery()))
        print('읽기 오류 복구·등록 브섭 재접속·실행 중 자동 절전 보류를 켰습니다. 매크로를 다시 시작하세요.')
    elif args.diagnose:
        print(json.dumps(diagnose(),ensure_ascii=False,indent=2))
        print('\n결과 저장: artifacts/bss/pc_diagnostics.json · 게임 입력 없음')
    else:
        settings_window()
