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


def http_url(name: str) -> str:
    value = required(name).rstrip("/")
    url = urlsplit(value)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
    ):
        raise ValueError(f"{name} 应为 HTTP(S) 地址")
    return value


def standard_overrides() -> list[str]:
    base_url = http_url("MODEL_BASE_URL")
    if urlsplit(base_url).path.endswith("/responses"):
        raise ValueError("MODEL_BASE_URL 应为 HTTP(S) API 前缀，例如 https://gateway.example.com/v1")
    provider = "model_providers.standard"
    overrides = [
        f'{provider}.name="Standard Responses"',
        f"{provider}.base_url={json.dumps(base_url, ensure_ascii=False)}",
        f'{provider}.wire_api="responses"',
    ]
    if os.getenv("MODEL_API_KEY"):
        overrides.append(f'{provider}.env_key="MODEL_API_KEY"')
    return overrides


@dataclass(frozen=True)
class GatewayConfig:
    url: str
    code: str = field(repr=False)
    headers: dict[str, str] = field(repr=False)
    context: dict = field(repr=False)

    @classmethod
    def load(cls) -> "GatewayConfig":
        headers = {}
        context = {}
        for key, name in (("system", "GATEWAY_SYSTEM"), ("operator", "GATEWAY_OPERATOR")):
            if value := os.getenv(name):
                context[key] = value
        if belongs := os.getenv("GATEWAY_WEIXIN_BLONGS_ID"):
            context["extra_json"] = {"weixin_blongs_id": int(belongs)}
        if auth_id := os.getenv("GATEWAY_AUTH_ID"):
            headers["auth-id"] = auth_id
        if api_key := os.getenv("GATEWAY_API_KEY"):
            system = required("GATEWAY_SYSTEM")
            context["system"] = system
            headers.update({"x-api-key": api_key, "x-system-id": system})
        elif stream_id := os.getenv("GATEWAY_STREAM_ID"):
            headers.update({"x-system-id": required("GATEWAY_SYSTEM_ID"), "x-stream-id": stream_id})
        url = http_url("GATEWAY_URL")
        if not urlsplit(url).path:
            url += "/ai/v1/toText"
        return cls(url, required("GATEWAY_CODE"), headers, context)


@dataclass(frozen=True)
class Settings:
    api_key: bytes = field(repr=False)
    provider: str
    model: str | None
    instructions: str
    runtime: CodexConfig = field(repr=False)
    gateway: GatewayConfig | None = None

    @classmethod
    def load(cls) -> "Settings":
        mode = os.getenv("CODEX_AUTH_MODE", "standard").strip().lower()
        api_key = required("AGENT_API_KEY").encode()
        home = Path(os.getenv("CODEX_HOME", ".agent-data/codex")).resolve()
        gateway = None
        if mode == "chatgpt":
            provider = "openai"
            model = os.getenv("CHATGPT_MODEL", "").strip() or None
            home = home / "chatgpt"
            overrides = ['cli_auth_credentials_store="file"']
        elif mode == "standard":
            provider = "standard"
            model = required("MODEL_NAME")
            overrides = standard_overrides()
        elif mode == "gateway":
            provider = "gateway"
            home = home / provider
            gateway = GatewayConfig.load()
            model = os.getenv("GATEWAY_MODEL_NAME") or "gateway"
            overrides = [
                'model_providers.gateway.name="Business Gateway"',
                'model_providers.gateway.wire_api="responses"',
                'model_providers.gateway.env_key="GATEWAY_RELAY_TOKEN"',
                'model_providers.gateway.request_max_retries=0',
                'model_providers.gateway.stream_max_retries=0',
            ]
        else:
            raise ValueError("CODEX_AUTH_MODE 必须是 chatgpt、standard 或 gateway")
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
        env.update({name: "" for name in ("GATEWAY_CODE", "GATEWAY_API_KEY", "GATEWAY_STREAM_ID")})
        if mode in {"chatgpt", "gateway"}:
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
        return cls(api_key, provider, model, instructions, runtime, gateway)
