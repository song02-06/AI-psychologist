@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "生成视频.py"
pause
