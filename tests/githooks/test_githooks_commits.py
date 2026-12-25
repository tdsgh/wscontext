import json
import sys
import time
from unittest.mock import ANY

from githook_support import (activate, checkpoint, commits_by, deactivate, edit, git_run,  # noqa: F401
                             head, isolated_git, launcher, log_lines, repo, trailers, wait_log, write_hook)

import pytest
from conftest import run_git, set_identity

from wscontext.capture.handlers import user_prompt_submit
from wscontext.capture.state import active_path, edits_path, read_json, worktree_key
from wscontext.config import load_config
from wscontext.githooks import dispatch, handlers
from wscontext.githooks.install import install
from wscontext.history.branch import HISTORY_REF, read_tip
from wscontext.store.paths import StorePaths


def _commit(repo, name: str, text: str = "x\n", *extra: str) -> str:
    (repo / name).write_text(text)
    run_git(repo, "add", name)
    run_git(repo, "commit", "-q", "-m", f"add {name}", *extra)
    return head(repo)


def _on_branch(repo, sha: str) -> bool:
    return git_run(repo, "cat-file", "-e", f"{HISTORY_REF}:records/checkpoints/{sha}.json") \
        .returncode == 0


def test_commit_a_session_makes_gets_trailer_and_checkpoint(repo, commits_by):
    store = StorePaths.resolve(repo)
    activate(store, "s-1")
    commits_by("s-1")
    sha = _commit(repo, "b.txt", "one\ntwo\n")
    assert trailers(repo) == ["s-1"]
    wait_log(store, "worker:git-checkpoint")
    rec = checkpoint(store, sha)
    assert rec.session_ids == ["s-1"] and rec.author == "t@example.com"
    assert (rec.files_changed, rec.insertions, rec.deletions) == (1, 2, 0)
    assert rec.rewritten_from is None and _on_branch(repo, sha)
    assert head(repo) == sha and run_git(repo, "status", "--porcelain") == ""
    assert all(e["ok"] for e in log_lines(store, "git:post-commit"))


def test_redacted_worktree_path_still_finds_the_active_session(repo, commits_by):
    # a rule matching the worktree path redacts the active.json key; lookups must follow
    (repo / ".wscontext").mkdir()
    (repo / ".wscontext" / "config.toml").write_text('[redaction]\nextra_patterns = ["repo$"]\n')
    store = StorePaths.resolve(repo)
    config = load_config(repo)
    activate(store, "s-1", config=config)
    commits_by("s-1")
    key = worktree_key(store, config)
    assert key.endswith("[REDACTED:custom-1]") and str(store.root) not in read_json(active_path(store))
    assert list(read_json(active_path(store))[key]) == ["s-1"]
    sha = _commit(repo, "b.txt")
    assert trailers(repo) == ["s-1"]
    wait_log(store, "worker:git-checkpoint")
    assert checkpoint(store, sha).session_ids == ["s-1"]
    deactivate(store, "s-1", config)
    assert read_json(active_path(store)) == {key: {}}


def test_commit_with_no_session_gets_neither(repo):
    store = StorePaths.resolve(repo)
    sha = _commit(repo, "b.txt")
    time.sleep(1)  # a spawned worker would have logged by now
    assert trailers(repo) == [] and checkpoint(store, sha) is None
    assert log_lines(store, "git:post-commit") and not log_lines(store, "worker:git-checkpoint")
    assert read_tip(store) is None


def test_finalized_session_is_not_linked_until_it_is_active_again(repo, commits_by):
    store = StorePaths.resolve(repo)
    activate(store, "s-old", minutes_ago=180)
    commits_by("s-old")
    _commit(repo, "b.txt")
    assert trailers(repo) == ["s-old"]  # it runs the commit, so it is not idle
    wait_log(store, "worker:sweep")  # the commit started it; it finalizes the idle session
    _commit(repo, "d.txt")
    assert trailers(repo) == []  # off the active list
    user_prompt_submit(store, load_config(repo), {"session_id": "s-old"})  # a prompt just now
    _commit(repo, "c.txt")
    assert trailers(repo) == ["s-old"]


def test_several_sessions_each_get_a_trailer_once(repo, commits_by):
    store = StorePaths.resolve(repo)
    activate(store, "s-a", minutes_ago=5)
    activate(store, "s-b")
    edit(store, "s-a", repo / "b.txt", "a\n")
    commits_by("s-b")
    _commit(repo, "b.txt", "a\nb\n")
    assert trailers(repo) == ["s-b", "s-a"]
    run_git(repo, "commit", "-q", "--amend", "--no-edit")
    assert trailers(repo) == ["s-b", "s-a"]


