"""在服务使用的凭证目录中运行官方 Codex 登录命令。"""

import argparse
import os

from codex_cli_bin import bundled_codex_path

from .config import Settings


def main() -> None:
    parser = argparse.ArgumentParser(description="管理 Agent 的 ChatGPT 订阅登录")
    parser.add_argument("action", choices=("login", "status", "logout"))
    args = parser.parse_args()
    if os.getenv("CODEX_AUTH_MODE", "").strip().lower() != "chatgpt":
        parser.exit(2, "请先将 CODEX_AUTH_MODE 设置为 chatgpt。\n")

    runtime = Settings.load().runtime
    commands = {"login": ["login", "--device-auth"], "status": ["login", "status"], "logout": ["logout"]}
    binary = str(bundled_codex_path())
    os.execve(
        binary,
        [binary, "-c", 'cli_auth_credentials_store="file"', *commands[args.action]],
        os.environ | (runtime.env or {}),
    )


if __name__ == "__main__":
    main()
