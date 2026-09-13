@echo off
rem ============================================================
rem  VIBE backend launcher - run OUTSIDE the TRAE sandbox.
rem  Why: the TRAE terminal sandbox blocks the browser (Chrome/
rem  Edge) launched by this backend from writing its user data
rem  directory, so "one-click Get Cookie" fails with
rem  "configuration directory locked" even when no browser is
rem  running. Starting the backend this way fixes it.
rem  Usage: double-click this file, keep the window open.
rem ============================================================
cd /d "%~dp0"
tasklist /FI "IMAGENAME eq python.exe" | findstr /i "backend.main" >nul 2>nul
if not errorlevel 1 (
    echo [info] A backend process already appears to be running.
    echo        Check http://127.0.0.1:8000 and close the old one if needed.
    pause
    exit /b 0
)
echo [info] Starting VIBE backend at http://127.0.0.1:8000 ...
start "VIBE-Backend" /min ".venv\Scripts\python.exe" -m backend.main
echo [info] Backend is starting in a minimized window.
echo        Close this window when done (backend keeps running).
timeout /t 3 >nul
