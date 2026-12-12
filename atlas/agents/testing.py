"""Test doubles for the investigator: a scripted model and a fake tool gateway.
Never used in a real investigation; here (not in tests/) so B5's command-line
tests can use them too. No network, no database.
"""

from __future__ import annotations

from atlas.agents.model import ModelReply, ToolCall
from atlas.common.store.cost import Usage


def reply(text: str = "", calls: list[tuple[str, str, dict]] | None = None,
          usage: Usage | None = None, stop_reason: str | None = None) -> ModelReply:
    """A model turn: text, and tool calls as (id, name, input)."""
    calls = calls or []
    raw = ([{"type": "text", "text": text}] if text else []) + \
          [{"type": "tool_use", "id": i, "name": n, "input": a} for i, n, a in calls]
    return ModelReply(text=text, tool_calls=[ToolCall(i, n, a) for i, n, a in calls],
                      stop_reason=stop_reason or ("tool_use" if calls else "end_turn"),
                      usage=usage or Usage(input_tokens=2000, output_tokens=200), model="claude-sonnet-5-5",
                      raw_content=raw)


class ScriptedModel:
    """Returns the given replies in order; records every request (to check tool_choice etc.)."""
    provider = "fake"
    deployment = "fake-deployment"

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[dict] = []

    def create(self, *, system, messages, tools, max_tokens, tool_choice=None, cache_ttl=None) -> ModelReply:
        self.requests.append({"system": system, "messages": [m for m in messages], "tools": tools,
                              "max_tokens": max_tokens, "tool_choice": tool_choice, "cache_ttl": cache_ttl})
        if not self.replies:
            raise AssertionError("the script ran out of replies")
        next_reply = self.replies.pop(0)
        return next_reply(messages) if callable(next_reply) else next_reply


class FakeBadRequest(Exception):
    """Shaped like the Anthropic SDK's BadRequestError: status_code, the RESPONSE body, a request id."""

    def __init__(self, message: str):
        super().__init__(f"Error code: 400 - {message}")
        self.status_code = 400
        self.body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
        self.request_id = "req_fake"


def request_problems(messages: list[dict]) -> list[str]:
    """What the Messages API would refuse in a request (the rules Atlas has to respect; refusals are
    400 invalid_request_error, located like "messages.3.content.0"):
      - a text block (or a string content) that is empty or only whitespace;
      - a tool_result with empty content;
      - an assistant turn with tool_use blocks NOT followed by a user turn that starts with a
        tool_result for every one of those ids;
      - a tool_result whose id isn't a tool_use of the turn just before."""
    problems = []
    for i, message in enumerate(messages):
        content = message["content"]
        if isinstance(content, str):
            if not content.strip():
                problems.append(f"messages.{i}.content: text content blocks must contain non-whitespace text")
            continue
        for j, block in enumerate(content):
            where = f"messages.{i}.content.{j}"
            if block.get("type") == "text" and not (block.get("text") or "").strip():
                problems.append(f"{where}: text content blocks must contain non-whitespace text")
            if block.get("type") == "tool_result":
                body = block.get("content")
                if body is None or (isinstance(body, str) and not body.strip()) or body == []:
                    problems.append(f"{where}: tool_result content must not be empty")
        if message["role"] == "assistant":
            uses = [b["id"] for b in content if b.get("type") == "tool_use"]
            if uses:
                after = messages[i + 1]["content"] if i + 1 < len(messages) else []
                after = after if isinstance(after, list) else []
                answered = [b.get("tool_use_id") for b in after if b.get("type") == "tool_result"]
                leading = [b.get("tool_use_id") for b in after[:len(uses)]]
                if sorted(leading) != sorted(uses) and i + 1 < len(messages):
                    problems.append(f"messages.{i + 1}: tool_use ids {uses} were found without tool_result "
                                    f"blocks immediately after (got {answered})")
        if message["role"] == "user" and i > 0 and messages[i - 1]["role"] == "assistant":
            previous = [b["id"] for b in messages[i - 1]["content"] if b.get("type") == "tool_use"]
            for j, block in enumerate(content):
                if block.get("type") == "tool_result" and block.get("tool_use_id") not in previous:
                    problems.append(f"messages.{i}.content.{j}: unexpected tool_use_id {block.get('tool_use_id')!r}")
    return problems


class StrictScriptedModel(ScriptedModel):
    """A ScriptedModel that refuses invalid requests like the real API (FakeBadRequest, before
    using up a reply), including a forced tool_choice ("tool" or "any"), which Claude on Foundry
    refuses. Use it to prove Atlas never builds a request the service would reject."""

    def create(self, *, system, messages, tools, max_tokens, tool_choice=None, cache_ttl=None) -> ModelReply:
        problems = request_problems(messages)
        if tool_choice and tool_choice.get("type") in ("tool", "any"):     # exactly as Foundry refuses it
            problems.insert(0, 'tool_choice: type "tool" and "any" are not supported for this model')
        if problems:
            self.requests.append({"system": system, "messages": list(messages), "refused": problems})
            raise FakeBadRequest(problems[0])
        return super().create(system=system, messages=messages, tools=tools, max_tokens=max_tokens,
                              tool_choice=tool_choice, cache_ttl=cache_ttl)


class FakeGateway:
    """Tools that answer from a dict: name -> text (or a callable(arguments) -> text)."""

    def __init__(self, answers: dict | None = None):
        self.answers = answers or {}
        self.calls: list[tuple[str, dict]] = []

    def definitions(self) -> list[dict]:
        return [{"name": n, "description": f"fake {n}", "input_schema": {"type": "object", "properties": {}}}
                for n in self.answers]

    def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        self.calls.append((name, arguments))
        if name not in self.answers:
            return f"REFUSED: no tool named {name!r} is offered here", True
        answer = self.answers[name]
        return (answer(arguments) if callable(answer) else answer), False

    def close(self) -> None:
        pass
