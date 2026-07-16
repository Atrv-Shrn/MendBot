#!/usr/bin/env python
"""Run the golden-set report card and publish scores to Langfuse.

For each case: reset the PR to its golden sha, run the real agent live (traced),
read back what it did from GitHub, score the decisions, and attach the scores to
a Langfuse dataset-item run so you can compare runs over time.

    uv run python -m evals.run_eval [--judge] [--only CASE_ID] [--run-name NAME]

    --judge      also compute the optional LLM-as-judge review_quality score
    --only       run just one case by id (clean | typo | risky | tricky)
    --run-name   label for this experiment run (default: eval-<git-sha>-<time>)

Run from the repo root.

Requires real GITHUB_* / OLLAMA_* creds, Langfuse keys, and the sandbox repo
with the four PRs (see evals/golden_set.yaml). Mutating + live — never in CI by
default.
"""

from __future__ import annotations

import argparse
import subprocess
import time

from app.agent import run_agent
from app.config import get_settings
from evals.gh_reset import EvalGitHub
from evals.lf import get_langfuse
from evals.manifest import Case, load_cases
from evals.scorers import judge_review_quality, score_all


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True
        ).strip()
    except Exception:
        return "nogit"


def _run_case(case: Case, *, judge: bool) -> tuple[dict, list]:
    """Reset, run the agent live, read back the outcome, and score it."""
    settings = get_settings()
    gh = EvalGitHub(case.installation_id)
    try:
        # 1. Reset to a known starting point so the run is repeatable.
        gh.force_reset_head(case.repo, case.head_branch, case.golden_sha)
        gh.delete_bot_comments(case.repo, case.pr_number, settings.BOT_LOGIN)

        # 2. Run the real agent (traced; nests under the linked item run).
        result = run_agent(case.payload())

        # 3. Read back what actually happened on GitHub.
        commit_sha = result.get("commit_sha")
        committed_paths = gh.commit_files(case.repo, commit_sha) if commit_sha else []
        comment_id = result.get("comment_id")
        review_text = gh.comment_body(case.repo, comment_id) if comment_id else ""

        outcome = {
            "status": result.get("status"),
            "verdict": result.get("verdict"),
            "commit_sha": commit_sha,
            "committed_paths": committed_paths,
            "review_text": review_text,
        }
    finally:
        gh.close()

    # 4. Score the decisions (deterministic) + optional prose judge.
    scores = score_all(case.expected, outcome)
    if judge:
        q = judge_review_quality(review_text)
        if q is not None:
            scores.append(q)
    return outcome, scores


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge", action="store_true", help="also run the LLM review-quality judge")
    ap.add_argument("--only", help="run just one case by id")
    ap.add_argument("--run-name", help="experiment run name")
    args = ap.parse_args()

    settings = get_settings()
    langfuse = get_langfuse()
    dataset_name, cases = load_cases()
    if args.only:
        cases = [c for c in cases if c.id == args.only]
        if not cases:
            raise SystemExit(f"no case with id {args.only!r}")

    run_name = args.run_name or f"eval-{_git_sha()}-{int(time.time())}"
    run_metadata = {"git_sha": _git_sha(), "model": settings.OLLAMA_MODEL, "judge": args.judge}
    dataset = langfuse.get_dataset(dataset_name)
    items = {it.id: it for it in dataset.items}

    print(f"Run '{run_name}' over {len(cases)} case(s) in '{dataset_name}':\n")
    totals: dict[str, list[float]] = {}
    for case in cases:
        item = items.get(case.id)
        if item is None:
            print(f"! {case.id}: no dataset item (run sync_dataset.py first) — skipping")
            continue

        # Link this run to the dataset item; the agent's trace nests inside.
        with item.run(run_name=run_name, run_metadata=run_metadata) as root_span:
            outcome, scores = _run_case(case, judge=args.judge)
            root_span.update_trace(output=outcome)
            for s in scores:
                root_span.score_trace(name=s.name, value=s.value, comment=s.comment)
                totals.setdefault(s.name, []).append(s.value)

        line = ", ".join(f"{s.name}={s.value:g}" for s in scores)
        print(f"  {case.id}: verdict={outcome['verdict']!r} commit={bool(outcome['commit_sha'])} | {line}")

    langfuse.flush()
    print("\nAverages:")
    for name, vals in sorted(totals.items()):
        print(f"  {name}: {sum(vals) / len(vals):.2f}  (n={len(vals)})")
    print(f"\nDone. View the run in Langfuse: {settings.LANGFUSE_HOST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
