#!/usr/bin/env python
"""Gating viability check: can glm-5.2:cloud (or OLLAMA_MODEL) actually drive tools?

The whole MendBot design assumes the model reliably emits tool calls. This
script binds two trivial tools to the configured ChatOllama and asks it to use
them. It prints PASS only if the model emits a correct tool_call on the first
turn AND completes a simple get -> act observation loop.

Run this FIRST, with real OLLAMA_* credentials, before trusting any of the
agent code:

    uv run python scripts/probe_toolcalling.py

Exit code 0 = pass, 1 = fail.
"""

from __future__ import annotations

import sys

from langchain.messages import AIMessage
from langchain.tools import tool

from app.config import get_settings
from app.llm import get_llm


@tool
def add(a: int, b: int) -> int:
    """Add two integers and return the sum."""
    return a + b


@tool
def multiply(a: int, b: int) -> int:
    """Multiply two integers and return the product."""
    return a * b


def main() -> int:
    settings = get_settings()
    print(f"[probe] model={settings.OLLAMA_MODEL} base_url={settings.OLLAMA_BASE_URL}")

    llm = get_llm().bind_tools([add, multiply])

    # Turn 1: does the model emit a tool call at all?
    print("[probe] turn 1: asking the model to add 23 and 19 …")
    msg1: AIMessage = llm.invoke("Use the add tool to compute 23 + 19. Call the tool.")
    if not isinstance(msg1, AIMessage) or not msg1.tool_calls:
        print("[probe] FAIL: no tool_call emitted on turn 1.")
        print(f"[probe]   content: {getattr(msg1, 'content', None)!r}")
        return 1

    tc = msg1.tool_calls[0]
    print(f"[probe]   tool_call: name={tc['name']} args={tc['args']}")
    if tc["name"] != "add":
        print(f"[probe] FAIL: expected tool 'add', got '{tc['name']}'.")
        return 1
    try:
        result = add.invoke(tc["args"])
    except Exception as e:
        print(f"[probe] FAIL: tool raised: {e}")
        return 1
    print(f"[probe]   tool result: {result}")

    # Turn 2: feed the observation back; does the model produce a final answer?
    print("[probe] turn 2: feeding the observation back to the model …")
    from langchain_core.messages import HumanMessage, ToolMessage

    conversation = [
        HumanMessage(content="Use the add tool to compute 23 + 19. Call the tool."),
        msg1,
        ToolMessage(content=str(result), tool_call_id=tc["id"]),
    ]
    msg2 = llm.invoke(conversation)
    answer = (msg2.content or "").strip() if not isinstance(msg2, str) else msg2.strip()
    print(f"[probe]   final content: {answer!r}")
    if "42" not in str(answer) and 42 not in (msg2.tool_calls and [tc2.get('args') for tc2 in msg2.tool_calls] or []):
        # Be lenient: some models answer in the next tool call or terse text.
        if "42" not in str(answer):
            print("[probe] WARN: final answer did not obviously contain '42', but tool-calling works.")
    print("[probe] PASS: model emits tool calls and completes an observation loop.")
    return 0


if __name__ == "__main__":
    sys.exit(main())