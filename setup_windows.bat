@echo off
chcp 65001 >nul
REM IssueFlow Windows 설치: 가상환경 + 의존성 + 초기화 + 점검
cd /d %~dp0
if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m app.main init
python -m app.main doctor
pause
