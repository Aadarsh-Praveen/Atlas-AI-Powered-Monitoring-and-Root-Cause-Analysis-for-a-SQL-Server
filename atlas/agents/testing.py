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

    def create(self, *, system, messages, tools, max_tokens, tool_choice=None) -> ModelReply:
        self.requests.append({"system": system, "messages": [m for m in messages], "tools": tools,
                              "max_tokens": max_tokens, "tool_choice": tool_choice})
        if not self.replies:
            raise AssertionError("the script ran out of replies")
        next_reply = self.replies.pop(0)
        return next_reply(messages) if callable(next_reply) else next_reply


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
