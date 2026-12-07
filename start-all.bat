@echo off
title LiveKit Voice Agent Launcher
echo ========================================================
echo   Starting LiveKit Voice Interview Application
echo ========================================================
echo.

cd /d "%~dp0"

echo Launching self-hosted TTS server in WSL (Kitten TTS; STT runs inside the agent)...
start "Kitten TTS" wsl --cd "%~dp0speech" bash start-tts.sh

echo Launching Token Server...
start "Token Server" cmd /c "start-token-server.bat"

echo Launching Agent Worker...
start "Voice Agent" cmd /c "start-agent.bat"

echo Launching React Frontend...
start "React Frontend" cmd /c "start-frontend.bat"

echo All services launched!
echo Check the opened windows for logs.
pause
