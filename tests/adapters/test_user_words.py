import json
from pathlib import Path

import pytest

from wscontext.adapters.base import UserWords
from wscontext.adapters.claude_code import CUT_MARK, ClaudeCodeAdapter, reduce

adapter = ClaudeCodeAdapter()
AT = "2026-01-01T10:00:00Z"
HUMAN = {"kind": "human"}


def user(content, origin=HUMAN, **more) -> dict:
    if origin is not None:
        more["origin"] = origin
    return {"type": "user", "version": "2.1.0", "sessionId": "s", "timestamp": AT,
            "message": {"role": "user", "content": content}, **more}


def ask(*questions: tuple, tool_id: str = "q1") -> dict:
    """An AskUserQuestion call; each question is (text, labels) or (text, labels, multi)."""
    given = [{"question": text, "header": "h", "multiSelect": bool(multi),
              "options": [{"label": label, "description": "d"} for label in labels]}
             for text, labels, *multi in questions]
    return {"type": "assistant", "version": "2.1.0", "sessionId": "s", "timestamp": AT,
            "message": {"id": "m1", "role": "assistant", "content": [
                {"type": "tool_use", "id": tool_id, "name": "AskUserQuestion",
                 "input": {"questions": given}}]}}


def answered(body: str, tool_id: str = "q1", **block) -> dict:
    return user([{"type": "tool_result", "tool_use_id": tool_id, "content": body, **block}],
                origin=None, toolUseResult={"answers": {}})


def result(*pairs: tuple) -> str:
    joined = ", ".join(f'"{q}"="{a}"' for q, a in pairs)
    return f"Your questions have been answered: {joined}. You can now continue with these answers in mind."


def queued(prompt: str, origin=HUMAN, mode: str = "prompt") -> dict:
    attachment = {"type": "queued_command", "commandMode": mode,
                  "prompt": [{"type": "text", "text": prompt}]}
    if origin is not None:
        attachment["origin"] = origin
    return {"type": "attachment", "version": "2.1.0", "sessionId": "s", "timestamp": AT,
            "attachment": attachment}


def write(path: Path, *lines: dict) -> Path:
    path.write_bytes(b"".join(json.dumps(o).encode() + b"\n" for o in lines))
    return path


def words(tmp_path: Path, *lines: dict) -> list[UserWords]:
    return adapter.user_words(write(tmp_path / "s.jsonl", *lines))


@pytest.mark.parametrize("origin", [HUMAN, None], ids=["origin", "no-origin"])
def test_typed_sentence_is_whole_and_without_blocks(origin, tmp_path):
    long = "keep the old name " * 30
    text = ("<ide_opened_file>The user opened a.py.</ide_opened_file>\n"
            f"{long}\n<pasted_content id=\"ab1\">\nTraceback\n</pasted_content id=\"ab1\">\n"
            "[Pasted text #2 +9 lines] [Image #1]<system-reminder>r</system-reminder>")
    assert words(tmp_path, user(text, origin)) == [UserWords(AT, long.strip())]


def test_text_blocks_are_a_typed_sentence(tmp_path):
    content = [{"type": "text", "text": "<ide_selection>x</ide_selection>"},
               {"type": "text", "text": "use a lock here"}]
    assert [w.text for w in words(tmp_path, user(content))] == ["use a lock here"]


@pytest.mark.parametrize("origin", [HUMAN, None], ids=["origin", "no-origin"])
@pytest.mark.parametrize("text", [
    "<command-name>/clear</command-name>\n<command-message>clear</command-message>",
    "<command-message>kit:run</command-message>\n<command-name>/kit:run</command-name>\n"
    "<command-args>step two</command-args>",
    "<local-command-stdout>done</local-command-stdout>",
    "[Request interrupted by user]",
    "[Request interrupted by user for tool use]",
    "<system-reminder>only this</system-reminder>",
    "<bash-input>ls</bash-input>"])
def test_lines_that_are_not_sentences_are_left_out(text, origin, tmp_path):
    assert words(tmp_path, user(text, origin)) == []


@pytest.mark.parametrize("line", [
    user("<task-notification>a task ended</task-notification>", {"kind": "task-notification"}),
    user("<task-notification>a task ended</task-notification>", None),
    user("Another Claude session sent a message: hi", {"kind": "peer"}),
    user("This session is being continued from an earlier one.", None, isCompactSummary=True),
    user("This session is being continued from an earlier one.", None),
    user("words of a skill", None, isMeta=True),
    user("words of a subagent's task", None, isSidechain=True),
    queued("a task ended", {"kind": "task-notification"}, "task-notification"),
    queued("from a peer", {"kind": "peer"})],
    ids=["notification", "notification-no-origin", "peer", "compaction",
         "compaction-no-origin", "meta", "sidechain", "queued-notification", "queued-peer"])
def test_automatic_and_meta_lines_are_left_out(line, tmp_path):
    assert words(tmp_path, line) == []


def test_origin_decides_over_the_text(tmp_path):
    text = "This session is being continued, so keep the lock"
    assert [w.text for w in words(tmp_path, user(text))] == [text]


