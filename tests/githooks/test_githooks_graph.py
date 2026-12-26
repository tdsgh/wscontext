"""The Git hooks keep the code graph current, with real hooks and real workers."""

import time
from pathlib import Path

import pytest
from conftest import run_git
from githook_support import git_run, isolated_git, log_lines, write_launcher  # noqa: F401

from wscontext.capture import worker as capture_worker
from wscontext.config import load_config
from wscontext.githooks import handlers
from wscontext.githooks.install import install
from wscontext.graph import build, db, start
from wscontext.store.paths import StorePaths

# each worker a hook starts leaves a line in this file
COUNT_STARTS = """\
from wscontext.capture import worker
real = worker.spawn_worker
def spawn(args, cwd, module="wscontext.capture.worker"):
    real(args, cwd, module)
    if module == "wscontext.graph.worker":
        with open({starts!r}, "a") as f:
            f.write("started\\n")
worker.spawn_worker = spawn
"""


class Repo:
    def __init__(self, root: Path, starts: Path):
        self.root = root
        self.store = StorePaths.resolve(root)
        self.starts = starts

    def git(self, *args: str) -> None:
        done = git_run(self.root, *args)
        assert done.returncode == 0, done.stderr

    def commit(self, name: str) -> None:
        (self.root / name).write_text(f"def {name.removesuffix('.py')}():\n    pass\n")
        self.git("add", name)
        self.git("commit", "-q", "-m", f"add {name}")

    def settle(self) -> int:
        """Wait until every worker a hook started is done: each logs one line as its last act.
        Returns how many there were."""
        deadline = time.monotonic() + 60
        while True:
            count = len(self.starts.read_text().splitlines()) if self.starts.exists() else 0
            done = log_lines(self.store, "worker:graph")
            if len(done) >= count:
                assert all(e["ok"] for e in done), done
                return count
            assert time.monotonic() < deadline, (count, done)
            time.sleep(0.05)

    def graph(self) -> set[str]:
        """The files of the graph, which must be current."""
        self.settle()
        conn = db.connect(self.store, readonly=True)
        try:
            assert not start.behind(self.store, conn)
            files = {r[0] for r in conn.execute("SELECT path FROM files")}
        finally:
            conn.close()
        assert build.changed_files(self.store, load_config(self.root)) == 0
        assert not start.claim_path(self.store).exists()
        return files


@pytest.fixture
def made(git_repo: Path, tmp_path: Path):
    starts = tmp_path / "starts"
    install(git_repo, write_launcher(tmp_path / "plugin", COUNT_STARTS.format(starts=str(starts))))
    run_git(git_repo, "config", "wscontext.capture", "on")
    repo = Repo(git_repo, starts)
    yield repo
    repo.settle()


def test_a_commit_builds_the_graph(made):
    made.commit("one.py")
    assert made.graph() == {"one.py"}
    made.commit("two.py")
    assert made.graph() == {"one.py", "two.py"}
    made.git("commit", "-q", "--amend", "-m", "again")
    assert made.graph() == {"one.py", "two.py"}
    assert made.settle() == 3


def test_a_branch_switch_and_a_merge_leave_a_current_graph(made):
    made.git("checkout", "-q", "-b", "feature")
    made.commit("f.py")
    made.git("checkout", "-q", "main")
    assert made.graph() == set()
    before = made.settle()
    made.git("checkout", "-q", "main", "--", ".")  # a file checkout
    assert made.settle() == before
    made.git("merge", "-q", "feature")  # fast-forward
    assert made.graph() == {"f.py"}
    made.git("checkout", "-q", "-b", "side", "HEAD~1")
    made.commit("s.py")
    made.git("merge", "-q", "--no-ff", "-m", "merge", "main")
    assert made.graph() == {"f.py", "s.py"}


