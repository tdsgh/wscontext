"""The reason of a commit: which of the user's words are chosen, and the rows that keep them."""

import json
import sqlite3
from pathlib import Path

import pytest

from conftest import run_git
from index_support import add_vectors, store  # noqa: F401
from wscontext.adapters.base import UserWords
from wscontext.config import Config
from wscontext.history import branch as history
from wscontext.index import build, reasons
from wscontext.index.build import index_session, purge_removed, rebuild, refresh
from wscontext.index.db import connect, db_path
from wscontext.index.reasons import Commit, choose, commit_terms, reasons_for
from wscontext.store.records import (CheckpointRecord, SessionRecord, write_checkpoint,
                                     write_session)

UPLOAD = Commit("a" * 40, "2026-02-01T10:00:00+00:00",
                "Uploader: retry with backoff\n\nA failed upload waits longer before each attempt.\n\n"
                "AI-Session: zebra-quartz", ("src/uploader.py", "tests/test_uploader.py"))


def typed(text: str) -> tuple[str, UserWords]:
    return "s1", UserWords("2026-02-01T09:00:00Z", text)


def picked(question: str, answer: str) -> tuple[str, UserWords]:
    return "s1", UserWords("2026-02-01T09:00:00Z", answer, question, typed=False)


def texts(quotes) -> list[tuple[str | None, str]]:
    return [(q.question, q.text) for q in quotes]


# the rule

def test_the_words_that_match_the_commit_are_chosen_not_the_newest():
    words = [typed("A failed upload must retry with a longer backoff each time."),
             picked("How long may a failed upload wait before the uploader retries?", "One minute"),
             typed("Next we look at the colours of the settings page.")]
    assert texts(choose(words, UPLOAD)) == [
        (None, "A failed upload must retry with a longer backoff each time."),
        ("How long may a failed upload wait before the uploader retries?", "One minute")]


def test_words_about_something_else_give_no_reason():
    assert choose([typed("The colours of the settings page are too bright for me."),
                   picked("Which font should the page use?", "Serif")], UPLOAD) == []
    assert choose([], UPLOAD) == []


@pytest.mark.parametrize("text", [
    "continue", "commit it", "yes, go ahead", "start WP3", "ok, looks good. Commit and push it",
    "Start the uploader retry", "done, uploader retried"])
def test_a_reply_that_only_says_to_go_on_is_no_reason(text):
    assert choose([typed(text)], UPLOAD) == []


@pytest.mark.parametrize("question, answer", [
    ("Commit the uploader retry with backoff (2 files)?", "Commit"),
    ("The uploader retry with backoff is ready. Commit these files?", "After the tests"),
    ("Accept the uploader's retry and backoff as built?", "Accept all"),
    ("Next is the uploader with retry and backoff. Start it?", "Start WP4"),
    ("May I run the uploader retry against the test server?", "Yes, run it"),
    ("How should the uploader retry and backoff step go on?", "Continue as drafted")])
def test_an_answer_that_only_approves_a_step_is_no_reason(question, answer):
    assert choose([picked(question, answer)], UPLOAD) == []


def test_an_answer_that_decides_something_is_a_reason():
    asked = "Should the uploader retry a failed upload?"
    assert texts(choose([picked(asked, "Yes, with a growing backoff")], UPLOAD)) == [
        (asked, "Yes, with a growing backoff")]


def test_a_typed_answer_counts_by_its_own_words():
    asked = "Should the uploader retry a failed upload with backoff?"
    unclear = ("s1", UserWords("2026-02-01T09:00:00Z", "I do not understand what you are asking me",
                               asked))
    assert choose([unclear], UPLOAD) == []
    clear = ("s1", UserWords("2026-02-01T09:00:00Z", "The upload must retry, but with a longer backoff",
                             asked))
    assert texts(choose([clear], UPLOAD)) == [(asked, clear[1].text)]


