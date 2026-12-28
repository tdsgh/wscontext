"""Hand-written lines in the shape that Claude Code 2.1 writes for a skill."""

import json

from wscontext.adapters.claude_code import ClaudeCodeAdapter, reduce

TEXT = "Base directory for this skill: /kit/skills/run-build-plan\n\nRuns a plan.\n\n\nARGUMENTS: "


def _user(content, ts, **extra):
    return {"type": "user", "version": "2.1.358", "timestamp": ts,
            "message": {"role": "user", "content": content}, **extra}


def _call(tid, given, ts, **extra):
    return {"type": "assistant", "version": "2.1.358", "timestamp": ts, "message": {
        "role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": "Skill", "input": given}]}, **extra}


def _result(tid, ts, **extra):
    return _user([{"type": "tool_result", "tool_use_id": tid, "content": "Launching skill", **extra}], ts)


def _meta(text, ts, **extra):
    return _user([{"type": "text", "text": text}], ts, isMeta=True, **extra)


def _typed(name, ts, args=None):
    given = f"\n<command-args>{args}</command-args>" if args else ""
    return _user(f"<command-message>{name}</command-message>\n<command-name>/{name}</command-name>{given}", ts)


def _uses(tmp_path, *lines, stored=False):
    data = "".join(json.dumps(line) + "\n" for line in lines).encode()
    path = tmp_path / "s.jsonl"
    path.write_bytes(reduce(data) if stored else data)
    return ClaudeCodeAdapter().skill_uses(path)


def test_skills_used_by_claude_and_typed_in_order(tmp_path):
    lines = [
        _typed("kit:run-build-plan", "T1", "docs/plan.md WP1"), _meta(TEXT + "docs/plan.md WP1", "T1"),
        _call("t1", {"skill": "wscontext:kit-extension", "args": "before-docs start=abc"}, "T2"),
        _result("t1", "T3"), _meta(TEXT + "before-docs", "T3", sourceToolUseID="t1"),
        _call("t2", {"skill": "kit:adopt"}, "T4"), _result("t2", "T5")]
    for stored in (False, True):
        uses = _uses(tmp_path, *lines, stored=stored)
        assert [(u.name, u.args, u.timestamp, u.typed) for u in uses] == [
            ("kit:run-build-plan", "docs/plan.md WP1", "T1", True),
            ("wscontext:kit-extension", "before-docs start=abc", "T2", False), ("kit:adopt", "", "T4", False)]
        assert [u.text for u in uses] == [TEXT + "docs/plan.md WP1", TEXT + "before-docs", ""]


def test_the_text_starts_after_what_the_ide_adds(tmp_path):
    meta = _user([{"type": "text", "text": "<ide_opened_file>a.md</ide_opened_file>"},
                  {"type": "text", "text": TEXT}], "T1", isMeta=True)
    (use,) = _uses(tmp_path, _typed("kit:run-build-plan", "T1"), meta)
    assert (use.args, use.text) == ("", TEXT)


def test_what_is_no_start_of_a_skill(tmp_path):
    assert _uses(tmp_path,
                 _meta("<local-command-caveat>Not sent to you.</local-command-caveat>", "T0"),
                 _typed("exit", "T1"), _user("<local-command-stdout>bye</local-command-stdout>", "T1"),
                 _meta(TEXT, "T2"),  # not after a typed command
                 _call("t1", {"skill": "kit:adopt"}, "T3"), _result("t1", "T4", is_error=True),
                 _call("t2", {"skill": "kit:adopt"}, "T5", isSidechain=True),
                 _call("t3", {"skill": 7}, "T6")) == []


def test_an_unknown_version_gives_nothing(tmp_path):
    line = _call("t1", {"skill": "kit:adopt"}, "T1") | {"version": "9.0.0"}
    assert _uses(tmp_path, line) == []


def test_a_tool_call_names_the_agent_that_it_started(tmp_path):
    call = _call("t1", {}, "T1")
    call["message"]["content"][0]["name"] = "Agent"
    path = tmp_path / "s.jsonl"
    path.write_text(json.dumps(call) + "\n" + json.dumps(_result("t1", "T2") | {
        "toolUseResult": {"agentId": "a1", "status": "completed"}}) + "\n")
    assert [u.agent_id for u in ClaudeCodeAdapter().tool_uses(path)] == ["a1"]