@pytest.mark.parametrize("backend", ["merge", "apply"])
def test_a_rebase_leaves_a_current_graph_and_only_its_end_starts_a_worker(made, backend):
    made.git("checkout", "-q", "-b", "feature")
    made.commit("one.py")
    made.commit("two.py")
    made.git("checkout", "-q", "main")
    made.commit("m.py")
    made.git("checkout", "-q", "feature")
    assert made.graph() == {"one.py", "two.py"}
    before = made.settle()
    made.git("rebase", "-q", f"--{backend}", "main")
    assert made.graph() == {"one.py", "two.py", "m.py"}
    # the first checkout of the `apply` backend looks like any branch switch
    assert made.settle() - before in ({1} if backend == "merge" else {1, 2})


@pytest.mark.parametrize("backend", ["merge", "apply"])
def test_a_rebase_that_only_moves_the_branch_forward_leaves_a_current_graph(made, backend):
    made.git("branch", "behind")
    made.commit("m.py")
    made.git("checkout", "-q", "behind")
    assert made.graph() == set()
    made.git("rebase", "-q", f"--{backend}", "main")
    assert made.graph() == {"m.py"}


def test_ten_quick_commits_start_few_workers_and_leave_a_current_graph(made, monkeypatch):
    """As fast as a script can: the handler runs in this process, the workers are real."""
    monkeypatch.setattr(handlers, "spawn_worker", lambda *a, **k: None)
    real, started = capture_worker.spawn_worker, []

    def spawn(args, cwd, module):
        real(args, cwd, module)
        started.append(args)

    monkeypatch.setattr(capture_worker, "spawn_worker", spawn)
    config = load_config(made.root)
    for i in range(10):
        (made.root / f"f{i}.py").write_text(f"def f{i}():\n    pass\n")
        run_git(made.root, "add", ".")
        run_git(made.root, "-c", "core.hooksPath=/nowhere", "commit", "-q", "-m", f"f{i}")
        handlers.post_commit(made.store, config, [], "")
    made.starts.write_text("started\n" * len(started))
    assert made.graph() == {f"f{i}.py" for i in range(10)}
    assert 1 <= len(started) <= 5


@pytest.mark.parametrize("key", [None, "off"])
def test_a_repository_that_is_not_set_up_stays_untouched(made, key):
    run_git(made.root, "config", "--unset", "wscontext.capture")
    if key:
        run_git(made.root, "config", "wscontext.capture", key)
    made.commit("one.py")
    made.git("checkout", "-q", "-b", "side")
    made.commit("two.py")
    made.git("rebase", "-q", "main~1")
    assert not made.starts.exists() and not made.store.local.exists()


@pytest.mark.parametrize("hook, args, todo, starts", [
    ("post-commit", [], None, 1), ("post-commit", [], "", 0), ("post-commit", [], "pick 1\n", 0),
    ("post-checkout", ["a", "b", "1"], None, 1), ("post-checkout", ["a", "b", "0"], None, 0),
    ("post-checkout", [], None, 0), ("post-checkout", ["a", "b", "1"], "pick 1\n", 0),
    ("post-checkout", ["a", "b", "1"], "", 1), ("post-checkout", ["a", "b", "1"], "noop\n", 1),
    ("post-merge", ["0"], None, 1), ("post-merge", ["1"], None, 1),
    ("post-rewrite", ["amend"], None, 0), ("post-rewrite", ["rebase"], "", 1)])
def test_which_hook_starts_the_worker(made, monkeypatch, hook, args, todo, starts):
    calls = []
    monkeypatch.setattr(handlers, "spawn_worker", lambda *a, **k: None)
    monkeypatch.setattr(capture_worker, "spawn_worker", lambda a, cwd, module: calls.append((a, module)))
    if todo is not None:
        folder = made.store.git_dir / "rebase-merge"
        folder.mkdir()
        (folder / "git-rebase-todo").write_text(todo)
    handlers.HANDLERS[hook](made.store, load_config(made.root), args, "")
    assert calls == [(["refresh", str(made.root)], "wscontext.graph.worker")] * starts
