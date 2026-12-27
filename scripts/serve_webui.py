#!/usr/bin/env python3
"""Knowledge Graph Web UI 命令行入口（应用实现位于 src/webui）。"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from src.webui import create_app


def main():
    import argparse

    parser = argparse.ArgumentParser(description="知识图谱 Web UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5050)
    parser.add_argument("--token", default=None,
                        help="访问令牌；不设置时仅本机监听会自动生成本地会话，非本机监听必须显式设置")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    is_loopback = args.host in ("127.0.0.1", "localhost", "::1")
    if args.token is not None:
        args.token = args.token.strip()
        if len(args.token) < 8:
            parser.error("--token 不能为空且至少需要 8 个字符")
    if not is_loopback and not args.token:
        parser.error("非本机监听（--host）必须显式设置 --token，拒绝无鉴权暴露")
    if args.debug and not is_loopback:
        parser.error("--debug 不能与非本机监听同时使用")

    app = create_app(write_token=args.token, auto_login=args.token is None)

    print(f"\n  Knowledge Graph Web UI")
    print(f"  Open http://{args.host}:{args.port} in your browser")
    if args.token:
        print("  首次访问请在登录页输入 --token（令牌不会放入 URL 或访问日志）")
    else:
        print("  已为本机浏览器启用 HttpOnly 同源会话；无需手工输入令牌")
    print()

    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
