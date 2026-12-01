@echo off
title Sepsense Backend
cd /d %~dp0
call .venv\Scripts\activate.bat
echo Starting backend...
.venv\Scripts\uvicorn.exe backend.api.main:app --host 127.0.0.1 --port 8000
pause
