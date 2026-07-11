"""Per-run context shared by the agent's tools.

One :class:`RunState` exists per PR event. It is *not* durable — it lives only
for the duration of one agent run. Everything the tools need to be consistent
with each other (the PR under review, the head sha writes are anchored to, the
set of files in the diff, the staged fixes) hangs off this object so no tool
ever has to re-derive it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .models import Edit, Verdict

if TYPE_CHECKING:  # avoid import cycle at runtime
    from .github_app import GitHubClient


class RunState:
    """Mutable, in-memory context for a single PR-review run.

    The agent is free to call tools in any order; this object is what keeps
    those calls coherent — e.g. ``post_review`` records that a comment exists so
    a second call is refused, and ``finish`` reads the staged fixes to flush.
    """

    def __init__(
        self,
        *,
        github: "GitHubClient",
        repo: str,
        pr_number: int,
        installation_id: int,
        head_sha: str,
        head_branch: str,
        diff_files: set[str],
    ) -> None:
        self.github = github
        self.repo = repo
        self.pr_number = pr_number
        self.installation_id = installation_id
        self.head_sha = head_sha
        self.head_branch = head_branch

        # Files touched by the PR (excluding deletions — can't edit a gone file).
        self.diff_files: set[str] = diff_files

        # --- Review comment state ---
        self.commented: bool = False
        self.comment_id: int | None = None
        self.review_body: str | None = None

        # --- Staged-fix state ---
        # path -> list of Edits (applied to the base file content at flush time).
        self.staged_fixes: dict[str, list[Edit]] = {}
        # path -> base file content at head sha (cache so we don't refetch).
        self.file_cache: dict[str, str] = {}
        # path -> materialized full content after applying all staged edits.
        self.merged_content: dict[str, str] = {}
        # Running total of replaced lines across all staged edits (for the cap).
        self.fix_lines_used: int = 0

        # --- Run outcome ---
        self.done: bool = False
        self.verdict: Verdict | None = None
        self.commit_sha: str | None = None

    # --- helpers -----------------------------------------------------------

    def base_content(self, path: str) -> str:
        """Fetch (and cache) the file's content at the PR head sha."""
        if path not in self.file_cache:
            self.file_cache[path] = self.github.get_file(self.repo, path, self.head_sha)
        return self.file_cache[path]


def apply_edits(content: str, edits: list[Edit]) -> tuple[str | None, str | None]:
    """Apply a set of line edits to ``content``.

    Edits must be non-overlapping. Returns ``(new_content, None)`` on success or
    ``(None, error_message)`` on failure (overlap or out-of-range). Edits are
    applied last-line-first so earlier indices stay valid as we splice.
    """
    if not edits:
        return content, None

    ordered = sorted(edits, key=lambda e: e.start_line)
    for prev, nxt in zip(ordered, ordered[1:]):
        if nxt.start_line <= prev.end_line:
            return None, (
                f"overlapping edits (lines {prev.start_line}-{prev.end_line} and "
                f"{nxt.start_line}-{nxt.end_line})"
            )

    lines = content.split("\n")
    out = lines
    for e in sorted(ordered, key=lambda e: e.start_line, reverse=True):
        if e.start_line < 1 or e.end_line > len(lines):
            return None, (
                f"line range {e.start_line}-{e.end_line} out of bounds "
                f"(file has {len(lines)} lines)"
            )
        repl = e.new_text.split("\n") if e.new_text != "" else []
        out = out[: e.start_line - 1] + repl + out[e.end_line :]

    return "\n".join(out), None