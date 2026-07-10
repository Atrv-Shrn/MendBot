"""Tool-guard unit tests — the deterministic safety core.

These assert the guards refuse out-of-diff / out-of-range / over-cap edits and
accept valid ones, independent of any model. Per SPEC, a blocked call returns an
ERROR string (never raises).
"""

from __future__ import annotations

from app.config import get_settings
from app.run_state import RunState
from app.tools import build_tools
from tests.fakes import FakeGitHub


def _state(files=None, head_sha="abcdef1234567890"):
    gh = FakeGitHub(head_sha=head_sha, files=files)
    diff = {f["filename"] for f in gh.get_pr_files("o/r", 1) if f.get("status") != "removed"}
    st = RunState(
        github=gh,
        repo="o/r",
        pr_number=1,
        installation_id=1,
        head_sha=head_sha,
        head_branch="feat",
        diff_files=diff,
    )
    return st, gh


def _tool(state, name):
    for t in build_tools(state):
        if t.name == name:
            return t
    raise KeyError(name)


def test_get_file_refuses_out_of_diff():
    st, _ = _state()
    out = _tool(st, "get_file").invoke({"path": "not_in_diff.py"})
    assert out.startswith("ERROR")
    assert "not in" in out


def test_get_file_returns_in_diff():
    st, _ = _state()
    out = _tool(st, "get_file").invoke({"path": "a.py"})
    assert "typo_here" in out


def test_push_safe_fix_refuses_out_of_diff():
    st, _ = _state()
    out = _tool(st, "push_safe_fix").invoke(
        {"path": "other.py", "start_line": 1, "end_line": 1, "new_text": "x"}
    )
    assert out.startswith("ERROR")
    assert st.fix_lines_used == 0


def test_push_safe_fix_refuses_out_of_range():
    st, _ = _state()
    out = _tool(st, "push_safe_fix").invoke(
        {"path": "a.py", "start_line": 1, "end_line": 999, "new_text": "x"}
    )
    assert "out of bounds" in out or "cap" in out
    assert "a.py" not in st.staged_fixes


def test_push_safe_fix_refuses_overspan(monkeypatch):
    # Shrink the per-edit cap to force a refusal on a small-ish span.
    monkeypatch.setattr(get_settings(), "MAX_FIX_SPAN", 2)
    st, _ = _state()
    out = _tool(st, "push_safe_fix").invoke(
        {"path": "a.py", "start_line": 1, "end_line": 4, "new_text": "x"}
    )
    assert "cap" in out or "span" in out
    assert out.startswith("ERROR")


def test_push_safe_fix_stages_valid_edit():
    st, gh = _state()
    out = _tool(st, "push_safe_fix").invoke(
        {"path": "a.py", "start_line": 3, "end_line": 3, "new_text": "fixed"}
    )
    assert out.startswith("Staged")
    assert st.fix_lines_used == 1
    assert st.merged_content["a.py"] == "import os\n\nfixed\nx = 1\n"


def test_push_safe_fix_refuses_over_cap(monkeypatch):
    monkeypatch.setattr(get_settings(), "MAX_FIX_LINES", 1)
    st, _ = _state()
    # First edit (1 line) fits; second (1 line) would total 2 > cap.
    _tool(st, "push_safe_fix").invoke({"path": "a.py", "start_line": 3, "end_line": 3, "new_text": "fixed"})
    out = _tool(st, "push_safe_fix").invoke(
        {"path": "a.py", "start_line": 4, "end_line": 4, "new_text": "y = 2"}
    )
    assert out.startswith("ERROR")
    assert "cap" in out


def test_push_safe_fix_rejects_overlapping_edits_to_same_file():
    st, _ = _state()
    _tool(st, "push_safe_fix").invoke({"path": "a.py", "start_line": 2, "end_line": 4, "new_text": "block"})
    out = _tool(st, "push_safe_fix").invoke(
        {"path": "a.py", "start_line": 3, "end_line": 3, "new_text": "overlap"}
    )
    assert out.startswith("ERROR")
    assert "overlapping" in out
    # The rejected edit was rolled back: only one edit remains.
    assert len(st.staged_fixes["a.py"]) == 1


def test_finish_drops_fixes_when_head_moved():
    st, gh = _state()
    _tool(st, "push_safe_fix").invoke({"path": "a.py", "start_line": 3, "end_line": 3, "new_text": "fixed"})
    _tool(st, "post_review").invoke({"roast": "r", "summary": "s", "findings": "f"})
    # Simulate someone pushing to the head while the agent was thinking.
    gh.set_head("zzzzzzzzzzzzzzz")
    out = _tool(st, "finish").invoke({"verdict": "changes"})
    assert "dropped" in out
    assert gh.pushed_commits == []
    # The comment still got the verdict appended.
    assert gh.edited_comments
    assert "changes" in gh.edited_comments[0][1]


def test_finish_pushes_one_commit_and_records_verdict():
    st, gh = _state()
    _tool(st, "push_safe_fix").invoke({"path": "a.py", "start_line": 3, "end_line": 3, "new_text": "fixed"})
    _tool(st, "post_review").invoke({"roast": "r", "summary": "s", "findings": "f"})
    out = _tool(st, "finish").invoke({"verdict": "changes"})
    assert "Pushed 1 commit" in out
    assert len(gh.pushed_commits) == 1
    assert gh.pushed_commits[0]["edits"]["a.py"] == "import os\n\nfixed\nx = 1\n"
    assert gh.pushed_commits[0]["message"].startswith("🤖 MendBot")
    assert st.verdict == "changes"
    assert st.commit_sha == "commitsha000001"


def test_post_review_only_once():
    st, _ = _state()
    first = _tool(st, "post_review").invoke({"roast": "r", "summary": "s", "findings": "f"})
    assert first.startswith("Review comment posted")
    second = _tool(st, "post_review").invoke({"roast": "r2", "summary": "s2", "findings": "f2"})
    assert second.startswith("ERROR")


def test_tools_refuse_after_finish():
    st, _ = _state()
    _tool(st, "post_review").invoke({"roast": "r", "summary": "s", "findings": "f"})
    _tool(st, "finish").invoke({"verdict": "approve"})
    out = _tool(st, "push_safe_fix").invoke(
        {"path": "a.py", "start_line": 3, "end_line": 3, "new_text": "fixed"}
    )
    assert out.startswith("ERROR")


def test_finish_no_second_comment_when_edit_fails():
    # If appending the verdict to the review comment fails, finish must NOT post
    # a second standalone comment (spec: "one comment per run", "verdict recorded
    # IN the review comment"). The original review stands; verdict lives in state.
    st, gh = _state()
    gh.edit_should_fail = True
    _tool(st, "post_review").invoke({"roast": "r", "summary": "s", "findings": "f"})
    out = _tool(st, "finish").invoke({"verdict": "changes"})
    assert "Verdict recorded" in out or "finished" in out
    assert len(gh.posted_comments) == 1  # only the original review — no second comment
    assert st.verdict == "changes"