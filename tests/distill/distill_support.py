"""A fake `claude` on PATH, and sessions and documents to distill."""

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import run_git

from wscontext.config import Config, DistillConfig, DocumentsConfig
from wscontext.store.paths import StorePaths
from wscontext.store.records import SessionRecord, write_session

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "distill"
SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
TOOL_RESULT = "TOOL-RESULT-BODY"

# The fake records what it was given and prints what `respond.json` next to it says.
FAKE = '''import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "respond.json"), encoding="utf-8") as f:
    respond = json.load(f)
stdin = sys.stdin.read()
with open(os.path.join(here, "calls.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "stdin": stdin, "cwd": os.getcwd()}) + "\\n")
time.sleep(respond["sleep"])
sys.stdout.write(respond["stdout"])
sys.exit(respond["exit"])
'''


class FakeClaude:
    def __init__(self, bin_dir: Path):
        self.bin_dir = bin_dir

    def respond(self, result: str | dict = "ok", *, exit: int = 0, sleep: float = 0,
                edit=None) -> dict:
        """Answer with a recorded result from tests/fixtures/distill, or a dict."""
        data = json.loads((FIXTURES / f"{result}.json").read_text()) if isinstance(result, str) \
            else result
        if edit:
            edit(data)
        (self.bin_dir / "respond.json").write_text(json.dumps(
            {"stdout": json.dumps(data), "exit": exit, "sleep": sleep}))
        return data

    def calls(self) -> list[dict]:
        path = self.bin_dir / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() \
            else []


@pytest.fixture(autouse=True)
def fake_claude(tmp_path: Path, monkeypatch) -> FakeClaude:
    """First on PATH in every distill test, so no test can reach a real `claude`."""
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text(f"#!{sys.executable}\n{FAKE}")
    script.chmod(0o755)
    (bin_dir / "claude.cmd").write_text(f'@"{sys.executable}" "%~dp0claude" %*\r\n')
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    fake = FakeClaude(bin_dir)
    fake.respond("ok")
    return fake


@pytest.fixture
def store(git_repo: Path) -> StorePaths:
    return StorePaths.resolve(git_repo)


def config(documents: tuple[str, ...] = (), **distill) -> Config:
    return Config(distill=replace(DistillConfig(enabled=True), **distill),
                  documents=DocumentsConfig(paths=documents))


def write_config(repo: Path, text: str) -> None:
    (repo / ".wscontext").mkdir(exist_ok=True)
    (repo / ".wscontext" / "config.toml").write_text(text)


EXCHANGES = [("pick a lock for the store", "A file lock: two writers race.", "src/app.py"),
             (f"the token is {SECRET}, keep it", "Noted; I will not store it.", None)]


def transcript(exchanges) -> bytes:
    """A stored-shape transcript: one prompt, one reply and an optional Edit per exchange."""
    lines = []
    for n, (prompt, reply, edited) in enumerate(exchanges):
        ts = f"2026-01-01T10:{n:02d}:00Z"
        lines.append({"type": "user", "version": "2.0.5", "sessionId": "s", "timestamp": ts,
                      "message": {"role": "user", "content": prompt}})
        content = [{"type": "text", "text": reply}]
        if edited:
            content.append({"type": "tool_use", "id": f"t{n}", "name": "Edit",
                            "input": {"file_path": edited, "old_string": "a", "new_string": "b"}})
        lines.append({"type": "assistant", "version": "2.0.5", "timestamp": ts,
                      "message": {"id": f"m{n}", "role": "assistant", "content": content}})
        if edited:
            lines.append({"type": "user", "version": "2.0.5", "timestamp": ts,
                          "message": {"role": "user", "content": [
                              {"type": "tool_result", "tool_use_id": f"t{n}",
                               "content": TOOL_RESULT}]}})
    return "".join(json.dumps(line) + "\n" for line in lines).encode()


def add_session(store: StorePaths, sid: str, *, ended: str | None = "2026-01-01T10:30:00Z",
                exchanges=EXCHANGES, files=("src/app.py",)) -> list[Path]:
    """A session record and its raw copy, written as is: the secret in EXCHANGES stays in it."""
    started = "2026-01-01T10:00:00Z" if ended is None else ended
    write_session(store, SessionRecord(session_id=sid, author="t@example.com",
                                       started_at=started, ended_at=ended,
                                       files_touched=list(files)), Config())
    raw = store.raw / "sessions" / f"{started[:10]}-{sid}.jsonl"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(transcript(exchanges))
    return [store.records / "sessions" / f"{sid}.json", raw]


def add_document(repo: Path, path: str, text: str) -> None:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    run_git(repo, "add", path)
    run_git(repo, "commit", "-q", "-m", f"doc {path}")
