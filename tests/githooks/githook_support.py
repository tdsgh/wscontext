import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import run_git

from wscontext.capture.handlers import post_tool_use
from wscontext.capture.state import active_path, update_json, worktree_key
from wscontext.config import Config, load_config
from wscontext.githooks.install import install
from wscontext.store.paths import StorePaths
from wscontext.store.records import RecordError, read_checkpoint

# POSIX: runs a command on a fresh pseudo-terminal that becomes its controlling terminal,
# so anything that prompts on /dev/tty blocks exactly as in an interactive shell.
PTY_RUN = """\
import os, pty, sys
pid, fd = pty.fork()
if pid == 0:
    os.execvp(sys.argv[1], sys.argv[1:])
while True:
    try:
        if not os.read(fd, 1024):
            break
    except OSError:
        break
sys.exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
"""


@pytest.fixture(autouse=True)
def isolated_git(tmp_path_factory, monkeypatch):
    """Git in these tests reads no user or system config and has no askpass program."""
    empty = tmp_path_factory.mktemp("gitconfig") / "config"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_EDITOR", "GIT_DIR", "GIT_INDEX_FILE",
                 "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)


# Runs the Git-hook dispatcher after a change to it.
HOOK_RUN = """\
import sys
from wscontext.githooks import dispatch
from wscontext.stdio import use_utf8
{change}
use_utf8()
sys.exit(dispatch.main(sys.argv[1:]))
"""
NO_GRAPH_WORKER = """\
from wscontext.graph import start
start.start_worker = lambda store: True
"""


def write_launcher(folder: Path, change: str) -> Path:
    """A stand-in for the plugin's `bin/ctx`: `ctx git-hook …` runs the Git-hook dispatcher."""
    path = folder / "bin" / "ctx"
    path.parent.mkdir(parents=True)
    script = folder / "hook_run.py"
    script.write_text(HOOK_RUN.format(change=change))
    path.write_text(f'#!/bin/sh\n[ "$1" = git-hook ] && shift\n'
                    f"exec '{sys.executable}' '{script}' \"$@\"\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def launcher(tmp_path: Path) -> Path:
    """Its hooks start no graph worker, so none outlives a test. `test_githooks_graph.py` has a
    launcher whose hooks do."""
    return write_launcher(tmp_path / "plugin", NO_GRAPH_WORKER)


@pytest.fixture
def repo(git_repo: Path, launcher: Path) -> Path:
    install(git_repo, launcher)
    run_git(git_repo, "config", "wscontext.capture", "on")
    return git_repo


@pytest.fixture
def commits_by(monkeypatch):
    """From here on Git runs in the shell tool of this session; None: a person runs it."""
    def switch(sid: str | None) -> None:
        if sid is None:
            monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
        else:
            monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    return switch


def git_run(cwd: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    full = None if env is None else {**os.environ, **env}
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=full,
                          timeout=60)


def pty_run(tmp_path: Path, cwd: Path, *cmd: str, timeout: float) -> int:
    """Run a command on a terminal of its own, where a prompt waits for an answer."""
    if os.name == "nt":  # a new console, hidden; no stream is redirected, so all three are the console
        hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW)
        return subprocess.run(cmd, cwd=cwd, timeout=timeout, startupinfo=hidden,
                              creationflags=subprocess.CREATE_NEW_CONSOLE).returncode
    script = tmp_path / "pty_run.py"
    script.write_text(PTY_RUN)
    return subprocess.run([sys.executable, str(script), *cmd], cwd=cwd, capture_output=True,
                          timeout=timeout).returncode


def activate(store: StorePaths, sid: str, minutes_ago: float = 0,
             config: Config = Config()) -> None:
    """Mark a session active in the store's worktree, as the SessionStart hook does."""
    at = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
    update_json(active_path(store), lambda d: d.setdefault(worktree_key(store, config), {}).__setitem__(sid, at),
                config)


def edit(store: StorePaths, sid: str, path: Path, text: str) -> None:
    """A session's Edit tool changes a file, then the PostToolUse hook runs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    post_tool_use(store, load_config(store.root), {
        "session_id": sid, "tool_name": "Edit", "tool_input": {"file_path": str(path)}})


def deactivate(store: StorePaths, sid: str, config: Config = Config()) -> None:
    update_json(active_path(store), lambda d: d.get(worktree_key(store, config), {}).pop(sid, None),
                config)


def log_lines(store: StorePaths, event: str) -> list[dict]:
    try:
        text = (store.logs / "hooks.jsonl").read_text()
    except FileNotFoundError:
        return []
    return [e for e in map(json.loads, text.splitlines()) if e["event"] == event]


def wait_log(store: StorePaths, event: str, count: int = 1, timeout: float = 30) -> list[dict]:
    """Wait for a detached worker: it logs its line when it is done."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        lines = log_lines(store, event)
        if len(lines) >= count:
            return lines
        time.sleep(0.05)
    raise AssertionError(f"no {count} x {event} in the hook log: {log_lines(store, event)}")


def checkpoint(store: StorePaths, sha: str):
    try:
        return read_checkpoint(store, sha)
    except (OSError, RecordError):
        return None


def trailers(repo: Path, rev: str = "HEAD") -> list[str]:
    out = git_run(repo, "log", "-1", "--format=%(trailers:key=AI-Session,valueonly)", rev).stdout
    return [line for line in out.splitlines() if line]


def head(repo: Path) -> str:
    return git_run(repo, "rev-parse", "HEAD").stdout.strip()


def write_hook(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path