def test_a_long_question_that_shares_only_common_words_loses():
    common = ("src", "tests", "module", "report", "table", "window")
    earlier = [commit_terms(Commit(str(n), "", " ".join(common))) for n in range(60)]
    commit = Commit(UPLOAD.sha, UPLOAD.date, UPLOAD.message + "\n" + " ".join(common), UPLOAD.paths)
    filler = " ".join(f"{word} colour margin button layout" for word in common)
    long = picked(f"In the {filler}, which one?", "The second")
    assert choose([long], commit, earlier) == []
    short = typed("The upload should retry with a longer backoff.")
    assert texts(choose([short, long], commit, earlier)) == [(None, short[1].text)]


def test_a_cut_shows_and_a_quote_is_never_reworded():
    filler = " ".join(f"filler{chr(97 + n % 26)}" for n in range(80))
    text = f"I looked at the page with the colours first. The uploader must retry a failed upload {filler}."
    [quote] = choose([typed(text)], UPLOAD)
    assert quote.text.startswith("… The uploader must retry") and quote.text.endswith(" …")
    assert quote.text.strip("… ") in text and len(quote.text.split()) <= 47
    asked = f"{filler}: how long should the uploader's backoff grow after a failed upload?"
    [quote] = choose([picked(asked, "Up to one minute")], UPLOAD)
    assert quote.text == "Up to one minute" and quote.question.startswith("… ")
    assert asked.endswith(quote.question.strip("… "))
    assert len(f"{quote.question} {quote.text}".split()) <= 46


def test_there_are_at_most_two_quotes_with_about_sixty_words():
    more = " ".join(f"filler{chr(97 + n)}" for n in range(26))
    words = [typed(f"{n} The uploader must retry a failed upload with a longer backoff {more}.")
             for n in ("First.", "Second.", "Third.")]
    quotes = choose(words, UPLOAD)
    assert len(quotes) == 2 and quotes[0].text != quotes[1].text
    assert sum(len(q.text.split()) for q in quotes) <= 64


def test_trailers_and_the_output_of_a_program_do_not_count():
    assert choose([typed("zebra quartz is the name that we have here")], UPLOAD) == []
    assert choose([typed("FAIL: uploader [retry]: $backoff = 3 | upload: failed => attempt")],
                  UPLOAD) == []


# the rows

def said(store, sid: str, *entries, imported: bool = False) -> Path:
    """A session with prompts (time, text) and answers (time, question, picked answer)."""
    lines = []
    for n, (at, *what) in enumerate(entries):
        ts = f"2026-02-01T{at}Z"
        if len(what) == 1:
            lines.append({"type": "user", "version": "2.1.314", "timestamp": ts,
                          "origin": {"kind": "human"}, "message": {"role": "user", "content": what[0]}})
            continue
        question, answer = what
        asked = {"questions": [{"question": question, "options": [{"label": answer}]}]}
        lines += [{"type": "assistant", "version": "2.1.314", "timestamp": ts, "message": {
                      "id": f"m{n}", "role": "assistant", "content": [
                          {"type": "tool_use", "id": f"q{n}", "name": "AskUserQuestion", "input": asked}]}},
                  {"type": "user", "version": "2.1.314", "timestamp": ts, "message": {
                      "role": "user", "content": [{"type": "tool_result", "tool_use_id": f"q{n}",
                                                   "content": f'Answers: "{question}"="{answer}"'}]}}]
    path = store.raw / "sessions" / f"2026-02-01-{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    write_session(store, SessionRecord(
        session_id=sid, author="ann", started_at="2026-02-01T08:00:00Z",
        ended_at="2026-02-01T20:00:00Z",
        imported_at="2026-02-02T08:00:00Z" if imported else None), Config())
    return path


def link(store, sha: str, *sessions: str, old: str | None = None) -> str:
    write_checkpoint(store, CheckpointRecord(sha=sha, author="ann", session_ids=list(sessions),
                                             created_at="2026-02-01T12:00:00Z",
                                             rewritten_from=old), Config())
    return sha


