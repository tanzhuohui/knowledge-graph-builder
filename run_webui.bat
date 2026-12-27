@echo off
setlocal
cd /d "%~dp0"
call "%~dp0_choose_python.bat"
if errorlevel 1 exit /b 1
%PY_CMD% scripts\serve_webui.py %*
exit /b %ERRORLEVEL%
