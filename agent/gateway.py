"""将 Codex Responses 请求转为业务网关的 toText 请求。"""

import hashlib
import json
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import aiohttp
from aiohttp import web

from .config import GatewayConfig

logger = logging.getLogger("uvicorn.error")


def function_name(name: str, namespace: str | None = None) -> str:
    if not namespace:
        return name
    full = f"{namespace}__{name}"
    if len(full) <= 64:
        return full
    return f"{name[:46]}__{hashlib.sha256(full.encode()).hexdigest()[:16]}"


def text_content(content: str | list) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or any(
        part.get("type") not in {"input_text", "output_text", "text"} for part in content
    ):
        raise ValueError("业务网关文本接口当前仅支持文本内容")
    return "".join(part["text"] for part in content)


def to_prompts(body: dict) -> list[dict]:
    prompts = []
    if instructions := body.get("instructions"):
        prompts.append({"role": "system", "content": instructions})
    items = body["input"]
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    for item in items:
        kind = item.get("type", "message")
        if kind == "message":
            role = item["role"]
            prompts.append(
                {
                    "role": "system" if role == "developer" else role,
                    "content": text_content(item["content"]),
                }
            )
        elif kind == "function_call":
            function = {
                "name": function_name(item["name"], item.get("namespace")),
                "arguments": item["arguments"],
            }
            prompts.append(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": item["call_id"], "type": "function", "function": function}
                    ],
                }
            )
        elif kind == "function_call_output":
            prompts.append(
                {
                    "role": "tool",
                    "tool_call_id": item["call_id"],
                    "content": text_content(item["output"]),
                }
            )
        elif kind != "reasoning":
            raise ValueError(f"业务网关文本接口不支持 input 类型 {kind}")
    return prompts


def gateway_payload(body: dict, config: GatewayConfig) -> tuple[dict, dict]:
    payload = {
        **config.context,
        "code": config.code,
        "client_request_id": str(uuid4()),
        "protocol": "responses",
        "raw_result": True,
        "stream": True,
        "stream_type": "sse",
        "prompts": to_prompts(body),
    }
    aliases = {}
    functions = []
    names = set()
    for group in body.get("tools", []):
        namespace = group["name"] if group["type"] == "namespace" else None
        for tool in group["tools"] if namespace else [group]:
            if tool["type"] != "function":
                raise ValueError(f"业务网关文本接口不支持工具类型 {tool['type']}")
            name = function_name(tool["name"], namespace)
            if name in names:
                raise ValueError("业务网关工具名重复")
            names.add(name)
            if namespace:
                aliases[name] = (namespace, tool["name"])
            definition = {k: tool[k] for k in ("description", "parameters", "strict") if k in tool}
            functions.append({"type": "function", "function": {"name": name, **definition}})
    if functions:
        payload["tools"] = functions
        choice = body.get("tool_choice", "auto")
        if isinstance(choice, dict):
            choice = {
                "type": "function",
                "function": {"name": function_name(choice["name"], choice.get("namespace"))},
            }
        payload["tool_choice"] = choice
        payload["parallel_tool_calls"] = body.get("parallel_tool_calls", False)
    if effort := (body.get("reasoning") or {}).get("effort"):
        payload["reasoning_effort"] = effort
    for source, dest in (
        ("max_output_tokens", "max_completion_tokens"),
        ("temperature", "temperature"),
        ("top_p", "top_p"),
    ):
        if source in body:
            payload[dest] = body[source]
    return payload, aliases


def sse(data: dict) -> bytes:
    return ("data: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode()


def adapt_event(event: str, data: str, aliases: dict) -> bytes:
    if event == "meta" or data == "[DONE]":
        return b""
    value = json.loads(data)
    if (
        event == "error"
        or value.get("type") == "error"
        or value.get("status_code") not in (1, None)
    ):
        return sse({"type": "error", "code": "gateway_error", "message": "业务网关返回流式错误"})
    if not value.get("type", "").startswith("response."):
        return b""
    # Codex 按 namespace 和 name 查找 MCP 工具，业务网关只接受扁平函数名称。
    items = [value, value.get("item", {}), *(value.get("response") or {}).get("output", [])]
    for item in items:
        kind = item.get("type", "")
        if kind != "function_call" and not kind.startswith("response.function_call_arguments."):
            continue
        if alias := aliases.get(item.get("name")):
            item["namespace"], item["name"] = alias
    return sse(value)


async def events(content: aiohttp.StreamReader, aliases: dict) -> AsyncIterator[bytes]:
    event = ""
    data = []
    async for raw in content:
        line = raw.rstrip(b"\r\n").decode()
        if not line:
            if data and (frame := adapt_event(event, "\n".join(data), aliases)):
                yield frame
            event, data = "", []
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif line.startswith("event:"):
            event = line[6:].strip()
    if data and (frame := adapt_event(event, "\n".join(data), aliases)):
        yield frame


@asynccontextmanager
async def gateway_relay(config: GatewayConfig):
    token = secrets.token_urlsafe(32)
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=300, sock_connect=10),
        cookie_jar=aiohttp.DummyCookieJar(),
    ) as client:

        async def responses(request: web.Request) -> web.StreamResponse:
            auth = request.headers.get("Authorization", "")
            if not secrets.compare_digest(auth.encode(), f"Bearer {token}".encode()):
                raise web.HTTPUnauthorized()
            try:
                payload, aliases = gateway_payload(await request.json(), config)
            except (KeyError, ValueError, TypeError, AttributeError) as exc:
                raise web.HTTPBadRequest(text="无法转换 Codex 输入或工具定义") from exc

            downstream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            try:
                async with client.post(
                    config.url,
                    json=payload,
                    headers={"Accept": "text/event-stream", **config.headers},
                    allow_redirects=False,
                    read_bufsize=4 * 1024 * 1024,
                ) as upstream:
                    if upstream.status != 200 or upstream.content_type != "text/event-stream":
                        # 业务网关鉴权和业务错误也可能使用 HTTP 200 + JSON 信封。
                        logger.warning(
                            "业务网关请求失败 http=%s content_type=%s client_request_id=%s",
                            upstream.status,
                            upstream.content_type,
                            payload["client_request_id"],
                        )
                        raise web.HTTPBadGateway(text="业务网关未返回 Responses 事件流")
                    await downstream.prepare(request)
                    async for frame in events(upstream.content, aliases):
                        await downstream.write(frame)
            except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
                if not downstream.prepared:
                    raise web.HTTPBadGateway(text="无法连接业务网关") from None
                await downstream.write(
                    sse(
                        {
                            "type": "error",
                            "code": "gateway_stream_error",
                            "message": "业务网关事件流中断",
                        }
                    )
                )
            return downstream

        app = web.Application(client_max_size=32 * 1024 * 1024)
        app.router.add_post("/v1/responses", responses)
        runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            port = runner.addresses[0][1]
            yield f"http://127.0.0.1:{port}/v1", token
        finally:
            await runner.cleanup()
