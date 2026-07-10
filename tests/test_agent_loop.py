"""Agent-loop tests with a stubbed model emitting scripted tool calls.

Covers the SPEC's "Agent loop" target: the agent dispatches tools, flushes
exactly one commit, and ends on ``finish``. Also covers the step-budget and
crash fallbacks in ``run_agent`` (zero writes when finish never runs).
"""

from __future__ import annotations

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage

from app import agent as agent_mod
from app.agent import SYSTEM_PROMPT, run_agent
from app.config import get_settings
from app.run_state import RunState
from app.tools import build_tools
from tests.fakes import FakeGitHub, ScriptedChatModel


def _state(gh=None, head_sha="abcdef1234567890"):
    gh = gh or FakeGitHub(head_sha=head_sha)
    diff = {f["filename"] for f in gh.get_pr_files("o/r", 1) if f.get("status") != "removed"}
    return RunState(
        github=gh,
        repo="o/r",
        pr_number=1,
        installation_id=1,
        head_sha=head_sha,
        head_branch="feat",
        diff_files=diff,
    ), gh


def _tc(name, args, idx):
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args, "id": str(idx), "type": "tool_call"}],
    )


def test_scripted_agent_posts_one_comment_and_one_commit():
    state, gh = _state()
    script = [
        _tc("get_pr_diff", {}, 1),
        _tc("push_safe_fix", {"path": "a.py", "start_line": 3, "end_line": 3, "new_text": "fixed"}, 2),
        _tc("post_review", {"roast": "cheeky", "summary": "s", "findings": "f"}, 3),
        _tc("finish", {"verdict": "changes"}, 4),
        AIMessage(content="All done."),
    ]
    ag = create_agent(
        model=ScriptedChatModel(script),
        tools=build_tools(state),
        system_prompt=SYSTEM_PROMPT,
    )
    ag.invoke(
        {"messages": [{"role": "user", "content": "review this"}]},
        config={"recursion_limit": 30},
    )

    assert state.done is True
    assert state.verdict == "changes"
    # Exactly one review comment, one fix commit.
    assert len(gh.posted_comments) == 1
    assert "cheeky" in gh.posted_comments[0]
    assert len(gh.pushed_commits) == 1
    assert gh.pushed_commits[0]["edits"]["a.py"] == "import os\n\nfixed\nx = 1\n"
    # Verdict was appended to the comment via edit.
    assert any("changes" in body for _, body in gh.edited_comments)


def test_scripted_agent_comment_only_no_commit():
    state, gh = _state()
    script = [
        _tc("get_pr_diff", {}, 1),
        _tc("post_review", {"roast": "r", "summary": "s", "findings": "f"}, 2),
        _tc("finish", {"verdict": "comment"}, 3),
        AIMessage(content="done"),
    ]
    ag = create_agent(model=ScriptedChatModel(script), tools=build_tools(state), system_prompt=SYSTEM_PROMPT)
    ag.invoke({"messages": [{"role": "user", "content": "review"}]}, config={"recursion_limit": 20})

    assert state.verdict == "comment"
    assert len(gh.posted_comments) == 1
    assert gh.pushed_commits == []
    assert state.commit_sha is None


# --- run_agent fallbacks --------------------------------------------------


def _payload():
    return {
        "action": "opened",
        "installation": {"id": 1},
        "repository": {"full_name": "o/r"},
        "pull_request": {
            "number": 1,
            "head": {"sha": "abcdef1234567890", "ref": "feat"},
            "draft": False,
        },
        "sender": {"login": "human-dev"},
    }


def test_run_agent_recursion_fallback_posts_no_commit(monkeypatch):
    gh = FakeGitHub()
    monkeypatch.setattr(agent_mod, "_new_state", lambda payload: _state(gh)[0])
    # A model that loops forever on get_pr_diff (never calls finish).
    looping = ScriptedChatModel([_tc("get_pr_diff", {}, i) for i in range(50)])
    monkeypatch.setattr(agent_mod, "get_llm", lambda: looping)
    monkeypatch.setattr(get_settings(), "AGENT_RECURSION_LIMIT", 4)

    result = run_agent(_payload())

    assert result["status"] == "recursion_limit"
    # Fallback comment posted, but NO fix commit (only finish pushes).
    assert len(gh.posted_comments) == 1
    assert "step budget" in gh.posted_comments[0]
    assert gh.pushed_commits == []


class _RaisingModel(ScriptedChatModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise RuntimeError("ollama down")


def test_run_agent_crash_leaves_zero_writes(monkeypatch):
    gh = FakeGitHub()
    monkeypatch.setattr(agent_mod, "_new_state", lambda payload: _state(gh)[0])
    monkeypatch.setattr(agent_mod, "get_llm", lambda: _RaisingModel([]))

    result = run_agent(_payload())

    assert result["status"] == "crashed"
    assert gh.posted_comments == []
    assert gh.pushed_commits == []