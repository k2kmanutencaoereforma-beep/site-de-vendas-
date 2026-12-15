@echo off
rem Windows: de dois cliques neste arquivo
cd /d "%~dp0"
set PY=
where python >nul 2>&1 && set PY=python
if "%PY%"=="" where py >nul 2>&1 && set PY=py -3
if "%PY%"=="" (
  echo Instale o Python 3.10 ou mais novo em python.org e marque "Add Python to PATH".
  pause
  exit /b 1
)
if not exist .venv\Scripts\activate.bat %PY% -m venv .venv
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
if not exist .env copy .env.example .env >nul
start "" http://localhost:8000
echo K2K LEADSITE em http://localhost:8000  (feche esta janela para parar)
uvicorn main:app --host 0.0.0.0 --port 8000
pause
