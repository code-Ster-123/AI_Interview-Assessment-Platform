@echo off
title LiveKit Token Server
rem Runs the FastAPI token/API server inside WSL using backend/venv.
echo Starting FastAPI Token Server on http://localhost:8080 ...
wsl --cd "%~dp0backend" venv/bin/python server.py
pause
