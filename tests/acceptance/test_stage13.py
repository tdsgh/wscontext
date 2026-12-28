"""The stage-13 run: its selection, which hooks it runs for a written plan and how it compares two
`ctx find` answers, with no launcher and no plugin."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import stage13 as s13  # noqa: E402


def test_list_shows_every_scenario_and_none_is_paid(capsys):
    assert s13.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert all(s.name in out for s in s13.SCENARIOS)
    assert not any(s.claude for s in s13.SCENARIOS)


def test_only_the_scenario_with_a_commit_notice_runs_alone():
    assert s13.ALONE == {"plan_and_notice"} <= {s.name for s in s13.SCENARIOS}


def test_an_unknown_scenario_is_refused(capsys):
    with pytest.raises(SystemExit):
        s13.main(["--only", "nothing"])
    assert "unknown scenario" in capsys.readouterr().err


def test_the_hooks_of_a_written_plan_are_the_ones_that_claude_code_runs(tmp_path):
    entry = lambda matcher, *hooks: {"matcher": matcher, "hooks": list(hooks)}
    hooks = {"PostToolUse": [
        entry("*", {"command": "count"}),
        entry("Write|Edit", {"command": "hint write", "if": "Write(//**/*.md)"},
              {"command": "hint edit", "if": "Edit(//**/*.md)"}),
        entry("Bash", {"command": "shell only"})]}
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}))
    assert s13.hook_commands(tmp_path, "PostToolUse", "Write") == ["count", "hint write"]
    # an absence in this code: nothing but the tool counter runs after a plan is written
    assert [c.rsplit("hook ", 1)[1] for c in s13.hook_commands(ROOT, "PostToolUse", "Write")] == ["PostToolUse"]
    assert len(s13.hook_commands(ROOT, "UserPromptSubmit")) == 1


def test_only_by_meaning_is_left_out_of_the_comparison_and_the_order_counts():
    old = {"flags": [], "results": [{"id": "a", "rank": 1, "by_meaning": False},
                                    {"id": "b", "rank": 2, "by_meaning": False}]}
    new = {"flags": [], "results": [{"id": "a", "rank": 1}, {"id": "b", "rank": 2}]}
    assert s13.without_by_meaning(old) == new
    assert s13.without_by_meaning(old) != {**new, "results": new["results"][::-1]}
    assert s13.without_by_meaning(old) != {**new, "flags": ["index-busy"]}


def test_the_search_check_gives_all_its_questions():
    assert len(set(s13.questions())) == 35
