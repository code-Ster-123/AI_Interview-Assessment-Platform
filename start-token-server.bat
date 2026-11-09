@echo off
title LiveKit Token Server
cd /d "%~dp0backend"

if not exist ".venv" (
    echo Creating Python virtual environment...
    python -m venv .venv
)

echo Activating virtual environment...
call .venv\Scripts\activate.bat

echo Starting FastAPI Token Server on http://localhost:8080 ...
python server.py
pause
