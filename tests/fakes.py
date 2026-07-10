"""In-memory GitHubClient + scripted chat model for tests (no network)."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class FakeGitHub:
    """A minimal, recorded stand-in for ``app.github_app.GitHubClient``.

    Default behavior models a one-file PR with a typo on line 3 of ``a.py`` and
    a head sha that does not move. Call ``set_head`` to simulate a moved head.
    """

    def __init__(self, *, head_sha: str = "abcdef1234567890", files: list[dict] | None = None) -> None:
        self.head_sha = head_sha
        self._files = files if files is not None else [{"filename": "a.py", "status": "modified"}]
        self.file_contents: dict[str, str] = {"a.py": "import os\n\ntypo_here\nx = 1\n"}
        self.posted_comments: list[str] = []
        self.comment_id_counter = 1000
        self.edited_comments: list[tuple[int, str]] = []
        self.pushed_commits: list[dict[str, Any]] = []
        self.ref_sha_override: str | None = None
        self.edit_should_fail: bool = False

    # --- read ---
    def get_pr_files(self, repo, pr_number):
        return list(self._files)

    def get_pr_diff(self, repo, pr_number):
        return "diff --git a/a.py b/a.py\n@@ -1,3 +1,3 @@\n-typo_here\n+fixed\n"

    def get_file(self, repo, path, ref):
        return self.file_contents[path]

    def get_ref_sha(self, repo, ref):
        return self.ref_sha_override if self.ref_sha_override is not None else self.head_sha

    # --- write ---
    def post_pr_comment(self, repo, pr_number, body):
        self.posted_comments.append(body)
        cid = self.comment_id_counter
        self.comment_id_counter += 1
        return cid

    def edit_pr_comment(self, repo, comment_id, body):
        if self.edit_should_fail:
            raise RuntimeError("edit failed (simulated)")
        self.edited_comments.append((comment_id, body))

    def push_single_commit(self, repo, head_branch, parent_sha, edits, message):
        commit = {"branch": head_branch, "parent": parent_sha, "edits": dict(edits), "message": message}
        self.pushed_commits.append(commit)
        return "commitsha000001"

    def close(self):
        pass

    # --- test helpers ---
    def set_head(self, sha: str) -> None:
        """Simulate the PR head moving mid-run (forces finish to drop fixes)."""
        self.ref_sha_override = sha


class ScriptedChatModel(BaseChatModel):
    """A chat model that returns a pre-loaded queue of AIMessages, ignoring input.

    Lets the test drive ``create_agent`` with scripted tool calls — exactly the
    SPEC's "stubbed model that emits scripted tool calls" agent-loop test.
    """

    def __init__(self, script: list[AIMessage], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._script = list(script)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):  # type: ignore[override]
        # We ignore the tool schemas; the test scripts the calls explicitly.
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        if not self._script:
            # If the agent asks for more turns than scripted, end gracefully.
            msg = AIMessage(content="done")
        else:
            msg = self._script.pop(0)
        return ChatResult(generations=[ChatGeneration(message=msg)])