@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   Detective AI - 一键启动
echo ============================================

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] 未找到 Python，请先安装并加入 PATH。
  pause
  exit /b 1
)
where npm >nul 2>nul
if errorlevel 1 (
  echo [ERROR] 未找到 Node.js / npm，请先安装并加入 PATH。
  pause
  exit /b 1
)

python -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
  echo [SETUP] 安装后端依赖...
  python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
)

if not exist "apps\web\node_modules" (
  echo [SETUP] 安装前端依赖...
  pushd "apps\web"
  call npm install
  popd
)

if not exist "packs\roles" (
  echo [SETUP] 生成角色与玩法资源...
  python scripts\generate_packs.py
)

set API_PORT=8001
set WEB_PORT=5173

netstat -ano | findstr ":%API_PORT%" | findstr "LISTENING" >nul
if errorlevel 1 (
  echo [START] 后端 API  http://127.0.0.1:%API_PORT%
  start "Detective API" cmd /k python -m uvicorn apps.api.main:app --host 127.0.0.1 --port %API_PORT%
) else (
  echo [SKIP]  后端已在运行：%API_PORT%
)

timeout /t 3 /nobreak >nul

netstat -ano | findstr ":%WEB_PORT%" | findstr "LISTENING" >nul
if errorlevel 1 (
  echo [START] 前端页面  http://127.0.0.1:%WEB_PORT%
  start "Detective Web" cmd /k "cd /d %~dp0apps\web && npm run dev"
) else (
  echo [SKIP]  前端已在运行：%WEB_PORT%
)

timeout /t 3 /nobreak >nul

netstat -ano | findstr ":%API_PORT%" | findstr "LISTENING" >nul
if errorlevel 1 (
  echo [ERROR] 后端未启动成功，请查看 "Detective API" 窗口中的报错信息。
  pause
  exit /b 1
)

netstat -ano | findstr ":%WEB_PORT%" | findstr "LISTENING" >nul
if errorlevel 1 (
  echo [ERROR] 前端未启动成功，请查看 "Detective Web" 窗口中的报错信息。
  pause
  exit /b 1
)

start "" "http://127.0.0.1:%WEB_PORT%"

echo.
echo 启动完成，浏览器已打开。运行 stop.bat 可停止服务。
pause