def test_editor_commit_is_linked_and_an_untouched_editor_still_aborts(repo, tmp_path, commits_by):
    store = StorePaths.resolve(repo)
    activate(store, "s-ed")
    commits_by("s-ed")
    editor = write_hook(tmp_path / "editor", 'printf "typed subject\\n" | cat - "$1" > "$1.new"'
                                             ' && mv "$1.new" "$1"\n')
    (repo / "b.txt").write_text("b\n")
    run_git(repo, "add", "b.txt")
    before = head(repo)
    aborted = git_run(repo, "commit", env={"GIT_EDITOR": "true"})
    assert aborted.returncode != 0 and head(repo) == before
    done = git_run(repo, "commit", env={"GIT_EDITOR": editor.as_posix()})
    assert done.returncode == 0, done.stderr
    assert git_run(repo, "log", "-1", "--format=%s").stdout.strip() == "typed subject"
    assert trailers(repo) == ["s-ed"]


def test_session_open_in_another_worktree_does_not_link(repo, tmp_path, commits_by):
    other = tmp_path / "other"
    run_git(repo, "worktree", "add", "-q", str(other), "-b", "other")
    activate(StorePaths.resolve(other), "s-other")
    _commit(repo, "b.txt")
    assert trailers(repo) == []
    commits_by("s-other")
    _commit(other, "c.txt")
    assert trailers(other) == ["s-other"]


def test_amend_writes_a_new_checkpoint_and_keeps_the_old(repo, commits_by):
    store = StorePaths.resolve(repo)
    activate(store, "s-1")
    commits_by("s-1")
    old = _commit(repo, "b.txt")
    wait_log(store, "worker:git-checkpoint")
    run_git(repo, "commit", "-q", "--amend", "-m", "reworded")
    new = head(repo)
    wait_log(store, "worker:git-rewrite")
    wait_log(store, "worker:git-checkpoint", 2)
    assert checkpoint(store, old).rewritten_from is None
    rec = checkpoint(store, new)
    assert rec.session_ids == ["s-1"] and rec.rewritten_from == old
    assert _on_branch(repo, old) and _on_branch(repo, new)


def test_rebase_writes_new_checkpoints_without_adding_the_current_session(repo, commits_by):
    store = StorePaths.resolve(repo)
    run_git(repo, "checkout", "-q", "-b", "feature")
    activate(store, "s-1")
    commits_by("s-1")
    picked = [_commit(repo, "f1.txt"), _commit(repo, "f2.txt")]
    wait_log(store, "worker:git-checkpoint", 2)
    deactivate(store, "s-1")
    activate(store, "s-2")
    commits_by("s-2")
    run_git(repo, "checkout", "-q", "main")
    _commit(repo, "m.txt")
    run_git(repo, "checkout", "-q", "feature")
    run_git(repo, "rebase", "-q", "main")
    wait_log(store, "worker:git-rewrite")
    rebased = run_git(repo, "rev-list", "--reverse", "main..feature").split()
    assert len(rebased) == 2 and not set(rebased) & set(picked)
    for old, new in zip(picked, rebased):
        assert trailers(repo, new) == ["s-1"]
        rec = checkpoint(store, new)
        assert rec.session_ids == ["s-1"] and rec.rewritten_from == old
        assert _on_branch(repo, new)


def test_existing_hook_runs_first_and_its_failure_still_fails_the_commit(git_repo, launcher, commits_by):
    hooks = git_repo / ".git" / "hooks"
    write_hook(hooks / "prepare-commit-msg",
               'echo "$@" >> "$(git rev-parse --git-dir)/original-ran"\n'
               '[ -f "$(git rev-parse --git-dir)/fail" ] && exit 3\nexit 0\n')
    install(git_repo, launcher)
    run_git(git_repo, "config", "wscontext.capture", "on")
    store = StorePaths.resolve(git_repo)
    activate(store, "s-1")
    commits_by("s-1")
    sha = _commit(git_repo, "b.txt")
    ran = (git_repo / ".git" / "original-ran").read_text()
    assert ran.startswith(".git/COMMIT_EDITMSG message") and trailers(git_repo) == ["s-1"]
    (git_repo / ".git" / "fail").write_text("")
    (git_repo / "c.txt").write_text("c\n")
    run_git(git_repo, "add", "c.txt")
    failed = git_run(git_repo, "commit", "-q", "-m", "blocked")
    assert failed.returncode != 0 and head(git_repo) == sha


def test_chained_post_rewrite_gets_the_same_input(git_repo, launcher, commits_by):
    hooks = git_repo / ".git" / "hooks"
    write_hook(hooks / "post-rewrite", 'cat > "$(git rev-parse --git-dir)/rewrite-input"\n')
    install(git_repo, launcher)
    run_git(git_repo, "config", "wscontext.capture", "on")
    store = StorePaths.resolve(git_repo)
    activate(store, "s-1")
    commits_by("s-1")
    old = _commit(git_repo, "b.txt")
    run_git(git_repo, "commit", "-q", "--amend", "-m", "again")
    assert (git_repo / ".git" / "rewrite-input").read_text() == f"{old} {head(git_repo)}\n"
    wait_log(store, "worker:git-rewrite")
    assert checkpoint(store, head(git_repo)).rewritten_from == old


