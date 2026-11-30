@echo off
chcp 65001 >nul
REM 전체 테스트 (실제 외부 API 호출 없음)
cd /d %~dp0
call .venv\Scripts\activate.bat
set PYTHONUTF8=1
python -m pytest -q
pause
