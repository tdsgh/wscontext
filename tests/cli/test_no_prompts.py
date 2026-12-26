"""A session with no prompts is in no list, search or count, on every surface alike.

Each case goes through the real hooks, workers and commands. `Case.agrees` then checks `ctx find`,
`ctx sessions`, the first-prompt brief, the counts of `ctx stats` and, for the same transcript in a
clone that never captured it, the offer of `ctx import`.
"""

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "index"))
from conftest import run_git
from cli_support import isolated_git  # noqa: F401  (fixture)
from index_support import add_session
from test_prompt_hits import PROMPT, TOPICS

from wscontext.adapters import claude_home
from wscontext.capture import dispatch, importer, worker
from wscontext.capture.brief import build_prompt
from wscontext.capture.state import turn_state_path
from wscontext.cli.main import main
from wscontext.config import Config, SyncConfig
from wscontext.history import sync
from wscontext.history.branch import HISTORY_REF, commit_paths, ls_blobs, read_tip
from wscontext.index.build import refresh
from wscontext.store.paths import StorePaths
from wscontext.store.records import read_session

SID = "sess-case"
CLEAR = ("<command-name>/clear</command-name>\n            <command-message>clear</command-message>\n"
         "            <command-args></command-args>")
CLEAR_OUTPUT = "<local-command-stdout></local-command-stdout>"
ASKED, ANSWER = TOPICS["keys"]
OTHERS = [sid for sid in TOPICS if not sid.startswith("keys")]


class Case:
    def __init__(self, repo: Path, capsys):
        self.repo, self.capsys = repo, capsys
        self.store = StorePaths.resolve(repo)
        self.path = claude_home.projects_dir() / "-proj" / f"{SID}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.path.write_text("")
        for sid in OTHERS:  # past work around it, so that the brief has something to weigh
            add_session(self.store, sid, [(*TOPICS[sid], "")])

    def line(self, kind: str, **fields) -> None:
        with self.path.open("a") as f:
            f.write(json.dumps({"type": kind, "sessionId": SID, "cwd": str(self.repo), "version": "2.1.0",
                                "gitBranch": "main", "timestamp": "2026-03-01T10:00:00Z", **fields}) + "\n")

    def hook(self, event: str, **fields) -> None:
        entry = dispatch.run(event, json.dumps({"session_id": SID, "cwd": str(self.repo),
                                                "transcript_path": str(self.path), **fields}))
        assert entry["ok"], entry

    def open(self, source: str = "startup") -> None:
        self.hook("SessionStart", source=source)
        self.line("system", subtype="informational", content="ready")

    def clear(self) -> None:
        for text in (CLEAR, CLEAR_OUTPUT):
            self.line("user", message={"role": "user", "content": text})

    def ask(self) -> None:
        self.hook("UserPromptSubmit", prompt=ASKED)
        self.line("user", message={"role": "user", "content": ASKED})
        self.line("assistant", message={"id": "m1", "role": "assistant",
                                        "content": [{"type": "text", "text": ANSWER}]})
        self.hook("Stop")

    def close(self) -> None:
        self.hook("SessionEnd")

    def as_written_by_0_7_0(self) -> None:
        """The record as 0.7.0 leaves it, with an index that is built again after the update."""
        path = self.store.records / "sessions" / f"{SID}.json"
        record = json.loads(path.read_text())
        del record["prompts"]
        path.write_text(json.dumps(record))
        shutil.rmtree(self.store.index)

    def ctx(self, *argv: str) -> dict:
        self.capsys.readouterr()
        assert main([*argv, "--json"]) == 0
        return json.loads(self.capsys.readouterr().out)

    def agrees(self, listed: bool, imported: int = 0) -> None:
        find = [r["id"] for r in self.ctx("find", "signing keys staging cluster", "--kind", "session")["results"]]
        assert (SID in find) is listed
        assert SID not in [r["id"] for r in self.ctx("find", "clear")["results"]]
        sessions = self.ctx("sessions", "--full")
        assert (SID in [r["id"] for r in sessions["results"]]) is listed
        count = len(OTHERS) + listed
        assert sessions["total"] == count
        found = build_prompt(self.store, Config(), "sess-next", PROMPT)
        assert (found[1] if found else []) == ([SID] if listed else [])

        data = {k: v for block in self.ctx("dev", "stats", "data")["results"] for k, v in block.items()}
        assert (data["sessions"], data["index"]["sessions"], data["index"]["lag"]) == (count, count, 0)
        assert data["imported_sessions"] == imported
        assert sum(w["sessions"] for w in data["growth"]["sessions"]) == count
        turns, queries = self.ctx("dev", "stats", "turns")["results"], self.ctx("dev", "stats", "queries")["results"][0]
        assert turns[0]["sessions"] == queries["adoption"]["sessions"] == count - imported
        assert (SID in [r["session_id"] for r in turns[1]["per_session"]]) is (listed and not imported)

        assert self.ctx("show", SID)["results"][0]["id"].startswith(SID)  # its ID still opens it
        self.offer_agrees(listed)

    def offer_agrees(self, listed: bool) -> None:
        """The same transcript where it was never captured: idle first, then in use."""
        shutil.rmtree(self.store.local)
        if read_tip(self.store):
            run_git(self.repo, "update-ref", "-d", HISTORY_REF)
        for age, offered, in_use in ((86400, [SID] * listed, 0), (0, [], int(listed))):
            stamp = time.time() - age
            os.utime(self.path, (stamp, stamp))
            offer = importer.find(self.store, Config())
            assert [s.transcript.session_id for s in offer.sessions] == offered
            assert (offer.in_use, offer.unreadable) == (in_use, [])


