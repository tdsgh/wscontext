import json

from support import capture_on, hook, transcript  # noqa: F401  (fixtures)

from wscontext.capture import brief
from wscontext.capture.dispatch import NOTICE_FOR_AGENT as FOR_AGENT, REPEAT_NOTICE
from wscontext.config import Config
from wscontext.store import notices


def test_notice_comes_out_as_system_message_once(hook, monkeypatch):
    monkeypatch.setattr(brief, "build", lambda *a: "THE BRIEF")
    notices.post(hook.store, Config(), "push-failed", "push failed")
    notices.post(hook.store, Config(), "another-kind", "something happened")
    first = hook("SessionStart", "session_start")
    assert json.loads(first["output"]) == {
        "systemMessage": "something happened\npush failed",
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": (
            f"THE BRIEF\n\nsomething happened {REPEAT_NOTICE}\n\npush failed {FOR_AGENT}")}}
    assert "ctx sync" not in REPEAT_NOTICE  # only a failed push asks for ctx sync
    second = hook("SessionStart", "session_start")
    assert second["output"] == json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart", "additionalContext": "THE BRIEF"}})


def test_without_notice_output_is_unchanged(hook, monkeypatch):
    monkeypatch.setattr(brief, "build", lambda *a: "THE BRIEF")
    assert hook("SessionStart", "session_start")["output"] == json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart", "additionalContext": "THE BRIEF"}})
    monkeypatch.setattr(brief, "build", lambda *a: None)
    assert "output" not in hook("SessionStart", "session_start")


def test_notice_on_resume_without_a_brief(hook, monkeypatch):
    monkeypatch.setattr(brief, "build", lambda *a: "THE BRIEF")
    notices.post(hook.store, Config(), "push-failed", "push failed")
    entry = hook("SessionStart", "session_start_resume")
    assert entry["ok"] and json.loads(entry["output"]) == {
        "systemMessage": "push failed",
        "hookSpecificOutput": {"hookEventName": "SessionStart",
                               "additionalContext": f"push failed {FOR_AGENT}"}}


def test_notice_comes_out_at_the_next_prompt_once(hook):
    hook("SessionStart", "session_start")
    notices.post(hook.store, Config(), "push-failed", "push failed")
    first = hook("UserPromptSubmit", "user_prompt_submit")
    assert json.loads(first["output"]) == {
        "systemMessage": "push failed",
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                               "additionalContext": f"push failed {FOR_AGENT}"}}
    assert "repeating this notice to the operator word for word" in FOR_AGENT
    assert "run `ctx sync` in a terminal outside Claude Code" in FOR_AGENT
    assert "output" not in hook("UserPromptSubmit", "user_prompt_submit")


def test_first_prompt_with_a_prompt_brief_and_a_notice_carries_both(hook, monkeypatch):
    hook("SessionStart", "session_start")
    monkeypatch.setattr(brief, "build_prompt", lambda *a: ("PROMPT BRIEF", ["s-1"]))
    notices.post(hook.store, Config(), "push-failed", "push failed")
    out = json.loads(hook("UserPromptSubmit", "user_prompt_submit")["output"])
    assert out["systemMessage"] == "push failed"
    assert out["hookSpecificOutput"]["additionalContext"] == (
        f"PROMPT BRIEF\n\npush failed {FOR_AGENT}")


def test_a_notice_of_the_removed_distiller_is_not_shown(hook, monkeypatch):
    monkeypatch.setattr(brief, "build", lambda *a: None)
    notices.post(hook.store, Config(), "distill-spend", "distillation spent $5.00")
    notices.post(hook.store, Config(), "distill-failed", "distillation failed")
    entry = hook("SessionStart", "session_start")
    assert entry["ok"] and "output" not in entry
    assert "output" not in hook("UserPromptSubmit", "user_prompt_submit")
