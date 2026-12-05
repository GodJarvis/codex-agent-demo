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

    def test_standard_is_default_and_keeps_its_session_directory(self):
        os.environ.update(MODEL_BASE_URL="http://gateway.invalid/v1", MODEL_NAME="legacy")
        standard = Settings.load()
        self.assertEqual(standard.provider, "standard")
        self.assertIsNone(standard.gateway)
        self.assertEqual(standard.runtime.env["CODEX_HOME"], self.env["CODEX_HOME"])
        os.environ["CODEX_AUTH_MODE"] = "standard"
        self.assertEqual(Settings.load(), standard)

    def test_subscription_uses_its_own_provider_and_history(self):
        os.environ["CODEX_AUTH_MODE"] = "chatgpt"
        subscription = Settings.load()
        self.assertEqual(subscription.provider, "openai")
        self.assertIsNone(subscription.model)
        self.assertEqual(subscription.runtime.env["CODEX_HOME"], self.env["CODEX_HOME"] + "/chatgpt")
        self.assertFalse(any("gateway" in entry for entry in subscription.runtime.config_overrides))

    def test_gateway_uses_business_code_and_dedicated_history(self):
        os.environ.update(CODEX_AUTH_MODE="gateway", GATEWAY_CODE="qa-code",
                          GATEWAY_URL="https://gateway.invalid/v1/ai/toText",
                          GATEWAY_SYSTEM="test-system", GATEWAY_API_KEY="test-key",
                          GATEWAY_WEIXIN_BLONGS_ID="0", GATEWAY_AUTH_ID="123",
                          MODEL_NAME="standard-only", MODEL_API_KEY="standard-key")
        settings = Settings.load()
        self.assertEqual(settings.provider, "gateway")
        self.assertEqual(settings.model, "gateway")
        self.assertEqual(settings.runtime.env["CODEX_HOME"], self.env["CODEX_HOME"] + "/gateway")
        self.assertEqual(settings.runtime.env["GATEWAY_CODE"], "")
        self.assertEqual(settings.runtime.env["MODEL_API_KEY"], "")
        self.assertIn('model_providers.gateway.env_key="GATEWAY_RELAY_TOKEN"',
                      settings.runtime.config_overrides)
        self.assertNotIn("qa-code", repr(settings))
        self.assertEqual(settings.gateway.url, "https://gateway.invalid/v1/ai/toText")
        self.assertEqual(settings.gateway.headers,
                         {"x-api-key": "test-key", "x-system-id": "test-system", "auth-id": "123"})
        self.assertEqual(settings.gateway.context["extra_json"]["weixin_blongs_id"], 0)
        os.environ["GATEWAY_MODEL_NAME"] = "test-model"
        self.assertEqual(Settings.load().model, "test-model")

    def test_gateway_requires_both_system_credentials(self):
        os.environ.update(CODEX_AUTH_MODE="gateway", GATEWAY_URL="https://gateway.invalid",
                          GATEWAY_CODE="qa-code", GATEWAY_SYSTEM="test-system", GATEWAY_API_KEY="test-key")
        for name in ("GATEWAY_SYSTEM", "GATEWAY_API_KEY"):
            with (
                self.subTest(name=name),
                patch.dict(os.environ, {name: " "}),
                self.assertRaisesRegex(ValueError, name),
            ):
                Settings.load()

    def test_gateway_domain_uses_to_text_endpoint(self):
        os.environ.update(CODEX_AUTH_MODE="gateway", GATEWAY_CODE="qa-code",
                          GATEWAY_SYSTEM="test-system", GATEWAY_API_KEY="test-key")
        for url in ("https://gateway.invalid", "https://gateway.invalid/"):
            with self.subTest(url=url):
                os.environ["GATEWAY_URL"] = url
                self.assertEqual(Settings.load().gateway.url, "https://gateway.invalid/ai/v1/toText")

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
