"""`ctx uninstall --data` (D4): preview, token, deletion. Every repository here is a throwaway."""

import json
import os
import stat
import time
from pathlib import Path

import pytest
from cli_support import World, add_session, checkpoint, isolated_git, spawned, world  # noqa: F401
from conftest import run_git, set_identity

from wscontext.capture import dispatch
from wscontext.capture.state import active_path, update_json
from wscontext.cli import uninstall
from wscontext.cli.main import main
from wscontext.config import Config
from wscontext.githooks import dispatch as githook
from wscontext.graph import worker as graph_worker
from wscontext.history import sync
from wscontext.history.branch import HISTORY_REF, LEGACY_REF, commit_paths
from wscontext.logs import now_iso
from wscontext.store.paths import StorePaths

OLD = time.time() - 30 * 86400


def link_folder(link: Path, target: Path) -> None:
    """A folder link: a junction on Windows, which needs no privilege, else a symlink."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
            for p in sorted(root.rglob("*"))}


def token_of(out: str) -> str:
    return out.rsplit("--offer ", 1)[1].strip()


def preview(world: World, capsys) -> str:
    code, out, err = world.ctx(capsys, "uninstall", "--data")
    assert code == 0, err
    return out


def delete(world: World, capsys, token: str) -> tuple[int, str, str]:
    return world.ctx(capsys, "uninstall", "--data", "--offer", token)


def wscontext_refs(repo: Path) -> list[str]:
    return [r for r in run_git(repo, "for-each-ref", "--format=%(refname)").split()
            if "wscontext" in r]


def wscontext_files(repo: Path) -> list[str]:
    return [p.relative_to(repo / ".git").as_posix() for p in (repo / ".git").rglob("*")
            if "wscontext" in p.name]


def add_remote(world: World, tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    run_git(tmp_path, "init", "-q", "--bare", str(bare))
    run_git(world.repo, "remote", "add", "origin", str(bare))
    return bare


def share(world: World) -> None:
    run_git(world.repo, "push", "-q", "origin", f"{HISTORY_REF}:{HISTORY_REF}")
    sync.fetch_tracking(world.store, "origin")


def more(world: World, sid: str) -> None:
    commit_paths(world.store, add_session(world.store, sid), f"session {sid}")


def set_up(world: World, tmp_path: Path, capsys) -> None:
    """`ctx init`, and the graph worker it starts, which `spawned` keeps from running."""
    assert world.ctx(capsys, "init", "--launcher", str(tmp_path / "ctx"))[0] == 0
    assert graph_worker.main(["refresh", str(world.repo)]) == 0


def mark_active(world: World, sid: str, started: str) -> None:
    update_json(active_path(world.store),
                lambda d: d.setdefault(str(world.repo), {}).update({sid: started}), Config())


def test_plain_uninstall_keeps_the_data_and_says_how_to_delete_it(world, capsys):
    code, out, _ = world.ctx(capsys, "uninstall")
    assert code == 0
    assert "captured data kept: 1 session, " in out and str(world.store.local) in out
    assert "`ctx uninstall --data`" in out
    assert (world.store.records / "sessions" / "sess-one.json").is_file()


def test_plain_uninstall_creates_no_store(git_repo, monkeypatch, capsys):
    monkeypatch.chdir(git_repo)
    assert main(["uninstall"]) == 0
    assert "no captured data" in capsys.readouterr().out
    assert not (git_repo / ".git" / "wscontext").exists()


def test_preview_changes_nothing_and_counts(world, capsys):
    checkpoint(world.store, world.c1, ["sess-one"])
    run = world.store.records / "decisions" / "sess-one" / "r1.json"
    run.parent.mkdir(parents=True)
    run.write_text(json.dumps({"decisions": [{}, {}]}), encoding="utf-8")
    before = snapshot(world.repo)
    out = preview(world, capsys)
    assert snapshot(world.repo) == before
    for line in ("sessions: 1", "commit links: 1", "decision records: 2", "On no remote: 1 session.",
                 "lost for good", HISTORY_REF, "--offer "):
        assert line in out
    assert preview(world, capsys) == out  # the token is stable
    data = json.loads(world.ctx(capsys, "uninstall", "--data", "--json")[1])
    assert data["token"] == token_of(out) and data["sessions_on_no_remote"] == 1
    assert snapshot(world.repo) == before


def test_an_old_token_is_refused(world, capsys):
    token = token_of(preview(world, capsys))
    more(world, "sess-two")
    before = snapshot(world.repo)
    code, _, err = delete(world, capsys, token)
    assert code == 1 and "changed" in err
    assert snapshot(world.repo) == before


def test_deletion_leaves_no_file_and_no_ref_and_hooks_bring_nothing_back(world, tmp_path, capsys):
    repo = world.repo
    set_up(world, tmp_path, capsys)
    run_git(repo, "add", ".wscontext/config.toml", "CLAUDE.md")
    run_git(repo, "commit", "-q", "--no-verify", "-m", "set up")
    committed = (repo / ".wscontext" / "config.toml").read_bytes()
    add_remote(world, tmp_path)
    share(world)
    run_git(repo, "update-ref", LEGACY_REF, HISTORY_REF)
    run_git(repo, "update-ref", "refs/remotes/origin/wscontext/history", HISTORY_REF)
    run_git(repo, "update-ref", "refs/remotes/origin/wscontext/mine", "HEAD")  # not ours
    run_git(repo, "pack-refs", "--all")
    run_git(repo, "update-ref", "refs/wscontext/remotes/origin/legacy-history", HISTORY_REF)

    code, out, err = delete(world, capsys, token_of(preview(world, capsys)))
    assert code == 0, out + err
    assert "deleted: 1 session" in out and "git gc --prune=now" in out
    assert wscontext_refs(repo) == ["refs/remotes/origin/wscontext/mine"]
    run_git(repo, "update-ref", "-d", "refs/remotes/origin/wscontext/mine")
    assert not (repo / ".git" / "wscontext").exists()
    assert wscontext_files(repo) == []
    assert (repo / ".wscontext" / "config.toml").read_bytes() == committed
    assert not (repo / "CLAUDE.md").exists()  # it held the block only

    for event in ("session-start", "user-prompt-submit", "stop", "session-end"):
        dispatch.run(event, json.dumps({"session_id": "later", "cwd": str(repo), "prompt": "x"}))
    githook.run("post-commit", [], "", cwd=repo)
    assert not (repo / ".git" / "wscontext").exists()

    code, out, _ = world.ctx(capsys, "uninstall", "--data")
    assert code == 0 and "no captured data left" in out
    code, out, _ = delete(world, capsys, "0" * 8)
    assert code == 0 and "no captured data left" in out
    assert not (repo / ".git" / "wscontext").exists()


def test_the_remote_history_is_unchanged(world, tmp_path, capsys):
    bare = add_remote(world, tmp_path)
    share(world)
    sha = run_git(bare, "rev-parse", HISTORY_REF)
    assert delete(world, capsys, token_of(preview(world, capsys)))[0] == 0
    assert run_git(bare, "rev-parse", HISTORY_REF) == sha


def test_unshared_sessions_are_counted(world, tmp_path, capsys):
    add_remote(world, tmp_path)
    more(world, "sess-two")
    share(world)
    record = world.store.records / "sessions" / "sess-two.json"
    record.write_bytes(record.read_bytes() + b" \n")  # newer than what the remote has
    more(world, "sess-three")
    out = preview(world, capsys)
    assert "sessions: 3" in out
    assert "On no remote: 1 session." in out
    assert "On a remote only in part: 1 session." in out
    run_git(world.repo, "remote", "remove", "origin")
    assert "On no remote: 3 sessions." in preview(world, capsys)  # a stale copy proves nothing


def test_linked_worktrees_lose_the_store_together(world, tmp_path, monkeypatch, capsys):
    other = tmp_path / "other tree"
    run_git(world.repo, "worktree", "add", "-q", "-b", "other", str(other))
    monkeypatch.chdir(other)
    code, out, err = delete(world, capsys, token_of(preview(world, capsys)))
    assert code == 0, out + err
    assert not world.store.local.exists() and wscontext_refs(world.repo) == []


def test_an_active_session_refuses_and_is_named(world, capsys):
    token = token_of(preview(world, capsys))
    mark_active(world, "sess-live", now_iso())  # starts between the preview and the deletion
    before = snapshot(world.repo)
    code, _, err = delete(world, capsys, token)
    assert code == 1 and "session sess-live" in err and "Nothing has changed" in err
    assert snapshot(world.repo) == before
    assert "would be refused now" in preview(world, capsys)


def test_an_idle_session_does_not_refuse(world, capsys):
    mark_active(world, "sess-dead", "2020-01-01T00:00:00+00:00")
    assert delete(world, capsys, token_of(preview(world, capsys)))[0] == 0


@pytest.mark.parametrize("name", ["state/locks/worker-sess-one.lock", "state/locks/githooks.lock",
                                  "state/locks/sweep.lock", "index/index.lock", "index/graph.lock",
                                  "index/graph.worker", "index/distill.worker"])
def test_a_held_lock_refuses_and_a_stale_one_does_not(world, capsys, name):
    lock = world.store.local.joinpath(*name.split("/"))
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("1 1\n", encoding="utf-8")
    token = token_of(preview(world, capsys))
    code, _, err = delete(world, capsys, token)
    assert code == 1 and f"a worker holds {name}" in err
    assert world.store.records.is_dir()
    os.utime(lock, (OLD, OLD))
    assert delete(world, capsys, token)[0] == 0


def test_deleting_waits_for_the_graph_worker_that_init_started(world, tmp_path, capsys):
    assert world.ctx(capsys, "init", "--launcher", str(tmp_path / "ctx"))[0] == 0
    code, _, err = delete(world, capsys, token_of(preview(world, capsys)))
    assert code == 1 and "a worker holds index/graph.worker. Wait for it" in err
    assert graph_worker.main(["refresh", str(world.repo)]) == 0
    assert (world.store.index / "graph.db").is_file()
    code, out, err = delete(world, capsys, token_of(preview(world, capsys)))
    assert code == 0, out + err
    # a worker that comes up only now finds capture off
    assert graph_worker.main(["refresh", str(world.repo)]) == 0
    assert not world.store.local.exists()


def test_the_claim_of_a_0_7_0_distill_worker_holds_as_long_as_it_did_there(world, capsys):
    """Its default timeout of 300 s and the 120 s of slack 0.7.0 gave a run."""
    claim = world.store.index / "distill.worker"
    claim.parent.mkdir(parents=True, exist_ok=True)
    claim.write_text("1 1\n", encoding="utf-8")
    token = token_of(preview(world, capsys))
    os.utime(claim, (time.time() - 380,) * 2)
    code, _, err = delete(world, capsys, token)
    assert code == 1 and "a worker holds index/distill.worker" in err
    os.utime(claim, (time.time() - 430,) * 2)
    assert delete(world, capsys, token)[0] == 0


def test_a_lock_taken_while_capture_is_switched_off_still_refuses(world, monkeypatch, capsys):
    token = token_of(preview(world, capsys))
    real = uninstall._switch_off

    def racing(store):
        line = real(store)
        lock = store.state / "locks" / "githooks.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("1 1\n", encoding="utf-8")
        return line

    monkeypatch.setattr(uninstall, "_switch_off", racing)
    code, _, err = delete(world, capsys, token)
    assert code == 1 and "Capture is off now" in err
    assert (world.store.records / "sessions" / "sess-one.json").is_file()
    assert HISTORY_REF in wscontext_refs(world.repo)


@pytest.mark.parametrize("content", ["{not json", "[1]", '{"w": 1}', '{"w": {"s": "?"}}'])
def test_an_unreadable_session_list_refuses(world, capsys, content):
    token = token_of(preview(world, capsys))
    active_path(world.store).parent.mkdir(parents=True, exist_ok=True)
    active_path(world.store).write_text(content, encoding="utf-8")
    before = snapshot(world.repo)
    for argv in (["uninstall", "--data"], ["uninstall", "--data", "--offer", token]):
        code, _, err = world.ctx(capsys, *argv)
        assert code == 1 and "nothing was deleted" in err
    assert snapshot(world.repo) == before


def test_an_unreadable_ref_refuses(world, capsys):
    (world.repo / ".git" / "refs" / "wscontext" / "history").write_text("garbage\n", encoding="utf-8")
    code, _, err = world.ctx(capsys, "uninstall", "--data")
    assert code == 1 and "nothing was deleted" in err
    assert world.store.records.is_dir()


def test_links_inside_the_store_are_removed_and_their_targets_kept(world, tmp_path, capsys):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    link_folder(world.store.raw / "elsewhere", outside)
    out = preview(world, capsys)
    assert "only the link is removed" in out
    assert delete(world, capsys, token_of(out))[0] == 0
    assert not world.store.local.exists()
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_a_linked_store_folder_loses_the_link_only(world, tmp_path, capsys):
    moved = tmp_path / "moved store"
    os.rename(world.store.local, moved)
    link_folder(world.store.local, moved)
    kept = snapshot(moved)
    out = preview(world, capsys)
    assert "the files there stay" in out and "lost for good" not in out
    code, out, err = delete(world, capsys, token_of(out))
    assert code == 0, out + err
    assert not os.path.lexists(world.store.local) and wscontext_refs(world.repo) == []
    assert snapshot(moved) == kept


def test_read_only_files_are_deleted(world, capsys):
    record = world.store.records / "sessions" / "sess-one.json"
    os.chmod(record, stat.S_IREAD)
    os.chmod(record.parent, stat.S_IREAD | stat.S_IEXEC)
    code, out, err = delete(world, capsys, token_of(preview(world, capsys)))
    assert code == 0, out + err
    assert not world.store.local.exists()


def test_a_failure_half_way_is_reported_and_a_second_run_finishes(world, monkeypatch, capsys):
    real = os.unlink

    def held(path, *args, **kwargs):
        if str(path).endswith("sess-one.json"):
            raise PermissionError(13, "in use")
        return real(path, *args, **kwargs)

    token = token_of(preview(world, capsys))
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", held)
        code, out, _ = delete(world, capsys, token)
    assert code == 1 and "not finished" in out and "sess-one.json" in out
    assert HISTORY_REF in wscontext_refs(world.repo)
    out = preview(world, capsys)
    assert "sessions: 1" in out
    assert delete(world, capsys, token_of(out))[0] == 0
    assert not world.store.local.exists() and wscontext_refs(world.repo) == []


def test_a_write_during_the_deletion_is_reported(world, monkeypatch, capsys):
    real = uninstall._delete_refs

    def late(store, refs):
        (store.logs).mkdir(parents=True)
        (store.logs / "hooks.jsonl").write_text("{}\n", encoding="utf-8")
        return real(store, refs)

    token = token_of(preview(world, capsys))
    monkeypatch.setattr(uninstall, "_delete_refs", late)
    code, out, _ = delete(world, capsys, token)
    assert code == 1 and "wrote again" in out


def test_paths_with_spaces_and_non_ascii_names(git_repo, tmp_path, monkeypatch, capsys):
    repo = tmp_path / "проект with space é"
    run_git(tmp_path, "clone", "-q", str(git_repo), str(repo))
    set_identity(repo)
    monkeypatch.chdir(repo)
    store = StorePaths.resolve(repo)
    commit_paths(store, add_session(store, "sess-one"), "session")
    assert main(["uninstall", "--data"]) == 0
    token = token_of(capsys.readouterr().out)
    assert main(["uninstall", "--data", "--offer", token]) == 0
    assert not store.local.exists() and wscontext_refs(repo) == []


def test_a_settings_file_that_was_never_committed_goes_too(world, tmp_path, capsys):
    set_up(world, tmp_path, capsys)
    folder = world.repo / ".wscontext"
    out = preview(world, capsys)
    assert "It also deletes .wscontext/config.toml" in out
    with (folder / "config.toml").open("a", encoding="utf-8") as f:
        f.write("# mine\n")
    code, _, err = delete(world, capsys, token_of(out))  # the preview did not show this content
    assert code == 1 and "changed" in err and (folder / "config.toml").is_file()
    (folder / "notes.txt").write_text("keep", encoding="utf-8")
    code, out, err = delete(world, capsys, token_of(preview(world, capsys)))
    assert code == 0, out + err
    assert "left for you to delete: .wscontext/notes.txt" in out
    assert "other committed files are unchanged" in out  # the CLAUDE.md block was removed
    assert [p.name for p in folder.iterdir()] == ["notes.txt"]


def test_a_changed_committed_settings_file_stays(world, tmp_path, capsys):
    set_up(world, tmp_path, capsys)
    run_git(world.repo, "add", ".wscontext/config.toml")
    run_git(world.repo, "commit", "-q", "--no-verify", "-m", "set up")
    settings = world.repo / ".wscontext" / "config.toml"
    settings.write_bytes(settings.read_bytes() + b"# mine\n")
    content = settings.read_bytes()
    out = preview(world, capsys)
    assert "also deletes" not in out
    assert delete(world, capsys, token_of(out))[0] == 0
    assert settings.read_bytes() == content


def test_a_session_that_ended_after_a_plain_uninstall_does_not_refuse(world, capsys):
    payload = json.dumps({"session_id": "sess-live", "cwd": str(world.repo)})
    run_git(world.repo, "config", "wscontext.capture", "on")
    mark_active(world, "sess-live", now_iso())
    assert world.ctx(capsys, "uninstall")[0] == 0
    token = token_of(preview(world, capsys))
    assert delete(world, capsys, token)[0] == 1
    dispatch.run("SessionEnd", payload)
    code, out, err = delete(world, capsys, token)
    assert code == 0, out + err
    assert not world.store.local.exists()


def test_offer_needs_data(world, capsys):
    code, _, err = world.ctx(capsys, "uninstall", "--offer", "x")
    assert code == 1 and "--data" in err
