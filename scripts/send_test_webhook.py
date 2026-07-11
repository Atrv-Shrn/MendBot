#!/usr/bin/env python
"""Send a signed, synthetic pull_request webhook to a local MendBot instance.

Useful for local dev without a tunnel. Computes the X-Hub-Signature-256 over the
payload using GITHUB_WEBHOOK_SECRET and POSTs it to the given URL (default
http://localhost:8000/webhook).

    uv run python scripts/send_test_webhook.py <owner/repo> <pr_number> <installation_id> [url]

The head sha/branch are fetched live so the agent has a real PR to review.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sys

import httpx

from app.config import get_settings
from app.github_app import GitHubClient


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 2
    repo, pr_number, installation_id = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    url = sys.argv[4] if len(sys.argv) > 4 else "http://localhost:8000/webhook"

    gh = GitHubClient(installation_id)
    try:
        pr = gh.get_pr(repo, pr_number)
    finally:
        gh.close()

    payload = {
        "action": "opened",
        "installation": {"id": installation_id},
        "repository": {"full_name": repo},
        "pull_request": {
            "number": pr["number"],
            "head": {"sha": pr["head"]["sha"], "ref": pr["head"]["ref"]},
            "draft": pr.get("draft", False),
        },
        "sender": {"login": "human-dev"},
    }
    body = json.dumps(payload).encode("utf-8")

    secret = get_settings().GITHUB_WEBHOOK_SECRET.encode("utf-8")
    sig = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()

    print(f"[send] POST {url} {repo}#{pr_number}")
    r = httpx.post(url, content=body, headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": sig, "Content-Type": "application/json"})
    print(f"[send] {r.status_code} {r.text}")
    return 0 if r.status_code == 202 else 1


if __name__ == "__main__":
    sys.exit(main())