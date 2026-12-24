"""The standard streams are UTF-8 on a system with another code page (Windows). Each test starts
a real process whose streams Python opens as code page 1252."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from cli_support import DATES, checkpoint, commit, isolated_git, spawned, world  # noqa: F401
from conftest import run_git

from wscontext.store.paths import StorePaths

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "index"))
from index_support import add_session  # noqa: E402
from wscontext.index.build import refresh  # noqa: E402

SUBJECT = "Починить поиск 検索を直す"
CTX = "wscontext.cli.main"


def run(module: str, *argv: str, cwd: Path, stdin: bytes = b"") -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    env.pop("PYTHONUTF8", None)
    return subprocess.run([sys.executable, "-m", module, *argv], cwd=cwd, input=stdin, env=env,
                          capture_output=True, timeout=60)


def quiet(store: StorePaths) -> None:
    """No sweep worker and no embedding model in the processes the test starts."""
    store.state.mkdir(parents=True, exist_ok=True)
    (store.state / "last_sweep").write_text(str(time.time()))
    (store.root / ".wscontext").mkdir(exist_ok=True)
    (store.root / ".wscontext" / "config.toml").write_text("[search]\nsemantic = false\n")


@pytest.fixture
def foreign(world):  # noqa: F811
    """`world` plus a commit with a Russian and Japanese subject that wrote b.py."""
    quiet(world.store)
    (world.repo / "b.py").write_text("x = 1\n")
    run_git(world.repo, "add", "b.py")
    checkpoint(world.store, commit(world.repo, SUBJECT + "\n\nAI-Session: sess-one", DATES["c2"]),
               ["sess-one"])
    return world


@pytest.mark.parametrize("argv", [["why", "b.py:1"], ["find", "поиск"]])
def test_a_command_prints_utf8_as_text_and_as_json(foreign, argv):
    done = run(CTX, *argv, cwd=foreign.repo)
    assert done.returncode == 0, done.stderr
    assert SUBJECT in done.stdout.decode("utf-8")
    done = run(CTX, *argv, "--json", cwd=foreign.repo)
    assert done.returncode == 0, done.stderr
    assert SUBJECT in json.dumps(json.loads(done.stdout.decode("utf-8")), ensure_ascii=False)


def test_an_error_prints_utf8_on_stderr(tmp_path):
    done = run(CTX, "поиск", cwd=tmp_path)
    assert done.returncode == 2 and "unknown command 'поиск'" in done.stderr.decode("utf-8")


def test_half_a_surrogate_pair_never_crashes_a_command(foreign):
    """Claude Code cuts long text by UTF-16 units, so a transcript can hold half an emoji."""
    add_session(foreign.store, "cut", [("cut emoji \ud83d", "ok", "")])
    done = run(CTX, "show", "cut", cwd=foreign.repo)
    assert done.returncode == 0, done.stderr
    assert "cut emoji \\ud83d" in done.stdout.decode("utf-8")
    done = run(CTX, "show", "cut", "--json", cwd=foreign.repo)
    assert done.returncode == 0 and "cut emoji \ud83d" in json.dumps(
        json.loads(done.stdout), ensure_ascii=False)


@pytest.mark.parametrize("entry", [(CTX, "hook"), ("wscontext.capture.dispatch",)])
@pytest.mark.parametrize("bad", [b"", b"\xff\x81"])
def test_a_hook_reads_its_input_as_utf8(git_repo, entry, bad):
    run_git(git_repo, "config", "wscontext.capture", "on")
    store = StorePaths.resolve(git_repo)
    quiet(store)
    add_session(store, "keys", [("заменить ключи подписи на тестовом кластере",
                                 "Ключи подписи заменены, кластер перезапущен.", "")])
    for n in range(8):
        add_session(store, f"other{n}", [(f"unrelated topic {n}", "Done.", "")])
    refresh(store)
    payload = json.dumps({"session_id": "new", "cwd": str(git_repo), "prompt":
                          "Почему ключи подписи снова сломались на тестовом кластере? BAD"},
                         ensure_ascii=False).encode("utf-8").replace(b"BAD", bad)
    done = run(*entry, "UserPromptSubmit", cwd=git_repo, stdin=payload)
    assert done.returncode == 0 and done.stderr == b""
    text = json.loads(done.stdout.decode("utf-8"))["hookSpecificOutput"]["additionalContext"]
    assert "[session keys]" in text and "заменить ключи подписи" in text


@pytest.mark.parametrize("entry", [(CTX, "git-hook"), ("wscontext.githooks.dispatch",)])
def test_a_git_hook_survives_a_bad_byte_and_prints_utf8(git_repo, entry):
    run_git(git_repo, "config", "wscontext.capture", "on")
    store = StorePaths.resolve(git_repo)
    quiet(store)
    done = run(*entry, "post-rewrite", "amend", cwd=git_repo, stdin=b"a b \xff\x81\n")
    assert done.returncode == 0
    with (git_repo / ".wscontext" / "config.toml").open("a") as f:
        f.write('[sync]\nremote = "nowhere"\n')
    (store.state / "sync.json").write_text(
        json.dumps({"push": {"ok": False, "remote": "nowhere", "error": "доступ запрещён"}}))
    done = run(*entry, "pre-push", "origin", "url", cwd=git_repo)
    assert done.returncode == 0 and "(доступ запрещён)" in done.stderr.decode("utf-8")
    log = [json.loads(x) for x in (store.logs / "hooks.jsonl").read_text().splitlines()]
    assert [e["ok"] for e in log if e["event"] == "git:post-rewrite"] == [True]
