@echo off
REM Start Celery Worker on Windows
cd /d "%~dp0"
if exist "venv\Scripts\activate.bat" (
    call venv\Scripts\activate.bat
)

echo ========================================================
echo  Starting Celery Worker for AI Interview Evaluation (Windows)
echo  Using Solo Pool for Windows Compatibility
echo ========================================================

celery -A tasks.celery_app worker --loglevel=info -P solo
