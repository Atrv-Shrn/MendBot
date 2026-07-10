#!/usr/bin/env python
"""Run a live MendBot review against a real PR (no webhook).

Lets you exercise the full agent loop end-to-end against a sandbox repo without
spinning up the webhook + tunnel. Builds a synthetic pull_request payload from
the arguments and calls run_agent directly.

    uv run python scripts/verify_agent_live.py <owner/repo> <pr_number> <installation_id>

Requires real GITHUB_* and OLLAMA_* credentials in the environment / .env.
"""

from __future__ import annotations

import sys

from app.agent import run_agent
from app.github_app import GitHubClient


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__)
        return 2
    repo, pr_number, installation_id = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])

    # Pull the head sha + branch from the live PR so the payload is real.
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
        "sender": {"login": "manual-run"},
    }

    print(f"[live] reviewing {repo}#{pr_number} (head {pr['head']['sha'][:7]})")
    result = run_agent(payload)
    print("[live] result:", result)
    return 0 if result["status"] in ("done", "recursion_limit") else 1


if __name__ == "__main__":
    sys.exit(main())