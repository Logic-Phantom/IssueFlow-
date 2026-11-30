@echo off
chcp 65001 >nul
REM 오늘 콘텐츠 1개 제작. THREADS_PUBLISH_ENABLED=true 이면 실제 게시 (--live)
cd /d %~dp0
call .venv\Scripts\activate.bat
set PYTHONUTF8=1
python -m app.main today --live %*
python -m app.main preview
pause
