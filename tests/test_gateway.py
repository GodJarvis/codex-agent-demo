import json
import os
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from agent.config import GatewayConfig
from agent.gateway import gateway_relay


class GatewayRelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_translates_tool_history_and_restores_namespace_in_sse(self):
        received = []

        async def upstream(request):
            received.append(({k.lower(): v for k, v in request.headers.items()}, await request.json()))
            result = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await result.prepare(request)
            await result.write(b'event: meta\r\ndata: {"status_code":1}\r\n\r\n')
            item = {"type": "function_call", "name": "business__clock", "call_id": "c2"}
            for event in (
                {"type": "response.output_item.done", "item": item},
                {"type": "response.completed", "response": {"output": [item]}},
            ):
                encoded = json.dumps(event).encode()
                await result.write(b"data: " + encoded[:10])
                await result.write(encoded[10:] + b"\r\n\r\n")
            return result

        app = web.Application()
        app.router.add_post("/v1/ai/toText", upstream)
        async with TestServer(app) as server, ClientSession() as client:
            env = {
                "GATEWAY_URL": str(server.make_url("/v1/ai/toText")),
                "GATEWAY_CODE": "test-code",
                "GATEWAY_API_KEY": "upstream-key",
                "GATEWAY_SYSTEM": "demo",
            }
            with patch.dict(os.environ, env, clear=True):
                config = GatewayConfig.load()
            async with gateway_relay(config) as (url, token):
                async with client.post(url + "/responses", json={}) as denied:
                    self.assertEqual(denied.status, 401)
                body = {
                    "instructions": "保持简短",
                    "input": [
                        {"role": "user", "content": [{"type": "input_text", "text": "时间"}]},
                        {
                            "type": "function_call",
                            "namespace": "business",
                            "name": "clock",
                            "arguments": "{}",
                            "call_id": "c1",
                        },
                        {"type": "function_call_output", "call_id": "c1", "output": "10:00"},
                    ],
                    "tools": [
                        {
                            "type": "namespace",
                            "name": "business",
                            "tools": [
                                {
                                    "type": "function",
                                    "name": "clock",
                                    "parameters": {"type": "object"},
                                }
                            ],
                        }
                    ],
                }
                async with client.post(
                    url + "/responses", json=body, headers={"Authorization": f"Bearer {token}"}
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    frames = [
                        json.loads(line[6:]) for line in (await resp.text()).splitlines() if line
                    ]

        self.assertEqual(len(received), 1)
        headers, payload = received[0]
        self.assertNotIn("authorization", headers)
        self.assertEqual({k: v for k, v in headers.items() if k.startswith("x-") or k == "auth-id"},
                         {"x-api-key": "upstream-key", "x-system-id": "demo"})
        self.assertEqual(payload["system"], "demo")
        self.assertEqual(payload["code"], "test-code")
        self.assertEqual(payload["protocol"], "responses")
        self.assertIs(payload["raw_result"], True)
        self.assertIs(payload["stream"], True)
        self.assertEqual(payload["tools"][0]["function"]["name"], "business__clock")
        self.assertEqual(payload["prompts"][0], {"role": "system", "content": "保持简短"})
        self.assertEqual(payload["prompts"][2]["tool_calls"][0]["id"], "c1")
        self.assertEqual(payload["prompts"][3]["tool_call_id"], "c1")
        self.assertEqual(len(frames), 2)
        for item in (frames[0]["item"], frames[1]["response"]["output"][0]):
            self.assertEqual(
                (item["namespace"], item["name"], item["call_id"]), ("business", "clock", "c2")
            )

    async def test_json_business_error_fails_before_streaming(self):
        async def rejected(request):
            return web.json_response({"status_code": -1, "msg": "系统密钥鉴权失败"})

        app = web.Application()
        app.router.add_post("/ai/v1/toText", rejected)
        async with TestServer(app) as server, ClientSession() as client:
            config = GatewayConfig(str(server.make_url("/ai/v1/toText")), "test", {}, {})
            async with (
                gateway_relay(config) as (url, token),
                client.post(
                    url + "/responses",
                    json={"input": "hello"},
                    headers={"Authorization": f"Bearer {token}"},
                ) as resp,
            ):
                self.assertEqual(resp.status, 502)
