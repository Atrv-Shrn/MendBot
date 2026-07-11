"""Typed Fix / verdict primitives shared across the run."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

# The verdict is recorded *in the review comment*, never submitted as a formal
# GitHub review (Approve / Request changes) — that would gate merges, which is a
# bigger social contract than a comment. See SPEC "API / interface contract".
Verdict = Literal["approve", "comment", "changes"]


class Edit(BaseModel):
    """A single localized line-range replacement staged for the fix commit.

    Line numbers are 1-indexed against the file's content at the PR head sha
    (i.e. the lines the model sees in the diff), not against any prior edit.
    """

    start_line: int
    end_line: int
    new_text: str

    @property
    def span(self) -> int:
        return self.end_line - self.start_line + 1