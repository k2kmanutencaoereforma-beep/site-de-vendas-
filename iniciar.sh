#!/usr/bin/env bash
# Mac e Linux: ./iniciar.sh
cd "$(dirname "$0")"
PY=$(command -v python3 || command -v python)
[ -z "$PY" ] && { echo "Instale o Python 3.10 ou mais novo em python.org"; exit 1; }
[ -d .venv ] || "$PY" -m venv .venv || exit 1
. .venv/bin/activate
pip install -q -r requirements.txt || exit 1
[ -f .env ] || cp .env.example .env
(sleep 2; (command -v open >/dev/null && open http://localhost:8000) || (command -v xdg-open >/dev/null && xdg-open http://localhost:8000)) >/dev/null 2>&1 &
echo "K2K LEADSITE em http://localhost:8000  (Ctrl+C para parar)"
exec uvicorn main:app --host 0.0.0.0 --port 8000
