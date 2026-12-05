import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from openai_codex.generated.v2_all import GetAccountResponse

from agent.config import Settings
from agent.main import ChatRequest, open_turn


class AuthModeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {
            "AGENT_API_KEY": "test-only",
            "CODEX_HOME": str(root / "codex"),
            "AGENT_WORKSPACE": str(root / "workspace"),
        }
        self.enterContext(patch.dict(os.environ, self.env, clear=True))

    def test_existing_gateway_keeps_its_session_directory(self):
        os.environ.update(MODEL_BASE_URL="http://gateway.invalid/v1", MODEL_NAME="legacy")
        gateway = Settings.load()
        self.assertEqual(gateway.provider, "gateway")
        self.assertEqual(gateway.runtime.env["CODEX_HOME"], self.env["CODEX_HOME"])
        for mode in ("standard", "gateway"):
            os.environ["CODEX_AUTH_MODE"] = mode
            self.assertEqual(Settings.load(), gateway)
        os.environ["CODEX_AUTH_MODE"] = "chatgpt"
        subscription = Settings.load()
        self.assertEqual(subscription.provider, "openai")
        self.assertIsNone(subscription.model)
        self.assertEqual(subscription.runtime.env["CODEX_HOME"], self.env["CODEX_HOME"] + "/chatgpt")
        self.assertFalse(any("gateway" in entry for entry in subscription.runtime.config_overrides))

    def test_phoenix_uses_business_code_and_dedicated_history(self):
        os.environ.update(CODEX_AUTH_MODE="phoenix-gateway", PHOENIX_CODE="qa-code",
                          PHOENIX_URL="https://gateway.invalid/v1/ai/toText",
                          PHOENIX_WEIXIN_BLONGS_ID="0", PHOENIX_AUTH_ID="123")
        settings = Settings.load()
        self.assertEqual(settings.provider, "phoenix-gateway")
        self.assertEqual(settings.runtime.env["CODEX_HOME"], self.env["CODEX_HOME"] + "/phoenix-gateway")
        self.assertEqual(settings.runtime.env["PHOENIX_CODE"], "")
        self.assertNotIn("qa-code", repr(settings))
        self.assertEqual(settings.phoenix.url, "https://gateway.invalid/v1/ai/toText")
        self.assertEqual(settings.phoenix.headers["auth-id"], "123")
        self.assertEqual(settings.phoenix.context["extra_json"]["weixin_blongs_id"], 0)

    def test_phoenix_domain_uses_to_text_endpoint(self):
        os.environ.update(CODEX_AUTH_MODE="phoenix-gateway", PHOENIX_CODE="qa-code")
        for url in ("https://gateway.invalid", "https://gateway.invalid/"):
            with self.subTest(url=url):
                os.environ["PHOENIX_URL"] = url
                self.assertEqual(Settings.load().phoenix.url, "https://gateway.invalid/ai/v1/toText")

    async def test_subscription_requires_chatgpt_identity_before_start_or_resume(self):
        os.environ["CODEX_AUTH_MODE"] = "chatgpt"
        state = SimpleNamespace(settings=Settings.load(), active=set())
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        client = AsyncMock()
        self.enterContext(patch("agent.main.AsyncCodex", return_value=client))

        for account in (None, {"type": "apiKey"}, {"type": "chatgpt", "email": None, "planType": "plus"}):
            client.account.return_value = GetAccountResponse.model_validate(
                {"account": account, "requiresOpenaiAuth": True}
            )
            for thread_id in (None, uuid4()):
                with self.subTest(account=account, resume=bool(thread_id)):
                    client.reset_mock()
                    body = ChatRequest(message="hello", thread_id=thread_id)
                    operation = client.thread_resume if thread_id else client.thread_start
                    if account is not None and account["type"] == "chatgpt":
                        operation.return_value.id = str(thread_id or uuid4())
                        async with open_turn(request, body):
                            pass
                        self.assertEqual(operation.await_args.kwargs["model_provider"], "openai")
                        operation.return_value.turn.assert_awaited_once_with("hello")
                    else:
                        with self.assertRaises(HTTPException) as caught:
                            async with open_turn(request, body):
                                self.fail("未验证订阅身份就启动了对话")
                        self.assertEqual(caught.exception.status_code, 503)
                        client.thread_start.assert_not_awaited()
                        client.thread_resume.assert_not_awaited()
                    self.assertEqual(state.active, set())
                    client.close.assert_awaited_once()
