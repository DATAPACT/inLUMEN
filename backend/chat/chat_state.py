"""Per-session agent state (the AutoGen team checkpoint) of the pipeline editor.

The state is stored in the ``chat_sessions`` table when ``DATABASE_URL`` is
set, otherwise as JSON files under ``CHAT_STATE_DIR``. Rows and files are
scoped to the workspace of the current request (auth.auth_middleware).
User-visible messages are kept in chat.conversations, not here.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from auth.auth_middleware import current_workspace_id
from workspaces.workspace_paths import contained_path, safe_workspace_id
from workspaces.workspace_store import LOCAL_WORKSPACE_ID


STATE_DIR = Path(os.getenv("CHAT_STATE_DIR", "./state"))
_SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_ENGINE = None
_ENGINE_URL = ""
_ENGINE_LOCK = threading.Lock()


def _session_id(value: str) -> str:
    session_id = str(value or "").strip()
    if not _SAFE_SESSION_ID.fullmatch(session_id):
        raise ValueError("invalid chat session id")
    return session_id


def _database_url() -> str:
    return os.getenv("DATABASE_URL", "").strip()


def _engine():
    global _ENGINE, _ENGINE_URL
    database_url = _database_url().replace("postgresql://", "postgresql+psycopg://", 1)
    with _ENGINE_LOCK:
        if _ENGINE is not None and _ENGINE_URL == database_url:
            return _ENGINE
        if _ENGINE is not None:
            _ENGINE.dispose()
        engine = create_engine(database_url, pool_pre_ping=True)
        with engine.begin() as connection:
            connection.execute(
                text("""
            CREATE TABLE IF NOT EXISTS chat_sessions (
                workspace_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                state_json TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (workspace_id, session_id)
            )
            """)
            )
        _ENGINE = engine
        _ENGINE_URL = database_url
        return engine


def state_file(session_id: str) -> Path:
    """Return the state file path of a session in the current workspace.

    Creates the workspace directory. Raises ValueError for an unsafe session
    id and workspaces.workspace_paths.UnsafeWorkspacePath (400) for an unsafe
    workspace id.
    """
    workspace_id = current_workspace_id()
    filename = f"{_session_id(session_id)}.json"
    if workspace_id == LOCAL_WORKSPACE_ID:
        path = contained_path(STATE_DIR, filename)
    else:
        path = contained_path(
            STATE_DIR, "chat-sessions", safe_workspace_id(workspace_id), filename
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_state_from_disk(session_id: str) -> Any:
    """Return the stored agent state of a session, or None if there is none.

    Reads the database when ``DATABASE_URL`` is set, otherwise the file.
    """
    session_id = _session_id(session_id)
    if _database_url():
        engine = _engine()
        with engine.connect() as connection:
            row = connection.execute(
                text("""
                SELECT state_json FROM chat_sessions
                WHERE workspace_id=:workspace_id AND session_id=:session_id
            """),
                {
                    "workspace_id": current_workspace_id(),
                    "session_id": session_id,
                },
            ).first()
        return json.loads(str(row[0])) if row is not None else None
    path = state_file(session_id)
    if not path.exists():
        return None
    return json.loads(path.read_text("utf-8"))


def save_state_to_disk(session_id: str, team_state: Any) -> None:
    """Store the agent state of a session as JSON, replacing an older one."""
    session_id = _session_id(session_id)
    encoded = json.dumps(team_state, ensure_ascii=False)
    if _database_url():
        engine = _engine()
        with engine.begin() as connection:
            connection.execute(
                text("""
                INSERT INTO chat_sessions (
                    workspace_id, session_id, state_json, updated_at
                ) VALUES (
                    :workspace_id, :session_id, :state_json, now()
                )
                ON CONFLICT(workspace_id, session_id) DO UPDATE SET
                    state_json=excluded.state_json,
                    updated_at=now()
            """),
                {
                    "workspace_id": current_workspace_id(),
                    "session_id": session_id,
                    "state_json": encoded,
                },
            )
        return
    state_file(session_id).write_text(encoded, encoding="utf-8")


def clear_state_from_disk(session_id: str) -> None:
    """Delete the stored agent state of a session; no error if there is none."""
    session_id = _session_id(session_id)
    if _database_url():
        engine = _engine()
        with engine.begin() as connection:
            connection.execute(
                text("""
                DELETE FROM chat_sessions
                WHERE workspace_id=:workspace_id AND session_id=:session_id
            """),
                {
                    "workspace_id": current_workspace_id(),
                    "session_id": session_id,
                },
            )
        return
    path = state_file(session_id)
    if path.exists():
        path.unlink()


def clear_workspace_chat_states() -> int:
    """Remove every server-side chat session in the authenticated workspace."""
    workspace_id = current_workspace_id()
    if _database_url():
        with _engine().begin() as connection:
            result = connection.execute(text("DELETE FROM chat_sessions WHERE workspace_id=:workspace_id"),
                                        {"workspace_id": workspace_id})
            return result.rowcount
    # Local development mixes other state files in STATE_DIR; only scoped workspace
    # directories can be cleared in bulk without touching unrelated state.
    if workspace_id == LOCAL_WORKSPACE_ID:
        return 0
    directory = contained_path(
        STATE_DIR, "chat-sessions", safe_workspace_id(workspace_id)
    )
    removed = 0
    if directory.is_dir():
        for path in directory.glob("*.json"):
            if path.is_file():
                path.unlink()
                removed += 1
    return removed
