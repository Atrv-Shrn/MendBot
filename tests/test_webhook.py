"""/webhook HMAC + event-rule tests (FastAPI TestClient)."""

from __future__ import annotations

import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app

SECRET = get_settings().GITHUB_WEBHOOK_SECRET.encode("utf-8")


def _sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET, body, hashlib.sha256).hexdigest()


def _payload(**overrides):
    base = {
        "action": "opened",
        "installation": {"id": 1},
        "repository": {"full_name": "o/r"},
        "pull_request": {
            "number": 7,
            "head": {"sha": "abcdef1234567890", "ref": "feat"},
            "draft": False,
        },
        "sender": {"login": "human-dev"},
    }
    base.update(overrides)
    return base


def _post(client, payload, *, event="pull_request", sig=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode("utf-8")
    if sig is None:
        sig = _sign(body)
    return client.post(
        "/webhook",
        content=body,
        headers={
            "X-GitHub-Event": event,
            "X-Hub-Signature-256": sig,
            "Content-Type": "application/json",
        },
    )


def test_health():
    client = TestClient(app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_bad_signature_returns_401():
    client = TestClient(app)
    r = _post(client, _payload(), sig="sha256=deadbeef")
    assert r.status_code == 401


def test_missing_signature_returns_401():
    client = TestClient(app)
    r = _post(client, _payload(), sig="")
    assert r.status_code == 401


def test_unparseable_payload_returns_400():
    client = TestClient(app)
    # Valid signature over an invalid-JSON body.
    raw = b"{not json"
    r = _post(client, {}, raw=raw, sig=_sign(raw))
    assert r.status_code == 400


def test_non_object_payload_returns_400():
    client = TestClient(app)
    # Valid JSON but not an object (a list). Must not 500 — contract is 401/400 only.
    raw = b"[]"
    r = _post(client, {}, raw=raw, sig=_sign(raw))
    assert r.status_code == 400


def test_non_pr_event_ignored():
    client = TestClient(app)
    r = _post(client, _payload(), event="push")
    assert r.status_code == 202
    assert r.json()["status"] == "ignored"


def test_unhandled_action_ignored():
    client = TestClient(app)
    r = _post(client, _payload(action="closed"))
    assert r.status_code == 202
    assert r.json()["status"] == "ignored"


def test_draft_pr_ignored():
    client = TestClient(app)
    pr = _payload()["pull_request"] | {"draft": True}
    r = _post(client, _payload(pull_request=pr))
    assert r.status_code == 202
    assert r.json()["reason"] == "draft PR"


def test_bot_author_ignored():
    client = TestClient(app)
    r = _post(client, _payload(sender={"login": "dependabot[bot]"}))
    assert r.status_code == 202
    assert r.json()["reason"] == "bot author"


def test_accepted_launches_agent(monkeypatch):
    called = {}

    def fake_run_agent(payload):
        called["payload"] = payload

    monkeypatch.setattr("app.main.run_agent", fake_run_agent)
    client = TestClient(app)
    r = _post(client, _payload())
    assert r.status_code == 202
    assert r.json() == {"status": "accepted"}
    assert called["payload"]["pull_request"]["number"] == 7