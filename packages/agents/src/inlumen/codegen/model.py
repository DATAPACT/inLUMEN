"""How the code generator reaches a model, and who hears about each request.

Every model call goes through :func:`inlumen.codegen.llm.generate_json`. By
default it posts to the OpenAI-compatible endpoint in the request's
``LLMConfig`` (:class:`HttpModelClient`). A library caller can install any
:class:`ModelClient` for one run with :func:`use_model`, and receive one event
per request with :func:`use_events`.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from inlumen.contracts.events import EventSink  # noqa: F401  (re-exported)

# The public names of this module, see the Stability section of the README.
__all__ = [
    "ModelClient",
    "ModelReply",
]


@dataclass
class ModelReply:
    """One chat completion: the message content and the provider's usage block.

    ``usage`` uses the chat-completions keys (``prompt_tokens``,
    ``completion_tokens``, ``total_tokens`` and, when known, ``cost`` in USD).
    ``content`` is the reply text, or a list of parts whose ``text`` values
    are joined. ``finish_reason`` is the provider's (``"length"`` or
    ``"max_tokens"`` marks a cut-off reply); ``raw`` is the whole provider
    response, which the generator does not read.
    """

    content: Any
    usage: dict[str, Any] | None = None
    finish_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


@runtime_checkable
class ModelClient(Protocol):
    """Answers one system + user prompt; the generator parses the reply.

    Any object with a ``name`` and an async ``complete`` method fits; pass it
    to :func:`inlumen.codegen.run.generate` or install it with
    :func:`use_model`. ``name`` is reported as the model in each request
    event.
    """

    name: str

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_output: bool,
        max_tokens: int,
    ) -> ModelReply:
        """Send one request and return the reply.

        ``json_output`` asks for a JSON object (JSON mode) when the client
        supports it; ``max_tokens`` limits the length of the reply. Set
        ``finish_reason`` to ``"length"`` or ``"max_tokens"`` for a reply cut
        off at that limit, so that the generator asks once more (with a
        higher limit, or for a shorter reply). An exception raised here is
        passed on without a retry, except an
        :class:`inlumen.codegen.llm.LLMGenerationError` with code
        ``"incomplete_response"`` and param ``"max_output_tokens"``. A
        ``usage`` block in the reply is counted against the run's cost
        budget and reported to the event sink.
        """
        ...


# Set by use_model and use_events; read by llm.generate_json. None means the
# LLMConfig endpoint and no event sink.
CURRENT_MODEL: ContextVar[ModelClient | None] = ContextVar("codegen_model", default=None)
CURRENT_EVENTS: ContextVar[EventSink | None] = ContextVar("codegen_events", default=None)


@contextmanager
def use_model(client: ModelClient | None) -> Iterator[None]:
    """Send this context's model requests to ``client`` instead of the LLMConfig endpoint."""
    token = CURRENT_MODEL.set(client)
    try:
        yield
    finally:
        CURRENT_MODEL.reset(token)


@contextmanager
def use_events(sink: EventSink | None) -> Iterator[None]:
    """Report this context's model requests to ``sink``."""
    token = CURRENT_EVENTS.set(sink)
    try:
        yield
    finally:
        CURRENT_EVENTS.reset(token)
