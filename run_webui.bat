@echo off
setlocal
REM ============================================================
REM  Launch the local Knowledge Graph Web UI
REM  Usage:  run_webui.bat [--host 0.0.0.0] [--port 8080] [--token SECRET] [--debug]
REM  Default: http://127.0.0.1:5050
REM ============================================================

cd /d "%~dp0" || (echo Cannot change to the script directory. & pause & exit /b 1)

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found. Install Python 3.10+ and add it to PATH.
    pause
    exit /b 1
)

echo Starting Knowledge Graph Web UI...
echo Open http://127.0.0.1:5050 in your browser (press Ctrl+C to stop).
echo.
python scripts/serve_webui.py %*

if errorlevel 1 (
    echo.
    echo [ERROR] Web UI failed to start. See the output above.
    pause
)
endlocal
