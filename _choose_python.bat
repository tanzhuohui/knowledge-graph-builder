@echo off
rem Shared Python selection for run_extractor.bat and run_webui.bat.
rem Sets PY_CMD to a working .venv interpreter, py -3, or python.
set "PY_CMD="
set "VENV_PY=.venv\Scripts\python.exe"
if exist "%VENV_PY%" (
    "%VENV_PY%" --version >nul 2>&1
    if not errorlevel 1 set "PY_CMD=%VENV_PY%"
)
if defined PY_CMD exit /b 0

where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3"
)
if defined PY_CMD exit /b 0

where python >nul 2>&1
if not errorlevel 1 (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [ERROR] No working Python 3.10+ found. Run setup_env.bat first.
    exit /b 1
)
exit /b 0
