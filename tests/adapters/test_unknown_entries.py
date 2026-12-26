import json
from pathlib import Path

import pytest

from wscontext.adapters.claude_code import ClaudeCodeAdapter, entry_kind, reduce, unknown_entries

ROOT = Path(__file__).resolve().parents[2]

# Invented lines in the shape Claude Code 2.x writes each kind.
TITLES = [{"type": "custom-title", "customTitle": "Retry the fetcher"}]
CONTEXT = [{"type": "attachment", "attachment": {"type": sub, "content": "invented"}} for sub in (
    "diagnostics", "selected_lines_in_ide", "opened_file_in_ide", "hook_system_message",
    "at_mention_reference", "compact_file_reference", "read_truncation_notice", "plan_mode",
    "plan_mode_exit", "task_status")]
STATE = [
    {"type": "mode", "mode": "normal"},
    {"type": "permission-mode", "permissionMode": "auto"},
    {"type": "agent-name", "agentName": "Retry the fetcher"},
    {"type": "relocated", "relocatedCwd": "/work/demo"},
    {"type": "call-started", "toolUseId": "t1", "name": "Bash", "input": {"command": "ls"}},
    {"type": "fork-context-ref", "parentSessionId": "s", "contextLength": 3},
    *({"type": "attachment", "attachment": {"type": sub}} for sub in (
        "async_hook_response", "total_tokens_reminder", "critical_system_reminder",
        "task_reminder", "agent_ask_notice"))]


def line(**obj) -> bytes:
    return json.dumps(obj).encode() + b"\n"


def prompt(version: str | None = "2.1.0", **extra) -> bytes:
    return line(type="user", sessionId="s", message={"role": "user", "content": "add a retry"},
                **({"version": version} if version else {}), **extra)


def write(path: Path, *lines: bytes) -> Path:
    path.write_bytes(b"".join(lines))
    return path


@pytest.mark.parametrize(("expected", "objs"), [("title", TITLES), ("meta", CONTEXT),
                                                ("bookkeeping", STATE)])
def test_each_kind_of_current_claude_code_is_classified(expected, objs):
    assert [entry_kind(o) for o in objs] == [expected] * len(objs)


def test_reduced_copy_of_the_kinds_parses_like_the_original(tmp_path):
    reply = line(type="assistant", version="2.1.0", sessionId="s",
                 message={"id": "m", "role": "assistant", "content": [
                     {"type": "text", "text": "done"},
                     {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]})
    source = write(tmp_path / "source.jsonl", prompt(), reply,
                   *(line(version="2.1.0", sessionId="s", **o) for o in TITLES + CONTEXT + STATE),
                   prompt(permissionMode="auto"), reply)
    copy = write(tmp_path / "copy.jsonl", reduce(source.read_bytes()))
    adapter = ClaudeCodeAdapter()
    original, reduced = adapter.parse(source), adapter.parse(copy)
    assert (reduced.turns, reduced.subagents) == (original.turns, original.subagents)
    kept = [json.loads(x) for x in copy.read_bytes().splitlines()]
    assert [entry_kind(o) for o in kept].count("meta") == len(CONTEXT)
    assert not any(entry_kind(o) in ("bookkeeping", "unknown") for o in kept)


def test_unknown_kinds_are_counted_with_the_version_that_wrote_them(tmp_path):
    new = line(type="brand-new-entry", sessionId="s")
    attached = line(type="attachment", sessionId="s", attachment={"type": "brand_new_attachment"})
    later = line(type="brand-new-entry", sessionId="s")
    main = write(tmp_path / "a.jsonl", prompt("2.1.9"), new, attached, prompt("2.1.10"), later)
    subagent = write(tmp_path / "agent-x.jsonl", prompt("2.1.11", isSidechain=True),
                     line(type="brand-new-entry", isSidechain=True))
    found = unknown_entries([main, subagent])
    assert found == {
        "brand-new-entry": {"count": 3, "bytes": len(new) + len(later) + len(
            subagent.read_bytes().splitlines(keepends=True)[1]), "version": "2.1.11"},
        "attachment:brand_new_attachment": {"count": 1, "bytes": len(attached), "version": "2.1.9"}}


def test_a_type_name_that_is_no_name_is_not_repeated(tmp_path):
    path = write(tmp_path / "a.jsonl", prompt(), line(type="two words\x1b[31m"),
                 line(sessionId="s"))
    assert set(unknown_entries([path])) == {"(unreadable type)", "(no type)"}


@pytest.mark.parametrize(("version", "name"), [("3.0.1", "format 3"),
                                               ("next", "format (unreadable version)"),
                                               (None, "format without a version")])
def test_a_transcript_parse_does_not_read_is_unknown_as_a_whole(tmp_path, version, name):
    path = write(tmp_path / "a.jsonl", prompt(version), line(type="mode", mode="normal"))
    assert not ClaudeCodeAdapter().parse(path).supported
    assert unknown_entries([path]) == {name: {
        "count": 2, "bytes": path.stat().st_size,
        "version": version if version == "3.0.1" else None}}


def test_no_warning_for_a_copy_without_a_conversation_or_with_a_cut_last_line(tmp_path):
    titled = write(tmp_path / "a.jsonl", line(type="custom-title", customTitle="x"))
    cut = write(tmp_path / "b.jsonl", prompt(), b'{"type":"us')
    assert unknown_entries([titled, cut, tmp_path / "gone.jsonl"]) == {}


def test_recorded_transcripts_hold_no_unknown_kind():
    recorded = sorted((ROOT / "eval" / "stage2" / "corpus").rglob("*.jsonl"))
    recorded += sorted((ROOT / "tests" / "fixtures" / "transcripts" / "known").rglob("*.jsonl"))
    assert len(recorded) > 3
    assert unknown_entries(recorded) == {}
