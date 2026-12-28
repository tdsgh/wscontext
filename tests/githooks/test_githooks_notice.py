"""The notice after a commit, by real `git commit` runs: a name that the commit removed and a document
still writes."""

import json
import os
import shutil
import subprocess
import sys
import time

import pytest
from conftest import run_git, script_command
from githook_support import (activate, checkpoint, commits_by, git_run, head,  # noqa: F401  (fixtures)
                             isolated_git, log_lines, repo, trailers, wait_log, write_hook, write_launcher)

from wscontext.capture import dispatch as capture_dispatch
from wscontext.capture.state import commit_notices_path
from wscontext.cli.init import write_stable_launcher
from wscontext.githooks.install import CHAINED_SUFFIX, STABLE_LAUNCHER, install, renew_post_commit
from wscontext.store.locks import FileLock
from wscontext.store.paths import StorePaths

NO_GRAPH_WORKER = """\
from wscontext.graph import start
start.start_worker = lambda store: True
"""
# a busy machine must not decide these tests; the slow ones below keep the real limit
NO_HURRY = NO_GRAPH_WORKER + """\
from wscontext.config import HookConfig
from wscontext.githooks import handlers
HookConfig.__init__.__defaults__ = (60_000,)
handlers.NOTICE_SECONDS = 60
"""
SLOW_GIT = NO_GRAPH_WORKER + """\
import subprocess
from wscontext.config import HookConfig
from wscontext.graph import documents
HookConfig.__init__.__defaults__ = (60_000,)
def slow(*args, cwd, input=None, timeout=None):
    subprocess.run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=timeout)
documents.git_bytes = slow
"""
CODE = "def load_all():\n    pass\n\n\ndef save_all():\n    pass\n"
GUIDE = "# Guide\n\nFirst `load_all`, then `save_all`.\n"
# as `ctx init` of 0.10.0 wrote it
OLD_SHIM = """\
#!/bin/sh
# wscontext Git hook shim (post-commit): runs post-commit.pre-wscontext if present, then wscontext; exits with the original hook's code.
h="$0.pre-wscontext"; r=0; if [ -x "$h" ]; then "$h" "$@"; r=$?; fi; l='{launcher}'; if [ -x "$l" ]; then "$l" git-hook post-commit "$@" </dev/null >/dev/null 2>&1; fi; exit $r
"""
# as `ctx init` of 0.10.0 wrote it
OLD_LAUNCHER = """\
#!/bin/sh
# wscontext stable launcher: forwards to the plugin launcher named in ../plugin-root, which every launcher run refreshes.
d=$(cd "$(dirname "$0")/.." && pwd); exec "$(cat "$d/plugin-root")/bin/ctx" --plugin-data "$d" "$@"
"""


@pytest.fixture
def launcher(tmp_path):
    return write_launcher(tmp_path / "plugin", NO_HURRY)


@pytest.fixture
def documented(repo):  # noqa: F811
    """`docs/guide.md` writes the two functions of `a.py`."""
    save(repo, {"a.py": CODE, "docs/guide.md": GUIDE})
    return repo


