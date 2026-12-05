@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -X utf8 bss_version_manager.py --install "version_imports\version-a6be0dc9d0dd480e.json"
pause
