from wscontext.config import Config
from wscontext.store import notices
from wscontext.store.paths import StorePaths


def test_post_take_and_replace(git_repo):
    store, config = StorePaths.resolve(git_repo), Config()
    assert notices.take(store, config) == []
    notices.post(store, config, "push-failed", "first")
    notices.post(store, config, "spend", "spend")
    notices.post(store, config, "push-failed", "second")
    assert notices.take(store, config) == ["second", "spend"]  # in kind order
    assert notices.take(store, config) == []


def test_clear_removes_one_kind_and_leaves_the_others(git_repo):
    store, config = StorePaths.resolve(git_repo), Config()
    notices.clear(store, config, "push-failed")  # nothing pending: no error
    notices.post(store, config, "push-failed", "p")
    notices.post(store, config, "spend", "spend")
    notices.clear(store, config, "push-failed")
    notices.clear(store, config, "unknown")
    assert notices.take(store, config) == ["spend"]


def test_a_notice_of_the_removed_distiller_is_dropped(git_repo):
    store, config = StorePaths.resolve(git_repo), Config()
    for kind in ("distill-failed", "distill-spend", "push-failed"):
        notices.post(store, config, kind, kind)
    assert notices.take_by_kind(store, config) == {"push-failed": "push-failed"}
    assert (store.state / "notices.json").read_text(encoding="utf-8").strip() == "{}"
