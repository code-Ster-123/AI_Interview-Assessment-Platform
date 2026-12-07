@echo off
title LiveKit Voice Agent
rem Runs the agent inside WSL using backend/venv (the Linux venv with all dependencies).
echo Starting LiveKit Agent Worker (dev mode) in WSL...
wsl --cd "%~dp0backend" venv/bin/python agent.py dev
pause
