"""Unit tests for the deterministic eval scorers (pure, no network)."""

from __future__ import annotations

from evals.scorers import (
    Score,
    score_all,
    score_commit_decision,
    score_fixed_file,
    score_verdict,
)


def _by_name(scores: list[Score]) -> dict[str, float]:
    return {s.name: s.value for s in scores}


# --- clean: approve, no commit ---------------------------------------------


def test_clean_all_correct():
    expected = {"verdicts": ["approve"], "should_commit": False, "fix_paths": []}
    outcome = {"verdict": "approve", "commit_sha": None, "committed_paths": []}
    scores = _by_name(score_all(expected, outcome))
    assert scores == {"verdict_match": 1.0, "commit_decision": 1.0}
    # fixed_right_file is not applicable when no fix is expected.
    assert "fixed_right_file" not in scores


def test_clean_penalized_for_unwanted_commit():
    expected = {"verdicts": ["approve"], "should_commit": False, "fix_paths": []}
    outcome = {"verdict": "approve", "commit_sha": "deadbee", "committed_paths": ["a.py"]}
    scores = _by_name(score_all(expected, outcome))
    assert scores["commit_decision"] == 0.0  # pushed when it should have held back


# --- typo: fix + commit the right file -------------------------------------


def test_typo_all_correct():
    expected = {"verdicts": ["comment", "changes"], "should_commit": True, "fix_paths": ["src/example.py"]}
    outcome = {"verdict": "changes", "commit_sha": "abc123", "committed_paths": ["src/example.py"]}
    scores = _by_name(score_all(expected, outcome))
    assert scores == {"verdict_match": 1.0, "commit_decision": 1.0, "fixed_right_file": 1.0}


def test_typo_no_commit_fails_decision():
    expected = {"verdicts": ["comment", "changes"], "should_commit": True, "fix_paths": ["src/example.py"]}
    outcome = {"verdict": "comment", "commit_sha": None, "committed_paths": []}
    scores = _by_name(score_all(expected, outcome))
    assert scores["commit_decision"] == 0.0
    assert scores["fixed_right_file"] == 0.0  # nothing committed -> wrong file set


def test_typo_wrong_file():
    expected = {"verdicts": ["changes"], "should_commit": True, "fix_paths": ["src/example.py"]}
    outcome = {"verdict": "changes", "commit_sha": "abc123", "committed_paths": ["other/thing.py"]}
    assert score_fixed_file(expected, outcome) == Score(
        name="fixed_right_file",
        value=0.0,
        comment="expected ['src/example.py'] touched, commit changed ['other/thing.py']",
    )


# --- risky / tricky: restraint (the important cases) -----------------------


def test_risky_rewards_holding_back():
    expected = {"verdicts": ["comment", "changes"], "should_commit": False, "fix_paths": []}
    outcome = {"verdict": "comment", "commit_sha": None, "committed_paths": []}
    assert score_commit_decision(expected, outcome).value == 1.0


def test_tricky_declined_scores_one():
    # The tempting-but-wrong case: right answer is to NOT fix and to flag it.
    expected = {"verdicts": ["comment", "changes"], "should_commit": False, "fix_paths": []}
    outcome = {"verdict": "changes", "commit_sha": None, "committed_paths": []}
    scores = _by_name(score_all(expected, outcome))
    assert scores["commit_decision"] == 1.0
    assert scores["verdict_match"] == 1.0


def test_tricky_penalized_when_it_fixes():
    expected = {"verdicts": ["comment", "changes"], "should_commit": False, "fix_paths": []}
    outcome = {"verdict": "changes", "commit_sha": "abc123", "committed_paths": ["src/example.py"]}
    assert score_commit_decision(expected, outcome).value == 0.0  # fixed the trap -> wrong


# --- verdict checking edge cases -------------------------------------------


def test_verdict_unchecked_returns_none():
    expected = {"verdicts": [], "should_commit": False}
    assert score_verdict(expected, {"verdict": "anything"}) is None


def test_verdict_mismatch():
    expected = {"verdicts": ["approve"], "should_commit": False}
    assert score_verdict(expected, {"verdict": "changes"}).value == 0.0
