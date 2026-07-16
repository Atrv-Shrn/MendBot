"""Langfuse tracing — the one place the app couples to Langfuse.

Tracing records each agent run as a Langfuse *trace* (every model turn, every
tool call, timings, tokens) so a review is no longer a black box. It is bolted
on the side of the agent and is **off unless both Langfuse keys are set** (see
``Settings.langfuse_enabled``). With the keys absent, everything here is a no-op
and the ``langfuse`` package is never imported — so a build without Langfuse
configured behaves exactly like v1.0.0.

The public surface is :func:`trace_run`, a context manager wrapping one review:

    with trace_run(name=..., input=..., tags=...) as run:
        agent.invoke(..., config={"callbacks": run.callbacks, ...})
        run.set_output({...})

When enabled it opens one root span (→ one trace), hands back the LangChain
callbacks to attach, records trace input/output/tags, and — **critically** —
flushes buffered spans on exit. The review runs in a FastAPI ``BackgroundTask``
and Langfuse batches spans in memory, so without that flush the trace is lost.
When disabled, ``run.callbacks`` is empty and every method is a no-op.

All Langfuse imports are lazy so the module imports cleanly even if the SDK is
absent, and tracing failures degrade to "no trace" — never to a broken review.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator

from .config import get_settings

log = logging.getLogger("mendbot.observability")

# Langfuse's client is a process-wide singleton; construct it once, lazily.
_initialized = False


def _client():
    """Return the configured Langfuse client, or ``None`` when tracing is off.

    Any failure (bad keys, SDK missing, Langfuse unreachable) degrades to
    disabled rather than breaking a review.
    """
    global _initialized
    s = get_settings()
    if not s.langfuse_enabled:
        return None
    try:
        from langfuse import Langfuse, get_client

        if not _initialized:
            Langfuse(
                public_key=s.LANGFUSE_PUBLIC_KEY,
                secret_key=s.LANGFUSE_SECRET_KEY,
                host=s.LANGFUSE_HOST,
            )
            _initialized = True
        return get_client()
    except Exception:
        log.warning("Langfuse init failed; continuing without tracing", exc_info=True)
        return None


class _Run:
    """Handle yielded by :func:`trace_run`. Carries callbacks and the output sink."""

    def __init__(self, callbacks: list, span: Any | None) -> None:
        self.callbacks = callbacks
        self._span = span
        self._output: Any | None = None

    def set_output(self, output: Any) -> None:
        """Record the run's result as the trace output (verdict/comment/commit)."""
        self._output = output


@contextmanager
def trace_run(
    *, name: str, input: Any | None = None, tags: list[str] | None = None
) -> Iterator[_Run]:
    """Wrap one agent run in a Langfuse trace (a no-op when tracing is off)."""
    client = _client()
    if client is None:
        yield _Run(callbacks=[], span=None)
        return

    try:
        from langfuse.langchain import CallbackHandler

        handler = CallbackHandler()
    except Exception:
        log.warning("Langfuse CallbackHandler unavailable; no tracing this run", exc_info=True)
        yield _Run(callbacks=[], span=None)
        return

    with client.start_as_current_observation(as_type="span", name=name) as span:
        _safe_update_trace(span, input=input, tags=tags)
        run = _Run(callbacks=[handler], span=span)
        try:
            yield run
        finally:
            if run._output is not None:
                _safe_update_trace(span, output=run._output)
    # Span closed above; push everything before the background task exits.
    flush()


def get_trace_callbacks() -> list:
    """LangChain callbacks to attach to a run (empty when tracing is off).

    ``trace_run`` is the richer entry point (it also records trace I/O and
    flushes); this bare helper exists for callers that only need the callbacks.
    """
    if _client() is None:
        return []
    try:
        from langfuse.langchain import CallbackHandler

        return [CallbackHandler()]
    except Exception:
        log.warning("Langfuse CallbackHandler unavailable; no tracing", exc_info=True)
        return []


def _safe_update_trace(span: Any, **kwargs: Any) -> None:
    """Best-effort trace update — a signature mismatch must never break a run."""
    fields = {k: v for k, v in kwargs.items() if v is not None}
    if not fields:
        return
    try:
        span.update_trace(**fields)
    except Exception:
        log.warning("Langfuse update_trace failed (%s)", ", ".join(fields), exc_info=True)


def flush() -> None:
    """Push buffered spans to Langfuse. No-op when tracing is off."""
    client = _client()
    if client is None:
        return
    try:
        client.flush()
    except Exception:
        log.warning("Langfuse flush failed; trace may be incomplete", exc_info=True)
