"""Hooks and their workers act only where wscontext is set up."""

import io
import json
import sys

import pytest
from conftest import run_git
from support import transcript  # noqa: F401  (fixture)

from wscontext import gitutil
from wscontext.capture import dispatch, worker
from wscontext.capture.handlers import HANDLERS
from wscontext.capture.state import active_path, read_json, setup_state
from wscontext.githooks import dispatch as githooks
from wscontext.githooks import worker as githooks_worker
from wscontext.githooks.handlers import HANDLERS as GIT_HANDLERS
from wscontext.store.paths import StorePaths

# key in the Git config, config file in the working tree
NOT_SET_UP = [(None, False), ("off", False), ("off", True), ("nonsense", True)]
SET_UP = [(None, True), ("on", False), ("on", True)]


def set_state(repo, key, config_file) -> None:
    if key:
        run_git(repo, "config", "wscontext.capture", key)
    if config_file:
        (repo / ".wscontext").mkdir()
        (repo / ".wscontext" / "config.toml").write_text('[sync]\nremote = "origin"\n')


def snapshot(repo) -> dict:
    return {p.relative_to(repo).as_posix(): p.read_bytes() if p.is_file() else None
            for p in repo.rglob("*")}


@pytest.fixture
def spawned(monkeypatch) -> list:
    calls = []
    monkeypatch.setattr(worker, "spawn_worker", lambda *a, **k: calls.append(a))
    monkeypatch.setattr("wscontext.githooks.handlers.spawn_worker",
                        lambda *a, **k: calls.append(a))
    return calls


def fire_every_hook(repo, monkeypatch) -> None:
    """Every Claude Code and Git hook through its `main`, with input its handler accepts."""
    head = run_git(repo, "rev-parse", "HEAD").strip()
    message = repo.parent / "message"
    message.write_text("subject\n")
    monkeypatch.chdir(repo)
    for event in HANDLERS:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
            {"session_id": "s-1", "cwd": str(repo), "source": "startup", "prompt": "hello",
             "tool_name": "Bash", "tool_input": {"command": "ctx why a.txt:1"}})))
        assert dispatch.main([event]) == 0
    for hook in GIT_HANDLERS:
        args = {"prepare-commit-msg": [str(message)], "commit-msg": [str(message)],
                "post-checkout": [head, head, "1"], "post-merge": ["1"]}.get(hook, [])
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{head} {head}\n"))
        assert githooks.main([hook, *args]) == 0


@pytest.mark.parametrize("key, config_file", NOT_SET_UP)
def test_no_hook_leaves_a_trace_where_wscontext_is_not_set_up(git_repo, spawned, monkeypatch, capfd,
                                                              key, config_file):
    set_state(git_repo, key, config_file)
    before = snapshot(git_repo)
    fire_every_hook(git_repo, monkeypatch)
    assert snapshot(git_repo) == before
    assert spawned == [] and tuple(capfd.readouterr()) == ("", "")


def test_a_session_that_ends_after_capture_went_off_is_no_longer_active(git_repo, spawned):
    run_git(git_repo, "config", "wscontext.capture", "on")
    store = StorePaths.resolve(git_repo)
    for sid in ("s-1", "s-2"):
        dispatch.run("SessionStart", json.dumps({"session_id": sid, "cwd": str(git_repo)}))
    run_git(git_repo, "config", "wscontext.capture", "off")
    spawned.clear()
    before = snapshot(git_repo)
    dispatch.run("SessionEnd", json.dumps({"session_id": "s-1", "cwd": str(git_repo)}))
    after = snapshot(git_repo)
    assert [list(s) for s in read_json(active_path(store)).values()] == [["s-2"]]
    assert {p for p in before | after if before.get(p) != after.get(p)} == \
        {active_path(store).relative_to(git_repo).as_posix()}
    assert spawned == []


@pytest.mark.parametrize("key, config_file", SET_UP)
def test_every_hook_runs_where_wscontext_is_set_up(git_repo, spawned, monkeypatch, key, config_file):
    set_state(git_repo, key, config_file)
    fire_every_hook(git_repo, monkeypatch)
    log = (StorePaths.resolve(git_repo).logs / "hooks.jsonl").read_text().splitlines()
    assert [e["event"] for e in map(json.loads, log)] == \
        [*HANDLERS, *(f"git:{h}" for h in GIT_HANDLERS)]
    assert all(e["ok"] for e in map(json.loads, log)), log
    assert spawned


@pytest.mark.parametrize("key, config_file", NOT_SET_UP)
def test_a_worker_started_before_capture_was_switched_off_writes_nothing(git_repo, transcript, key,
                                                                         config_file):
    set_state(git_repo, key, config_file)
    head = run_git(git_repo, "rev-parse", "HEAD").strip()
    before = snapshot(git_repo)
    for action in ("fetch", "copy", "snapshot", "final", "sweep"):
        assert worker.main([action, "s-1", str(transcript), str(git_repo)]) == 0
    for action, arg in (("checkpoint", head), ("rewrite", "queue"), ("push", "")):
        assert githooks_worker.main([action, str(git_repo), arg]) == 0
    assert snapshot(git_repo) == before


def test_a_linked_worktree_follows_its_clone(git_repo, tmp_path):
    tree = tmp_path / "tree"
    run_git(git_repo, "worktree", "add", "-q", str(tree), "-b", "side")
    linked = StorePaths.resolve(tree)
    assert setup_state(linked) == "none"
    run_git(git_repo, "config", "wscontext.capture", "on")
    assert setup_state(linked) == "on"
    (tree / ".wscontext").mkdir()
    (tree / ".wscontext" / "config.toml").write_text("")
    run_git(git_repo, "config", "wscontext.capture", "off")
    assert setup_state(linked) == "off"


def test_a_key_outside_the_clones_own_config_does_not_count(git_repo, tmp_path, monkeypatch):
    personal = tmp_path / "gitconfig"
    personal.write_text("[wscontext]\n\tcapture = on\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(personal))
    assert setup_state(StorePaths.resolve(git_repo)) == "none"


def test_the_check_costs_one_git_call(git_repo, monkeypatch):
    calls = []
    real = gitutil.git_bytes
    monkeypatch.setattr(gitutil, "git_bytes",
                        lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    dispatch.run("Stop", json.dumps({"session_id": "s-1", "cwd": str(git_repo)}))
    assert calls == ["rev-parse", "config"]
