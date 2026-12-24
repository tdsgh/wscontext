import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import run_git
from distill_support import (EXCHANGES, add_session, fake_claude, store, transcript,  # noqa: F401
                             write_config)

from wscontext import distill as distill_pkg
from wscontext.capture import worker as capture_worker
from wscontext.capture.state import active_path
from wscontext.config import load_config
from wscontext.distill import worker
from wscontext.distill.run import MAX_FAILURES, failures_path
from wscontext.store import notices
from wscontext.store.locks import FileLock

ON = "[distill]\nenabled = true\n"


def _hooks(store) -> list[dict]:
    path = store.logs / "hooks.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _distilled(store) -> list[str]:
    return sorted(p.name for p in (store.records / "decisions").glob("*") if p.is_dir())


def _sources_called(fake) -> list[str]:
    # each session's first prompt names it
    return [c["stdin"].split("User: ", 1)[1].split("\n", 1)[0] for c in fake.calls()]


def _session(store, sid, minute):
    add_session(store, sid, ended=f"2026-01-01T10:{minute:02d}:00Z",
                exchanges=[(f"work on {sid}", "done", None)])


@pytest.fixture
def spawned(monkeypatch):
    calls = []
    monkeypatch.setattr(capture_worker, "spawn_worker",
                        lambda args, cwd, module="wscontext.capture.worker":
                        calls.append((list(args), cwd, module)))
    return calls


def test_works_through_the_automatic_set_newest_first(store, git_repo, fake_claude):
    write_config(git_repo, ON)
    for n, sid in enumerate(["s-a", "s-b", "s-c"]):
        _session(store, sid, n)
    worker.run(str(git_repo), [])
    assert _sources_called(fake_claude) == ["work on s-c", "work on s-b", "work on s-a"]
    assert _distilled(store) == ["s-a", "s-b", "s-c"]
    [entry] = _hooks(store)
    assert entry["event"] == "worker:distill" and entry["ok"] is True
    assert (entry["runs"], entry["written"]) == (3, 3)
    assert not worker.claim_path(store).exists()
    worker.run(str(git_repo), [])  # nothing left: no call
    assert len(fake_claude.calls()) == 3


def test_off_and_no_ids_does_nothing(store, git_repo, fake_claude):
    _session(store, "s-a", 0)
    worker.run(str(git_repo), [])
    assert fake_claude.calls() == [] and _distilled(store) == [] and _hooks(store) == []
    assert not (store.logs / "distill.jsonl").exists()


def test_ids_are_distilled_when_off_and_again(store, git_repo, fake_claude):
    _session(store, "s-a", 0)
    _session(store, "s-b", 1)
    worker.run(str(git_repo), ["s-a"])
    worker.run(str(git_repo), ["s-a"])
    assert _sources_called(fake_claude) == ["work on s-a", "work on s-a"]
    assert len(list((store.records / "decisions" / "s-a").glob("*.json"))) == 2
    assert not json.loads((store.state / "distill-requests.json").read_text())


def test_unknown_or_open_id_logs_a_failed_run(store, git_repo, fake_claude):
    add_session(store, "s-open", ended=None)
    worker.run(str(git_repo), ["s-open", "nope"])
    lines = [json.loads(x) for x in (store.logs / "distill.jsonl").read_text().splitlines()]
    assert sorted((x["source"], x["ok"]) for x in lines) == [("nope", False), ("s-open", False)]
    assert "still open" in lines[1]["error"] and fake_claude.calls() == []


def test_second_worker_exits_at_once_and_its_request_waits(store, git_repo, fake_claude):
    write_config(git_repo, ON)
    _session(store, "s-a", 0)
    with FileLock(worker.claim_path(store), stale_after=600, timeout=0):
        started = time.monotonic()
        worker.run(str(git_repo), ["s-a"])
        assert time.monotonic() - started < 5
        assert fake_claude.calls() == []
        assert _hooks(store)[-1]["skipped"] == "another distill worker is running"
    # the request made meanwhile is still there for the next worker, even with distilling off
    write_config(git_repo, "")
    worker.run(str(git_repo), [])
    assert _distilled(store) == ["s-a"]


def test_sources_that_arrive_during_a_pass_are_taken_before_exit(store, git_repo, fake_claude,
                                                                  monkeypatch):
    write_config(git_repo, ON)
    _session(store, "s-a", 0)
    real = worker.distill

    def and_another_ends(st, config, source):
        if source.id == "s-a":
            _session(store, "s-late", 5)
        return real(st, config, source)

    monkeypatch.setattr(worker, "distill", and_another_ends)
    worker.run(str(git_repo), [])
    assert _distilled(store) == ["s-a", "s-late"]
    assert _hooks(store)[-1]["runs"] == 2


