"""The model, behind a small interface: one module per model family.

The investigator only knows ModelClient.create(): a system prompt, the
conversation, the tool definitions in, a ModelReply out (text and tool calls,
why it stopped, token usage). Adding another family later (Decision 5) is one
more class here; nothing else changes.

AnthropicFoundryClient: Claude on Microsoft Foundry through Anthropic's
Messages API (the `anthropic` package's AnthropicFoundry client):
  - signs in with Microsoft Entra ID (DefaultAzureCredential: your az login
    locally; a managed identity in Phase 7). Token scope https://ai.azure.com/.default.
    NO API key anywhere;
  - `model` is the Foundry DEPLOYMENT name (ATLAS_MODEL_DEPLOYMENT);
  - retries transient errors (429, 5xx, timeouts) with the SDK's own backoff.
Sources: platform.claude.com "Claude in Microsoft Foundry" and Microsoft's
"Use Claude models in Foundry", read 2026-12-01.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from atlas.common.store.cost import Usage

ENTRA_SCOPE = "https://ai.azure.com/.default"
# Claude on Foundry refuses these: 400 invalid_request_error, 'tool_choice: type "tool" and "any" are
# not supported for this model' (production, 2026-12-12). Atlas only ever sends tool_choice "auto"
# (by leaving it out); the engine asks for the finish tool in words instead.
FORCED_TOOL_CHOICE = {"tool", "any"}
MAX_RETRIES = 4
REQUEST_TIMEOUT_SECONDS = 180


@dataclass
class ToolCall:
    id: str                 # the model's tool_use id: evidence points at it
    name: str
    input: dict


@dataclass
class ModelReply:
    text: str                                   # any text the model wrote (its reasoning out loud)
    tool_calls: list[ToolCall]
    stop_reason: str                            # end_turn, tool_use, max_tokens, ...
    usage: Usage
    model: str                                  # what the service says it ran
    raw_content: list[dict] = field(default_factory=list)   # the assistant turn, to send back as-is


class ModelClient(Protocol):
    provider: str           # recorded in investigations.model_provider
    deployment: str

    def create(self, *, system: str, messages: list[dict], tools: list[dict], max_tokens: int,
               tool_choice: dict | None = None, cache_ttl: str | None = None) -> ModelReply: ...


CACHE_TTLS = {"5m": {"type": "ephemeral"}, "1h": {"type": "ephemeral", "ttl": "1h"}}


def with_cache_markers(system: str, messages: list[dict], tools: list[dict], ttl: str | None):
    """The request's (system, messages, tools) with prompt-caching breakpoints (cache_control): on the
    LAST tool, on the system prompt, and on the LAST block of the latest message. 3 of the 4 allowed.
    The cache is a prefix (tools, then system, then the messages up to a breakpoint), so each turn reads
    everything before its newest message from the cache (0.05x the input price for Sonnet 5.5) and
    writes only what's new. ttl: "5m" (the default lifetime, refreshed on every hit) or "1h" (for an
    agent that waits a long time between turns: the commander, while specialists work). None: no
    caching. Anthropic's prompt-caching page lists Microsoft Foundry as supported ("stable"); prompts
    under 512 tokens (Sonnet 5.5) simply aren't cached, without an error. Copies: never mutates the
    conversation the engine keeps."""
    if ttl is None:
        return system, messages, tools
    marker = CACHE_TTLS[ttl]
    marked_tools = [*tools[:-1], {**tools[-1], "cache_control": marker}] if tools else tools
    marked_system = [{"type": "text", "text": system, "cache_control": marker}]
    marked_messages = list(messages)
    if marked_messages:
        last = marked_messages[-1]
        content = last["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else [dict(b) for b in content]
        if blocks:
            blocks[-1] = {**blocks[-1], "cache_control": marker}
        marked_messages[-1] = {**last, "content": blocks}
    return marked_system, marked_messages, marked_tools


def error_detail(error: BaseException) -> str:
    """The model service's own error, short and safe to log and store: HTTP status, error type,
    message, request id. Never the request (prompts, tool results) and never a credential: the
    Anthropic SDK's APIStatusError keeps the RESPONSE body in .body, which is all that's read here.
    Anything else (timeouts, our own exceptions) is its class name and message, cut to 500 characters."""
    status = getattr(error, "status_code", None)
    body = getattr(error, "body", None)
    inner = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else {}
    if status is None and not inner:
        return f"{type(error).__name__}: {str(error)[:500]}"
    kind = inner.get("type") or type(error).__name__
    message = str(inner.get("message") or getattr(error, "message", "") or error)[:800]
    request_id = getattr(error, "request_id", None)
    return (f"model service refused the request: {status or ''} {kind}: {message}".replace("  ", " ")
            + (f" (request id {request_id})" if request_id else ""))


def reply_from_message(message) -> ModelReply:
    """An Anthropic Messages API response -> ModelReply. Shared by the real client and tests."""
    text_parts, calls, raw = [], [], []
    for block in message.content:
        kind = getattr(block, "type", None)
        if kind == "text":
            text_parts.append(block.text)
            raw.append({"type": "text", "text": block.text})
        elif kind == "tool_use":
            calls.append(ToolCall(block.id, block.name, dict(block.input or {})))
            raw.append({"type": "tool_use", "id": block.id, "name": block.name, "input": dict(block.input or {})})
    u = message.usage
    usage = Usage(input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                  cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
                  cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0)
    return ModelReply("\n".join(text_parts), calls, message.stop_reason, usage, message.model, raw)


class AnthropicFoundryClient:
    provider = "anthropic-foundry"

    def __init__(self, settings, sdk_client=None, timeout: float = REQUEST_TIMEOUT_SECONDS,
                 max_retries: int = MAX_RETRIES):
        """timeout, max_retries: per request. Investigations keep the defaults; the chat (Phase 8)
        uses a short timeout and no retries, to answer within the dashboard's wait."""
        settings.require_model()
        self.deployment = settings.model_deployment
        if sdk_client is None:
            from anthropic import AnthropicFoundry
            from azure.identity import DefaultAzureCredential, get_bearer_token_provider
            token_provider = get_bearer_token_provider(DefaultAzureCredential(), ENTRA_SCOPE)
            sdk_client = AnthropicFoundry(resource=settings.foundry_resource, azure_ad_token_provider=token_provider,
                                          max_retries=max_retries, timeout=timeout)
        self._client = sdk_client

    def create(self, *, system: str, messages: list[dict], tools: list[dict], max_tokens: int,
               tool_choice: dict | None = None, cache_ttl: str | None = None) -> ModelReply:
        system, messages, tools = with_cache_markers(system, messages, tools, cache_ttl)
        request = {"model": self.deployment, "system": system, "messages": messages, "tools": tools,
                   "max_tokens": max_tokens}
        if tool_choice:
            if tool_choice.get("type") in FORCED_TOOL_CHOICE:      # a bug in Atlas, not a model outage
                raise ValueError(f"tool_choice {tool_choice.get('type')!r} isn't supported on Foundry: use auto")
            request["tool_choice"] = tool_choice
        return reply_from_message(self._client.messages.create(**request))


def model_client(settings, **options) -> ModelClient:
    """The client for the configured family. One family today. options: timeout, max_retries."""
    return AnthropicFoundryClient(settings, **options)