def test_wscontext_failure_never_fails_a_commit(repo, launcher, commits_by):
    store = StorePaths.resolve(repo)
    activate(store, "s-1")
    commits_by("s-1")
    launcher.write_text("#!/bin/sh\nexit 9\n")
    _commit(repo, "b.txt")
    assert trailers(repo) == []
    launcher.unlink()
    _commit(repo, "c.txt")
    launcher.write_text(f"#!/bin/sh\nshift\nexec '{sys.executable}' -m wscontext.githooks.dispatch"
                        ' "$@"\n')
    launcher.chmod(0o755)
    # A store that cannot be written: every handler fails inside, the commit does not.
    (repo / ".git" / "wscontext" / "state" / "active.json").unlink()
    (repo / ".git" / "wscontext" / "state" / "active.json").mkdir()
    sha = _commit(repo, "d.txt")
    assert head(repo) == sha and trailers(repo) == []


def test_handler_errors_and_bad_input_exit_zero(repo, monkeypatch, commits_by):
    monkeypatch.chdir(repo)
    for argv in ([], ["nope"], ["prepare-commit-msg"], ["prepare-commit-msg", "/no/such/file"],
                 ["post-commit", "extra"]):
        assert dispatch.main(argv) == 0
    store = StorePaths.resolve(repo)
    activate(store, "s-1")
    commits_by("s-1")
    entry = dispatch.run("prepare-commit-msg", [str(repo / "missing")], "", cwd=repo)
    assert entry["ok"] is False and "FileNotFoundError" in entry["error"]
    assert "unknown git hook" in dispatch.run("nope", [], "", cwd=repo)["error"]
    assert log_lines(store, "git:nope")


def test_slow_handler_stops_at_time_budget(repo, monkeypatch):
    (repo / ".wscontext").mkdir()
    (repo / ".wscontext" / "config.toml").write_text("[hooks]\ntime_budget_ms = 100\n")
    monkeypatch.setitem(handlers.HANDLERS, "post-commit", lambda *a: time.sleep(3))
    started = time.monotonic()
    entry = dispatch.run("post-commit", [], "", cwd=repo)
    assert time.monotonic() - started < 2
    assert entry["ok"] is False and "timeout" in entry["error"]


def test_scissors_and_comments_count_as_empty():
    assert handlers._is_empty("\n# Please enter\n#\n", ("#",))
    assert handlers._is_empty("# ------------------------ >8 ------------------------\n"
                              "diff --git a/x b/x\n", ("#",))
    assert not handlers._is_empty("subject\n# comment\n", ("#",))
    assert not handlers._is_empty("; not a comment here\n", ("#",))
    assert handlers._is_empty("; comment\n", tuple(handlers.AUTO_COMMENT_CHARS))


def test_real_hook_environment_in_a_linked_worktree(git_repo, launcher, tmp_path, commits_by):
    """Git sets GIT_DIR and GIT_INDEX_FILE (here an index.lock) for the hooks and the worker."""
    write_hook(git_repo / ".git" / "hooks" / "prepare-commit-msg",
               'env | grep "^GIT_" > "$(git rev-parse --git-common-dir)/hook-env"\n')
    install(git_repo, launcher)
    run_git(git_repo, "config", "wscontext.capture", "on")
    wt = tmp_path / "wt"
    run_git(git_repo, "worktree", "add", "-q", str(wt), "-b", "side")
    main_head = head(git_repo)
    store = StorePaths.resolve(wt)
    assert store.local == StorePaths.resolve(git_repo).local
    activate(store, "s-wt")
    commits_by("s-wt")
    (wt / "a.txt").write_text("changed\n")
    run_git(wt, "commit", "-q", "-a", "-m", "from the worktree")
    sha = head(wt)
    env = dict(line.split("=", 1) for line in
               (git_repo / ".git" / "hook-env").read_text().splitlines())
    assert env["GIT_DIR"].endswith(".git/worktrees/wt")
    assert env["GIT_INDEX_FILE"].endswith("index.lock")
    wait_log(store, "worker:git-checkpoint")
    assert trailers(wt) == ["s-wt"] and checkpoint(store, sha).session_ids == ["s-wt"]
    assert _on_branch(git_repo, sha)
    assert head(wt) == sha and head(git_repo) == main_head
    for tree in (wt, git_repo):
        assert run_git(tree, "status", "--porcelain") == ""
        assert run_git(tree, "diff", "--cached", "--name-only") == ""


def _diverge(repo, active: str | None = None) -> None:
    """`main` and `feature` each carry one commit the other lacks."""
    run_git(repo, "checkout", "-q", "-b", "feature")
    _commit(repo, "f.txt")
    run_git(repo, "checkout", "-q", "main")
    _commit(repo, "m.txt")
    if active:
        activate(StorePaths.resolve(repo), active)


