@echo off
title LiveKit React Frontend
cd /d "%~dp0frontend"

echo Starting React Frontend on http://localhost:3000 ...
npm run dev
pause
