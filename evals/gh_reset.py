"""Eval-only GitHub operations — deliberately separate from the prod client.

The production ``GitHubClient`` never force-pushes: ``_update_ref`` sends
``force: False`` on purpose, so MendBot can only ever fast-forward a branch.
Grading, though, needs to shove each test PR's head *back* to a known commit
between runs, which is a forced overwrite.

Keeping that force-reset here — in tooling the deployed app never imports —
means the safety invariant in ``app/github_app.py`` stays intact. This helper
reuses ``GitHubClient`` purely for App auth (token minting + URL building) and
adds the few extra calls the eval loop needs.
"""

from __future__ import annotations

import logging

from app.github_app import GitHubClient

log = logging.getLogger("mendbot.evals.gh_reset")


class EvalGitHub:
    """Grading-only GitHub calls (force-reset, cleanup, read-back)."""

    def __init__(self, installation_id: int) -> None:
        # Compose (not subclass) a prod client: we only borrow its auth + I/O
        # plumbing, never its write path.
        self._gh = GitHubClient(installation_id)

    # --- reset / cleanup ---------------------------------------------------

    def force_reset_head(self, repo: str, head_branch: str, sha: str) -> None:
        """Force the PR head branch back to ``sha``. EVAL ONLY — force=True.

        This is the one place a forced ref update is allowed, and it lives
        nowhere the deployed app can reach.
        """
        gh = self._gh
        r = gh._client.patch(
            f"{gh._api('/repos/%s/git/refs/%s', repo, f'heads/{head_branch}')}",
            json={"sha": sha, "force": True},
            headers=gh._headers(),
        )
        r.raise_for_status()
        log.info("reset %s@%s -> %s", repo, head_branch, sha[:7])

    def delete_bot_comments(self, repo: str, pr_number: int, bot_login: str) -> int:
        """Delete MendBot's prior comments on the PR so each run starts clean."""
        gh = self._gh
        deleted = 0
        r = gh._client.get(
            f"{gh._api('/repos/%s/issues/%s/comments', repo, pr_number)}",
            params={"per_page": 100},
            headers=gh._headers(),
        )
        r.raise_for_status()
        for c in r.json():
            login = (c.get("user") or {}).get("login", "")
            if login == bot_login or login.endswith("[bot]"):
                d = gh._client.delete(
                    f"{gh._api('/repos/%s/issues/comments/%s', repo, c['id'])}",
                    headers=gh._headers(),
                )
                d.raise_for_status()
                deleted += 1
        return deleted

    # --- read-back for scoring --------------------------------------------

    def commit_files(self, repo: str, sha: str) -> list[str]:
        """Filenames changed by commit ``sha`` (to check the fix hit the right file)."""
        gh = self._gh
        r = gh._client.get(
            f"{gh._api('/repos/%s/commits/%s', repo, sha)}",
            headers=gh._headers(),
        )
        r.raise_for_status()
        return [f["filename"] for f in r.json().get("files", [])]

    def comment_body(self, repo: str, comment_id: int) -> str:
        """The text of a posted issue comment (the review, for the LLM judge)."""
        gh = self._gh
        r = gh._client.get(
            f"{gh._api('/repos/%s/issues/comments/%s', repo, comment_id)}",
            headers=gh._headers(),
        )
        r.raise_for_status()
        return r.json().get("body", "")

    def close(self) -> None:
        self._gh.close()
