"""The stage-7 run: its selection and what it reads from the transcript of the paid session, with no
launcher, no plugin and no `claude`."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import stage7 as s7  # noqa: E402
from stage1 import Fail  # noqa: E402
from stage5 import select  # noqa: E402

PLAN = "/tmp/config/plans/calm-otter.md"
HINT = ("wscontext: files this plan does not name that may need a change too.\n"
        "From past commits and links in the code. A suggestion, not a rule.\n"
        "- billing/report.py: changed together with billing/totals.py in 3 of its 3 commits\n"
        "Full map: ctx map billing/totals.py")


def use(use_id: str, name: str, content: str = "") -> dict:
    given = {"file_path": PLAN, "content": content}
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": use_id, "name": name,
                                                          "input": given}]}}


def hint(use_id: str, text: str = HINT) -> dict:
    return {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": [text],
                                                 "toolUseID": use_id, "hookName": "PostToolUse:Edit"}}


ANSWER = {"type": "assistant", "message": {"content": [{"type": "text", "text": "The plan."}]}}
WRITE, EDIT = use("t1", "Write", s7.FIRST_LINE + "\n"), use("t2", "Edit")


def test_no_claude_skips_the_paid_scenario_only():
    chosen, skipped = select(s7.SCENARIOS, [], True, {})
    assert [s.name for s in s7.SCENARIOS if s.claude] == ["plan_mode"]
    assert [s.name for s in chosen] == [s.name for s in s7.SCENARIOS if not s.claude]
    assert list(skipped) == ["plan_mode"]


def test_list_shows_every_scenario_and_the_cap(capsys):
    assert s7.main(["--list", "--max-budget-usd", "0.4"]) == 0
    out = capsys.readouterr().out
    assert all(s.name in out for s in s7.SCENARIOS) and "at most $0.40" in out


def test_one_hint_after_the_edit_and_before_the_answer_passes():
    assert "calm-otter.md" in s7.plan_run([WRITE, EDIT, hint("t2"), ANSWER])
    # the order of the hint and the tool's result, and a later edit after the hint, do not matter
    assert s7.plan_run([WRITE, EDIT, hint("t2"), use("t3", "Edit"), ANSWER])


@pytest.mark.parametrize("entries, message", [
    ([WRITE, EDIT, ANSWER], "0 hints reached Claude"),
    ([WRITE, EDIT, hint("t2"), hint("t2"), ANSWER], "2 hints reached Claude"),
    ([WRITE, hint("t1"), EDIT, ANSWER], "not the Edit of the plan"),
    ([use("t1", "Write", "change billing/totals.py"), EDIT, hint("t2"), ANSWER], "without file names"),
    ([WRITE, EDIT, ANSWER, hint("t2")], "before its final answer"),
    ([WRITE, EDIT, hint("t2", "files this plan does not name\n- other.py: x"), ANSWER], "the hint lacks"),
])
def test_what_the_paid_session_must_show(entries, message):
    with pytest.raises(Fail, match=message):
        s7.plan_run(entries)


def test_without_a_login_the_paid_scenario_installs_nothing(tmp_path, monkeypatch):
    box = s7.Box(tmp_path, None, None, 0.5, {}, claude_bin="claude")
    monkeypatch.setattr(s7, "local_marketplace", lambda *a: pytest.fail("it went on without a login"))
    with pytest.raises(Fail, match="CLAUDE_CODE_OAUTH_TOKEN"):
        s7.plan_mode(box)


def test_installed_is_for_the_paid_scenario_only(capsys):
    with pytest.raises(SystemExit):
        s7.main(["--installed"])
    assert "--only plan_mode" in capsys.readouterr().err


def test_installed_spends_nothing_when_another_version_is_installed(tmp_path):
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin" / "plugin.json").write_text('{"version": "0.0.1"}')
    box = s7.ThisMachine(tmp_path, s7.Plugin(tmp_path, tmp_path, {}), None, 0.5, {}, claude_bin="claude")
    with pytest.raises(Fail, match="the installed plugin is 0.0.1"):
        s7.plan_mode(box)