def test_merge_commit_a_session_makes_gets_a_checkpoint(repo, commits_by):
    store = StorePaths.resolve(repo)
    _diverge(repo, "s-1")
    commits_by("s-1")
    run_git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    sha = head(repo)
    assert trailers(repo) == ["s-1"]
    wait_log(store, "worker:git-checkpoint")
    rec = checkpoint(store, sha)
    assert rec.session_ids == ["s-1"] and rec.rewritten_from is None and _on_branch(repo, sha)
    assert all(e["ok"] for e in log_lines(store, "git:post-merge"))


def test_fast_forward_merge_writes_no_checkpoint(repo, commits_by):
    store = StorePaths.resolve(repo)
    run_git(repo, "checkout", "-q", "-b", "feature")
    theirs = _commit(repo, "f.txt", "x\n", "--trailer", "AI-Session: s-theirs")
    wait_log(store, "worker:git-checkpoint")  # their commit's own checkpoint
    run_git(repo, "checkout", "-q", "main")
    activate(store, "s-1")
    commits_by("s-1")
    run_git(repo, "merge", "-q", "feature")
    assert head(repo) == theirs
    time.sleep(1)
    assert log_lines(store, "git:post-merge") and len(log_lines(store, "worker:git-checkpoint")) == 1


def test_fast_forward_onto_a_merge_commit_writes_no_checkpoint(repo, commits_by):
    store = StorePaths.resolve(repo)
    run_git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "s.txt")
    run_git(repo, "checkout", "-q", "-b", "feature", "main")
    # someone else's merge commit whose first parent is our HEAD
    run_git(repo, "merge", "-q", "--no-ff", "-m", "their merge\n\nAI-Session: s-theirs", "side")
    theirs = head(repo)
    wait_log(store, "worker:git-checkpoint")  # their merge's own checkpoint
    run_git(repo, "checkout", "-q", "main")
    activate(store, "s-1")
    commits_by("s-1")
    run_git(repo, "merge", "-q", "feature")
    assert head(repo) == theirs and trailers(repo) == ["s-theirs"]
    time.sleep(1)
    assert len(log_lines(store, "git:post-merge")) == 2
    assert len(log_lines(store, "worker:git-checkpoint")) == 1


def test_squash_merge_writes_no_checkpoint_until_the_commit(repo, commits_by):
    store = StorePaths.resolve(repo)
    _diverge(repo, "s-1")
    commits_by("s-1")
    run_git(repo, "merge", "-q", "--squash", "feature")
    time.sleep(1)
    assert log_lines(store, "git:post-merge") and not log_lines(store, "worker:git-checkpoint")
    run_git(repo, "commit", "-q", "-m", "squashed")
    wait_log(store, "worker:git-checkpoint")
    assert checkpoint(store, head(repo)).session_ids == ["s-1"]


def test_merge_with_no_session_writes_no_checkpoint(repo):
    store = StorePaths.resolve(repo)
    _diverge(repo)
    run_git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    time.sleep(1)
    assert trailers(repo) == [] and checkpoint(store, head(repo)) is None
    assert log_lines(store, "git:post-merge") and not log_lines(store, "worker:git-checkpoint")


def test_post_commit_spawns_a_sweep_when_one_is_due(repo, monkeypatch):
    spawned = []
    monkeypatch.setattr(handlers, "spawn_worker", lambda args, cwd: spawned.append(args))
    store = StorePaths.resolve(repo)
    config = load_config(repo)
    handlers.post_commit(store, config, [], "")
    assert [a[0] for a in spawned] == ["sweep"]
    store.state.mkdir(parents=True, exist_ok=True)
    (store.state / "last_sweep").write_text(f"{time.time()}\n")
    handlers.post_commit(store, config, [], "")
    assert len(spawned) == 1  # swept today and nothing idle


def _graph_spawns(repo, monkeypatch, hook, args, graph=True):
    spawned = []
    monkeypatch.setattr(handlers, "spawn_worker",
                        lambda a, cwd, module="": spawned.append((a, module)))
    store = StorePaths.resolve(repo)
    if graph:
        store.index.mkdir(parents=True, exist_ok=True)
        (store.index / "graph.db").write_bytes(b"")
    handlers.HANDLERS[hook](store, load_config(repo), args, "")
    return [s for s in spawned if s[1] == "wscontext.graph.worker"], store


def test_branch_checkout_spawns_the_graph_worker(repo, monkeypatch):
    spawned, store = _graph_spawns(repo, monkeypatch, "post-checkout", ["a", "b", "1"])
    assert spawned == [(["refresh", str(store.root)], "wscontext.graph.worker")]


def test_file_checkout_spawns_no_graph_worker(repo, monkeypatch):
    assert _graph_spawns(repo, monkeypatch, "post-checkout", ["a", "b", "0"])[0] == []
    assert _graph_spawns(repo, monkeypatch, "post-checkout", [])[0] == []


