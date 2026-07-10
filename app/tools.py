"""The agent's hands: LangChain ``@tool`` functions over GitHub, with guards.

The agent is *free* — it decides which tool to call and when. The tools are
*strict* — every dangerous capability is gated in the tool body, so no reasoning
path can bypass it. A blocked call returns an **error string** the agent reads
and reacts to (e.g. "that file isn't in the diff"); it never raises, so the run
keeps going. This is the standard free-agent / strict-tools safety pattern.

Tools are built per-run via :func:`build_tools`, closing over the run's
:class:`~app.run_state.RunState`. That keeps each PR event fully isolated.
"""

from __future__ import annotations

import logging

from langchain.tools import tool

from .config import get_settings
from .models import Edit, Verdict
from .run_state import RunState, apply_edits

log = logging.getLogger("mendbot.tools")

FIX_COMMIT_MESSAGE = "🤖 MendBot: safe fixes"


def build_tools(state: RunState) -> list:
    """Return the five tools bound to ``state`` for one PR run."""

    @tool
    def get_pr_diff() -> str:
        """Return the unified diff of the pull request currently under review.

        Call this first to see exactly what changed. Read-only.
        """
        return state.github.get_pr_diff(state.repo, state.pr_number)

    @tool
    def get_file(path: str) -> str:
        """Return the full current text of a file **that is part of this PR's diff**, at the PR head.

        Use this when the diff alone is too narrow to judge a change and you need
        surrounding context (imports, callers, the rest of the function).

        Args:
            path: Repository-relative path. Must be a file changed by this PR.

        Refuses paths that are not in the PR diff — MendBot never reads outside
        the change under review.
        """
        if state.done:
            return "ERROR: run already finished."
        if path not in state.diff_files:
            return (
                f"ERROR: '{path}' is not in this PR's diff. get_file only works "
                "on files changed by the PR."
            )
        return state.base_content(path)

    @tool
    def post_review(roast: str, summary: str, findings: str) -> str:
        """Post MendBot's single roast + review comment on the PR. Call at most once per run.

        Args:
            roast: A short, witty-but-useful roast of the change (1-3 sentences). Tone is
                playful, never mean; the goal is a review people actually read.
            summary: A neutral 1-2 sentence summary of what the PR does.
            findings: A markdown list of concrete findings (bugs, smells, nits), each with
                file:line when possible and a suggested action. Group by severity.

        After posting, call ``finish(verdict)`` to record your verdict
        (approve / comment / changes) — it is appended to this comment — and to
        flush any staged fixes into one commit. One comment per run.
        """
        if state.done:
            return "ERROR: run already finished."
        if state.commented:
            return (
                "ERROR: a review comment was already posted this run. Do not post a "
                "second one — call finish(verdict) to record the verdict on the "
                "existing comment."
            )
        body = _format_review(roast, summary, findings)
        comment_id = state.github.post_pr_comment(state.repo, state.pr_number, body)
        state.comment_id = comment_id
        state.review_body = body
        state.commented = True
        return (
            f"Review comment posted (id={comment_id}). Now call finish(verdict) "
            "with 'approve', 'comment', or 'changes' to record the verdict on this "
            "comment and flush any staged safe fixes into one commit."
        )

    @tool
    def push_safe_fix(path: str, start_line: int, end_line: int, new_text: str) -> str:
        """Stage a safe, localized edit to a file in the PR diff. Nothing is pushed yet.

        Use this ONLY for edits that are obviously safe and clearly correct:
        typos, off-by-one fixes, a missing null check, a wrong constant — small,
        self-contained changes you'd stake a commit on. When in doubt, put it in
        the review findings instead and do NOT fix.

        Args:
            path: File to edit. Must be in the PR diff.
            start_line: First line to replace (1-indexed, in the file at the PR head —
                the line numbers you see in the diff).
            end_line: Last line to replace (inclusive). Must be >= start_line.
            new_text: The replacement text for lines start_line..end_line (may be empty
                to delete them).

        Guards (a blocked call returns an ERROR string; nothing is staged):
          - file must be in the PR diff;
          - line range must be in bounds at the PR head;
          - the span (end_line - start_line + 1) must be <= MAX_FIX_SPAN (50);
          - the run's total replaced lines must stay <= MAX_FIX_LINES.

        Edits are accumulated and flushed as exactly ONE commit when you call
        ``finish``. Multiple edits to the same file are merged (they must not
        overlap).
        """
        if state.done:
            return "ERROR: run already finished; no further edits accepted."
        cfg = get_settings()

        if path not in state.diff_files:
            return (
                f"ERROR: '{path}' is not in the PR diff. MendBot only edits files "
                "changed by the PR. Describe the issue in your review instead."
            )
        if end_line < start_line:
            return "ERROR: end_line must be >= start_line."

        span = end_line - start_line + 1
        if span > cfg.MAX_FIX_SPAN:
            return (
                f"ERROR: this edit spans {span} lines; the per-edit cap is "
                f"{cfg.MAX_FIX_SPAN}. Split it up, or just describe it in the review."
            )
        if state.fix_lines_used + span > cfg.MAX_FIX_LINES:
            return (
                f"ERROR: this edit would bring the run's total fix lines to "
                f"{state.fix_lines_used + span}, over the cap of {cfg.MAX_FIX_LINES}. "
                "Comment on the rest instead of fixing."
            )

        try:
            base = state.base_content(path)
        except Exception as e:  # network/HTTP blip — surface to the agent, don't crash
            return f"ERROR: could not read '{path}' at the PR head: {e}"

        base_lines = base.split("\n")
        if start_line < 1 or end_line > len(base_lines):
            return (
                f"ERROR: line range {start_line}-{end_line} is out of bounds for "
                f"'{path}' (it has {len(base_lines)} lines at the PR head)."
            )

        edit = Edit(start_line=start_line, end_line=end_line, new_text=new_text)
        edits = state.staged_fixes.setdefault(path, [])
        edits.append(edit)

        merged, err = apply_edits(base, edits)
        if err is not None:
            edits.pop()  # roll back the edit we just appended
            return f"ERROR: {err}. The edit was not staged."
        assert merged is not None
        state.merged_content[path] = merged
        state.fix_lines_used += span

        return (
            f"Staged fix for '{path}' (lines {start_line}-{end_line}, {span} line(s)). "
            f"{len(state.staged_fixes)} file(s) staged, "
            f"{state.fix_lines_used}/{cfg.MAX_FIX_LINES} fix-line budget used. "
            "Nothing is pushed yet — call finish(verdict) to commit."
        )

    @tool
    def finish(verdict: Verdict) -> str:
        """End the review run.

        Args:
            verdict: One of ``approve`` (the PR is good), ``comment`` (non-blocking
                notes, no fixes needed), or ``changes`` (real problems; fix or address
                before merge).

        This:
          1. Records the verdict by appending it to the review comment (or posting a
             minimal verdict comment if post_review was never called).
          2. Flushes any staged fixes into exactly ONE commit on the PR's head branch
             — but only if the PR head hasn't moved since the run started. If it moved,
             the staged fixes are dropped for safety and the comment still stands.

        Call this exactly once, as your last action. The verdict lives in the comment,
        not as a formal GitHub review (we don't gate merges).
        """
        if state.done:
            return "Run already finished."
        state.done = True
        state.verdict = verdict

        # 1. Record the verdict in the review comment.
        if state.commented and state.comment_id is not None:
            body = (state.review_body or "") + f"\n\n---\n**Verdict:** {verdict}"
            try:
                state.github.edit_pr_comment(state.repo, state.comment_id, body)
                state.review_body = body
            except Exception:
                # Graceful degradation: do NOT post a second comment (that would
                # violate "one comment per run" and "verdict recorded IN the
                # review comment"). The original review stands; the verdict is
                # held in run state only. Matches the spec's drop-the-mutation
                # resilience pattern (head-moved -> drop fixes, comment stands).
                log.warning(
                    "could not append verdict to comment %s; original review stands",
                    state.comment_id,
                    exc_info=True,
                )
        else:
            try:
                cid = state.github.post_pr_comment(
                    state.repo,
                    state.pr_number,
                    f"🤖 MendBot run ended.\n\n**Verdict:** {verdict}\n\n"
                    "*(No detailed review was posted this run.)*",
                )
                state.comment_id = cid
                state.commented = True
            except Exception:
                pass

        # 2. Flush staged fixes into one commit (head-sha recheck first).
        if not state.staged_fixes:
            return f"Verdict recorded as {verdict}. No staged fixes to commit. Run finished."

        try:
            current_head = state.github.get_ref_sha(state.repo, f"heads/{state.head_branch}")
        except Exception as e:
            state.staged_fixes.clear()
            return (
                f"Verdict recorded as {verdict}, but the PR head could not be re-read "
                f"({e}); staged fixes were dropped for safety. Run finished."
            )

        if current_head != state.head_sha:
            n_staged = len(state.staged_fixes)
            state.staged_fixes.clear()
            state.merged_content.clear()
            return (
                f"Verdict recorded as {verdict}. The PR head moved mid-run "
                f"(was {state.head_sha[:7]}, now {current_head[:7]}); "
                f"{n_staged} staged fix(es) dropped for safety. Run finished."
            )

        edits = {p: c for p, c in state.merged_content.items()}
        try:
            commit_sha = state.github.push_single_commit(
                state.repo,
                state.head_branch,
                state.head_sha,
                edits,
                FIX_COMMIT_MESSAGE,
            )
            state.commit_sha = commit_sha
        except Exception as e:
            state.staged_fixes.clear()
            state.merged_content.clear()
            return (
                f"Verdict recorded as {verdict}, but pushing the fix commit failed "
                f"({e}); no commit was written. Run finished."
            )

        state.staged_fixes.clear()
        state.merged_content.clear()
        return (
            f"Verdict recorded as {verdict}. Pushed 1 commit with "
            f"{len(edits)} file fix(s): {commit_sha[:7]}. Run finished."
        )

    return [get_pr_diff, get_file, post_review, push_safe_fix, finish]


def _format_review(roast: str, summary: str, findings: str) -> str:
    """Assemble the single review comment body."""
    return (
        "## 🤖 MendBot review\n\n"
        f"> 🔥 **Roast:** {roast}\n\n"
        f"**Summary:** {summary}\n\n"
        "### Findings\n"
        f"{findings}\n"
    )