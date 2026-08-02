#!/usr/bin/env bash
# 一键搭建 knowledge-graph-builder 运行环境 (Linux/macOS/WSL)
# 用法:  bash setup_env.sh
# 要求: Python 3.10+ (建议 3.11/3.12/3.13)
set -e
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] 未找到 python3，请先安装 Python 3.10+。"
  exit 1
fi

echo "Python: $(python3 --version)"
echo "[1/3] 创建虚拟环境 .venv ..."
python3 -m venv .venv

echo "[2/3] 安装依赖 (requirements.txt) ..."
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt

echo "[3/3] 运行测试套件自检 ..."
./.venv/bin/python -m pytest tests/ -q

echo
echo "完成。后续使用:"
echo "  激活:    source .venv/bin/activate"
echo "  抽取:    .venv/bin/python scripts/run_extraction.py"
echo "  Web UI:  .venv/bin/python scripts/serve_webui.py"
echo "  (局域网: 加 --host 0.0.0.0 --token 你的强令牌)"
