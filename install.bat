@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem All messages are plain ASCII so the script works in any Windows code page.
set "QUIET=0"
if /I "%~1"=="quiet" set "QUIET=1"

echo ============================================
echo   Detective AI - Install dependencies
echo ============================================
echo.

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
  goto :fail
)
for /f "delims=" %%V in ('%PY% -c "import sys; print(sys.version.split()[0])"') do set "PYVER=%%V"
echo [OK] Python %PYVER%

rem ---- Find Node.js and npm ----
where node >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Node.js was not found in PATH.
  echo         Install Node.js 18+ from https://nodejs.org/ and reopen this window.
  goto :fail
)
where npm >nul 2>nul
if errorlevel 1 (
  echo [ERROR] npm was not found in PATH.
  echo         Reinstall Node.js 18+ and reopen this window.
  goto :fail
)
for /f "delims=" %%V in ('node --version') do set "NODEVER=%%V"
echo [OK] Node.js %NODEVER%

rem ---- Backend dependencies ----
echo.
echo [SETUP] Installing Python dependencies ...
%PY% -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo [ERROR] Failed to install Python dependencies.
  echo         If the network is slow, set a mirror first, for example:
  echo         set PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
  goto :fail
)
echo [OK] Python dependencies installed.

rem ---- Frontend dependencies ----
echo.
echo [SETUP] Installing frontend dependencies ...
pushd "%~dp0apps\web"
call npm install --no-audit --no-fund
if errorlevel 1 (
  popd
  echo [ERROR] Failed to install frontend dependencies.
  goto :fail
)
echo [OK] Frontend dependencies installed.

echo.
echo [SETUP] Building frontend production bundle ...
call npm run build
if errorlevel 1 (
  popd
  echo [ERROR] Frontend build failed.
  goto :fail
)
popd
echo [OK] Frontend build completed.

rem ---- Packs fallback ----
if not exist "packs\roles" (
  echo.
  echo [SETUP] Generating role packs ...
  %PY% scripts\generate_packs.py
  if errorlevel 1 (
    echo [ERROR] Failed to generate role packs.
    goto :fail
  )
  echo [OK] Role packs generated.
)

echo.
echo ============================================
echo   Installation complete.
echo   Run start.bat to launch Detective.
echo ============================================
if "%QUIET%"=="0" pause
exit /b 0

:fail
echo.
echo Installation failed. Fix the error above and try again.
if "%QUIET%"=="0" pause
exit /b 1
