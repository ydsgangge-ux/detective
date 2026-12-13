@echo off
chcp 65001 >nul
setlocal

echo ============================================
echo   Detective AI - 停止服务
echo ============================================

for %%P in (8001 5173) do (
  for /f "tokens=5" %%A in ('netstat -ano ^| findstr ":%%P" ^| findstr "LISTENING"') do (
    echo [STOP] 端口 %%P  PID %%A
    taskkill /F /PID %%A >nul 2>nul
  )
)

echo 已停止。
timeout /t 3 >nul
