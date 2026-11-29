"""AutoGen chat clients that apply inLUMEN's request policy and provider errors.

``ProviderAwareChatClient`` is AutoGen's Chat Completions client with the
token, reasoning and sampling parameters chosen by
:func:`inlumen.llm_requests.request_policy`. ``OpenAIResponsesClient`` sends
the same calls to the OpenAI Responses API, reusing AutoGen's message/tool
conversion and accounting interface. Responses requests are stateless, with
reasoning output replayed during tool loops; provider storage is disabled.
Streaming callers receive one complete result.

Both clients raise a redacted ``ProviderRequestError`` for a provider failure.
Used by :func:`inlumen.design.run.openai_model_client` and by the inLUMEN
backend.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from functools import wraps
from hashlib import sha256

from autogen_core import FunctionCall
from autogen_core.models import CreateResult, RequestUsage
from autogen_ext.models.openai import OpenAIChatCompletionClient
from openai.lib._pydantic import to_strict_json_schema

from .llm_requests import (
    provider_error,
    remember_provider_error,
    request_policy,
    responses_request,
    responses_result,
)


def _preserve_provider_error(method):
    """Decorate a client method so a provider failure raises a ``ProviderRequestError``.

    The error is also remembered for ``provider_error_scope``, and the API key
    is removed from its text.
    """

    @wraps(method)
    async def call(self, *args, **kwargs):
        try:
            return await method(self, *args, **kwargs)
        except Exception as exc:
            error = provider_error(exc, secrets=(self._client.api_key,))
            if error is not None:
                remember_provider_error(error)
                raise error from None
            raise

    return call


class ProviderAwareChatClient(OpenAIChatCompletionClient):
    """AutoGen's OpenAI Chat Completions client with inLUMEN's request policy.

    ``provider`` (default ``"custom"``) is passed to ``request_policy``;
    ``"openai"`` makes the OpenAI model rules apply whatever the base URL.
    The output token limit may be given per call as ``max_output_tokens``,
    ``max_completion_tokens`` or ``max_tokens`` in ``extra_create_args``.
    """

    _api_format = "chat_completions"

    def __init__(self, *, provider="custom", **kwargs):
        self._provider = provider
        super().__init__(**kwargs)

    def _process_create_args(
        self, messages, tools, tool_choice, json_output, extra_create_args
    ):
        # AutoGen validates per-call options against the Chat Completions schema.
        # Resolve token aliases before validation and apply policy after its merge.
        overrides = dict(extra_create_args)
        token_fields = ("max_output_tokens", "max_completion_tokens", "max_tokens")
        limits = [overrides.pop(key) for key in token_fields if key in overrides]
        params = super()._process_create_args(
            messages, tools, tool_choice, json_output, overrides
        )
        args = params.create_args
        default_limit = args.pop("max_completion_tokens", args.pop("max_tokens", None))
        limit = limits[0] if limits else default_limit
        policy = request_policy(
            args["model"],
            str(self._client.base_url),
            provider=self._provider,
            api_format=self._api_format,
            reasoning_effort=args.pop("reasoning_effort", None),
            tools=bool(tools),
        )
        args.update(
            policy.parameters(
                limit,
                temperature=args.pop("temperature", None),
                top_p=args.pop("top_p", None),
            )
        )
        return params

    @_preserve_provider_error
    async def create(self, *args, **kwargs):
        """AutoGen's ``create``; a provider failure raises ``ProviderRequestError``."""
        return await super().create(*args, **kwargs)

    async def create_stream(self, *args, **kwargs):
        """AutoGen's ``create_stream``; a provider failure raises ``ProviderRequestError``."""
        try:
            async for chunk in super().create_stream(*args, **kwargs):
                yield chunk
        except Exception as exc:
            error = provider_error(exc, secrets=(self._client.api_key,))
            if error is not None:
                remember_provider_error(error)
                raise error from None
            raise