def test_costly_failures_stop_automatic_retries(store, git_repo, fake_claude):
    write_config(git_repo, ON)
    _session(store, "s-a", 0)
    fake_claude.respond("error")
    for _ in range(MAX_FAILURES + 1):
        worker.run(str(git_repo), [])
    assert len(fake_claude.calls()) == MAX_FAILURES
    assert json.loads(failures_path(store).read_text()) == {"s-a": MAX_FAILURES}
    fake_claude.respond("ok")
    worker.run(str(git_repo), ["s-a"])  # asking for it still works
    assert _distilled(store) == ["s-a"]
    assert json.loads(failures_path(store).read_text()) == {}


def test_failures_in_a_row_end_the_pass(store, git_repo, fake_claude):
    write_config(git_repo, ON)
    for n in range(5):
        _session(store, f"s-{n}", n)
    fake_claude.respond("ok", exit=1, edit=lambda d: d.update(total_cost_usd=0))
    worker.run(str(git_repo), [])
    assert len(fake_claude.calls()) == worker.STOP_AFTER_FAILURES
    assert "in a row" in _hooks(store)[-1]["stopped"]


def test_missing_claude_stops_the_worker(store, git_repo, fake_claude, monkeypatch, tmp_path):
    write_config(git_repo, ON)
    _session(store, "s-a", 0)
    _session(store, "s-b", 1)
    if os.name == "nt":  # a link needs a privilege; Git's own folder holds only Git
        git_only = Path(shutil.which("git")).parent
    else:
        git_only = tmp_path / "git-only"
        git_only.mkdir()
        (git_only / "git").symlink_to(shutil.which("git"))
    assert shutil.which("claude", path=str(git_only)) is None
    monkeypatch.setenv("PATH", str(git_only))
    worker.run(str(git_repo), [])
    entry = _hooks(store)[-1]
    assert entry["ok"] is False and "claude" in entry["error"]
    assert len((store.logs / "distill.jsonl").read_text().splitlines()) == 1
    assert len(notices.take(store, load_config(git_repo))) == 1


def test_module_entry_point(store, git_repo, fake_claude):
    _session(store, "s-a", 0)
    subprocess.run([sys.executable, "-m", "wscontext.distill.worker", str(git_repo),
                    "--ids", "s-a"], check=True, timeout=60, capture_output=True)
    assert _distilled(store) == ["s-a"]


def test_start_spawns_by_module_name(store, git_repo, spawned):
    cfg = load_config(git_repo)
    assert distill_pkg.start(store, cfg) is False and spawned == []
    assert distill_pkg.start(store, cfg, ["s-a"]) is True
    assert spawned == [([str(store.root)], store.root, "wscontext.distill.worker")]
    assert list(json.loads((store.state / "distill-requests.json").read_text())) == ["s-a"]
    write_config(git_repo, ON)
    assert distill_pkg.start(store, load_config(git_repo)) is True


def test_capture_final_step_starts_the_distill_worker(store, git_repo, tmp_path, spawned):
    source = tmp_path / "claude" / "sess-x.jsonl"
    source.parent.mkdir()
    source.write_bytes(transcript(EXCHANGES))
    run_git(git_repo, "config", "wscontext.capture", "on")  # captured before the config file exists
    capture_worker.run("final", "sess-x", str(source), str(git_repo))
    assert spawned == []  # off by default
    write_config(git_repo, ON)
    capture_worker.run("final", "sess-x", str(source), str(git_repo))
    assert spawned == [([str(store.root)], store.root, "wscontext.distill.worker")]


def test_capture_sweep_starts_the_distill_worker_after_finalizing(store, git_repo, spawned):
    write_config(git_repo, ON)
    active_path(store).parent.mkdir(parents=True, exist_ok=True)
    active_path(store).write_text(json.dumps(
        {str(store.root): {"sess-idle": "2020-01-01T00:00:00+00:00"}}))
    capture_worker.run("sweep", "", "", str(git_repo))
    assert [h for h in _hooks(store) if h["event"] == "worker:sweep"][-1]["finalized"] \
        == ["sess-idle"]
    assert spawned == [([str(store.root)], store.root, "wscontext.distill.worker")]
