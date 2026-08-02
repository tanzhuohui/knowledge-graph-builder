@echo off
REM ============================================================
REM  一键搭建 knowledge-graph-builder 运行环境
REM  用法: 双击运行，或在项目根目录执行 setup_env.bat
REM  要求: Python 3.10+ (建议 3.11/3.12/3.13)
REM ============================================================
setlocal
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] 未找到 python，请先安装 Python 3.10+ 并加入 PATH。
    pause & exit /b 1
)

python --version
echo.
echo [1/3] 创建虚拟环境 .venv ...
python -m venv .venv

echo [2/3] 安装依赖 (requirements.txt) ...
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt

echo [3/3] 运行测试套件自检 ...
.venv\Scripts\python.exe -m pytest tests/ -q

echo.
echo 完成。后续使用:
echo   激活:     .venv\Scripts\activate
echo   抽取:     .venv\Scripts\python.exe scripts/run_extraction.py
echo   Web UI:   .venv\Scripts\python.exe scripts/serve_webui.py
echo   (局域网: 加 --host 0.0.0.0 --token 你的强令牌)
endlocal
pause
