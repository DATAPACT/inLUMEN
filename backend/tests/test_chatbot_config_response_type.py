"""Chatbot configuration answers are JSON, also when they carry request text.

CodeQL py/reflective-xss reports ``return config`` in the two chatbot
configuration routes. That line returns only the (response, status) pair of
_json_error, whose message is fixed text; a stored configuration is answered
through jsonify. This test checks the content type of both kinds of answer.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import inlumen_api

HTML = "<script>alert(1)</script>"


class ChatbotConfigResponseTypeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {
            "APP_ENV": "development", "AUTH_ENABLED": "false", "DATABASE_URL": "",
            "INLUMEN_SECRET_DB_PATH": str(Path(temp.name) / "secrets.sqlite3"),
            "INLUMEN_SECRET_KEY_PATH": str(Path(temp.name) / "secrets.key"),
            "INLUMEN_SECRET_ENCRYPTION_KEY": "",
        })
        env.start()
        self.addCleanup(env.stop)
        self.stored = [{
            "id": "c1", "name": "Saved", "provider": "custom", "model": "m",
            "codegenModel": "c", "baseUrl": "https://llm.test/v1",
        }, {"id": "c2", "name": "No model", "baseUrl": "https://llm.test/v1"}]
        for target, kwargs in (
            ("_load_chatbot_configs", {"side_effect": lambda: list(self.stored)}),
            ("_save_chatbot_configs", {}),
            ("save_llm_credential", {}),
            ("has_llm_credential", {"return_value": False}),
        ):
            patcher = patch.object(inlumen_api, target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = inlumen_api.app.test_client()

    def test_validation_errors_are_json_without_the_request_text(self):
        for method, path in (("POST", "/api/chatbot-configs"), ("PUT", "/api/chatbot-configs/c2")):
            with self.subTest(method=method):
                response = self.client.open(path, method=method, json={
                    "name": HTML, "model": " ", "baseUrl": HTML, "codegenModel": HTML,
                })
                self.assertEqual(400, response.status_code)
                self.assertEqual("application/json", response.mimetype)
                self.assertEqual({"error": "model is required"}, response.get_json())
                self.assertNotIn(HTML, response.get_data(as_text=True))

    def test_saved_configuration_is_answered_as_json(self):
        response = self.client.put("/api/chatbot-configs/c1", json={"name": HTML})
        self.assertEqual(200, response.status_code)
        self.assertEqual("application/json", response.mimetype)
        self.assertEqual(HTML, response.get_json()["config"]["name"])


if __name__ == "__main__":
    unittest.main()
