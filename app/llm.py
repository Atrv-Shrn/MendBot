"""The agent's reasoning engine: ChatOllama bound to Ollama Cloud.

``ChatOllama`` is pointed at ``OLLAMA_BASE_URL`` (Ollama Cloud, *not* localhost)
and authenticated via ``OLLAMA_API_KEY``. Tool-binding happens in
:func:`app.agent.build_agent` via ``create_agent``; this module just exposes a
configured chat model.
"""

from __future__ import annotations

import os

from langchain_ollama import ChatOllama

from .config import get_settings

_llm: ChatOllama | None = None


def get_llm() -> ChatOllama:
    """Return a cached, Ollama-Cloud-configured ``ChatOllama``."""
    global _llm
    if _llm is not None:
        return _llm

    s = get_settings()
    # The underlying ollama client reads these env vars for cloud auth/host.
    # Set them from our Settings so behavior doesn't depend on the shell env.
    os.environ["OLLAMA_API_KEY"] = s.OLLAMA_API_KEY
    os.environ["OLLAMA_HOST"] = s.OLLAMA_BASE_URL

    _llm = ChatOllama(
        model=s.OLLAMA_MODEL,
        base_url=s.OLLAMA_BASE_URL,
        temperature=0,
    )
    return _llm


def reset_llm() -> None:
    """Drop the cached LLM (used by tests that swap config)."""
    global _llm
    _llm = None