def write(root, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    run_git(root, "add", "-A")


def save(root, files: dict[str, str]) -> None:
    """A commit that wscontext does not see."""
    write(root, files)
    run_git(root, "-c", f"core.hooksPath={root / 'none'}", "commit", "-q", "-m", "unseen")


def commit(root, files: dict[str, str], *args: str) -> str:
    """The error output of a `git commit` of these files."""
    write(root, files)
    done = git_run(root, "commit", "-q", "-m", "change", *args)
    assert done.returncode == 0 and done.stdout == "", done
    return done.stderr


def notices(root) -> list[dict]:
    try:
        return json.loads(commit_notices_path(StorePaths.resolve(root)).read_text())["notices"]
    except FileNotFoundError:
        return []


def text(root, *lines: str, more: str = "") -> str:
    short = run_git(root, "rev-parse", "--short", "HEAD").strip()
    return "".join(f"{line}\n" for line in [
        "wscontext: this commit removed names that documents still use.", *lines,
        f"Check these lines{more}. All documents to check: ctx after {short}"])


def start_session(root) -> None:
    entry = capture_dispatch.run("SessionStart", json.dumps({
        "session_id": "s-1", "cwd": str(root), "source": "startup"}))
    assert entry["ok"], entry


@pytest.mark.parametrize("session", [None, "s-1"])
def test_a_commit_by_a_person_or_a_session_prints_the_notice(documented, commits_by, session):  # noqa: F811
    commits_by(session)
    assert commit(documented, {"a.py": "x = 0\n"}) == text(
        documented, "- docs/guide.md:3 `load_all`", "- docs/guide.md:3 `save_all`")
    (notice,) = notices(documented)
    assert notice["commit"] == head(documented) and notice["at"].endswith("+00:00")
    assert notice["names"] == [["docs/guide.md", "load_all"], ["docs/guide.md", "save_all"]]
    assert all(e["ok"] for e in log_lines(StorePaths.resolve(documented), "git:post-commit"))


def test_a_plan_is_not_in_the_notice(repo):  # noqa: F811
    save(repo, {"a.py": CODE, **{path: "`load_all`\n" for path in
                                ("README.md", "docs/build-plan-api.md", "explanation.md")}})
    assert commit(repo, {"a.py": "x = 0\n"}) == text(
        repo, "- README.md:1 `load_all`", "- explanation.md:1 `load_all`")


def test_a_name_is_reported_once_for_each_document(documented):
    without_load = CODE.replace("load_all", "x")
    assert "`load_all`" in commit(documented, {"a.py": without_load})
    assert commit(documented, {"a.py": CODE}) == ""
    assert commit(documented, {"a.py": without_load}) == ""
    save(documented, {"a.py": CODE, "other.md": "`load_all`\n"})
    assert commit(documented, {"a.py": "x = 0\n"}) == text(
        documented, "- docs/guide.md:3 `save_all`", "- other.md:1 `load_all`")
    assert [len(n["names"]) for n in notices(documented)] == [1, 2]


def test_at_most_five_lines_and_the_rest_is_counted_and_not_repeated(documented):
    names = [f"part_{i}" for i in range(6)]
    save(documented, {"b.py": "\n".join(names), "b.md": "".join(f"`{n}`\n" for n in names)})
    assert commit(documented, {"b.py": "\n"}) == text(
        documented, "- b.md:1 `part_0`", "- b.md:2 `part_1`", "- b.md:3 `part_2`", more=" and 3 more")
    assert len(notices(documented)[0]["names"]) == 6
    save(documented, {"b.py": "\n".join(names)})
    assert commit(documented, {"b.py": "\n"}) == ""


def test_an_amend_repeats_nothing_and_reports_what_it_removes_itself(documented):
    commit(documented, {"a.py": CODE.replace("load_all", "x")})
    assert commit(documented, {}, "--amend") == ""
    assert commit(documented, {"a.py": "x = 0\n"}, "--amend") == text(
        documented, "- docs/guide.md:3 `save_all`")


def test_an_amend_of_a_commit_without_a_notice_does_not_report_that_commit(documented):
    save(documented, {"a.py": "x = 0\n"})
    assert commit(documented, {}, "--amend") == "" and notices(documented) == []


def _branches(root) -> None:
    """`main` and `feature` each have a commit; the one of `feature` removes the names."""
    run_git(root, "checkout", "-q", "-b", "feature")
    save(root, {"a.py": "x = 0\n"})
    run_git(root, "checkout", "-q", "main")
    save(root, {"m.txt": "m\n"})


@pytest.mark.parametrize("args", [
    ("cherry-pick", "feature"), ("cherry-pick", "-x", "feature"),
    ("merge", "--no-ff", "-m", "m", "feature"), ("merge", "--ff-only", "ahead"),
    ("rebase", "main", "feature")], ids=lambda a: " ".join(a[:2]))
def test_a_cherry_pick_a_merge_and_a_rebase_give_none(documented, args):
    _branches(documented)
    if "ahead" in args:
        run_git(documented, "checkout", "-q", "-b", "ahead")
        save(documented, {"a.py": "x = 0\n"})
        run_git(documented, "checkout", "-q", "main")
    done = git_run(documented, *args)
    assert done.returncode == 0 and "wscontext" not in done.stderr + done.stdout
    assert (documented / "a.py").read_text() == "x = 0\n" and notices(documented) == []
    # the same change as a commit of its own gives one
    save(documented, {"a.py": CODE})
    assert "`load_all`" in commit(documented, {"a.py": "x = 0\n"})


@pytest.mark.parametrize("start, end", [
    ("cherry-pick feature", "commit -q -m done"), ("cherry-pick feature", "cherry-pick --continue"),
    ("merge feature", "commit -q -m done"), ("rebase main feature", "commit -q -m done"),
    ("rebase main feature", "rebase --continue")])
def test_none_after_a_conflict_either(documented, start, end):
    _branches(documented)
    save(documented, {"a.py": CODE + "# more\n"})
    assert git_run(documented, *start.split()).returncode != 0
    write(documented, {"a.py": "x = 0\n"})
    done = git_run(documented, *end.split(), env={"GIT_EDITOR": "true"})
    assert done.returncode == 0, done.stderr
    assert "wscontext" not in done.stderr + done.stdout and notices(documented) == []
    assert log_lines(StorePaths.resolve(documented), "git:post-commit")


def test_a_subject_about_a_cherry_pick_does_not_hide_the_notice(documented):
    write(documented, {"a.py": "x = 0\n"})
    done = git_run(documented, "commit", "-q", "-m", "undo: cherry-pick: load")
    assert "`load_all`" in done.stderr


@pytest.mark.parametrize("settings", ["[graph]\ncommit_notice = false\n", "[retrieval]\nenabled = false\n"])
def test_none_with_the_setting_off(documented, settings):
    save(documented, {".wscontext/config.toml": settings})
    assert commit(documented, {"a.py": "x = 0\n"}) == "" and notices(documented) == []


def test_none_in_a_repository_that_is_not_set_up(documented):
    run_git(documented, "config", "--unset", "wscontext.capture")
    assert commit(documented, {"a.py": "x = 0\n"}) == "" and notices(documented) == []


def test_none_without_a_reflog(documented):
    run_git(documented, "config", "core.logAllRefUpdates", "false")
    shutil.rmtree(documented / ".git" / "logs")
    assert commit(documented, {"a.py": "x = 0\n"}) == "" and notices(documented) == []


def test_a_first_commit_and_a_commit_that_fixes_the_document_give_none(documented):
    assert commit(documented, {"a.py": "x = 0\n", "docs/guide.md": "# Guide\n"}) == ""
    run_git(documented, "checkout", "-q", "--orphan", "fresh")
    assert commit(documented, {"docs/guide.md": GUIDE}) == "" and notices(documented) == []
    assert all(e["ok"] for e in log_lines(StorePaths.resolve(documented), "git:post-commit"))


@pytest.mark.skipif(os.name == "nt", reason="Windows allows no such file name")
def test_no_control_character_reaches_the_terminal(documented):
    save(documented, {"docs/\x1b[31m.md": GUIDE, "docs/x\ny.md": GUIDE})
    out = commit(documented, {"a.py": "x = 0\n"})
    assert out == text(documented, "- docs/guide.md:3 `load_all`", "- docs/guide.md:3 `save_all`")


def test_the_stored_names_are_redacted_and_still_reported_once(documented):
    save(documented, {".wscontext/config.toml": '[redaction]\nextra_patterns = ["load_[a-z]+", "guide"]\n'})
    assert "- docs/guide.md:3 `load_all`" in commit(documented, {"a.py": "x = 0\n"})
    stored = commit_notices_path(StorePaths.resolve(documented)).read_text()
    assert "load_all" not in stored and "guide" not in stored and "save_all" in stored
    save(documented, {"a.py": CODE})
    assert commit(documented, {"a.py": "x = 0\n"}) == ""


def test_a_slow_git_gives_no_text_and_the_checkpoint_is_still_made(git_repo, tmp_path, commits_by):  # noqa: F811
    install(git_repo, write_launcher(tmp_path / "slow", SLOW_GIT))
    run_git(git_repo, "config", "wscontext.capture", "on")
    save(git_repo, {"a.py": CODE, "docs/guide.md": GUIDE})
    store = StorePaths.resolve(git_repo)
    activate(store, "s-1")
    commits_by("s-1")
    started = time.monotonic()
    assert commit(git_repo, {"a.py": "x = 0\n"}) == ""
    assert time.monotonic() - started < 30
    assert trailers(git_repo) == ["s-1"] and notices(git_repo) == []
    wait_log(store, "worker:git-checkpoint")
    assert checkpoint(store, head(git_repo)).session_ids == ["s-1"]
    assert all(e["ok"] for e in log_lines(store, "git:post-commit"))


def test_a_busy_state_file_gives_no_text_and_is_not_waited_for(documented, tmp_path):
    install(documented, write_launcher(tmp_path / "real-limit", NO_GRAPH_WORKER))
    path = commit_notices_path(StorePaths.resolve(documented))
    with FileLock(path.with_name(path.name + ".lock"), stale_after=60):
        assert commit(documented, {"a.py": "x = 0\n"}) == ""
    assert notices(documented) == []


def test_an_error_gives_no_text_and_is_logged(documented):
    store = StorePaths.resolve(documented)
    commit_notices_path(store).mkdir(parents=True)
    assert commit(documented, {"a.py": "x = 0\n"}) == ""
    assert log_lines(store, "git:post-commit")[-1]["ok"] is False


def test_two_commits_at_the_same_time_report_a_name_once(documented, tmp_path):
    other = tmp_path / "other"
    save(documented, {"b.py": "def only_here():\n    pass\n", "b.md": "`only_here`\n"})
    run_git(documented, "worktree", "add", "-q", str(other), "-b", "other")
    write(documented, {"a.py": "x = 0\n"})
    write(other, {"a.py": "x = 0\n", "b.py": "x = 0\n"})
    running = [subprocess.Popen(["git", "commit", "-q", "-m", "change"], cwd=root, stderr=subprocess.PIPE,
                                text=True) for root in (documented, other)]
    out = [p.communicate(timeout=60)[1] for p in running]
    assert [p.returncode for p in running] == [0, 0]
    for name in ("`load_all`", "`save_all`", "`only_here`"):
        assert "".join(out).count(name) == 1
    pairs = [tuple(pair) for notice in notices(documented) for pair in notice["names"]]
    assert sorted(pairs) == [("b.md", "only_here"), ("docs/guide.md", "load_all"),
                             ("docs/guide.md", "save_all")]


@pytest.mark.skipif(os.name == "nt", reason="the null device cannot be told apart there")
def test_a_hook_file_that_cannot_print_remembers_nothing(documented, launcher):
    path = documented / ".git" / "hooks" / "post-commit"
    write_hook(path, "").write_text(OLD_SHIM.format(launcher=launcher))
    assert commit(documented, {"a.py": "x = 0\n"}) == "" and notices(documented) == []


def test_a_session_start_renews_the_hook_file_of_0_10_0(documented, launcher):
    path = documented / ".git" / "hooks" / "post-commit"
    chained = write_hook(path.with_name("post-commit" + CHAINED_SUFFIX), "echo mine >&2\nexit 0\n")
    before = chained.read_bytes()
    old = OLD_SHIM.format(launcher=launcher)
    path.write_text(old)
    others = {p.name: p.read_bytes() for p in path.parent.iterdir() if p != path}
    start_session(documented)
    assert path.read_text() == old.replace(" 2>&1; fi", "; fi")
    assert {p.name: p.read_bytes() for p in path.parent.iterdir() if p != path} == others
    out = commit(documented, {"a.py": "x = 0\n"})
    assert out.startswith("mine\nwscontext: this commit") and chained.read_bytes() == before


def test_a_session_start_in_a_linked_worktree_renews_the_file_too(documented, launcher, tmp_path):
    path = documented / ".git" / "hooks" / "post-commit"
    path.write_text(OLD_SHIM.format(launcher=launcher))
    run_git(documented, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "wt")
    start_session(tmp_path / "wt")
    assert "2>&1" not in path.read_text()


def test_a_session_start_leaves_the_hook_file_of_another_tool(documented):
    path = write_hook(documented / ".git" / "hooks" / "post-commit",
                      'tool git-hook post-commit "$@" </dev/null >/dev/null 2>&1; fi\n')
    before = path.read_bytes()
    start_session(documented)
    assert path.read_bytes() == before
    path.unlink()
    start_session(documented)
    assert not path.exists()


def test_a_session_start_changes_nothing_with_an_own_hooks_folder(documented, launcher):
    old = OLD_SHIM.format(launcher=launcher)
    husky = write_hook(documented / ".husky" / "post-commit", "")
    unused = documented / ".git" / "hooks" / "post-commit"
    for path in (husky, unused):
        path.write_text(old)
    run_git(documented, "config", "core.hooksPath", ".husky")
    start_session(documented)
    assert husky.read_text() == old and unused.read_text() == old


@pytest.fixture
def data(documented, tmp_path):
    """A plugin data folder with a stable launcher of 0.10.0 and the hook files of 0.10.0 that name it.
    Its path has a quote and a space. The plugin it names is gone."""
    data = tmp_path / "it's data"
    write_hook(data / "bin" / "ctx", "").write_text(OLD_LAUNCHER)
    (data / "plugin-root").write_text((tmp_path / "gone").as_posix())
    install(documented, data / "bin" / "ctx")
    path = documented / ".git" / "hooks" / "post-commit"
    path.write_text(path.read_text().replace('"$@" </dev/null >/dev/null;', '"$@" </dev/null >/dev/null 2>&1;'))
    assert "2>&1" in path.read_text()
    return data


@pytest.mark.parametrize("plugin", ["gone", "not executable", "no record"])
def test_a_commit_and_a_push_are_silent_when_the_plugin_is_gone(documented, data, tmp_path, plugin):
    if plugin == "not executable":
        (tmp_path / "gone" / "bin").mkdir(parents=True)
        (tmp_path / "gone" / "bin" / "ctx").write_text("no program\n")
    elif plugin == "no record":
        (data / "plugin-root").unlink()
    stable = write_stable_launcher(data)
    install(documented, stable)
    write(documented, {"a.py": "x = 0\n"})
    git_run(tmp_path, "init", "-q", "--bare", "remote.git")
    # the other hooks throw their error output away
    for args in (["commit", "-q", "-m", "change"], ["push", "-q", str(tmp_path / "remote.git"), "HEAD"]):
        done = git_run(documented, *args)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    # a command says what is wrong, as before
    other = subprocess.run([*script_command(stable), "why", "a.py"], capture_output=True, text=True)
    assert other.returncode != 0 and other.stderr


def test_a_session_start_renews_the_stable_launcher_of_0_10_0(documented, data):
    path = data / "bin" / "ctx"
    mode = path.stat().st_mode
    start_session(documented)
    assert path.read_bytes() == STABLE_LAUNCHER != OLD_LAUNCHER.encode()
    assert path.stat().st_mode == mode and [p.name for p in path.parent.iterdir()] == ["ctx"]
    assert "2>&1" not in (documented / ".git" / "hooks" / "post-commit").read_text()
    assert commit(documented, {"a.py": "x = 0\n"}) == ""


def test_the_launcher_is_renewed_behind_a_hook_file_that_prints_already(documented, data):
    install(documented, data / "bin" / "ctx")
    start_session(documented)
    assert (data / "bin" / "ctx").read_bytes() == STABLE_LAUNCHER


def test_the_renewed_launcher_still_forwards_the_commit(documented, data, launcher):
    # `write_launcher` takes no plugin options, which the stable launcher adds
    write_hook(data.parent / "new" / "bin" / "ctx", f"shift 2\nexec '{launcher}' \"$@\"\n")
    (data / "plugin-root").write_text((data.parent / "new").as_posix())
    start_session(documented)
    assert "`load_all`" in commit(documented, {"a.py": "x = 0\n"})


def test_a_session_start_leaves_a_custom_launcher(documented, data):
    path = data / "bin" / "ctx"
    path.write_text(OLD_LAUNCHER + "# mine\n")
    before = path.stat().st_mtime_ns
    start_session(documented)
    assert path.read_text() == OLD_LAUNCHER + "# mine\n" and path.stat().st_mtime_ns == before


def test_a_second_session_start_writes_nothing(documented, data, monkeypatch):
    start_session(documented)
    monkeypatch.setattr("wscontext.githooks.install.atomic_write", lambda *a, **k: 1 / 0)
    monkeypatch.setattr("wscontext.githooks.install.git", lambda *a, **k: 1 / 0)
    renew_post_commit(documented, documented / ".git")


def test_a_hook_file_that_cannot_be_renewed_does_not_fail_the_session_start(documented, monkeypatch):
    from wscontext.capture import handlers
    monkeypatch.setattr(handlers, "renew_post_commit", lambda *a: 1 / 0)
    start_session(documented)


def test_the_commit_hook_loads_only_the_standard_library(documented):
    write(documented, {"a.py": "x = 0\n"})
    run_git(documented, "-c", "core.hooksPath=none", "commit", "-q", "-m", "change")
    code = ("import sys\nbefore = set(sys.modules)\n"
            "from wscontext.githooks import dispatch\n"
            "from wscontext.config import HookConfig\n"
            "from wscontext.githooks import handlers\n"
            "HookConfig.__init__.__defaults__ = (60_000,)\nhandlers.NOTICE_SECONDS = 60\n"
            "handlers.start.start_worker = lambda store: True\n"
            "assert dispatch.main(['post-commit']) == 0\n"
            "assert 'wscontext.graph.documents' in sys.modules\n"
            "new = {m.split('.')[0] for m in set(sys.modules) - before}\n"
            "print(sorted(new - set(sys.stdlib_module_names) - {'wscontext'}))")
    done = subprocess.run([sys.executable, "-c", code], cwd=documented, capture_output=True, text=True,
                          check=True)
    assert done.stdout.strip() == "[]" and "`load_all`" in done.stderr