def test_no_graph_file_spawns_no_graph_worker(repo, monkeypatch):
    assert _graph_spawns(repo, monkeypatch, "post-checkout", ["a", "b", "1"], graph=False)[0] == []
    assert _graph_spawns(repo, monkeypatch, "post-merge", ["0"], graph=False)[0] == []


def test_merge_spawns_the_graph_worker_including_squash_and_fast_forward(repo, monkeypatch):
    for args in (["0"], ["1"]):
        assert len(_graph_spawns(repo, monkeypatch, "post-merge", args)[0]) == 1


def test_real_branch_switch_and_merge_run_the_graph_worker(repo):
    store = StorePaths.resolve(repo)
    store.index.mkdir(parents=True, exist_ok=True)
    (store.index / "graph.db").write_bytes(b"")
    run_git(repo, "checkout", "-q", "-b", "feature")
    wait_log(store, "worker:graph")
    assert all(e["ok"] for e in log_lines(store, "git:post-checkout"))
    _commit(repo, "g.txt", "x\n")
    run_git(repo, "checkout", "-q", "main")
    wait_log(store, "worker:graph", 2)
    run_git(repo, "checkout", "-q", "main", "--", ".")  # file checkout
    time.sleep(1)
    assert len(log_lines(store, "worker:graph")) == 2
    run_git(repo, "merge", "-q", "feature")
    wait_log(store, "worker:graph", 3)
    assert log_lines(store, "git:post-merge")[-1]["ok"]


# --- which sessions took part in a commit ---

def _edits(store) -> dict:
    return read_json(edits_path(store))


def _stage_commit(repo, message: str = "work") -> str:
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", message)
    return head(repo)


def test_only_the_committing_session_is_linked(repo, commits_by):
    store = StorePaths.resolve(repo)
    activate(store, "s-1")
    activate(store, "s-open")
    commits_by("s-1")
    _commit(repo, "b.txt")
    assert trailers(repo) == ["s-1"]


def test_a_person_commits_the_files_of_one_session(repo):
    store = StorePaths.resolve(repo)
    activate(store, "s-1")
    activate(store, "s-open")
    edit(store, "s-1", repo / "src" / "b.txt", "b\n")
    edit(store, "s-open", repo / "other.txt", "o\n")
    run_git(repo, "add", "src")
    run_git(repo, "commit", "-q", "-m", "by hand")
    assert trailers(repo) == ["s-1"]
    wait_log(store, "worker:git-checkpoint")
    assert checkpoint(store, head(repo)).session_ids == ["s-1"]
    assert list(_edits(store)[str(store.root)]) == ["other.txt"]


def test_an_ended_session_is_linked_when_its_edit_is_committed_later(repo):
    store = StorePaths.resolve(repo)
    activate(store, "s-1")
    edit(store, "s-1", repo / "b.txt", "b\n")
    deactivate(store, "s-1")
    _stage_commit(repo)
    assert trailers(repo) == ["s-1"]


def test_files_nobody_edited_and_already_committed_edits_give_no_link(repo, commits_by):
    store = StorePaths.resolve(repo)
    activate(store, "s-1")
    edit(store, "s-1", repo / "b.txt", "b\n")
    _commit(repo, "hand.txt")
    assert trailers(repo) == []
    commits_by("s-1")
    _stage_commit(repo)
    assert trailers(repo) == ["s-1"] and _edits(store) == {}
    commits_by(None)
    _commit(repo, "b.txt", "changed by hand\n")
    assert trailers(repo) == []


def test_two_commits_of_one_edited_file_are_both_linked(repo):
    """What `git add -p` does: the first commit leaves a part of the edit in the working folder."""
    store = StorePaths.resolve(repo)
    edit(store, "s-1", repo / "a.txt", "one\n")
    run_git(repo, "add", "a.txt")
    (repo / "a.txt").write_text("one\ntwo\n")
    run_git(repo, "commit", "-q", "-m", "first part")
    assert trailers(repo) == ["s-1"]
    run_git(repo, "commit", "-q", "-a", "-m", "second part")
    assert trailers(repo) == ["s-1"] and _edits(store) == {}


def test_commit_all_and_commit_path_read_their_own_index(repo):
    store = StorePaths.resolve(repo)
    _commit(repo, "b.txt")
    edit(store, "s-a", repo / "a.txt", "a2\n")
    edit(store, "s-b", repo / "b.txt", "b2\n")
    run_git(repo, "add", "b.txt")
    run_git(repo, "commit", "-q", "-m", "a only", "a.txt")
    assert trailers(repo) == ["s-a"] and list(_edits(store)[str(store.root)]) == ["b.txt"]
    edit(store, "s-a", repo / "a.txt", "a3\n")
    run_git(repo, "commit", "-q", "-a", "-m", "all")
    assert sorted(trailers(repo)) == ["s-a", "s-b"] and _edits(store) == {}


def test_deleted_and_renamed_files_are_in_the_commit(repo):
    store = StorePaths.resolve(repo)
    edit(store, "s-1", repo / "a.txt", "a\nmore\n")
    run_git(repo, "mv", "a.txt", "moved.txt")
    _stage_commit(repo)
    assert trailers(repo) == ["s-1"] and _edits(store) == {}


