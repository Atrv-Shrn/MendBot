#!/usr/bin/env python
"""Upsert the golden set into a Langfuse dataset.

Reads evals/golden_set.yaml and pushes each case as a dataset item (keyed by the
case id, so re-running updates in place instead of duplicating).

    uv run python -m evals.sync_dataset

(Run from the repo root. Requires Langfuse keys in .env and the stack running.)
"""

from __future__ import annotations

from evals.lf import get_langfuse
from evals.manifest import load_cases


def main() -> int:
    langfuse = get_langfuse()
    dataset_name, cases = load_cases()

    langfuse.create_dataset(
        name=dataset_name,
        description="MendBot golden set: fixed test PRs graded on the agent's decisions.",
    )

    for case in cases:
        langfuse.create_dataset_item(
            dataset_name=dataset_name,
            id=case.id,  # stable id -> idempotent upsert
            input={
                "case_id": case.id,
                "repo": case.repo,
                "pr_number": case.pr_number,
                "head_branch": case.head_branch,
            },
            expected_output=case.expected,
            metadata={
                "description": case.description,
                "golden_sha": case.golden_sha,
                "installation_id": case.installation_id,
            },
        )
        print(f"  upserted item: {case.id}")

    langfuse.flush()
    print(f"Synced {len(cases)} item(s) into dataset '{dataset_name}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
