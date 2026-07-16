"""Load the golden-set manifest (evals/golden_set.yaml) into typed cases."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_MANIFEST = Path(__file__).with_name("golden_set.yaml")


@dataclass(frozen=True)
class Case:
    """One golden test PR and its expected outcome."""

    id: str
    description: str
    repo: str
    pr_number: int
    head_branch: str
    golden_sha: str
    installation_id: int
    expected: dict[str, Any]

    def payload(self) -> dict[str, Any]:
        """A synthetic pull_request webhook payload for ``run_agent``.

        head sha is the golden sha because the reset step pins the head there
        before the run, so the review sees the exact same starting point every time.
        """
        return {
            "action": "opened",
            "installation": {"id": self.installation_id},
            "repository": {"full_name": self.repo},
            "pull_request": {
                "number": self.pr_number,
                "head": {"sha": self.golden_sha, "ref": self.head_branch},
                "draft": False,
            },
            "sender": {"login": "mendbot-eval"},
        }


def load_cases() -> tuple[str, list[Case]]:
    """Return ``(dataset_name, cases)`` from the manifest."""
    data = yaml.safe_load(_MANIFEST.read_text(encoding="utf-8"))
    dataset = data["dataset"]
    cases = [
        Case(
            id=c["id"],
            description=c.get("description", ""),
            repo=c["repo"],
            pr_number=int(c["pr_number"]),
            head_branch=c["head_branch"],
            golden_sha=c["golden_sha"],
            installation_id=int(c["installation_id"]),
            expected=c.get("expected", {}),
        )
        for c in data["cases"]
    ]
    return dataset, cases