def commit(store, at: str, message: str, path: str, *sessions: str) -> str:
    (store.root / path).write_text(message)
    run_git(store.root, "add", "-A")
    run_git(store.root, "commit", "-q", "-m", message, "--date", f"2026-02-01T{at}+00:00")
    return link(store, head(store), *sessions)


def head(store) -> str:
    return run_git(store.root, "rev-parse", "HEAD").strip()


def stored(store, *shas: str) -> dict[str, list[str]]:
    conn = connect(store, readonly=True)
    try:
        return {sha: [q.text for q in quotes] for sha, quotes in reasons_for(conn, shas).items()}
    finally:
        conn.close()


RETRY = "The uploader must retry a failed upload with backoff."
CACHE = "The parser cache should live in memory, not on disk."


def test_each_commit_gets_the_words_said_after_the_previous_one(store):
    said(store, "s1", ("09:00:00", RETRY), ("10:30:00", CACHE), ("11:30:00", RETRY + " Really."))
    one = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    two = commit(store, "11:00:00", "Parser cache in memory", "parser.py", "s1")
    three = commit(store, "11:10:00", "Uploader retry and backoff again", "uploader.py", "s1")
    refresh(store)
    # the third has no words in its window, although older and newer words match it
    assert stored(store, one, two, three, "f" * 40) == {one: [RETRY], two: [CACHE], three: []}
    conn = connect(store, readonly=True)
    [quote] = reasons_for(conn, [one])[one]
    conn.close()
    assert (quote.session_id, quote.date, quote.question) == ("s1", "2026-02-01T09:00:00Z", None)


def test_commits_made_together_share_the_words(store):
    said(store, "s1", ("08:00:00", RETRY + " Early."), ("09:00:00", CACHE), ("09:30:00", RETRY))
    commit(store, "08:30:00", "Something else", "other.py", "s1")
    first = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    second = commit(store, "10:00:50", "Parser cache in memory", "parser.py", "s1")
    third = commit(store, "10:01:40", "Uploader retry and backoff again", "uploader.py", "s1")
    same = commit(store, "10:01:40", "Parser cache in memory again", "parser.py", "s1")
    later = commit(store, "10:02:41", "Parser cache in memory, documented", "parser.py", "s1")
    refresh(store)
    # each commit is within a minute of the one before it, except the last
    assert stored(store, first, second, third, same, later) == {
        first: [RETRY], second: [CACHE], third: [RETRY], same: [CACHE], later: []}


def test_an_amended_commit_keeps_its_reason(store):
    said(store, "s1", ("09:00:00", RETRY), ("10:30:00", "Please rename a helper in it for me."))
    old = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    refresh(store)
    run_git(store.root, "commit", "-q", "--amend", "-m", "Uploader retry and backoff, renamed")
    kept = link(store, head(store), "s1", old=old)
    run_git(store.root, "commit", "-q", "--amend", "--date", "2026-02-01T11:00:00+00:00", "-m",
            "Uploader retry and backoff, with a new date")
    dated = link(store, head(store), "s1", old=kept)
    refresh(store)
    assert stored(store, kept, dated) == {kept: [RETRY], dated: [RETRY]}


