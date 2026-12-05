import asyncio
import json
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import replace
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from openai_codex import (
    ApprovalMode,
    AsyncCodex,
    AsyncTurnHandle,
    CodexError,
    JsonRpcError,
    Sandbox,
)
from openai_codex.models import (
    AgentMessageDeltaNotification,
    ItemCompletedNotification,
    ItemStartedNotification,
    TurnCompletedNotification,
)
from pydantic import BaseModel, ConfigDict, StringConstraints

from .config import Settings
from .phoenix import phoenix_relay

logger = logging.getLogger("uvicorn.error")
bearer = HTTPBearer(auto_error=False)
TURN_TIMEOUT = 300
MAX_ACTIVE_TURNS = 4


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.load()
    async with AsyncExitStack() as resources:
        if settings.phoenix:
            url, token = await resources.enter_async_context(phoenix_relay(settings.phoenix))
            runtime = replace(
                settings.runtime,
                env={**(settings.runtime.env or {}), "CODEX_PHOENIX_RELAY_TOKEN": token},
                config_overrides=(*settings.runtime.config_overrides,
                                  f'model_providers.phoenix-gateway.base_url="{url}"'),
            )
            settings = replace(settings, runtime=runtime)
        app.state.settings = settings
        app.state.active = set()
        yield


app = FastAPI(title="Codex Agent", lifespan=lifespan)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64000)]
    thread_id: UUID | None = None
    stream: bool = False


class ChatReply(BaseModel):
    thread_id: str
    turn_id: str
    text: str


def authorize(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    if not credentials or not secrets.compare_digest(
        credentials.credentials.encode(), request.app.state.settings.api_key
    ):
        raise HTTPException(401, "Agent 访问密钥无效", headers={"WWW-Authenticate": "Bearer"})


@app.get("/healthz")
async def health():
    return {"status": "ok"}


async def request_resources() -> AsyncIterator[AsyncExitStack]:
    async with AsyncExitStack() as resources:
        yield resources


@asynccontextmanager
async def open_turn(request: Request, body: ChatRequest) -> AsyncIterator[AsyncTurnHandle]:
    settings: Settings = request.app.state.settings
    active: set[str] = request.app.state.active
    key = str(body.thread_id or uuid4())
    if key in active:
        raise HTTPException(409, "上一轮仍在执行")
    if len(active) >= MAX_ACTIVE_TURNS:
        raise HTTPException(429, "Agent 正忙，请稍后重试", headers={"Retry-After": "2"})
    active.add(key)
    client = AsyncCodex(settings.runtime)
    options = {
        "model": settings.model,
        "model_provider": settings.provider,
        "developer_instructions": settings.instructions,
        "sandbox": Sandbox.read_only,
        "approval_mode": ApprovalMode.deny_all,
    }
    try:
        async with asyncio.timeout(30):
            if settings.provider == "openai":
                account = (await client.account()).account
                if account is None or account.root.type != "chatgpt":
                    raise HTTPException(503, "订阅模式需要登录 ChatGPT，请联系服务管理员完成设备码登录")
            if body.thread_id is None:
                thread = await client.thread_start(**options)
                active.remove(key)
                key = thread.id
                active.add(key)
            else:
                try:
                    thread = await client.thread_resume(key, **options)
                except JsonRpcError as exc:
                    if any(s in exc.message.lower() for s in ("not found", "no rollout found", "unknown thread")):
                        raise HTTPException(404, "会话不存在") from exc
                    raise
            turn = await thread.turn(body.message)
        yield turn
    except TimeoutError:
        raise HTTPException(504, "Codex 请求超时") from None
    except (CodexError, OSError, RuntimeError) as exc:
        logger.warning("Codex 请求失败 (%s), thread=%s", type(exc).__name__, key)
        raise HTTPException(502, "Codex 请求失败，请检查上游模型连接和服务日志") from None
    finally:
        try:
            await client.close()
        finally:
            active.discard(key)


def frame(event: str, **data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def stream_turn(turn: AsyncTurnHandle, resources: AsyncExitStack) -> AsyncIterator[str]:
    yield frame("started", thread_id=turn.thread_id, turn_id=turn.id)
    terminal = frame("error", status="failed", detail="Codex 事件流中断")
    try:
        async with asyncio.timeout(TURN_TIMEOUT), aclosing(turn.stream()) as events:
            async for event in events:
                payload = event.payload
                if isinstance(payload, AgentMessageDeltaNotification):
                    yield frame("delta", item_id=payload.item_id, text=payload.delta)
                elif isinstance(payload, (ItemStartedNotification, ItemCompletedNotification)):
                    item = payload.item.root
                    if item.type == "mcpToolCall":
                        yield frame(
                            "tool", item_id=item.id, server=item.server, name=item.tool,
                            status=item.status.value,
                        )
                    elif item.type == "agentMessage" and isinstance(payload, ItemCompletedNotification):
                        yield frame(
                            "message", item_id=item.id, text=item.text,
                            phase=item.phase.value if item.phase else None,
                        )
                elif isinstance(payload, TurnCompletedNotification):
                    status = payload.turn.status.value
                    if status == "completed":
                        terminal = frame("done", status=status)
                    else:
                        logger.warning("Codex 轮次结束 (%s), turn=%s", status, turn.id)
                        terminal = frame("error", status=status, detail="Codex 未完成本轮请求")
                    break
    except TimeoutError:
        terminal = frame("error", status="timeout", detail="模型响应超时")
    except (CodexError, OSError, RuntimeError) as exc:
        logger.warning("Codex 流中断 (%s), turn=%s", type(exc).__name__, turn.id)
    # 收到结束事件后，客户端即可发起下一轮。
    await resources.aclose()
    yield terminal


@app.post(
    "/v1/chat",
    response_model=ChatReply,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def chat(
    body: ChatRequest,
    request: Request,
    _: Annotated[None, Depends(authorize)],
    resources: Annotated[AsyncExitStack, Depends(request_resources)],
):
    turn = await resources.enter_async_context(open_turn(request, body))
    if body.stream:
        return StreamingResponse(
            stream_turn(turn, resources),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    async with asyncio.timeout(TURN_TIMEOUT):
        result = await turn.run()
    if result.status.value != "completed":
        raise HTTPException(502, "Codex 未完成本轮请求")
    await resources.aclose()
    return ChatReply(thread_id=turn.thread_id, turn_id=turn.id, text=result.final_response or "")
