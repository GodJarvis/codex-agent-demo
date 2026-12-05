import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from openai_codex import CodexConfig


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"缺少环境变量 {name}")
    return value


def gateway_overrides() -> list[str]:
    base_url = required("MODEL_BASE_URL").rstrip("/")
    url = urlsplit(base_url)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or url.path.endswith("/responses")
    ):
        raise ValueError("MODEL_BASE_URL 应为 HTTP(S) API 前缀，例如 https://gateway.example.com/v1")
    provider = "model_providers.gateway"
    overrides = [
        f'{provider}.name="Agent gateway"',
        f"{provider}.base_url={json.dumps(base_url, ensure_ascii=False)}",
        f'{provider}.wire_api="responses"',
    ]
    if os.getenv("MODEL_API_KEY"):
        overrides.append(f'{provider}.env_key="MODEL_API_KEY"')
    return overrides


@dataclass(frozen=True)
class Settings:
    api_key: bytes = field(repr=False)
    provider: str
    model: str | None
    instructions: str
    runtime: CodexConfig = field(repr=False)

    @classmethod
    def load(cls) -> "Settings":
        mode = os.getenv("CODEX_AUTH_MODE", "gateway").strip().lower()
        api_key = required("AGENT_API_KEY").encode()
        home = Path(os.getenv("CODEX_HOME", ".agent-data/codex")).resolve()
        if mode == "chatgpt":
            provider = "openai"
            model = os.getenv("CHATGPT_MODEL", "").strip() or None
            # 订阅凭证和会话单独保存，旧网关部署继续使用原目录。
            home = home / "chatgpt"
            overrides = ['cli_auth_credentials_store="file"']
        elif mode == "gateway":
            provider = "gateway"
            model = required("MODEL_NAME")
            overrides = gateway_overrides()
        else:
            raise ValueError("CODEX_AUTH_MODE 必须是 chatgpt 或 gateway")
        workspace = Path(os.getenv("AGENT_WORKSPACE", ".agent-data/workspace")).resolve()
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        workspace.mkdir(parents=True, exist_ok=True)
        tools_script = str(Path(__file__).with_name("business_tools.py").resolve())
        overrides.extend([
            f'model_provider="{provider}"',
            'features.shell_tool=false',
            'features.multi_agent=false',
            'features.goals=false',
            'web_search="disabled"',
            f'mcp_servers.business.command={json.dumps(sys.executable, ensure_ascii=False)}',
            f'mcp_servers.business.args={json.dumps([tools_script], ensure_ascii=False)}',
            'mcp_servers.business.required=true',
        ])
        env = {"CODEX_HOME": str(home), "AGENT_API_KEY": ""}
        if mode == "chatgpt":
            env["MODEL_API_KEY"] = ""
        runtime = CodexConfig(
            cwd=str(workspace),
            env=env,
            config_overrides=tuple(overrides),
        )
        instructions = os.getenv("AGENT_INSTRUCTIONS") or (
            "你是通用任务助手。按用户的语言回答，结合对话上下文完成任务。"
            "需要外部事实时使用可用工具，依据实际返回值作答。"
        )
        return cls(api_key, provider, model, instructions, runtime)
