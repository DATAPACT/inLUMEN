import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llm.llm_config import resolve_llm_config, select_model_client


class LLMConfigTest(unittest.TestCase):
    def test_requires_request_supplied_configuration(self):
        with self.assertRaisesRegex(ValueError, "LLM provider is required"):
            resolve_llm_config({})

    def test_ignores_backend_environment_llm_configuration(self):
        previous_values = {
            key: os.environ.get(key)
            for key in (
                "LLM_PROVIDER",
                "LLM_BASE_URL",
                "LLM_API_KEY",
                "LLM_MODEL",
            )
        }
        try:
            os.environ["LLM_PROVIDER"] = "openrouter"
            os.environ["LLM_BASE_URL"] = "https://openrouter.ai/api/v1"
            os.environ["LLM_API_KEY"] = "env-secret"
            os.environ["LLM_MODEL"] = "gpt-oss-120b"

            with self.assertRaisesRegex(ValueError, "LLM provider is required"):
                resolve_llm_config({})
        finally:
            for key, value in previous_values.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_requires_browser_supplied_api_key(self):
        with self.assertRaisesRegex(ValueError, "LLM API key is required"):
            resolve_llm_config({
                "provider": "openrouter",
                "model": "gpt-oss-120b",
                "base_url": "https://openrouter.ai/api/v1",
            })

    def test_accepts_browser_supplied_configuration(self):
        config = resolve_llm_config({
            "provider": "openrouter",
            "model": "gpt-oss-120b",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": "session-secret",
        })

        self.assertEqual("openrouter", config.provider)
        self.assertEqual("openai/gpt-oss-120b", config.model)
        self.assertEqual("https://openrouter.ai/api/v1", config.base_url)
        self.assertEqual("session-secret", config.api_key)

    @patch("llm.llm_config.OpenAIChatCompletionClient")
    def test_restricts_openrouter_to_selected_provider(self, client_mock):
        config = resolve_llm_config({
            "provider": "openrouter",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": "session-secret",
            "openrouter_provider_only": ["Cerebras"],
        })

        select_model_client(config)

        self.assertEqual(("cerebras",), config.openrouter_provider_only)
        self.assertEqual(
            {"provider": {"only": ["cerebras"]}},
            client_mock.call_args.kwargs["extra_body"],
        )
        self.assertEqual(
            {
                "HTTP-Referer": "https://github.com/DATAPACT/inLUMEN",
                "X-OpenRouter-Title": "inLUMEN",
            },
            client_mock.call_args.kwargs["default_headers"],
        )


class LLMSelectionLogTest(unittest.TestCase):
    def test_selection_log_masks_credentials_in_the_base_url(self):
        from llm.llm_config import LLMConfig, log_llm_selection

        config = LLMConfig(
            provider="openai-compatible", model="m",
            base_url="https://user:url-secret@llm.internal/v1", api_key="k",
        )
        with self.assertLogs("llm.llm_config", level="INFO") as logs:
            log_llm_selection("chat", config)
        text = "\n".join(logs.output)
        self.assertIn("llm.internal/v1", text)
        self.assertNotIn("url-secret", text)


if __name__ == "__main__":
    unittest.main()
