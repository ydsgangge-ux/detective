@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem All messages are plain ASCII so the script works in any Windows code page.
echo ============================================
echo   Detective AI - Start
echo ============================================

rem ---- Find a suitable Python ----
set "PY="
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  where py >nul 2>nul
  if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
  )
)
if not defined PY (
  echo [ERROR] Python 3.10+ was not found in PATH.
  echo         Install Python from https://www.python.org/downloads/
  echo         and enable "Add python.exe to PATH" during setup.
  pause
  exit /b 1
)

where node >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Node.js was not found in PATH.
  echo         Install Node.js 18+ from https://nodejs.org/ and reopen this window.
  pause
  exit /b 1
)
where npm >nul 2>nul
if errorlevel 1 (
  echo [ERROR] npm was not found in PATH.
  echo         Reinstall Node.js 18+ and reopen this window.
  pause
  exit /b 1
)

rem ---- Check whether dependencies are installed ----
set "NEED_INSTALL=0"
%PY% -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 set "NEED_INSTALL=1"
if not exist "apps\web\node_modules" set "NEED_INSTALL=1"
if not exist "apps\web\dist\index.html" set "NEED_INSTALL=1"
if not exist "packs\roles" set "NEED_INSTALL=1"

if "%NEED_INSTALL%"=="1" (
  echo.
  echo [SETUP] Dependencies are missing. Running install.bat ...
  echo.
  call "%~dp0install.bat" quiet
  if errorlevel 1 (
    echo [ERROR] Dependency installation failed. Run install.bat to see details.
    pause
    exit /b 1
  )
  cd /d "%~dp0"
)

set "API_PORT=8001"
set "WEB_PORT=5173"

netstat -ano | findstr ":%API_PORT%" | findstr "LISTENING" >nul
if errorlevel 1 (
  echo [START] Backend API  http://127.0.0.1:%API_PORT%
  start "Detective API" /D "%~dp0" cmd /k %PY% -m uvicorn apps.api.main:app --host 127.0.0.1 --port %API_PORT%
) else (
  echo [SKIP]  Backend is already running on port %API_PORT%.
)

timeout /t 3 /nobreak >nul

netstat -ano | findstr ":%WEB_PORT%" | findstr "LISTENING" >nul
if errorlevel 1 (
  echo [START] Frontend Web  http://127.0.0.1:%WEB_PORT%
  start "Detective Web" /D "%~dp0apps\web" cmd /k npm run dev
) else (
  echo [SKIP]  Frontend is already running on port %WEB_PORT%.
)

timeout /t 3 /nobreak >nul

netstat -ano | findstr ":%API_PORT%" | findstr "LISTENING" >nul
if errorlevel 1 (
  echo [ERROR] Backend failed to start. Check the "Detective API" window for details.
  pause
  exit /b 1
)

netstat -ano | findstr ":%WEB_PORT%" | findstr "LISTENING" >nul
if errorlevel 1 (
  echo [ERROR] Frontend failed to start. Check the "Detective Web" window for details.
  pause
  exit /b 1
)

start "" "http://127.0.0.1:%WEB_PORT%"

echo.
echo Startup complete. Browser opened. Run stop.bat to stop services.
pause
