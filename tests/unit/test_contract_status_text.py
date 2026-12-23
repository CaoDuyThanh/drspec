"""The agent prompts say what the CLI does: a saved contract is NEEDS_REVIEW with its score, VERIFIED only after a passing `verify run`;
and every supported-language list names Rust. Text tests on the installed files (no init, no network)."""

from __future__ import annotations

import re
from pathlib import Path

import drspec

AGENTS = Path(drspec.__file__).parent / "agents"


def test_judge_does_not_say_a_confidence_score_gives_verified():
    text = (AGENTS / "judge.md").read_text()
    for line in text.splitlines():
        # no line may tie a score or a threshold to VERIFIED (the table row, the template, the example that were wrong)
        assert not ("VERIFIED" in line and re.search(r"\d+-\d+|>=\s*\d+|\d+\s*>=|threshold", line)), line
    assert "Result Status" not in text
    assert "always stores the contract as NEEDS_REVIEW" in text
    assert "passing `drspec verify run`" in text


def test_judge_status_template_says_needs_review_first():
    text = (AGENTS / "judge.md").read_text()
    assert "Contract saved as NEEDS_REVIEW" in text
    assert "Contract saved as VERIFIED" not in text


def test_every_supported_language_list_names_rust():
    for name in ("helpers/cli.md", "librarian.md"):
        text = (AGENTS / name).read_text()
        for line in text.splitlines():
            if "Supported languages" in line:
                assert line.rstrip().endswith("C++, Rust"), f"{name}: {line}"
