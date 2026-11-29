import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import branch_blob
from distill_support import (SECRET, TOOL_RESULT, add_document, add_session, config, fake_claude,  # noqa: F401
                             store)

from wscontext.distill import prompt
from wscontext.distill.run import ClaudeMissing, MAX_TURNS, distill, failures_path
from wscontext.distill.sources import find, pending
from wscontext.history.branch import HISTORY_REF
from wscontext.store import notices
from wscontext.store.decisions import (Decision, DecisionEvent, DecisionRun, current, read_event,
                                       read_run, write_event, write_run)


def _session(store, sid="s-1", cfg=None):
    return find(store, cfg or config(), sid)


def _log(store) -> list[dict]:
    path = store.logs / "distill.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _runs(store) -> list[Path]:
    return sorted((store.records / "decisions").glob("*/*.json"))


def _flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def test_call_flags_folder_and_input(store, fake_claude):
    add_session(store, "s-1")
    cfg = config(model="haiku", max_item_usd=0.25)
    distill(store, cfg, _session(store, cfg=cfg))
    [call] = fake_claude.calls()
    argv = call["argv"]
    assert argv[0] == "-p" and _flag(argv, "--output-format") == "json"
    assert json.loads(_flag(argv, "--json-schema")) == prompt.SCHEMA
    assert _flag(argv, "--model") == "haiku"
    assert _flag(argv, "--tools") == ""
    assert _flag(argv, "--disallowedTools") == "mcp__*"
    assert _flag(argv, "--max-turns") == str(MAX_TURNS) == "3"
    assert "--no-session-persistence" in argv
    assert json.loads(_flag(argv, "--settings")) == {"disableAllHooks": True}
    assert _flag(argv, "--max-budget-usd") == "0.25"
    # nothing positional: the prompt goes on stdin
    assert len(argv) == 1 + 2 * 8 + 1
    cwd = Path(call["cwd"]).resolve()
    assert not cwd.is_relative_to(store.root.resolve()) and not cwd.exists()
    stdin = call["stdin"]
    assert SECRET not in stdin and "[REDACTED:github-token]" in stdin
    assert TOOL_RESULT not in stdin
    assert "User: pick a lock for the store" in stdin and "Tool: Edit src/app.py" in stdin
    assert "[exchange 0]" in stdin and "[exchange 1]" in stdin


def test_good_result_writes_a_run_and_commits_it(store, git_repo):
    add_session(store, "s-1")
    run = distill(store, config(), _session(store))
    [path] = _runs(store)
    assert path == store.records / "decisions" / "s-1" / f"{run.run}.json"
    assert read_run(path) == run
    first, second = run.decisions
    assert first.id == f"{run.run}-1" and first.text == "Use a file lock for the store."
    assert (first.why, first.rejected, first.files, first.names) == (
        "Two writers race.", ["a database"], ["src/app.py"], ["FileLock"])
    assert (first.source_kind, first.source, first.exchange) == ("session", "s-1", 1)
    assert (first.source_date, first.author) == ("2026-01-01T10:30:00Z", "t@example.com")
    assert second.exchange is None  # 99 was no exchange of the input
    assert run.cost_usd == 0.0123 and run.usage["input_tokens"] == 1500
    assert run.model == "sonnet" and len(run.input_hash) == 64
    assert branch_blob(git_repo, HISTORY_REF, f"records/decisions/s-1/{run.run}.json") \
        == path.read_bytes()
    [line] = _log(store)
    assert line["ok"] is True and line["records"] == 2 and line["source"] == "s-1"
    assert line["cost_usd"] == 0.0123 and line["input_chars"] > 0 and line["run"] == run.run
    assert line["model"] == "sonnet" and line["usage"]["output_tokens"] == 210


@pytest.mark.parametrize("respond", [
    {"result": "error"},
    {"result": "no_structured"},
    {"result": "ok", "exit": 1},
    {"result": "ok", "edit": lambda d: d["structured_output"].update(decisions="none")},
])
def test_failed_call_writes_nothing_and_logs(store, fake_claude, respond):
    add_session(store, "s-1")
    fake_claude.respond(**respond)
    assert distill(store, config(), _session(store)) is None
    assert _runs(store) == []
    [line] = _log(store)
    assert line["ok"] is False and line["error"] and line["records"] == 0


def test_error_result_logs_its_cost_and_counts_against_retries(store, fake_claude):
    add_session(store, "s-1")
    fake_claude.respond("error")
    distill(store, config(), _session(store))
    [line] = _log(store)
    assert line["cost_usd"] == 0.52 and "error_max_budget_usd" in line["error"]
    assert json.loads(failures_path(store).read_text()) == {"s-1": 1}
    fake_claude.respond("ok")
    distill(store, config(), _session(store))
    assert json.loads(failures_path(store).read_text()) == {}


def test_free_failure_is_not_counted(store, fake_claude):
    add_session(store, "s-1")
    fake_claude.respond("ok", edit=lambda d: d.update(total_cost_usd=0, is_error=True))
    distill(store, config(), _session(store))
    assert not failures_path(store).exists()


def test_timeout_writes_nothing(store, fake_claude):
    add_session(store, "s-1")
    fake_claude.respond("ok", sleep=10)
    assert distill(store, config(timeout_s=1), _session(store)) is None
    assert _runs(store) == []
    [line] = _log(store)
    assert line["ok"] is False and "timed out" in line["error"]
    assert json.loads(failures_path(store).read_text()) == {"s-1": 1}


def test_missing_claude_logs_and_posts_a_notice(store, fake_claude, monkeypatch, tmp_path):
    add_session(store, "s-1")
    source = _session(store)
    empty = tmp_path / "nothing-on-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(ClaudeMissing):
        distill(store, config(), source)
    assert _runs(store) == [] and fake_claude.calls() == []
    [line] = _log(store)
    assert line["ok"] is False and line["error"] == "claude not found on PATH"
    [text] = notices.take(store, config())
    assert "`claude`" in text and "enabled = false" in text