def test_first_commit_links_the_session_that_edited(tmp_path, launcher):
    fresh = tmp_path / "fresh"
    run_git(tmp_path, "init", "-q", "-b", "main", str(fresh))
    set_identity(fresh)
    install(fresh, launcher)
    run_git(fresh, "config", "wscontext.capture", "on")
    store = StorePaths.resolve(fresh)
    edit(store, "s-1", fresh / "one.txt", "1\n")
    _stage_commit(fresh, "first")
    assert trailers(fresh) == ["s-1"] and _edits(store) == {}


def test_amend_by_a_person_adds_the_session_whose_edit_it_takes(repo):
    store = StorePaths.resolve(repo)
    edit(store, "s-1", repo / "b.txt", "b\n")
    _stage_commit(repo)
    edit(store, "s-2", repo / "c.txt", "c\n")
    run_git(repo, "add", "c.txt")
    run_git(repo, "commit", "-q", "--amend", "--no-edit")
    assert trailers(repo) == ["s-1", "s-2"] and _edits(store) == {}


def test_cherry_pick_by_a_person_keeps_the_link_and_adds_none(repo):
    store = StorePaths.resolve(repo)
    run_git(repo, "checkout", "-q", "-b", "feature")
    edit(store, "s-1", repo / "b.txt", "b\n")
    picked = _stage_commit(repo)
    activate(store, "s-open")
    run_git(repo, "checkout", "-q", "main")
    run_git(repo, "cherry-pick", picked)
    assert trailers(repo) == ["s-1"]


def test_merge_by_a_person_links_nobody_from_the_other_branch(repo):
    store = StorePaths.resolve(repo)
    _diverge(repo, "s-1")
    listed = {str(store.root): {"f.txt": {"s-1": "2026-01-01T00:00:00+00:00"}}}
    edits_path(store).write_text(json.dumps(listed))
    run_git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    assert trailers(repo) == [] and _edits(store) == {}


def test_merge_conflict_links_the_session_that_resolved_it(repo):
    store = StorePaths.resolve(repo)
    run_git(repo, "checkout", "-q", "-b", "feature")
    _commit(repo, "a.txt", "theirs\n")
    _commit(repo, "f.txt")
    run_git(repo, "checkout", "-q", "main")
    _commit(repo, "a.txt", "ours\n")
    assert git_run(repo, "merge", "feature").returncode != 0
    edit(store, "s-1", repo / "a.txt", "ours and theirs\n")
    _stage_commit(repo, "merged")
    assert len(run_git(repo, "rev-list", "--parents", "-1", "HEAD").split()) == 3
    assert trailers(repo) == ["s-1"] and _edits(store) == {}


def _conflict(repo, *command: str) -> None:
    """`command` stops on a conflict in a.txt between `main` and the checked-out `feature`."""
    run_git(repo, "checkout", "-q", "-b", "feature")
    _commit(repo, "a.txt", "theirs\n")
    run_git(repo, "checkout", "-q", "main")
    _commit(repo, "a.txt", "ours\n")
    run_git(repo, "checkout", "-q", "feature")
    assert git_run(repo, *command).returncode != 0


def _next_commit_by_a_person(repo) -> list[str]:
    _commit(repo, "a.txt", "by hand\n")
    return trailers(repo)


def test_merge_conflict_solved_with_one_side_leaves_no_edit_behind(repo):
    store = StorePaths.resolve(repo)
    _conflict(repo, "merge", "main")
    edit(store, "s-1", repo / "a.txt", "theirs, first try\n")
    (repo / "a.txt").write_text("theirs\n")
    _stage_commit(repo, "merged")
    assert len(run_git(repo, "rev-list", "--parents", "-1", "HEAD").split()) == 3
    assert _next_commit_by_a_person(repo) == []


@pytest.mark.parametrize("backend", ["merge", "apply"])
@pytest.mark.parametrize("solved", ["both\n", "ours\n"])
def test_rebase_conflict_leaves_no_edit_behind(repo, backend, solved):
    """`ours` is what `main` has: the commit becomes empty and the rebase drops it."""
    store = StorePaths.resolve(repo)
    run_git(repo, "config", "rebase.backend", backend)
    _conflict(repo, "rebase", "main")
    edit(store, "s-1", repo / "a.txt", solved)
    run_git(repo, "add", "a.txt")
    ended = git_run(repo, "rebase", "--continue", env={"GIT_EDITOR": "true"})
    if ended.returncode:
        run_git(repo, "rebase", "--skip")
    assert not store.git_dir.joinpath(f"rebase-{backend}").exists()
    assert _next_commit_by_a_person(repo) == []


