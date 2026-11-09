@echo off
title LiveKit Gemini Voice Agent
cd /d "%~dp0backend"

if not exist ".venv" (
    echo Creating Python virtual environment...
    python -m venv .venv
)

echo Activating virtual environment...
call .venv\Scripts\activate.bat

echo Starting LiveKit Agent Worker in Dev Mode...
python agent.py dev
pause
