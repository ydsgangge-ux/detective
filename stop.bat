@echo off
setlocal EnableExtensions

rem All messages are plain ASCII so the script works in any Windows code page.
echo ============================================
echo   Detective AI - Stop services
echo ============================================

for %%P in (8001 5173) do (
  for /f "tokens=5" %%A in ('netstat -ano ^| findstr ":%%P" ^| findstr "LISTENING"') do (
    echo [STOP] Port %%P  PID %%A
    taskkill /F /PID %%A >nul 2>nul
  )
)

echo Done.
timeout /t 2 >nul
