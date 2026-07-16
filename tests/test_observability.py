"""Tracing must be a clean no-op when Langfuse keys are absent.

The test suite sets no LANGFUSE_* env (see conftest), so this mirrors a real
deploy that opted out: no callbacks, no import of the Langfuse SDK, no errors.
"""

from __future__ import annotations

from app import observability
from app.config import get_settings


def test_disabled_by_default():
    assert get_settings().langfuse_enabled is False


def test_get_trace_callbacks_empty_when_disabled():
    assert observability.get_trace_callbacks() == []


def test_trace_run_is_a_noop_context():
    with observability.trace_run(name="t", input={"x": 1}, tags=["a"]) as run:
        assert run.callbacks == []
        run.set_output({"verdict": "approve"})  # must not raise


def test_flush_is_safe_when_disabled():
    observability.flush()  # no client, must be a silent no-op
