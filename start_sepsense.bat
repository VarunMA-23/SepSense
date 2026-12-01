@echo off
echo ============================================================
echo  Sepsense Launcher
echo ============================================================

set ROOT=%~dp0
set VENV=%ROOT%.venv\Scripts

echo [1/3] Starting Backend API on port 8000...
start "Sepsense - Backend :8000" cmd /k "cd /d %ROOT% && %VENV%\activate.bat && uvicorn backend.api.main:app --host 127.0.0.1 --port 8000"

timeout /t 2 /nobreak >nul

echo [2/3] Starting Producer Service on port 9001...
start "Sepsense - Producer :9001" cmd /k "cd /d %ROOT% && %VENV%\activate.bat && uvicorn producer_service.main:app --host 127.0.0.1 --port 9001"

timeout /t 2 /nobreak >nul

echo [3/3] Starting Frontend on port 5173...
start "Sepsense - Frontend :5173" cmd /k "cd /d %ROOT%frontend && npm run dev"

echo.
echo ============================================================
echo  All services launched. Open: http://localhost:5173
echo ============================================================
