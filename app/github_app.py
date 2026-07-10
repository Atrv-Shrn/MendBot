"""GitHub App authentication and raw GitHub I/O.

This module is the only thing that talks to GitHub. It handles:

* App JWT (RS256, signed with the App private key) -> installation access token.
* Read I/O the tools need: PR metadata, the unified diff, the files in the diff,
  a single file's content at a ref.
* Write I/O for the single-commit fix path: the Git Data API sequence
  (blobs -> tree -> commit -> update ref) that lets many staged edits collapse
  into exactly one clean commit on the PR's head branch.

No guarding lives here — guards are in ``tools.py``. This layer just does what
it's told, correctly.
"""

from __future__ import annotations

import base64
import calendar
import time
from typing import Any

import httpx
import jwt

from .config import get_settings


class GitHubClient:
    """A per-run GitHub client bound to one installation.

    Constructed fresh for each PR event with the event's ``installation.id``.
    The installation token is fetched lazily and cached until near expiry.
    """

    def __init__(self, installation_id: int, *, client: httpx.Client | None = None) -> None:
        self.installation_id = installation_id
        self._token: str | None = None
        self._token_expires_at: float = 0.0
        self._client = client or httpx.Client(timeout=30.0)

    # --- auth --------------------------------------------------------------

    def _app_jwt(self) -> str:
        s = get_settings()
        now = int(time.time())
        # 60s clock-skew leeway on iat, 10min expiry (GitHub max is 10min).
        payload = {"iat": now - 60, "exp": now + 600, "iss": s.GITHUB_APP_ID}
        return jwt.encode(payload, s.github_private_key_pem, algorithm="RS256")

    def _install_token(self) -> str:
        if self._token and time.time() < self._token_expires_at - 60:
            return self._token
        s = get_settings()
        headers = {
            "Authorization": f"Bearer {self._app_jwt()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        r = self._client.post(
            f"{s.GITHUB_API_BASE}/app/installations/{self.installation_id}/access_tokens",
            headers=headers,
        )
        r.raise_for_status()
        data = r.json()
        self._token = data["token"]
        # Tokens last ~1h; prefer the API's expires_at when present. GitHub's
        # expires_at is a UTC string ("...Z"); parse it as UTC. time.mktime would
        # wrongly interpret it as local time and serve expired tokens off-UTC.
        expires_at = data.get("expires_at")
        self._token_expires_at = (
            calendar.timegm(time.strptime(expires_at, "%Y-%m-%dT%H:%M:%SZ"))
            if expires_at
            else time.time() + 3600.0
        )
        return self._token

    def _headers(self, *, accept: str = "application/vnd.github+json") -> dict[str, str]:
        return {
            "Authorization": f"token {self._install_token()}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
        }

    # --- read I/O ----------------------------------------------------------

    def get_pr(self, repo: str, pr_number: int) -> dict[str, Any]:
        r = self._client.get(
            f"{self._api('/repos/%s/pulls/%s', repo, pr_number)}",
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    def get_pr_diff(self, repo: str, pr_number: int) -> str:
        r = self._client.get(
            f"{self._api('/repos/%s/pulls/%s', repo, pr_number)}",
            headers=self._headers(accept="application/vnd.github.v3.diff"),
        )
        r.raise_for_status()
        return r.text

    def get_pr_files(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """All files in the PR diff, paginated."""
        files: list[dict[str, Any]] = []
        page = 1
        while True:
            r = self._client.get(
                f"{self._api('/repos/%s/pulls/%s/files', repo, pr_number)}",
                params={"per_page": 100, "page": page},
                headers=self._headers(),
            )
            r.raise_for_status()
            chunk = r.json()
            files.extend(chunk)
            if len(chunk) < 100:
                break
            page += 1
        return files

    def get_file(self, repo: str, path: str, ref: str) -> str:
        """Full text of ``path`` at ``ref`` (decoded from base64)."""
        r = self._client.get(
            f"{self._api('/repos/%s/contents/%s', repo, path)}",
            params={"ref": ref},
            headers=self._headers(),
        )
        r.raise_for_status()
        data = r.json()
        return base64.b64decode(data["content"]).decode("utf-8")

    def get_ref_sha(self, repo: str, ref: str) -> str:
        """Current sha a git ref points at (e.g. ref='heads/feature-x')."""
        r = self._client.get(
            f"{self._api('/repos/%s/git/ref/%s', repo, ref)}",
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()["object"]["sha"]

    # --- write I/O: comments ----------------------------------------------

    def post_pr_comment(self, repo: str, pr_number: int, body: str) -> int:
        """Post an issue comment on the PR (PRs are issues in the API)."""
        r = self._client.post(
            f"{self._api('/repos/%s/issues/%s/comments', repo, pr_number)}",
            json={"body": body},
            headers=self._headers(),
        )
        r.raise_for_status()
        return int(r.json()["id"])

    def edit_pr_comment(self, repo: str, comment_id: int, body: str) -> None:
        r = self._client.patch(
            f"{self._api('/repos/%s/issues/comments/%s', repo, comment_id)}",
            json={"body": body},
            headers=self._headers(),
        )
        r.raise_for_status()

    # --- write I/O: single commit via Git Data API ------------------------

    def _commit_tree_sha(self, repo: str, sha: str) -> str:
        r = self._client.get(
            f"{self._api('/repos/%s/commits/%s', repo, sha)}",
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()["commit"]["tree"]["sha"]

    def _create_blob(self, repo: str, content: str) -> str:
        r = self._client.post(
            f"{self._api('/repos/%s/git/blobs', repo)}",
            json={"content": content, "encoding": "utf-8"},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()["sha"]

    def _create_tree(self, repo: str, base_tree: str, items: list[dict[str, Any]]) -> str:
        r = self._client.post(
            f"{self._api('/repos/%s/git/trees', repo)}",
            json={"base_tree": base_tree, "tree": items},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()["sha"]

    def _create_commit_obj(
        self, repo: str, message: str, tree_sha: str, parents: list[str]
    ) -> str:
        r = self._client.post(
            f"{self._api('/repos/%s/git/commits', repo)}",
            json={"message": message, "tree": tree_sha, "parents": parents},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()["sha"]

    def _update_ref(self, repo: str, ref: str, sha: str) -> None:
        # force=False: a non-fast-forward update is rejected by GitHub. Since we
        # always parent on the current head, this is a fast-forward by construction.
        r = self._client.patch(
            f"{self._api('/repos/%s/git/refs/%s', repo, ref)}",
            json={"sha": sha, "force": False},
            headers=self._headers(),
        )
        r.raise_for_status()

    def push_single_commit(
        self,
        repo: str,
        head_branch: str,
        parent_sha: str,
        edits: dict[str, str],
        message: str,
    ) -> str:
        """Collapse ``edits`` (path -> full new content) into one commit on head.

        blobs -> tree (based on the parent commit's tree) -> commit -> update ref.
        Returns the new commit sha.
        """
        base_tree = self._commit_tree_sha(repo, parent_sha)
        items: list[dict[str, Any]] = []
        for path, content in edits.items():
            blob_sha = self._create_blob(repo, content)
            items.append({"path": path, "mode": "100644", "type": "blob", "sha": blob_sha})
        tree_sha = self._create_tree(repo, base_tree, items)
        commit_sha = self._create_commit_obj(repo, message, tree_sha, [parent_sha])
        self._update_ref(repo, f"heads/{head_branch}", commit_sha)
        return commit_sha

    # --- misc --------------------------------------------------------------

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _api(template: str, *args: Any) -> str:
        """Build an API URL, %-encoding each path arg but preserving slashes.

        Slashes are kept (``safe="/"``) because every arg that reaches here is a
        multi-segment path that GitHub routes on literally: ``owner/repo``, a
        repo-relative file path (``src/foo.py``), or a ref (``heads/feature-x``).
        Encoding those slashes to ``%2F`` makes the route not match -> 404.
        """
        from urllib.parse import quote

        s = get_settings()
        encoded = [quote(str(a), safe="/") for a in args]
        return s.GITHUB_API_BASE + (template % tuple(encoded))