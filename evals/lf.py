"""Langfuse client for the host-run eval scripts.

Unlike the app (where tracing silently no-ops without keys), the eval scripts
*require* Langfuse — so this fails loudly with a fix-it message when it's unset.
"""

from __future__ import annotations

from app.config import get_settings


def get_langfuse():
    """Return a configured Langfuse client, or exit with guidance if unset."""
    s = get_settings()
    if not s.langfuse_enabled:
        raise SystemExit(
            "Langfuse is not configured. Set LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY "
            "(and LANGFUSE_HOST, default http://localhost:3000) in .env, and make sure "
            "the Langfuse stack is up (docker compose up -d)."
        )
    from langfuse import Langfuse, get_client

    Langfuse(
        public_key=s.LANGFUSE_PUBLIC_KEY,
        secret_key=s.LANGFUSE_SECRET_KEY,
        host=s.LANGFUSE_HOST,
    )
    return get_client()
