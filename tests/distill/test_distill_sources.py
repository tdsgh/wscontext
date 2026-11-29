import json

import pytest
from conftest import run_git
from distill_support import add_document, add_session, config, fake_claude, store  # noqa: F401

from wscontext.capture.state import active_path
from wscontext.config import Config, SyncConfig
from wscontext.distill.run import distill
from wscontext.distill.sources import file_sections, find, pending
from wscontext.history import sync
from wscontext.history.branch import commit_paths
from wscontext.store.decisions import source_key
from wscontext.store.paths import StorePaths


def _ended(n: int) -> str:
    return f"2026-01-01T{n // 60:02d}:{n % 60:02d}:00Z"


def test_backlog_is_the_newest_finished_sessions(store):
    for n in range(35):
        add_session(store, f"s-{n:02d}", ended=_ended(n))
    found = pending(store, config())
    assert [s.id for s in found] == [f"s-{n:02d}" for n in range(34, -1, -1)]
    assert [s.id for s in found if s.automatic] == [f"s-{n:02d}" for n in range(34, 4, -1)]
    auto = pending(store, config(), automatic_only=True)
    assert [s.id for s in auto] == [f"s-{n:02d}" for n in range(34, 4, -1)]
    s = found[0]
    assert (s.kind, s.date, s.title) == ("session", _ended(34), "pick a lock for the store")
    assert s.chars > 0


def test_backlog_limit_is_a_setting(store):
    for n in range(5):
        add_session(store, f"s-{n}", ended=_ended(n))
    assert [s.id for s in pending(store, config(backlog_sessions=2), automatic_only=True)] \
        == ["s-4", "s-3"]


def test_open_session_is_never_pending(store):
    add_session(store, "s-running", ended=None)
    add_session(store, "s-resumed")
    active_path(store).parent.mkdir(parents=True, exist_ok=True)
    active_path(store).write_text(json.dumps({str(store.root): {"s-resumed": _ended(0)}}))
    assert pending(store, config()) == []
    for sid in ("s-running", "s-resumed"):
        with pytest.raises(LookupError, match="still open"):
            find(store, config(), sid)


def test_session_without_a_stored_copy_is_not_pending(store):
    add_session(store, "s-1")[1].unlink()
    assert pending(store, config()) == []


def test_distilled_session_is_not_pending(store):
    add_session(store, "s-1")
    add_session(store, "s-2", ended=_ended(1))
    [source] = [s for s in pending(store, config()) if s.id == "s-1"]
    distill(store, config(), source)
    assert [s.id for s in pending(store, config())] == ["s-2"]


def test_section_pending_until_distilled_and_again_when_changed(store, git_repo):
    add_document(git_repo, "docs/a.md", "# One\n\nWe use JSON.\n\n# Two\n\nWe use locks.\n")
    cfg = config(documents=("docs/a.md",))
    found = pending(store, cfg)
    assert sorted((s.kind, s.title, s.path, s.automatic) for s in found) == [
        ("document", "One", "docs/a.md", True), ("document", "Two", "docs/a.md", True)]
    for s in found:
        distill(store, cfg, s)
    assert pending(store, cfg) == []
    add_document(git_repo, "docs/a.md", "# One\n\nWe use JSON.\n\n# Two\n\nWe use file locks.\n")
    [again] = pending(store, cfg)
    assert again.title == "Two" and again.id == source_key("docs/a.md", "Two")


def test_repeated_headings_get_their_own_keys(store, git_repo):
    add_document(git_repo, "docs/p.md", "# A\n\n## Tests\n\none\n\n# B\n\n## Tests\n\ntwo\n")
    keys = [s.key for s in file_sections(store, "docs/p.md")]
    assert len(set(keys)) == 4
    assert keys[3] == source_key("docs/p.md", "Tests (2)")


def test_document_outside_the_repository_is_not_read(store, tmp_path):
    (tmp_path / "outside.md").write_text("# Secret plan\n\nbody\n")
    assert pending(store, config(documents=("../outside.md",))) == []


def test_session_distilled_on_another_clone_is_not_pending(shared_remote):
    _, a, b = shared_remote
    cfg = Config(sync=SyncConfig(remote="origin"))
    store_a, store_b = StorePaths.resolve(a), StorePaths.resolve(b)
    paths = add_session(store_a, "s-shared")
    commit_paths(store_a, paths, "session s-shared")
    [source] = pending(store_a, config())
    distill(store_a, config(), source)
    assert sync.push(store_a, cfg)
    assert sync.fetch(store_b, cfg, force=True)
    assert (store_b.records / "sessions" / "s-shared.json").exists()
    assert pending(store_b, config()) == []
    assert run_git(b, "rev-parse", "--verify", "refs/wscontext/history")
