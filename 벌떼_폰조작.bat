@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -X utf8 bss_phone.py --start
python -X utf8 bss_phone.py --show-control-url
pause
