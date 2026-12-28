import json
from importlib import metadata
from pathlib import Path

import pytest
from conftest import run_git

from cli_support import isolated_git, spawned  # noqa: F401

from wscontext.cli.main import main

ROOT = Path(__file__).resolve().parents[2]
VERSION = metadata.version("wscontext")


def settings(repo: Path) -> None:
    (repo / ".wscontext").mkdir()
    (repo / ".wscontext" / "config.toml").write_text('[sync]\nremote = "origin"\n')


def ready(capsys, *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = main([*argv, "dev", "ready"])
    out = capsys.readouterr()
    return code, out.out.removesuffix("\n"), out.err.removesuffix("\n")


def nothing_created(repo: Path, spawned) -> bool:
    return not (repo / ".git" / "wscontext").exists() and spawned == []


@pytest.mark.parametrize("key, with_settings, state", [
    (None, False, "off"),  # not set up
    (None, True, "ready"),
    ("off", True, "off"),
    ("on", True, "ready"),
    ("on", False, "ready"),
    ("yes", True, "off"),
])
def test_it_says_whether_capture_is_on(git_repo, monkeypatch, capsys, spawned, key,
                                       with_settings, state):
    monkeypatch.chdir(git_repo)
    if with_settings:
        settings(git_repo)
    if key:
        run_git(git_repo, "config", "wscontext.capture", key)
    said = f"ready {VERSION}" if state == "ready" else "off"
    assert ready(capsys) == (0, said, "")
    code, out, _ = ready(capsys, "--json")
    assert code == 0
    assert json.loads(out) == ({"state": "ready", "version": VERSION} if state == "ready"
                               else {"state": "off"})
    assert nothing_created(git_repo, spawned)


def test_the_version_is_that_of_the_plugin_that_runs(git_repo, monkeypatch, capsys):
    monkeypatch.chdir(git_repo)
    settings(git_repo)
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    assert ready(capsys, "--plugin-root", str(ROOT)) == (0, f"ready {manifest['version']}", "")


def test_in_a_subfolder_and_a_second_worktree(git_repo, tmp_path, monkeypatch, capsys, spawned):
    run_git(git_repo, "config", "wscontext.capture", "on")
    (git_repo / "sub").mkdir()
    second = tmp_path / "second"
    run_git(git_repo, "worktree", "add", "-q", "-b", "other", str(second))
    for folder in (git_repo / "sub", second):
        monkeypatch.chdir(folder)
        assert ready(capsys) == (0, f"ready {VERSION}", "")
    assert nothing_created(git_repo, spawned)


def test_outside_git_it_is_off(tmp_path, monkeypatch, capsys, spawned):
    monkeypatch.chdir(tmp_path)
    assert ready(capsys) == (0, "off", "")
    assert json.loads(ready(capsys, "--json")[1]) == {"state": "off"}
    assert list(tmp_path.iterdir()) == [] and spawned == []


def test_a_repository_that_git_cannot_read_is_a_failure(git_repo, monkeypatch, capsys, spawned):
    monkeypatch.chdir(git_repo)
    (git_repo / ".git" / "config").write_text("[broken\n")
    code, out, err = ready(capsys)
    assert code == 1 and out == "" and err.startswith("ctx: ")
    assert nothing_created(git_repo, spawned)
