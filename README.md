# Codex 通用 Agent

用 Python 把 Codex app-server 封装为一个可部署的 HTTP 服务。客户端向 `POST /v1/chat` 发送任务，FastAPI 通过官方 `openai-codex` SDK 启动本地 app-server。Codex 负责多轮上下文、调用模型与调度工具。模型连接支持个人 ChatGPT 订阅、标准 Responses 网关和业务网关。

例如，用户问“上海现在几点”，模型可以请求 `current_time`。Codex 调用 Python 工具，把实际时间发回模型，客户端收到最终回答。后续提问带上同一个 `thread_id` 即可续聊。

## 云服务器部署

服务器需要 Docker 和 Docker Compose。镜像自带 Python 和配套版本的 Codex 运行时。订阅模式需要容器能访问 OpenAI 的登录和推理服务，网关模式需要能访问指定网关。

1. 首次部署时，在项目目录执行 `install -m 600 .env.example .env`，填好 `AGENT_API_KEY`。新模板选用 `chatgpt`，省略 `CODEX_AUTH_MODE` 时使用 `standard`。从旧版升级的网关部署，请先按下方「旧版网关升级」迁移配置和会话。

   | 配置 | 用途 |
   | --- | --- |
   | `CODEX_AUTH_MODE` | `chatgpt` 使用 ChatGPT 订阅，`standard` 连接标准 Responses 网关，`gateway` 通过业务 code 调用 toText 接口 |
   | `CHATGPT_MODEL` | 订阅模式可选。留空由 Codex 选择默认模型，也可填写账号有权使用的模型 |
   | `MODEL_BASE_URL` | `standard` 必填。网关 API 前缀，例如 `https://gateway.example.com/v1`。Codex 会追加 `/responses` |
   | `MODEL_NAME` | `standard` 必填。标准网关接受的模型 ID 或部署别名 |
   | `MODEL_API_KEY` | 标准网关的 Bearer 密钥。免鉴权的内网网关可留空 |
   | `AGENT_API_KEY` | 所有模式都必填。业务客户端调用本 Agent 使用的独立密钥，可用 `openssl rand -hex 32` 生成 |
   | `AGENT_INSTRUCTIONS` | 可选的助手角色与业务指令，留空使用通用助手指令 |
   | `AGENT_PORT` | 可选的宿主机监听端口，默认 8000 |

2. 构建并启动服务。

   ```bash
   docker compose up -d --build
   curl -fsS http://127.0.0.1:8000/healthz
   ```

   `/healthz` 返回 `{"status":"ok"}` 表示 HTTP 服务就绪。只改 `.env` 时执行 `docker compose up -d`。升级源码或依赖后执行 `docker compose up -d --build agent`。如果启动日志仍提示 `CODEX_AUTH_MODE 必须是 chatgpt 或 gateway`，说明容器仍在使用旧版代码，需要用包含新模式的源码重建镜像。

