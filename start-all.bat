@echo off
title LiveKit Voice Agent Launcher
echo ========================================================
echo   Starting LiveKit Gemini Voice Agentic Application
echo ========================================================
echo.

cd /d "%~dp0"

echo Launching Token Server...
start "Token Server" cmd /c "start-token-server.bat"

echo Launching Agent Worker...
start "Voice Agent" cmd /c "start-agent.bat"

echo Launching React Frontend...
start "React Frontend" cmd /c "start-frontend.bat"

echo All services launched!
echo Check the opened windows for logs.
pause
