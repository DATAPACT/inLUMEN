"""Which workspace a generation run executes for.

Authenticated deployments set this per request (the codegen service's
security middleware); library callers keep the local default.
"""
from __future__ import annotations

from contextvars import ContextVar

# Outside "local-workspace", the sandbox refuses to download an input file
# from storage that was not staged with the request
# (sandbox.fetch_configured_input); the codegen service also uses the value
# to give each workspace its own Docker volume for model files.
EXECUTION_WORKSPACE: ContextVar[str] = ContextVar("execution_workspace", default="local-workspace")