3. **使用 Plus 订阅时**，在个人 ChatGPT 账号的安全设置中启用设备码登录，在云服务器上执行以下命令。

   ```bash
   docker compose exec agent python -m agent.auth login
   ```

   在自己的浏览器打开终端显示的官方链接，登录订阅账号，输入一次性设备码。等待终端提示登录成功，再用以下命令确认。显示 `Logged in using ChatGPT` 后即可发送任务。网关模式填好网关配置即可发送任务。

   ```bash
   docker compose exec agent python -m agent.auth status
   ```

   登录状态和订阅会话保存在命名卷的 `/data/codex/chatgpt` 下。个人订阅适用于自己调用的 Agent。管理员可在服务器终端运行 `docker compose exec agent python -m agent.auth logout` 退出该账号。一次性设备码和卷内的 `auth.json` 都属于敏感凭证。[官方设备码登录说明](https://developers.openai.com/codex/auth/#login-on-headless-devices)

4. 需要从公网调用时，将服务器上的 HTTPS 反向代理指向 `127.0.0.1:8000`。Compose 默认仅发布回环端口。使用 Nginx 时在现有 HTTPS 站点中加入以下配置，以便长回复逐块送达客户端。

   ```nginx
   location /v1/chat {
       proxy_pass http://127.0.0.1:8000;
       proxy_http_version 1.1;
       proxy_buffering off;
       proxy_read_timeout 360s;
   }
   ```

## 业务网关配置

在 `.env` 中设置以下参数。`GATEWAY_URL` 可以填域名或完整的 toText 地址。只填域名时会自动追加 `/ai/v1/toText`。其他部署如使用 `/v1/ai/toText`，直接填写对应 URL。

```dotenv
CODEX_AUTH_MODE=gateway
GATEWAY_URL=https://gateway.example.com/ai/v1/toText
GATEWAY_CODE=
GATEWAY_API_KEY=
GATEWAY_SYSTEM=
GATEWAY_AUTH_ID=
GATEWAY_OPERATOR=
GATEWAY_WEIXIN_BLONGS_ID=
```

`GATEWAY_CODE` 填业务调度 code。鉴权参数按上游部署填写。使用系统密钥时，`GATEWAY_API_KEY` 作为 `x-api-key` 请求头，`GATEWAY_SYSTEM` 同时写入请求头 `x-system-id` 和请求体 `system`。沿用旧系统鉴权的部署填写 `GATEWAY_STREAM_ID` 和 `GATEWAY_SYSTEM_ID`，分别传入 `x-stream-id` 和 `x-system-id`。两种方式都可通过 `GATEWAY_AUTH_ID` 指定授权的 `auth-id`，通过 `GATEWAY_OPERATOR` 和 `GATEWAY_WEIXIN_BLONGS_ID` 指定操作人和项目归属。每次上游请求生成独立的 `client_request_id`。可选的 `GATEWAY_MODEL_NAME` 用于指定 Codex 看到的模型名，默认 `gateway`。上游实际使用的模型由 `GATEWAY_CODE` 选定。

调用方继续使用 `/v1/chat`。Codex 将 Responses 输入发给容器内仅监听回环地址的适配器，适配器将文本历史和工具调用转换为业务网关的 `prompts`、`tools`，向配置地址发送 `code`、`protocol: "responses"`、`raw_result: true` 和 `stream: true`。即使调用方选择普通 JSON，适配器仍从业务网关读取 SSE，由 Agent 汇总最终回复。业务网关模式支持文本与函数工具，保留 MCP 工具命名空间和调用关联 ID。业务网关的历史字段可承载文本和工具记录，模型内部 reasoning 条目会被略过。

## 发送任务与续聊

在调用方设置 `AGENT_API_KEY` 为访问密钥。也可以打开服务的 `/docs` 页面，点击 **Authorize** 后直接测试接口。

```bash
curl -sS http://127.0.0.1:8000/v1/chat \
  -H "Authorization: Bearer ${AGENT_API_KEY}" \
  --json '{"message":"查一下上海现在几点，并记住我所在的时区。"}'
```

普通响应包含 `thread_id`、`turn_id`、`text`。把返回的 `thread_id` 填入下一次请求，Codex 会恢复已有上下文。

```bash
curl -N http://127.0.0.1:8000/v1/chat \
  -H "Authorization: Bearer ${AGENT_API_KEY}" \
  --json '{"thread_id":"替换为上一步返回的会话 ID","message":"换算成 UTC 是几点？","stream":true}'
```

开启 `stream` 后返回 SSE。先从 `started` 读取会话 ID，再按 `item_id` 拼接 `delta.text`。调用工具时，`tool` 事件给出工具名称和状态。`message.text` 是该条消息的完整内容，可用来校准已拼接的文本。`done` 表示本轮成功，`error` 表示本轮失败。流开始后发生的错误通过事件返回。

## 模型与工具

- 标准网关需要支持 `POST /responses` 的 SSE 输出。使用内置业务工具时，网关和模型还需支持带 `namespace` 的函数声明、函数调用及 `function_call_output` 回传。换模型时修改 `MODEL_BASE_URL`、`MODEL_NAME` 和对应密钥即可。
- 在 `agent/business_tools.py` 中添加带类型注解、用途说明和 `@server.tool()` 的 Python 函数，重新构建镜像即可扩展业务能力。现有 `current_time` 是可运行的参考。Codex 通过 stdio 连接工具进程，工具无需单独发布端口。
- 云部署默认使用只读沙箱，关闭 Shell 工具。业务动作由注册的 MCP 工具执行。部署时保持一个服务实例、一个 Uvicorn worker，适用于共用一个访问密钥的受信任业务方。

## 会话与排查

### 旧版网关升级

通过业务 code 调用 toText 的部署，将原 `.env` 中的模式改为 `gateway`，业务网关变量前缀统一改为 `GATEWAY_`，保留原地址和凭证值。曾使用 `MODEL_NAME` 指定业务网关显示名称的，改填 `GATEWAY_MODEL_NAME`。直接连接标准 Responses 接口的部署使用 `standard` 和原有的 `MODEL_*` 配置。

需要继续使用旧 `thread_id` 时，先运行 `docker compose stop agent` 并备份数据卷，然后用 `docker compose build agent` 构建新镜像。按原接入方式执行下表中的命令。

| 原接入方式 | 会话迁移命令 |
| --- | --- |
| 业务网关 | `docker compose run --rm --no-deps agent python -m agent.migrate_sessions gateway '原业务网关目录名'`。将占位符替换为原目录名，可用 `docker compose run --rm --no-deps agent ls /data/codex` 查看 |
| 标准 Responses 接口 | `docker compose run --rm --no-deps agent python -m agent.migrate_sessions standard` |

迁移会修正 SQLite 索引中的提供方标识。业务网关还会迁移会话目录和索引中的绝对路径。执行 `docker compose up -d agent` 后即可用原会话 ID 续聊。

### 常见问题

| 现象 | 行为与处理 |
| --- | --- |
| 容器重建后继续对话 | 保留 `agent-data` 卷和 Compose 项目名，在原模式下使用同一 `thread_id` 续聊。各模式独立保存会话，切换模式时新建会话，切回后可继续使用原 ID |
| HTTP 401 | 检查客户端的 `Authorization: Bearer ...` 与服务的 `AGENT_API_KEY` |
| HTTP 404 | 服务未找到指定会话，核对 ID 和使用的数据卷 |
| HTTP 409 / 429 | 同一会话一次执行一轮，服务最多并行执行 4 轮。等上一轮完成或按 `Retry-After` 稍后重试 |
| HTTP 503 | 订阅模式未检测到 ChatGPT 登录。在容器中运行上方的 `status` 和 `login` 命令 |
| HTTP 502 / SSE error | 订阅模式检查账号状态、额度和模型权限。网关模式检查上游 `/responses`、模型 ID 和工具协议。服务日志可用 `docker compose logs --tail 100 agent` 查看 |
| HTTP 504 / SSE timeout | 检查网关响应延迟。会话初始化限时 30 秒，每轮模型与工具执行限时 300 秒 |

每个请求持有独立的 app-server 子进程，结束后释放。恢复会话时从持久卷读取历史。备份或迁移时停止服务后复制整个卷，以便一并保留会话记录和 SQLite 状态。

本地开发可使用 Python 3.11+ 和 uv，在填好 `.env` 后执行以下命令。默认数据目录为项目下的 `.agent-data/`，可用 `CODEX_HOME` 和 `AGENT_WORKSPACE` 指定专用目录。

```bash
uv run --env-file .env --with-requirements requirements.txt uvicorn agent.main:app --host 127.0.0.1 --port 8000
```

本地订阅登录使用同一份 `.env`，命令为 `uv run --env-file .env --with-requirements requirements.txt python -m agent.auth login`。本地 Agent 默认将订阅登录保存在 `.agent-data/codex/chatgpt/`。
