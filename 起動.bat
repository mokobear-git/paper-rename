@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 論文ファイル名変更を起動します...
py server.py
pause