@pytest.mark.parametrize("command", ["rebase", "merge"])
def test_open_edits_stay_listed_across_a_rebase_and_a_merge(repo, tmp_path, command):
    """Changed (set aside by --autostash), untracked and ignored files, and another worktree's."""
    (repo / ".wscontext").mkdir()
    (repo / ".wscontext" / "config.toml").write_text('[redaction]\nextra_patterns = ["acme"]\n')
    (repo / ".gitignore").write_text("build/\n*.loc\nacme-out/\n")
    for name in ("open.txt", "acme.txt"):
        (repo / name).write_text("x\n")
    _stage_commit(repo, "start")
    other = tmp_path / "other"
    run_git(repo, "worktree", "add", "-q", str(other), "-b", "other")
    _diverge(repo)
    run_git(repo, "checkout", "-q", "feature")
    store = StorePaths.resolve(repo)
    names = ["open.txt", "acme.txt", "new.txt", "new/deep.txt", "build/out.txt", "x.loc",
             "acme-out/x.txt"]
    for name in names:
        edit(store, "s-1", repo / name, "edited\n")
    edit(store, "s-1", other / "a.txt", "edited there\n")
    before = _edits(store)
    key = worktree_key(store, load_config(repo))
    assert len(before[key]) == len(names) and len(before) == 2
    done = {"s-1": "2026-01-01T00:00:00+00:00"}
    before[str(StorePaths.resolve(other).root)]["m.txt"] = done  # the same entry, not ours to drop
    stale = json.loads(json.dumps(before))
    stale[key]["m.txt"] = done
    edits_path(store).write_text(json.dumps(stale))
    run_git(repo, command, "--autostash", "main")
    assert (repo / "open.txt").read_text() == "edited\n"
    assert _edits(store) == before


def _stash_repo(repo) -> StorePaths:
    """`feature` is checked out, `main` is ahead, and the redactor changes the name acme.txt."""
    (repo / ".wscontext").mkdir()
    (repo / ".wscontext" / "config.toml").write_text('[redaction]\nextra_patterns = ["acme"]\n')
    (repo / "acme.txt").write_text("x\n")
    _stage_commit(repo, "start")
    _diverge(repo)
    run_git(repo, "checkout", "-q", "feature")
    return StorePaths.resolve(repo)


@pytest.mark.parametrize("command", ["rebase", "merge"])
@pytest.mark.parametrize("name, options", [("a.txt", []), ("acme.txt", []), ("new.txt", ["-u"]),
                                           ("acme-new.txt", ["-u"])])
def test_a_stashed_edit_is_linked_after_a_rebase_or_a_merge(repo, command, name, options):
    store = _stash_repo(repo)
    edit(store, "s-1", repo / name, "edited\n")
    run_git(repo, "stash", *options)
    run_git(repo, "pack-refs", "--all")  # as `git gc` does: no refs/stash file is left
    run_git(repo, command, "main")
    run_git(repo, "stash", "pop")
    _stage_commit(repo)
    assert trailers(repo) == ["s-1"] and _edits(store) == {}


@pytest.mark.parametrize("command", ["rebase", "merge"])
@pytest.mark.parametrize("options", [[], ["-u"]])
def test_an_older_stash_entry_keeps_its_edit_listed(repo, command, options):
    store = _stash_repo(repo)
    edit(store, "s-1", repo / ("new.txt" if options else "a.txt"), "edited\n")
    run_git(repo, "stash", *options)
    edit(store, "s-2", repo / "acme.txt", "edited\n")
    run_git(repo, "stash")
    run_git(repo, command, "main")
    run_git(repo, "stash", "pop", "stash@{1}")
    _stage_commit(repo)
    assert trailers(repo) == ["s-1"]
    run_git(repo, "stash", "pop")
    _stage_commit(repo)
    assert trailers(repo) == ["s-2"] and _edits(store) == {}


def test_an_unreadable_stash_drops_no_edit(repo):
    store = _stash_repo(repo)
    edit(store, "s-1", repo / "a.txt", "edited\n")
    run_git(repo, "stash")
    before = _edits(store)
    stash = run_git(repo, "rev-parse", "refs/stash").strip()
    (repo / ".git" / "objects" / stash[:2] / stash[2:]).unlink()
    run_git(repo, "merge", "main")
    assert log_lines(store, "git:post-merge")[-1]["ok"] is False
    assert len(run_git(repo, "rev-list", "--parents", "-1", "HEAD").split()) == 3
    assert _edits(store) == before


def test_git_runs_for_the_stash_only_when_there_is_one(repo, monkeypatch):
    store = StorePaths.resolve(repo)
    calls = []
    run = handlers.git_bytes
    monkeypatch.setattr(handlers, "git_bytes", lambda *a, **k: calls.append(a) or run(*a, **k))
    assert handlers._stashed(store) == set() and calls == []
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text("stashed\n")
        run_git(repo, "add", name)
        run_git(repo, "stash")
    assert {"a.txt", "b.txt"} <= handlers._stashed(store) and len(calls) == 1
    for name in ("new.txt", "newer.txt"):  # entries that hold only an untracked file
        (repo / name).write_text("stashed\n")
        run_git(repo, "stash", "-u")
    assert {"a.txt", "b.txt", "new.txt", "newer.txt"} <= handlers._stashed(store) and len(calls) == 3
    run_git(repo, "stash", "clear")
    assert handlers._stashed(store) == set() and len(calls) == 3