class OpenAIResponsesClient(ProviderAwareChatClient):
    """A client for the OpenAI Responses API behind AutoGen's chat-client interface.

    After a reply with tool calls, the raw output items (including encrypted
    reasoning) are kept under the first call id. Later requests send them in
    place of the items rebuilt from the chat history for that reply. ``save_replay`` and
    ``load_replay`` carry them across a saved team state.
    """

    _api_format = "responses"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Bind encrypted replay to the model and endpoint that produced it.
        identity = f"{self._client.base_url} {self._create_args['model']}"
        self._replay_scope = sha256(identity.encode()).hexdigest()
        self._response_replay = {}

    def save_replay(self):
        """The kept output items, tagged with a hash of this endpoint and model."""
        return {"scope": self._replay_scope, "calls": deepcopy(self._response_replay)}

    def load_replay(self, state):
        """Restore output items from :meth:`save_replay`.

        Items saved for another endpoint or model are dropped.
        """
        calls = (
            state.get("calls", {}) if state.get("scope") == self._replay_scope else {}
        )
        self._response_replay = deepcopy(calls)

    @_preserve_provider_error
    async def create(
        self,
        messages,
        *,
        tools=(),
        tool_choice="auto",
        json_output=None,
        extra_create_args=None,
        cancellation_token=None,
    ):
        """Send one Responses request and return it as an AutoGen ``CreateResult``.

        Raises ``ValueError`` for a parameter that this client does not pass
        to the Responses API (for example ``seed``, or ``stream_options``
        other than ``include_usage``), and ``ProviderRequestError`` for a
        failed or incomplete response.
        """
        params = self._process_create_args(
            messages, tools, tool_choice, json_output, extra_create_args or {}
        )
        args = dict(params.create_args)
        # Responses returns usage with the final result, including for create_stream.
        stream_options = args.pop("stream_options", None) or {}
        if set(stream_options) - {"include_usage"}:
            raise ValueError(
                "Only include_usage is supported in Responses stream_options."
            )
        fmt = args.pop("response_format", None)
        if params.response_format is not None:
            fmt = {
                "type": "json_schema",
                "json_schema": {
                    "name": params.response_format.__name__,
                    "strict": True,
                    "schema": to_strict_json_schema(params.response_format),
                },
            }
        request = responses_request(
            params.messages,
            tools=params.tools,
            response_format=fmt,
            replay=self._response_replay,
        )
        for key in ("reasoning", "temperature", "top_p", "max_output_tokens"):
            if key in args:
                request[key] = args.pop(key)
        for key in ("model", "parallel_tool_calls", "seed", "user", "service_tier"):
            if key in args:
                # Responses has no seed parameter.
                if key == "seed":
                    raise ValueError("seed is not supported by the Responses API.")
                request[key] = args.pop(key)
        choice = args.pop("tool_choice", None)
        if choice is not None and params.tools:
            request["tool_choice"] = (
                {"type": "function", "name": choice["function"]["name"]}
                if isinstance(choice, dict)
                else choice
            )
        # SDK transport options also apply to Responses. In particular,
        # OpenRouter's provider routing lives in extra_body.
        for key in ("extra_body", "timeout"):
            if key in args:
                request[key] = args.pop(key)
        if args:
            raise ValueError(
                f"Unsupported Responses API parameters: {', '.join(sorted(args))}"
            )
        future = asyncio.ensure_future(self._client.responses.create(**request))
        if cancellation_token is not None:
            cancellation_token.link_future(future)
        raw = (await future).model_dump(exclude_none=True)
        text, calls, counts, finish = responses_result(
            raw, secrets=(self._client.api_key,)
        )
        if calls:
            self._response_replay[calls[0]["call_id"]] = raw["output"]
        usage = RequestUsage(
            prompt_tokens=counts["prompt_tokens"],
            completion_tokens=counts["completion_tokens"],
        )
        self._total_usage = RequestUsage(
            prompt_tokens=self._total_usage.prompt_tokens + usage.prompt_tokens,
            completion_tokens=self._total_usage.completion_tokens
            + usage.completion_tokens,
        )
        self._actual_usage = self._total_usage
        return CreateResult(
            content=[
                FunctionCall(id=c["call_id"], name=c["name"], arguments=c["arguments"])
                for c in calls
            ]
            if calls
            else text,
            thought=text if calls and text else None,
            finish_reason=finish,
            usage=usage,
            cached=False,
        )

    async def create_stream(
        self, messages, *, include_usage=None, extra_create_args=None, **kwargs
    ):
        """Yield the complete result of :meth:`create` as the only item.

        Raises ``ValueError`` when ``include_usage`` and
        ``stream_options["include_usage"]`` disagree.
        """
        overrides = extra_create_args or {}
        options = (
            overrides.get("stream_options", self._create_args.get("stream_options"))
            or {}
        )
        if (
            include_usage is not None
            and options.get("include_usage", include_usage) != include_usage
        ):
            raise ValueError("include_usage and stream_options.include_usage disagree.")
        yield await self.create(messages, extra_create_args=overrides, **kwargs)
