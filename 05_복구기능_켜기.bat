@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -X utf8 bss_pc_setup.py --enable-recovery
pause
