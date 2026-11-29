"""Workspace file paths stay inside their base directory (CodeQL py/path-injection).

The workspace id comes from the request context (auth.auth_middleware). The
workspace store only creates UUIDs and ``local-workspace``, but the files of
chat.chat_state and llm.chatbot_config_store must not depend on that.
"""

import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from chat import chat_state
from llm import chatbot_config_store
from workspaces.workspace_paths import UnsafeWorkspacePath, contained_path, safe_workspace_id
from workspaces.workspace_store import LOCAL_WORKSPACE_ID

HOSTILE_WORKSPACE_IDS = [
    "../outside",
    "..",
    "a/../../outside",
    "/etc",
    "..%2F..%2Foutside",
    "%2e%2e",
    "a\\..\\outside",
    "a\x00b",
    "a" * 65,
    "",
    ".hidden",
    "a b",
    "a\n",
    None,
    42,
]


class SafeWorkspaceIdTests(unittest.TestCase):
    def test_accepts_ids_of_the_workspace_store(self):
        for value in (str(uuid.uuid4()), LOCAL_WORKSPACE_ID, "workspace-a", "a" * 64):
            with self.subTest(value=value):
                self.assertEqual(value, safe_workspace_id(value))

    def test_refuses_hostile_ids(self):
        for value in HOSTILE_WORKSPACE_IDS:
            with self.subTest(value=value), self.assertRaises(UnsafeWorkspacePath):
                safe_workspace_id(value)


class ContainedPathTests(unittest.TestCase):
    def test_joins_parts_below_the_base(self):
        with tempfile.TemporaryDirectory() as root:
            path = contained_path(root, "chat-sessions", "w", "s.json")
            self.assertEqual(
                Path(os.path.realpath(root), "chat-sessions", "w", "s.json"), path
            )

    def test_refuses_paths_outside_the_base(self):
        with tempfile.TemporaryDirectory() as root:
            for parts in (("..",), ("../x.json",), ("a", "..", "..", "x"), ("/etc/passwd",), ("",), (".",)):
                with self.subTest(parts=parts), self.assertRaises(UnsafeWorkspacePath):
                    contained_path(root, *parts)

    def test_relative_base_is_resolved(self):
        with tempfile.TemporaryDirectory() as root:
            previous = os.getcwd()
            os.chdir(root)
            try:
                self.assertEqual(
                    Path(os.path.realpath(root), "state", "a.json"),
                    contained_path("./state", "a.json"),
                )
            finally:
                os.chdir(previous)


class ChatStatePathTests(unittest.TestCase):
    def _patch(self, root, workspace_id):
        return (
            patch.object(chat_state, "STATE_DIR", Path(root)),
            patch.object(chat_state, "_database_url", return_value=""),
            patch.object(chat_state, "current_workspace_id", return_value=workspace_id),
        )

    def test_valid_workspace_keeps_its_directory(self):
        workspace_id = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as root:
            first, second, third = self._patch(root, workspace_id)
            with first, second, third:
                chat_state.save_state_to_disk("session-1", {"a": 1})
                self.assertEqual({"a": 1}, chat_state.load_state_from_disk("session-1"))
                expected = Path(os.path.realpath(root), "chat-sessions", workspace_id, "session-1.json")
                self.assertEqual(expected, chat_state.state_file("session-1"))
                self.assertTrue(expected.is_file())
                chat_state.clear_state_from_disk("session-1")
                self.assertFalse(expected.exists())

    def test_local_workspace_uses_the_state_directory(self):
        with tempfile.TemporaryDirectory() as root:
            first, second, third = self._patch(root, LOCAL_WORKSPACE_ID)
            with first, second, third:
                self.assertEqual(
                    Path(os.path.realpath(root), "s.json"), chat_state.state_file("s")
                )

    def test_hostile_workspace_id_is_refused_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as parent:
            root = Path(parent, "state")
            root.mkdir()
            for workspace_id in HOSTILE_WORKSPACE_IDS:
                first, second, third = self._patch(root, workspace_id)
                with self.subTest(workspace_id=workspace_id), first, second, third:
                    with self.assertRaises(UnsafeWorkspacePath):
                        chat_state.save_state_to_disk("session-1", {"a": 1})
                    with self.assertRaises(UnsafeWorkspacePath):
                        chat_state.load_state_from_disk("session-1")
                    with self.assertRaises(UnsafeWorkspacePath):
                        chat_state.clear_state_from_disk("session-1")
                    with self.assertRaises(UnsafeWorkspacePath):
                        chat_state.clear_workspace_chat_states()
            self.assertEqual(["state"], os.listdir(parent))
            self.assertEqual([], os.listdir(root))

    def test_hostile_session_id_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            first, second, third = self._patch(root, "workspace-a")
            with first, second, third:
                for session_id in ("../x", "/etc/passwd", "a/b", "..", "a\x00b", "a" * 200, "%2e%2e%2fx"):
                    with self.subTest(session_id=session_id), self.assertRaises(ValueError):
                        chat_state.state_file(session_id)