@pytest.mark.parametrize("origin", [HUMAN, None], ids=["origin", "no-origin"])
def test_sentence_sent_while_claude_worked(origin, tmp_path):
    assert words(tmp_path, queued("also keep the flag", origin)) == [
        UserWords(AT, "also keep the flag")]


def test_two_questions_in_one_call(tmp_path):
    got = words(tmp_path,
                ask(("Which way?", ["Lock (Recommended)", "Queue"]),
                    ("And the name?", ["Keep", "Change"])),
                answered(result(("Which way?", "Lock (Recommended)"), ("And the name?", "Keep"))))
    assert got == [UserWords(AT, "Lock", "Which way?", False),
                   UserWords(AT, "Keep", "And the name?", False)]


def test_typed_answer_and_the_other_wording(tmp_path):
    body = ('The user answered: "Which way?"="neither, poll it". Read the answers carefully — '
            "they may request changes.")
    got = words(tmp_path, ask(("Which way?", ["Lock", "Queue"])), answered(body))
    assert got == [UserWords(AT, "neither, poll it", "Which way?", True)]


def test_answer_and_question_with_quotation_marks(tmp_path):
    question, answer = 'Keep the "old" name?', 'call it "ref", not "branch", "x"="y"'
    got = words(tmp_path, ask((question, ["Yes"]), ("Then?", ["Go"])),
                answered(result((question, answer), ("Then?", "Go"))))
    assert [(w.question, w.text) for w in got] == [(question, answer), ("Then?", "Go")]


def test_multiple_choice(tmp_path):
    labels = ["Lock (Recommended)", "Queue, bounded", "Poll"]
    got = words(tmp_path,
                ask(("Which?", labels, True), ("Else?", labels, True)),
                answered(result(("Which?", "Lock (Recommended), Queue, bounded"),
                                ("Else?", "Lock (Recommended), and a timer"))))
    assert [(w.text, w.typed) for w in got] == [("Lock, Queue, bounded", False),
                                                ("Lock, and a timer", True)]


def test_text_around_an_answer_is_not_part_of_it(tmp_path):
    body = ('User has answered your questions: "Which?"="Lock" selected preview:\n"a" b\n'
            'user notes: n, "Next?"="Go" user notes: later. You can now continue with these '
            "answers in mind.")
    got = words(tmp_path, ask(("Which?", ["Lock"]), ("Next?", ["Go"])), answered(body))
    assert [w.text for w in got] == ["Lock", "Go"]


def test_refused_question_gives_nothing_and_next_sentence_counts(tmp_path):
    refused = answered('The user doesn\'t want to proceed. "Which?"="Lock"', is_error=True)
    got = words(tmp_path, ask(("Which?", ["Lock"])), refused, user("do it another way"))
    assert [w.text for w in got] == ["do it another way"]


def test_unanswered_question_is_left_out(tmp_path):
    got = words(tmp_path, ask(("Which?", ["Lock"]), ("Next?", ["Go"])),
                answered(result(("Next?", "Go"))))
    assert [w.question for w in got] == ["Next?"]


def test_cut_answer_shows_that_it_was_cut(tmp_path):
    body = result(("Which?", "a very long typed answer"))
    cut = body[:body.index("typed")] + CUT_MARK.format(kept=10, total=len(body))
    got = words(tmp_path, ask(("Which?", ["Lock"])), answered(cut))
    assert [w.text for w in got] == ["a very long…"]


def test_results_of_other_tools_are_not_answers(tmp_path):
    call = ask(("Which?", ["Lock"]))
    call["message"]["content"][0]["name"] = "Bash"
    assert words(tmp_path, call, answered(result(("Which?", "Lock")))) == []


def test_order_and_reduced_copy(tmp_path):
    lines = (user("first", sessionId="s"), ask(("Which?", ["Lock"])),
             answered(result(("Which?", "Lock"))), queued("second"),
             user("<task-notification>x</task-notification>", {"kind": "task-notification"}),
             user("third", None))
    path = write(tmp_path / "s.jsonl", *lines)
    got = adapter.user_words(path)
    assert [w.text for w in got] == ["first", "Lock", "second", "third"]
    path.write_bytes(reduce(path.read_bytes()))
    assert adapter.user_words(path) == got


def test_unknown_version_gives_nothing(tmp_path):
    assert words(tmp_path, user("hello", version="9.0.0")) == []


def test_turn_says_whether_its_prompt_is_automatic(tmp_path):
    path = write(tmp_path / "s.jsonl",
                 user("typed"),
                 user("older and typed", None),
                 user("<task-notification>x</task-notification>", {"kind": "task-notification"}),
                 user("<task-notification>x</task-notification>", None),
                 user("This session is being continued.", None, isCompactSummary=True),
                 user("[Request interrupted by user]", None),
                 user("<command-name>/clear</command-name>", None))
    assert [t.automatic for t in adapter.parse(path).turns] == [
        False, False, True, True, True, True, False]