def _old_record(store, source="s-old", files=("src/app.py",), text="Use a database lock."):
    run = DecisionRun(run="20260101T000000Z-aaaaaa", source=source, source_kind="session",
                      decisions=[Decision(id="20260101T000000Z-aaaaaa-1", text=text,
                                          files=list(files), source=source)])
    write_run(store, run, config())
    return run.decisions[0].id


def test_candidate_replacement_writes_a_supersede_event(store, fake_claude, git_repo):
    old = _old_record(store)
    add_session(store, "s-1")

    def replace_old(d):
        d["structured_output"]["decisions"][0]["replaces"] = [old, "made-up-id"]
    fake_claude.respond("ok", edit=replace_old)
    run = distill(store, config(), _session(store))
    assert f"[{old}] Use a database lock." in fake_claude.calls()[0]["stdin"]
    [path] = sorted((store.records / "decision-events").glob("*.json"))
    event = read_event(path)
    assert (event.kind, event.record, event.by, event.origin) == (
        "supersede", old, run.decisions[0].id, "machine-written")
    assert branch_blob(git_repo, HISTORY_REF, f"records/decision-events/{path.name}")
    states = {c.decision.id: c for c in current(store)}
    assert states[old].status == "superseded"
    assert states[old].superseded_by == run.decisions[0].id
    assert _log(store)[0]["superseded"] == 1


def test_replaces_not_offered_is_dropped(store, fake_claude):
    add_session(store, "s-1")  # the fixture's second record replaces "not-a-candidate"
    distill(store, config(), _session(store))
    assert not (store.records / "decision-events").exists()


def test_unrelated_and_same_source_records_are_not_offered(store, fake_claude):
    _old_record(store, source="s-far", files=("other.py",), text="Name things plainly.")
    run = DecisionRun(run="20260101T000000Z-bbbbbb", source="s-1", source_kind="session",
                      decisions=[Decision(id="20260101T000000Z-bbbbbb-1", text="A lock.",
                                          files=["src/app.py"], source="s-1")])
    write_run(store, run, config())
    add_session(store, "s-1")
    distill(store, config(), _session(store))
    stdin = fake_claude.calls()[0]["stdin"]
    assert "Name things plainly" not in stdin and "bbbbbb-1" not in stdin
    assert "## Existing records that may be replaced\n\nNone." in stdin


def test_section_marked_superseded_gives_a_superseded_record(store, fake_claude, git_repo):
    add_document(git_repo, "docs/adr.md", "# ADR-001 Use JSON\n\nSuperseded by ADR-002.\n")
    cfg = config(documents=("docs/adr.md",))
    [source] = pending(store, cfg)
    fake_claude.respond("ok", edit=lambda d: d["structured_output"].update(decisions=[
        {"decision": "Records are JSON.", "why": "", "rejected": [], "files": [], "names": [],
         "exchange": 3, "replaces": [], "superseded_in_source": True}]))
    run = distill(store, cfg, source)
    [d] = run.decisions
    assert d.source_kind == "document" and d.exchange is None and d.author == "t@example.com"
    assert "Superseded by ADR-002." in fake_claude.calls()[0]["stdin"]
    [state] = current(store)
    assert state.status == "superseded" and state.superseded_by is None


def test_rejected_records_of_the_source_are_named(store, fake_claude):
    rid = _old_record(store, source="s-1", text="Store tokens in plain text.")
    write_event(store, DecisionEvent(event="20260102T000000Z-cccccc", kind="reject", record=rid,
                                     origin="reviewed", at="2026-01-02T00:00:00Z"), config())
    add_session(store, "s-1")
    # an explicit run again: the source already has a run
    distill(store, config(), _session(store))
    stdin = fake_claude.calls()[0]["stdin"]
    assert "## Rejected by the operator\n\n- Store tokens in plain text." in stdin


def test_newest_exchanges_are_kept_when_cut(store, fake_claude):
    exchanges = [(f"prompt number {n} " + "x" * 200, "ok", None) for n in range(10)]
    add_session(store, "s-1", exchanges=exchanges)
    cfg = config(max_input_chars=700)
    distill(store, cfg, _session(store, cfg=cfg))
    stdin = fake_claude.calls()[0]["stdin"]
    assert "prompt number 9" in stdin and "prompt number 8" in stdin
    assert "prompt number 0 " not in stdin
    assert _log(store)[0]["input_chars"] <= 700


def test_empty_session_is_marked_without_a_call(store, fake_claude):
    add_session(store, "s-1", exchanges=[])
    run = distill(store, config(), _session(store))
    assert run.decisions == [] and fake_claude.calls() == []
    assert len(_runs(store)) == 1


def test_records_never_overwritten(store, fake_claude, monkeypatch):
    add_session(store, "s-1")
    first = distill(store, config(), _session(store))
    monkeypatch.setattr("wscontext.distill.run.new_run_id", lambda: first.run)
    assert distill(store, config(), _session(store)) is None
    assert read_run(_runs(store)[0]) == first
    assert "write: FileExistsError" in _log(store)[-1]["error"]


def test_no_wscontext_distill_on_the_hook_or_capture_worker_path(tmp_path):
    code = ("import sys\n"
            "import wscontext.capture.dispatch, wscontext.capture.worker, "
            "wscontext.githooks.dispatch, wscontext.cli.main\n"
            "print(sorted(m for m in sys.modules if m.startswith('wscontext.distill')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True, cwd=tmp_path)
    assert out.stdout.strip() == "[]", out.stdout