def test_amend_leaves_edits_outside_the_commit_on_the_list(repo):
    store = StorePaths.resolve(repo)
    _commit(repo, "b.txt")
    listed = {str(store.root): {"a.txt": {"s-1": "2026-01-01T00:00:00+00:00"}}}
    edits_path(store).parent.mkdir(parents=True, exist_ok=True)
    edits_path(store).write_text(json.dumps(listed))
    run_git(repo, "commit", "-q", "--amend", "-m", "again")
    assert _edits(store) == listed


def test_edits_in_a_linked_worktree_link_there_in_both_directions(repo, tmp_path):
    other = tmp_path / "other"
    run_git(repo, "worktree", "add", "-q", str(other), "-b", "other")
    main_store, other_store = StorePaths.resolve(repo), StorePaths.resolve(other)
    edit(main_store, "s-main", other / "a.txt", "from main\n")
    edit(other_store, "s-other", repo / "a.txt", "from other\n")
    _stage_commit(repo)
    assert trailers(repo) == ["s-other"]
    assert _edits(main_store) == {str(other_store.root): {"a.txt": ANY}}
    _stage_commit(other)
    assert trailers(other) == ["s-main"] and _edits(main_store) == {}


def test_a_session_commits_in_another_worktree_of_the_clone(repo, tmp_path, commits_by):
    other = tmp_path / "other"
    run_git(repo, "worktree", "add", "-q", str(other), "-b", "other")
    activate(StorePaths.resolve(repo), "s-main")
    commits_by("s-main")
    _commit(other, "c.txt")
    assert trailers(other) == ["s-main"]


def test_a_session_of_another_repository_or_an_unsafe_name_is_ignored(repo, commits_by):
    activate(StorePaths.resolve(repo), "s-open")
    for sid in ("s-elsewhere", "../x", "a b", ""):
        commits_by(sid)
        _commit(repo, "b.txt", f"{sid}\n")
        assert trailers(repo) == []


def test_an_edited_path_the_redactor_changes_is_still_found(repo):
    (repo / ".wscontext").mkdir()
    (repo / ".wscontext" / "config.toml").write_text('[redaction]\nextra_patterns = ["acme"]\n')
    store = StorePaths.resolve(repo)
    for sid in ("s-1", "s-2"):
        edit(store, sid, repo / "acme-é.txt", f"{sid}\n")
    assert "acme" not in edits_path(store).read_text()
    [sessions] = _edits(store)[worktree_key(store, load_config(repo))].values()
    assert list(sessions) == ["s-1", "s-2"]
    _stage_commit(repo)
    assert trailers(repo) == ["s-1", "s-2"] and _edits(store) == {}


def test_edits_during_a_rebase_stay_on_the_list(repo):
    store = StorePaths.resolve(repo)
    _commit(repo, "b.txt")
    edit(store, "s-1", repo / "b.txt", "edited\n")
    (repo / ".git" / "rebase-merge").mkdir()
    before = _edits(store)
    _stage_commit(repo)
    (repo / ".git" / "rebase-merge").rmdir()
    assert trailers(repo) == [] and _edits(store) == before


def test_an_edit_made_again_while_the_list_is_cleaned_stays(repo, monkeypatch):
    store, config = StorePaths.resolve(repo), load_config(repo)
    edit(store, "s-1", repo / "b.txt", "b\n")
    run_git(repo, "add", "b.txt")
    run_git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "no hooks")
    monkeypatch.setattr(handlers, "spawn_worker", lambda *a, **k: None)
    drop = handlers.drop_edits

    def edit_then_drop(*args) -> None:
        edit(store, "s-1", repo / "b.txt", "again\n")
        drop(*args)

    monkeypatch.setattr(handlers, "drop_edits", edit_then_drop)
    handlers.post_commit(store, config, [], "")
    assert list(_edits(store)[str(store.root)]["b.txt"]) == ["s-1"]


def test_no_extra_git_call_when_no_listed_edit_is_in_the_commit(repo, monkeypatch):
    store, config = StorePaths.resolve(repo), load_config(repo)
    edit(store, "s-1", repo / "b.txt", "b\n")
    monkeypatch.setattr(handlers, "spawn_worker", lambda *a, **k: None)
    calls = []
    run = handlers.git_bytes
    monkeypatch.setattr(handlers, "git_bytes", lambda *a, **k: calls.append(a) or run(*a, **k))
    monkeypatch.setattr(handlers, "git", lambda *a, **k: calls.append(a))
    handlers.post_commit(store, config, [], "")
    assert len(calls) == 1 and "log" in calls[0]
