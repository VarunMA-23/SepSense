@echo off
title Sepsense Producer
cd /d %~dp0
call .venv\Scripts\activate.bat
echo Starting producer service...
.venv\Scripts\uvicorn.exe producer_service.main:app --host 127.0.0.1 --port 9001
pause