class ChatbotConfigPathTests(unittest.TestCase):
    def _patch(self, workspace_id):
        return (
            patch.object(chatbot_config_store, "_database_url", return_value=""),
            patch.object(chatbot_config_store, "current_workspace_id", return_value=workspace_id),
        )

    def test_valid_workspace_file(self):
        workspace_id = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as root:
            fallback = Path(root, "chatbot_configurations.json")
            first, second = self._patch(workspace_id)
            with first, second:
                chatbot_config_store.save_chatbot_configs(fallback, [{"id": "c1"}])
                self.assertEqual([{"id": "c1"}], chatbot_config_store.load_chatbot_configs(fallback))
            self.assertTrue(Path(root, f"chatbot_configurations-{workspace_id}.json").is_file())
            self.assertFalse(fallback.exists())

    def test_local_workspace_uses_the_fallback_file(self):
        with tempfile.TemporaryDirectory() as root:
            fallback = Path(root, "chatbot_configurations.json")
            first, second = self._patch(LOCAL_WORKSPACE_ID)
            with first, second:
                chatbot_config_store.save_chatbot_configs(fallback, [{"id": "c1"}])
                self.assertEqual([{"id": "c1"}], chatbot_config_store.load_chatbot_configs(fallback))
            self.assertTrue(fallback.is_file())

    def test_hostile_workspace_id_is_refused_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as parent:
            root = Path(parent, "state")
            root.mkdir()
            fallback = root / "chatbot_configurations.json"
            for workspace_id in HOSTILE_WORKSPACE_IDS:
                first, second = self._patch(workspace_id)
                with self.subTest(workspace_id=workspace_id), first, second:
                    with self.assertRaises(UnsafeWorkspacePath):
                        chatbot_config_store.save_chatbot_configs(fallback, [{"id": "c1"}])
                    with self.assertRaises(UnsafeWorkspacePath):
                        chatbot_config_store.load_chatbot_configs(fallback)
            self.assertEqual(["state"], os.listdir(parent))
            self.assertEqual([], os.listdir(root))


class RefusedWorkspaceIdAnswerTests(unittest.TestCase):
    def test_route_answers_400_with_a_fixed_message(self):
        import inlumen_api

        with tempfile.TemporaryDirectory() as root, \
                patch.dict(os.environ, {"APP_ENV": "development", "AUTH_ENABLED": "false", "DATABASE_URL": ""}), \
                patch.object(inlumen_api, "CHATBOT_CONFIGS_PATH", Path(root, "chatbot_configurations.json")), \
                patch.object(chatbot_config_store, "current_workspace_id", return_value="../../outside"):
            response = inlumen_api.app.test_client().get("/api/chatbot-configs")
        self.assertEqual(400, response.status_code)
        self.assertEqual("application/json", response.mimetype)
        body = response.get_json()
        self.assertEqual("The workspace id cannot be used for a file name.", body["detail"])
        self.assertNotIn("outside", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
