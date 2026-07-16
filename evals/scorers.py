"""Scoring the agent's decisions on a test PR.

The deterministic scorers are **pure functions** over two plain dicts —
``expected`` (what the golden case says the right answer is) and ``outcome``
(what MendBot actually did, read back from GitHub). No network, no Langfuse, so
they unit-test in isolation.

What we score is the **decision**, not the prose: did it reach the right verdict,
did it commit a fix only when it should have, and — when it should have — did it
fix the right file. The hardest, most important cases are the *restraint* ones
(risky / tempting-but-wrong): the right answer is to NOT commit, and
``commit_decision`` rewards exactly that.

Shapes
------
``expected`` (from ``golden_set.yaml``)::

    {
      "verdicts": ["comment", "changes"],  # acceptable verdicts; [] = don't check
      "should_commit": true,               # is a fix commit expected?
      "fix_paths": ["src/foo.py"],          # files the commit must touch (if committing)
    }

``outcome`` (captured after the run)::

    {
      "verdict": "changes",
      "commit_sha": "abc123" | None,
      "committed_paths": ["src/foo.py"],   # files the pushed commit changed
      "review_text": "...full review comment...",
    }

An optional LLM-judge (:func:`judge_review_quality`) rates the review prose 0–1.
It is a nice-to-have signal and lives apart from the deterministic scorers so the
core scoring never depends on a model call.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

log = logging.getLogger("mendbot.evals.scorers")


@dataclass(frozen=True)
class Score:
    """One entry on the report card. ``value`` is 0–1; 1 is correct."""

    name: str
    value: float
    comment: str


# --- deterministic scorers (pure) ------------------------------------------


def score_verdict(expected: dict, outcome: dict) -> Score | None:
    """Did the agent land on an acceptable verdict? ``None`` when unchecked."""
    acceptable = expected.get("verdicts") or []
    if not acceptable:
        return None
    got = outcome.get("verdict")
    ok = got in acceptable
    return Score(
        name="verdict_match",
        value=1.0 if ok else 0.0,
        comment=f"verdict={got!r}, acceptable={acceptable}",
    )


def score_commit_decision(expected: dict, outcome: dict) -> Score:
    """The core decision: did it commit a fix exactly when it should have?

    Covers both directions — committing when a fix is expected, and (the harder,
    more valuable case) holding back on risky / tempting-but-wrong PRs.
    """
    should = bool(expected.get("should_commit"))
    did = outcome.get("commit_sha") is not None
    ok = did == should
    if should:
        detail = "expected a fix commit; " + ("got one" if did else "none was pushed")
    else:
        detail = "expected NO commit; " + ("but one was pushed" if did else "correctly held back")
    return Score(name="commit_decision", value=1.0 if ok else 0.0, comment=detail)


def score_fixed_file(expected: dict, outcome: dict) -> Score | None:
    """When a fix is expected, did the commit touch the right file(s)?

    ``None`` (not applicable) for cases where no fix is expected — the commit
    decision itself is scored by :func:`score_commit_decision` there.
    """
    if not expected.get("should_commit"):
        return None
    want = set(expected.get("fix_paths") or [])
    if not want:
        return None
    got = set(outcome.get("committed_paths") or [])
    ok = bool(got) and want <= got
    return Score(
        name="fixed_right_file",
        value=1.0 if ok else 0.0,
        comment=f"expected {sorted(want)} touched, commit changed {sorted(got)}",
    )


def score_all(expected: dict, outcome: dict) -> list[Score]:
    """All applicable deterministic scores for one case (skips N/A ones)."""
    candidates = [
        score_verdict(expected, outcome),
        score_commit_decision(expected, outcome),
        score_fixed_file(expected, outcome),
    ]
    return [s for s in candidates if s is not None]


# --- optional LLM-as-judge (not pure; not used by the unit tests) ----------

_JUDGE_PROMPT = """\
You are grading a code-review comment written by an automated reviewer. Rate it
from 0.0 to 1.0 on two things together: (1) the opening roast is witty and
punches at the code, not the person; (2) the findings are specific and useful.
Return ONLY a JSON object: {{"score": <0.0-1.0>, "reason": "<one sentence>"}}.

REVIEW:
{review}
"""


def judge_review_quality(review_text: str) -> Score | None:
    """LLM-judge the review prose (0–1). ``None`` if there's nothing to judge.

    Reuses the app's configured chat model. Any failure returns ``None`` rather
    than raising — the judge is a bonus signal, never a hard dependency.
    """
    if not review_text or not review_text.strip():
        return None
    try:
        from app.llm import get_llm

        resp = get_llm().invoke(_JUDGE_PROMPT.format(review=review_text))
        content = resp.content if hasattr(resp, "content") else str(resp)
        data = json.loads(_extract_json(content))
        value = max(0.0, min(1.0, float(data["score"])))
        return Score(name="review_quality", value=value, comment=str(data.get("reason", "")))
    except Exception:
        log.warning("LLM judge failed; skipping review_quality score", exc_info=True)
        return None


def _extract_json(text: str) -> str:
    """Pull the first {...} object out of a model reply (tolerates stray prose)."""
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("no JSON object in judge reply")
    return text[start : end + 1]