def test_a_rebased_commit_keeps_its_reason(store):
    said(store, "s1", ("09:00:00", CACHE), ("10:30:00", RETRY))
    run_git(store.root, "checkout", "-q", "-b", "work")
    first = commit(store, "10:00:00", "Parser cache in memory", "parser.py", "s1")
    second = commit(store, "11:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    run_git(store.root, "checkout", "-q", "main")
    commit(store, "11:30:00", "Something else", "other.py")
    run_git(store.root, "rebase", "-q", "main", "work")
    new_first, new_second = run_git(store.root, "rev-list", "--reverse", "main..work").split()
    link(store, new_first, "s1", old=first)
    link(store, new_second, "s1", old=second)
    refresh(store)
    assert stored(store, new_first, new_second) == {new_first: [CACHE], new_second: [RETRY]}


def test_a_merge_commit_has_a_reason(store):
    said(store, "s1", ("09:00:00", "Merge the uploader branch, and its retry wins over ours."))
    commit(store, "07:00:00", "Base", "uploader.py")
    run_git(store.root, "checkout", "-q", "-b", "side")
    commit(store, "07:10:00", "Side", "uploader.py")
    run_git(store.root, "checkout", "-q", "main")
    commit(store, "07:20:00", "Main", "other.py")
    run_git(store.root, "merge", "-q", "--no-ff", "-m", "Merge the side branch: uploader retry", "side")
    merged = link(store, head(store), "s1")
    refresh(store)
    assert stored(store, merged)[merged] == ["Merge the uploader branch, and its retry wins over ours."]


def test_two_sessions_in_one_commit_each_have_their_own_window(store):
    said(store, "s1", ("09:00:00", CACHE), ("10:30:00", "The uploader needs a retry after a failure."))
    said(store, "s2", ("09:30:00", RETRY), imported=True)
    commit(store, "10:00:00", "Parser cache in memory", "parser.py", "s1")
    both = commit(store, "11:00:00", "Uploader retry and backoff", "uploader.py", "s1", "s2")
    refresh(store)
    # s2 made no commit before: its words from before the other commit count
    assert stored(store, both)[both] == [RETRY, "The uploader needs a retry after a failure."]


def test_only_approvals_and_automatic_messages_give_no_reason(store):
    path = said(store, "s1", ("09:00:00", "Commit the uploader retry with backoff?", "Commit"),
                ("09:10:00", "continue"))
    with path.open("a") as f:
        f.write(json.dumps({"type": "user", "timestamp": "2026-02-01T09:20:00Z",
                            "origin": {"kind": "task-notification"},
                            "message": {"role": "user", "content": RETRY}}) + "\n")
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    refresh(store)
    assert stored(store, sha) == {sha: []}


def test_a_commit_of_a_running_turn_gets_its_reason_when_the_turn_ends(store):
    said(store, "s1", ("08:30:00", "Hello, please read the project's documents first."))
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    refresh(store)
    assert stored(store, sha) == {sha: []}
    said(store, "s1", ("08:30:00", "Hello, please read the project's documents first."),
         ("09:00:00", RETRY))
    assert index_session(store, "s1")["reasons_chosen"] == 1
    assert stored(store, sha) == {sha: [RETRY]}


def test_a_second_refresh_writes_nothing_and_a_rebuild_gives_the_same(store):
    said(store, "s1", ("09:00:00", RETRY), ("10:30:00", CACHE))
    shas = [commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1"),
            commit(store, "11:00:00", "Parser cache in memory", "parser.py", "s1")]
    assert refresh(store)["reasons_chosen"] == 2
    before = stored(store, *shas)
    assert before == {shas[0]: [RETRY], shas[1]: [CACHE]}
    conn = sqlite3.connect(db_path(store))
    # a second run that wrote a row would fail
    conn.executescript("".join(
        f"CREATE TRIGGER no_{event}_{table} BEFORE {event} ON {table} BEGIN "
        "SELECT RAISE(ABORT, 'written'); END;"
        for table in ("reasons", "reason_basis") for event in ("INSERT", "UPDATE", "DELETE")))
    conn.close()
    again = refresh(store)
    assert (again["reasons_chosen"], again["lag"]) == (0, 0)
    rebuild(store)
    assert stored(store, *shas) == before


def test_a_new_version_of_the_rule_makes_the_rows_again(store, monkeypatch):
    said(store, "s1", ("09:00:00", RETRY))
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    refresh(store)
    monkeypatch.setattr(build, "RULE_VERSION", reasons.RULE_VERSION + 1)
    monkeypatch.setattr(reasons, "MIN_SCORE", 100.0)
    assert refresh(store)["reasons_chosen"] == 1
    assert stored(store, sha) == {sha: []}


def test_forgetting_a_session_removes_its_quotes_from_the_file(store):
    said(store, "s1", ("09:00:00", RETRY))
    said(store, "s2", ("09:30:00", "The uploader needs a retry after a zebraquartz failure."))
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1", "s2")
    refresh(store)
    assert len(stored(store, sha)[sha]) == 2 and b"zebraquartz" in db_path(store).read_bytes()
    (store.raw / "sessions" / "2026-02-01-s2.jsonl").unlink()
    (store.records / "sessions" / "s2.json").unlink()
    # the checkpoint still names it, as when another clone wrote it
    assert purge_removed(store, 5)
    assert stored(store, sha) == {sha: [RETRY]}
    assert not any(b"zebraquartz" in p.read_bytes() for p in store.index.glob("history.db*"))


def test_a_removed_checkpoint_takes_its_reason_along(store):
    said(store, "s1", ("09:00:00", RETRY))
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    refresh(store)
    (store.records / "checkpoints" / f"{sha}.json").unlink()
    refresh(store)
    assert stored(store, sha) == {}


def test_a_pruned_transcript_is_read_from_the_history(store, monkeypatch):
    path = said(store, "s1", ("09:00:00", RETRY))
    history.commit_paths(store, [path], "capture")
    refresh(store)
    path.unlink()
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    with monkeypatch.context() as m:
        m.setattr(history, "read_blob", lambda *_: None)
        refresh(store)
        assert stored(store, sha) == {}  # not looked at: tried again
    refresh(store)
    assert stored(store, sha) == {sha: [RETRY]}


def test_an_index_from_before_gets_the_table(store):
    said(store, "s1", ("09:00:00", RETRY))
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    refresh(store)
    conn = sqlite3.connect(db_path(store))
    conn.executescript("DROP TABLE reasons; DROP TABLE reason_basis;")
    conn.commit()
    conn.close()
    assert stored(store, sha) == {}
    refresh(store)
    assert stored(store, sha) == {sha: [RETRY]}


def test_an_index_with_vectors_loses_them_and_keeps_every_other_row(store):
    said(store, "s1", ("09:00:00", RETRY))
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    refresh(store)

    def kept() -> list:
        conn = sqlite3.connect(db_path(store))
        try:
            return [conn.execute(sql).fetchall() for sql in (
                "SELECT rowid, * FROM docs_fts", "SELECT * FROM sessions", "SELECT * FROM commits",
                "SELECT * FROM reasons", "SELECT * FROM reason_basis", "SELECT * FROM sources",
                "SELECT * FROM meta WHERE key != 'embedder' ORDER BY key")]
        finally:
            conn.close()

    def dump() -> list[str]:
        conn = sqlite3.connect(db_path(store))
        try:
            return list(conn.iterdump())
        finally:
            conn.close()

    before = kept()
    add_vectors(store)
    assert any("vectors" in line for line in dump())
    refresh(store)
    assert kept() == before and stored(store, sha) == {sha: [RETRY]}
    once = dump()
    assert not any("vectors" in line or "embedder" in line for line in once)
    refresh(store)
    assert dump() == once


def test_a_failure_leaves_search_as_it_is_and_is_tried_again(store, monkeypatch):
    said(store, "s1", ("09:00:00", RETRY))
    sha = commit(store, "10:00:00", "Uploader retry and backoff", "uploader.py", "s1")
    with monkeypatch.context() as m:
        m.setattr(build, "choose", lambda *_: 1 / 0)
        result = refresh(store)
    assert result["lag"] == 1 and result["sessions_indexed"] == 1
    assert stored(store, sha) == {}
    assert refresh(store)["lag"] == 0
    assert stored(store, sha) == {sha: [RETRY]}
