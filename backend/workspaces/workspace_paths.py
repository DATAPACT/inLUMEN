"""Paths of per-workspace files on the local disk.

Without ``DATABASE_URL`` the chat agent state (chat.chat_state) and the saved
chatbot configurations (llm.chatbot_config_store) are JSON files whose paths
contain the workspace id. Every such path is built here:

- ``safe_workspace_id`` accepts only ids of the form the workspace store
  creates (a UUID, or ``local-workspace``): letters, digits, ``_`` and ``-``,
  at most 64 characters, starting with a letter or digit.
- ``contained_path`` joins validated parts to a base directory and refuses the
  result when it is not inside that directory.
"""
from __future__ import annotations

import os
import re
from pathlib import Path


_SAFE_WORKSPACE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def safe_workspace_id(value: object) -> str:
    """Return ``value`` when it can be used as a file or directory name.

    Raises ValueError for any other value, for example one that holds a path
    separator, ``..``, a NUL character or more than 64 characters.
    """
    workspace_id = value if isinstance(value, str) else ""
    if not _SAFE_WORKSPACE_ID.fullmatch(workspace_id):
        raise ValueError("invalid workspace id")
    return workspace_id


def contained_path(base: str | os.PathLike[str], *parts: str) -> Path:
    """Return ``base`` joined with ``parts``, checked to stay inside ``base``.

    The base directory is resolved with ``os.path.realpath``; the joined path
    is normalised with ``os.path.normpath``, so ``..`` and absolute parts
    cannot leave the base. A symbolic link set up by the operator for the
    last part (for example a configuration file) keeps working. Raises
    ValueError when the path is not below the base directory.
    """
    base_path = os.path.realpath(base)
    prefix = base_path if base_path.endswith(os.sep) else base_path + os.sep
    full_path = os.path.normpath(os.path.join(base_path, *parts))
    if not full_path.startswith(prefix):
        raise ValueError("path is outside its base directory")
    return Path(full_path)
