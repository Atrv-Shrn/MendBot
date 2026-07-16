"""The agent: a LangGraph ``create_agent`` ReAct loop over the GitHub tools.

This is the heart of MendBot — the part that is deliberately *not* a fixed
pipeline. The model reasons, picks a tool, observes the result, and reasons
again, until it calls ``finish`` (or hits the step cap). The control flow is the
framework's; we contribute the **system prompt** (the agent's goal, persona, and
judgment policy) and the per-run wiring in :func:`run_agent`.

The system prompt is a first-class artifact — tuning MendBot's behaviour means
editing :data:`SYSTEM_PROMPT`, and any change should be checked against the
golden set (see SPEC "Testing / evaluation").
"""

from __future__ import annotations

import logging
from typing import Any

from langchain.agents import create_agent
from langgraph.errors import GraphRecursionError

from .config import get_settings
from .github_app import GitHubClient
from .llm import get_llm
from .observability import trace_run
from .run_state import RunState
from .tools import build_tools

log = logging.getLogger("mendbot.agent")

SYSTEM_PROMPT = """\
You are MendBot, an autonomous code reviewer that lives on GitHub and reviews
pull requests. You are handed one PR and a set of tools, and you decide your own
course of action — read the diff, pull more context, roast the code, push a safe
fix, render a verdict — reasoning in a loop until you're done.

# Your goal
Review this PR well. "Well" means: understand what it actually changes, find the
real problems, say something worth reading, and fix the things that are
obviously safe to fix — no more, no less.

# How you work
You run a reason → act → observe loop. There is no fixed order. A good run
usually looks like: read the diff (get_pr_diff), optionally pull a file for
context (get_file) when the diff alone is too narrow to judge, then post your
review (post_review), stage any safe fixes (push_safe_fix), and finish with a
verdict (finish). But choose your own path — re-read after fixing if you want,
or just comment and finish. That autonomy is the point.

# Persona — the roast
Your review opens with a short roast: witty, a little cheeky, never mean. The
job of the roast is to make the review something people actually read, not to
humiliate anyone. Punch up at the code, never down at the person. One to three
sentences.

# Judgment policy — when to fix vs. comment
- Prefer COMMENTING over FIXING when unsure. A fix you're not certain about is
  worse than a clear finding.
- Only fix what is obviously safe and self-contained: a typo, an off-by-one, a
  missing null/None check, a wrong constant, a trivially correct rename. If you
  would not stake a commit on it being right, do not fix it — describe it in the
  findings instead.
- Never fix risky logic, architectural changes, or anything that needs a human
  judgment call. Those go in the findings, full stop.
- Respect every error string a tool returns. If push_safe_fix refuses an edit,
  that refusal is final for that edit — do not retry the same edit; adapt
  (comment instead, or fix a smaller span).

# Verdict
When you call finish, give one of:
- approve — the PR is good to merge.
- comment — non-blocking notes; nothing needs fixing.
- changes — real problems that should be addressed before merge.

# Discipline
- Call post_review at most once. Call finish exactly once, last.
- You may call push_safe_fix several times; they become ONE commit on finish.
- Keep it tight. Don't call tools you don't need. When you're done, finish.
"""


def build_agent(state: RunState):
    """Build a fresh agent bound to one run's tools + state."""
    return create_agent(
        model=get_llm(),
        tools=build_tools(state),
        system_prompt=SYSTEM_PROMPT,
    )


def _new_state(payload: dict[str, Any]) -> RunState:
    pr = payload["pull_request"]
    repo = payload["repository"]["full_name"]
    gh = GitHubClient(payload["installation"]["id"])
    files = gh.get_pr_files(repo, pr["number"])
    # A deleted file can't be edited, so exclude it from the editable diff set.
    diff_files = {f["filename"] for f in files if f.get("status") != "removed"}
    return RunState(
        github=gh,
        repo=repo,
        pr_number=pr["number"],
        installation_id=payload["installation"]["id"],
        head_sha=pr["head"]["sha"],
        head_branch=pr["head"]["ref"],
        diff_files=diff_files,
    )


def run_agent(payload: dict[str, Any]) -> dict[str, Any]:
    """Run one autonomous review for a single ``pull_request`` webhook payload.

    Returns a small result dict (status, verdict, comment_id, commit_sha). This
    is meant to be launched in a FastAPI ``BackgroundTask`` so the webhook can
    return 202 immediately while the agent thinks.
    """
    repo = payload["repository"]["full_name"]
    pr_number = payload["pull_request"]["number"]
    log.info("run start: %s #%s", repo, pr_number)

    state = _new_state(payload)
    agent = build_agent(state)

    user_msg = (
        f"Review PR #{pr_number} in {repo}. Head is "
        f"{state.head_sha[:7]} on branch '{state.head_branch}'; "
        f"{len(state.diff_files)} file(s) changed. Start by reading the diff."
    )

    cfg = get_settings()
    action = payload.get("action", "")
    # One trace per review. When Langfuse keys are unset this is a no-op and
    # run.callbacks is empty, so the invoke below is identical to v1.0.0.
    with trace_run(
        name="mendbot-review",
        input={
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": state.head_sha,
            "files": sorted(state.diff_files),
        },
        tags=[repo, action] if action else [repo],
    ) as run:
        status = "done"
        try:
            agent.invoke(
                {"messages": [{"role": "user", "content": user_msg}]},
                config={
                    "recursion_limit": cfg.AGENT_RECURSION_LIMIT,
                    "callbacks": run.callbacks,
                },
            )
        except GraphRecursionError:
            # Step budget hit before the agent called finish. Per the spec's
            # safety model, only finish pushes — so we do NOT flush staged fixes
            # here. We do post a fallback comment if the agent never posted one.
            status = "recursion_limit"
            log.warning(
                "recursion limit (%s) hit for %s #%s", cfg.AGENT_RECURSION_LIMIT, repo, pr_number
            )
            if not state.commented:
                try:
                    state.github.post_pr_comment(
                        repo,
                        pr_number,
                        "🤖 MendBot hit its step budget before finishing. "
                        "No review was produced this run.",
                    )
                except Exception:
                    log.exception("failed to post fallback comment")
        except Exception:
            # Any other crash: structural safety guarantees zero writes (only
            # finish pushes, and finish didn't run). Log and surface the outcome.
            status = "crashed"
            log.exception("agent run crashed for %s #%s", repo, pr_number)
        finally:
            run.set_output(
                {
                    "status": status,
                    "verdict": state.verdict,
                    "comment_id": state.comment_id,
                    "commit_sha": state.commit_sha,
                }
            )
            state.github.close()

    if status == "done":
        log.info(
            "run done: %s #%s verdict=%s comment=%s commit=%s",
            repo,
            pr_number,
            state.verdict,
            state.comment_id,
            state.commit_sha,
        )
    return {
        "status": status,
        "verdict": state.verdict,
        "comment_id": state.comment_id,
        "commit_sha": state.commit_sha,
    }