@pytest.fixture
def case(git_repo, monkeypatch, capsys, isolated_git):  # noqa: F811
    monkeypatch.chdir(git_repo)
    run_git(git_repo, "config", "wscontext.capture", "on")
    (git_repo / ".wscontext").mkdir()
    (git_repo / ".wscontext" / "config.toml").write_text("")
    started: list[list[str]] = []
    monkeypatch.setattr(worker, "spawn_worker", lambda args, cwd, module="":
                        None if module else started.append(args))
    made = Case(git_repo, capsys)
    real = made.hook

    def hook(event: str, **fields) -> None:
        real(event, **fields)
        while started:  # what the detached worker does, right after the hook
            args = started.pop(0)
            if args[0] != "sweep":
                worker.run(*args)

    made.hook = hook
    return made


def test_opened_and_closed(case):
    case.open()
    case.close()
    assert read_session(case.store, SID).prompts == 0
    case.agrees(False)


def test_opened_and_closed_without_a_transcript(case):
    case.path.unlink()
    case.hook("SessionStart", source="startup")
    case.close()
    case.line("system", subtype="informational")  # only for the import offer
    assert read_session(case.store, SID).prompts == 0
    case.agrees(False)


def test_a_0_7_0_record_of_a_session_that_never_had_a_transcript(case):
    case.path.unlink()
    case.hook("SessionStart", source="startup")
    case.close()
    case.line("system", subtype="informational")
    case.as_written_by_0_7_0()
    case.agrees(False)


def test_only_clear(case):
    case.open("clear")
    case.clear()
    case.close()
    record = read_session(case.store, SID)
    assert record.prompts == 0 and len(record.turns) == 2
    case.agrees(False)


def test_clear_and_then_a_prompt(case):
    case.open("clear")
    case.clear()
    case.ask()
    case.close()
    record = read_session(case.store, SID)
    assert record.prompts == 1 and len(record.turns) == 3
    case.agrees(True)


def test_running_without_a_prompt(case):
    case.open("clear")
    case.clear()
    assert turn_state_path(case.store, SID).exists()
    case.agrees(False)


def test_running_with_a_prompt(case):
    case.open()
    case.ask()
    assert read_session(case.store, SID).prompts is None
    case.agrees(True)


