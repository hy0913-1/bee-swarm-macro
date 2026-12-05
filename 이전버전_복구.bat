@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -X utf8 bss_update.py --restore
pause
