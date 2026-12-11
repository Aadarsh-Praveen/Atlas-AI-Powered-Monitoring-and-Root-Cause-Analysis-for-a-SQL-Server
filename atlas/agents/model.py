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
               tool_choice: dict | None = None) -> ModelReply: ...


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
               tool_choice: dict | None = None) -> ModelReply:
        request = {"model": self.deployment, "system": system, "messages": messages, "tools": tools,
                   "max_tokens": max_tokens}
        if tool_choice:
            request["tool_choice"] = tool_choice
        return reply_from_message(self._client.messages.create(**request))


def model_client(settings, **options) -> ModelClient:
    """The client for the configured family. One family today. options: timeout, max_retries."""
    return AnthropicFoundryClient(settings, **options)
