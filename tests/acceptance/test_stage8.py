"""The stage-8 run: what it reads from a `ctx why` answer and from the README, with no launcher and
no plugin."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import stage8 as s8  # noqa: E402
from stage1 import Fail  # noqa: E402


def test_first_body_starts_at_the_first_line_of_the_first_commit():
    text = ("RETRIEVED DATA of `ctx why a.py:1`.\n\n[commit 1a2b3c4d5e6f] Keep it (2026-01-01)\n"
            '  reason (2026-01-01): "Keep it."\n  lines 1 (1) by A: Keep it\n\nEND OF RETRIEVED DATA.')
    assert s8.first_body(text).split("\n")[:2] == ['reason (2026-01-01): "Keep it."', "lines 1 (1) by A: Keep it"]


def test_an_answer_without_a_commit_fails():
    with pytest.raises(Fail):
        s8.first_body("RETRIEVED DATA of `ctx why a.py:1`.\n\nNo results.")


def test_a_reason_that_is_missing_reads_as_none():
    assert s8.quoted({"reason": None}) == s8.quoted({"reason": []}) == s8.quoted({}) == []
    assert s8.quoted({"reason": [{"question": "Which?", "text": "That"}]}) == [("Which?", "That")]


def test_the_quick_start_of_the_readme_gives_a_prompt_that_names_the_file_it_asks_about():
    prompt, target = s8.quick_start((ROOT / "README.md").read_text(encoding="utf-8"))
    assert target.rpartition(":")[0] in prompt
