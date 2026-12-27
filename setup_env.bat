@echo off
setlocal
cd /d "%~dp0"

set "PY_CMD="
where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3"
)
if not defined PY_CMD (
    where python >nul 2>&1
    if not errorlevel 1 (
        python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
        if not errorlevel 1 set "PY_CMD=python"
    )
)
if not defined PY_CMD (
    echo [ERROR] Python 3.10+ not found. Install Python and add it to PATH.
    exit /b 1
)

echo Using Python:
%PY_CMD% --version

set "VENV_PY=.venv\Scripts\python.exe"
if exist "%VENV_PY%" (
    "%VENV_PY%" --version >nul 2>&1
    if errorlevel 1 (
        echo [WARN] Existing .venv is broken. Recreating it...
        rmdir /s /q ".venv"
    )
)

if not exist "%VENV_PY%" (
    echo [1/3] Creating virtual environment .venv ...
    %PY_CMD% -m venv .venv
    if errorlevel 1 exit /b 1
)

echo [2/3] Installing runtime and test dependencies ...
"%VENV_PY%" -m pip install --upgrade pip
if errorlevel 1 exit /b 1
"%VENV_PY%" -m pip install -r requirements-dev.txt
if errorlevel 1 exit /b 1

echo [3/3] Running test suite self-check ...
"%VENV_PY%" -m pytest tests -q
if errorlevel 1 exit /b 1

echo.
echo Done. Next steps:
echo   Activate:  .venv\Scripts\activate
echo   Extract:   .venv\Scripts\python.exe scripts/run_extraction.py
echo   Web UI:    .venv\Scripts\python.exe scripts/serve_webui.py
echo   LAN mode:  add --host 0.0.0.0 --token ^<strong-token^>
endlocal
