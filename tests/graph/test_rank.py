import subprocess
import sys

import pytest

from conftest import run_git
from graph_support import config, store, unknown_language, write  # noqa: F401
from wscontext.graph import db, query, rank
from wscontext.graph.build import refresh

pytestmark = pytest.mark.usefixtures("unknown_language")


def commit(store, *paths: str) -> None:
    """One commit that changes `paths`; an existing file keeps its text and gets one more line."""
    for path in paths:
        file = store.root / path
        write(store, path, (file.read_text() if file.exists() else "") + "\n")
    run_git(store.root, "add", "-A")
    run_git(store.root, "commit", "-q", "-m", "change")


def suggest(store, *paths: str) -> rank.Suggestions:
    refresh(store, config())
    conn = db.connect(store, readonly=True)
    try:
        return rank.suggest(conn, store.root, paths)
    finally:
        conn.close()


def names(suggestions: list[rank.Suggestion]) -> list[str]:
    return [s.path for s in suggestions]


def test_a_file_with_both_signals_is_listed_once_with_both_reasons(store):
    write(store, "load.py", "def load():\n    pass\n")
    write(store, "use.py", "from load import load\n\nload()\n")
    for _ in range(3):
        commit(store, "load.py", "use.py")
    commit(store, "load.py")

    found = suggest(store, "load.py")

    assert found.files == [rank.Suggestion(
        "use.py", [rank.Together("load.py", 3, 4)],
        [query.Dependent("use.py", "load.py", [query.Use("load", 3)])])]
    assert found.tests == []
    assert found.strong == found.files


def test_the_reasons_name_every_listed_file_best_share_first(store):
    for _ in range(4):
        commit(store, "a.py", "b.py", "other.py")
    for _ in range(4):
        commit(store, "a.py")

    [other] = suggest(store, "a.py", "b.py").files

    assert other.together == [rank.Together("b.py", 4, 4), rank.Together("a.py", 4, 8)]


def test_files_that_changed_together_come_before_files_that_only_import(store):
    commit(store, "a.py", "b.py", "c.py")
    # three imports and the name of a listed file: by score alone this test would come first
    write(store, "tests/test_a.py", "import a\nimport b\nimport c\n")
    commit(store, "tests/test_a.py")
    for _ in range(3):
        commit(store, "a.py", "tests/test_flow.py")
    for _ in range(3):
        commit(store, "a.py")

    # 3 of 7 commits: a share of 0.33 is too low; one more common commit is enough
    assert names(suggest(store, "a.py", "b.py", "c.py").tests) == ["tests/test_a.py"]
    commit(store, "a.py", "tests/test_flow.py")
    found = suggest(store, "a.py", "b.py", "c.py").tests
    assert names(found) == ["tests/test_flow.py", "tests/test_a.py"]
    assert found[1].together == []


def test_one_common_commit_is_no_suggestion_and_two_are_a_strong_one(store):
    commit(store, "a.py", "b.py")
    assert suggest(store, "a.py") == rank.Suggestions([], [], [])
    commit(store, "a.py", "b.py")
    found = suggest(store, "a.py")
    assert names(found.files) == names(found.strong) == ["b.py"]


def test_an_import_alone_is_never_strong(store):
    write(store, "a.py", "def f():\n    pass\n")
    write(store, "user.py", "import a\n\na.f()\n")
    commit(store, "a.py")
    commit(store, "user.py")

    found = suggest(store, "a.py")

    assert names(found.files) == ["user.py"] and found.strong == []


def test_tests_are_apart_and_a_test_named_after_a_listed_file_comes_first(store):
    for _ in range(3):
        commit(store, "load.py", "tests/test_all.py", "tests/test_load.py", "src.py")

    found = suggest(store, "load.py")

    assert names(found.files) == ["src.py"]
    assert names(found.tests) == ["tests/test_load.py", "tests/test_all.py"]
    # the strong ones are the top of one order over both lists
    assert names(found.strong) == ["tests/test_load.py", "src.py", "tests/test_all.py"]


def test_at_most_five_are_strong(store):
    others = [f"f{n}.py" for n in range(7)]
    for _ in range(3):
        commit(store, "a.py", *others)

    found = suggest(store, "a.py")

    assert names(found.files) == others
    assert names(found.strong) == others[:5]


def test_listed_files_documents_and_removed_files_are_left_out(store):
    for _ in range(3):
        commit(store, "a.py", "b.py", "README.md", "gone.py", "gone.toml", "kept.toml")
    (store.root / "gone.py").unlink()
    (store.root / "gone.toml").unlink()

    assert names(suggest(store, "a.py", "b.py").files) == ["kept.toml"]


def test_a_document_and_a_new_file_can_be_listed(store):
    for _ in range(3):
        commit(store, "guide.md", "a.py")

    assert names(suggest(store, "guide.md", "new.py").files) == ["a.py"]
    assert suggest(store, "new.py") == rank.Suggestions([], [], [])
    assert suggest(store) == rank.Suggestions([], [], [])


def test_the_module_imports_only_the_standard_library():
    code = ("import sys\nbefore = set(sys.modules)\nimport wscontext.graph.rank\n"
            "new = set(sys.modules) - before\n"
            "print(sorted({m.split('.')[0] for m in new} - set(sys.stdlib_module_names)),\n"
            "      sorted(m for m in new if m.startswith('wscontext.graph.')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == (
        "['wscontext'] ['wscontext.graph.query', 'wscontext.graph.rank']")
