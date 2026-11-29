@echo off
title CYNERA Platform Runner
echo ===================================================
echo Starting CYNERA Platform (Backend + Frontend)
echo ===================================================

echo Starting FastAPI Backend on http://127.0.0.1:8000 ...
start "CYNERA Backend (Port 8000)" cmd /k "cd /d D:\NEXORA && python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload"

echo Starting Vite Frontend on http://localhost:3000 ...
start "CYNERA Frontend (Port 3000)" cmd /k "cd /d D:\NEXORA\frontend && npm run dev"

echo.
echo ===================================================
echo CYNERA services launched!
echo - Frontend: http://localhost:3000
echo - Backend:  http://127.0.0.1:8000
echo - Swagger:  http://127.0.0.1:8000/docs
echo ===================================================
pause
