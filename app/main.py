"""FastAPI webhook service — the always-on entry point.

GitHub POSTs ``pull_request`` events here. We verify the HMAC signature, apply
event rules (skip drafts, skip our own bot account, act only on opened /
synchronize), and launch the agent in a ``BackgroundTask`` so the webhook can
return 202 immediately while the agent thinks. The agent is slow and bursty; the
webhook layer is fast and always-on — that split is the point of the
BackgroundTask (see SPEC "architecture / runtime decomposition").
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, status

from .agent import run_agent
from .config import get_settings

log = logging.getLogger("mendbot.webhook")

app = FastAPI(title="MendBot", version="0.1.0")

# Actions we act on. reopened/synchronize/etc. beyond this are ignored.
HANDLED_ACTIONS = {"opened", "synchronize"}


def verify_signature(body: bytes, signature: str | None) -> bool:
    """Constant-time HMAC-SHA256 check of the GitHub webhook signature."""
    if not signature or not signature.startswith("sha256="):
        return False
    secret = get_settings().GITHUB_WEBHOOK_SECRET.encode("utf-8")
    expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhook", status_code=status.HTTP_202_ACCEPTED)
async def webhook(request: Request, background_tasks: BackgroundTasks) -> dict[str, str]:
    body = await request.body()

    if not verify_signature(body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid signature")

    event = request.headers.get("X-GitHub-Event", "")
    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="unparseable payload")
    if not isinstance(payload, dict):
        # Valid JSON but not an object (e.g. `[]`, `42`) — not a webhook payload.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="unparseable payload")

    # Only pull_request events are in scope; everything else is acknowledged + ignored.
    if event != "pull_request":
        return {"status": "ignored", "reason": f"event '{event}' not handled"}

    action = payload.get("action")
    if action not in HANDLED_ACTIONS:
        return {"status": "ignored", "reason": f"action '{action}' not handled"}

    pr = payload.get("pull_request") or {}
    if pr.get("draft"):
        return {"status": "ignored", "reason": "draft PR"}

    # Loop guard: ignore events caused by bot accounts (our own fix commits
    # trigger synchronize events — without this, MendBot would review itself).
    sender = (payload.get("sender") or {}).get("login", "")
    settings = get_settings()
    if sender == settings.BOT_LOGIN or sender.endswith("[bot]"):
        return {"status": "ignored", "reason": "bot author"}

    # Fast in, slow out: queue the agent and return 202 right away.
    background_tasks.add_task(run_agent, payload)
    repo = (payload.get("repository") or {}).get("full_name", "?")
    number = pr.get("number", "?")
    log.info("accepted %s #%s action=%s — agent queued", repo, number, action)
    return {"status": "accepted"}