def test_running_appears_in_the_lists_and_counts_before_its_first_answer(case):
    case.open()
    case.hook("UserPromptSubmit", prompt=ASKED)
    assert SID in [r["id"] for r in case.ctx("sessions")["results"]]
    assert case.ctx("dev", "stats", "turns")["results"][0]["sessions"] == len(OTHERS) + 1


def test_a_closed_session_that_goes_on_appears_with_its_first_prompt(case):
    case.open()
    case.close()
    case.open("resume")
    assert SID not in [r["id"] for r in case.ctx("sessions")["results"]]
    case.ask()
    case.agrees(True)


def test_a_session_whose_first_prompt_no_hook_saw_is_not_lost(case):
    """Capture was switched on while it ran: the turn state has no turn, the copy has the prompt."""
    case.hook("SessionStart", source="compact")
    case.line("user", message={"role": "user", "content": ASKED})
    case.line("assistant", message={"id": "m1", "role": "assistant",
                                    "content": [{"type": "text", "text": ANSWER}]})
    case.hook("Stop")
    case.close()
    case.agrees(True)


@pytest.mark.parametrize("asked", [True, False])
def test_imported(case, asked):
    case.clear()
    if asked:
        case.line("user", message={"role": "user", "content": ASKED})
        case.line("assistant", message={"id": "m1", "role": "assistant",
                                        "content": [{"type": "text", "text": ANSWER}]})
    os.utime(case.path, (time.time() - 86400,) * 2)
    offer = importer.find(case.store, Config())
    assert importer.run(case.store, Config(), offer, offer.items, []).sessions == [SID] * asked
    if asked:
        assert read_session(case.store, SID).prompts == 1
        case.agrees(True, imported=1)
    else:
        case.offer_agrees(False)


@pytest.mark.parametrize("asked", [True, False])
def test_a_0_7_0_record_without_the_field(case, asked):
    case.open("clear")
    case.clear()
    if asked:
        case.ask()
    case.close()
    case.as_written_by_0_7_0()
    assert read_session(case.store, SID).prompts is None
    case.agrees(asked)


@pytest.mark.parametrize("asked", [True, False])
@pytest.mark.parametrize("old", [True, False])
def test_a_record_whose_raw_copy_was_pruned(case, asked, old):
    case.open("clear")
    case.clear()
    if asked:
        case.ask()
    case.close()
    [raw] = (case.store.raw / "sessions").glob(f"*-{SID}.jsonl")
    raw.unlink()  # as the sweep leaves it: the history ref holds the copy
    if old:
        case.as_written_by_0_7_0()
    else:
        shutil.rmtree(case.store.index)
    case.agrees(asked)


def test_a_session_without_a_prompt_is_left_out_of_pending_and_still_shared(shared_remote, monkeypatch,
                                                                             capsys, spawned_nothing):
    _, a, _ = shared_remote
    monkeypatch.chdir(a)
    (a / ".wscontext").mkdir()
    (a / ".wscontext" / "config.toml").write_text('[sync]\nremote = "origin"\n')
    run_git(a, "config", "wscontext.capture", "on")
    store = StorePaths.resolve(a)
    on = Config(sync=SyncConfig(remote="origin"))
    for sid, turns in (("sess-asked", [(ASKED, ANSWER, "")]), ("sess-empty", [(CLEAR, "", "")])):
        path = add_session(store, sid, turns)
        commit_paths(store, [path, store.records / "sessions" / f"{sid}.json"], sid)
    refresh(store)
    capsys.readouterr()
    assert main(["sessions", "--pending", "--json"]) == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)["results"]] == ["sess-asked"]
    assert main(["dev", "stats", "data", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["sync"]["pending_sessions"] == 1
    assert sync.pending(store, on) == ["sess-asked", "sess-empty"]
    assert sync.push(store, on)
    shared = ls_blobs(store, read_tip(store, sync.tracking_ref("origin")))
    assert {"records/sessions/sess-empty.json", "raw/sessions/2026-02-01-sess-empty.jsonl"} <= set(shared)


@pytest.fixture
def spawned_nothing(monkeypatch):
    monkeypatch.setattr(worker, "spawn_worker", lambda *a, **k: None)
