import subprocess
from pathlib import Path

import pytest


def run_git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def put_store_file(local: Path, rel: str, data: bytes) -> Path:
    """Write a file under a local store (`StorePaths.local`) at a branch-style path."""
    path = local.joinpath(*rel.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def branch_blob(repo: Path, rev: str, rel: str) -> bytes:
    return subprocess.run(["git", "cat-file", "blob", f"{rev}:{rel}"], cwd=repo, check=True,
                          capture_output=True).stdout


def set_identity(repo: Path) -> None:
    run_git(repo, "config", "user.email", "t@example.com")
    run_git(repo, "config", "user.name", "Test")
    run_git(repo, "config", "commit.gpgsign", "false")


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    set_identity(repo)
    (repo / "a.txt").write_text("a\n")
    run_git(repo, "add", "a.txt")
    run_git(repo, "commit", "-q", "-m", "init")
    return repo


@pytest.fixture
def shared_remote(tmp_path: Path, git_repo: Path) -> tuple[Path, Path, Path]:
    """A bare remote under tmp_path and two clones of it, `a` and `b`, with remote `origin`."""
    bare = tmp_path / "remote.git"
    run_git(tmp_path, "clone", "-q", "--bare", str(git_repo), str(bare))
    clones = []
    for name in ("a", "b"):
        run_git(tmp_path, "clone", "-q", str(bare), str(tmp_path / name))
        set_identity(tmp_path / name)
        clones.append(tmp_path / name)
    return bare, clones[0], clones[1]


@pytest.fixture(scope="session", autouse=True)
def never_real_claude_files(tmp_path_factory):
    """Under the per-test fixtures below, with its own MonkeyPatch: a test's
    `monkeypatch.undo()` falls back to these empty paths, never to the real ones."""
    from wscontext.adapters import claude_home
    from wscontext.redact import account
    guard = tmp_path_factory.mktemp("guard")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(claude_home, "config_dir", lambda: guard / "claude-home")
        patch.setattr(account, "account_file_path", lambda: guard / ".claude.json")
        yield guard


@pytest.fixture(scope="session", autouse=True)
def no_git_auto_maintenance():
    """Git (2.56 at least) runs maintenance in the background after a commit; its
    `objects/maintenance.lock` races tests that snapshot `.git`."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CONFIG_COUNT", "1")
        patch.setenv("GIT_CONFIG_KEY_0", "maintenance.auto")
        patch.setenv("GIT_CONFIG_VALUE_0", "false")
        yield


@pytest.fixture(autouse=True)
def no_real_account_file(tmp_path_factory, monkeypatch):
    """Never read the developer's own ~/.claude.json; a test that needs one sets its own."""
    from wscontext.redact import account
    nowhere = tmp_path_factory.mktemp("no-account") / ".claude.json"
    monkeypatch.setattr(account, "account_file_path", lambda: nowhere)


@pytest.fixture(autouse=True)
def no_real_claude_home(tmp_path_factory, monkeypatch):
    """Never read the developer's own ~/.claude; a test that needs transcripts writes them
    under `claude_home.config_dir() / "projects"`."""
    from wscontext.adapters import claude_home
    empty = tmp_path_factory.mktemp("claude-home")
    monkeypatch.setattr(claude_home, "config_dir", lambda: empty)
    return empty
