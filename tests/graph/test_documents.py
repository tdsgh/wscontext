import os
import subprocess
import sys
import time

import pytest

from conftest import run_git
from graph_support import store, unknown_language, write  # noqa: F401  (fixtures)
from wscontext.graph import documents
from wscontext.graph.documents import Finding, Gone, gone, is_past, naming

pytestmark = pytest.mark.usefixtures("unknown_language")

NOTHING = Gone([], [])


def commit(store, files: dict[str, str | None] | None = None) -> str:
    """One commit that writes `files`; None removes a file."""
    for rel, text in (files or {}).items():
        if text is None:
            run_git(store.root, "rm", "-q", rel)
        else:
            write(store, rel, text)
    run_git(store.root, "add", "-A")
    run_git(store.root, "commit", "-q", "--allow-empty", "-m", "c")
    return run_git(store.root, "rev-parse", "HEAD").strip()


def change(store, before: dict, after: dict) -> Gone:
    old = commit(store, before)
    return gone(store.root, old, commit(store, after))


def names(result: Gone) -> list[tuple[str, int, str]]:
    return [(f.document, f.line, f.name) for f in result.found]


@pytest.mark.parametrize("name, code", [
    ("load_all", "def load_all():\n    pass\n"), ("loadAll", "x = loadAll()\n"),
    ("max_items", "max_items = 3\n"), ("--dry-run", 'add("--dry-run")\n'),
    ("Loader", "class Loader:\n    pass\n"), ("run", "pub(crate) fn run() {}\n"),
    ("Start", "func (s *Server) Start() {}\n"), ("PostToolUse", '"PostToolUse"\n')])
def test_a_removed_name_that_a_document_writes_as_code(store, name, code):
    result = change(store, {"src/a.py": code, "docs/g.md": f"# T\n\nUse `{name}` here.\n"},
                    {"src/a.py": "x = 0\n"})
    assert result == Gone([Finding("docs/g.md", 3, name)], [])


@pytest.mark.parametrize("name", ["architecture", "Superseded", "README", "JSON", "-q", "___"])
def test_an_ordinary_word_is_no_name(store, name):
    assert change(store, {"a.py": f"# {name}\n", "g.md": f"`{name}`\n"},
                  {"a.py": "x = 0\n"}) == NOTHING


@pytest.mark.parametrize("files", [
    {"a.py": "x = 0\n", "b.py": "def load_all(): pass\n"},  # moved
    {"a.py": "x = 0\n", "tests/test_a.py": "load_all = None\n"},  # still in a test
    {"a.py": "def load_all(x): pass\n"},  # the line changed
    {"a.py": "x = 0\n", "g.md": "Nothing to load.\n"}])  # the document is fixed
def test_a_name_that_is_not_gone(store, files):
    assert change(store, {"a.py": "def load_all(): pass\n", "g.md": "`load_all`\n"},
                  files) == NOTHING


def test_a_longer_name_in_the_code_does_not_keep_one(store):
    result = change(store, {"a.py": 'add("--limit")\nload_all()\n', "g.md": "`--limit load_all`\n"},
                    {"a.py": 'add("--limit-bytes")\nload_all_now()\n'})
    assert [f.name for f in result.found] == ["--limit", "load_all"]


def test_a_renamed_option(store):
    result = change(store, {"a.py": 'add("--max-size")\n', "g.md": "Run `tool --max-size=3`.\n"},
                    {"a.py": 'add("--limit")\n'})
    assert names(result) == [("g.md", 1, "--max-size")]


def test_a_name_counts_only_between_backticks_or_in_a_code_block(store):
    document = ("load_all in prose.\n\n"       # 1
                "```sh\n"                      # 3
                "run load_all\n"
                "```\n\n"
                "    save_all()\n\n"           # 7
                "- an item\n\n"                # 9
                "    drop_all in the item\n\n"
                "A span that goes `over\n"     # 13
                "two_lines` here.\n\n"
                "~~~~\n"                       # 16
                "```\n"
                "in_tildes\n"
                "~~~~\n")
    code = "load_all save_all drop_all two_lines in_tildes\n"
    result = change(store, {"a.py": code, "g.md": document}, {"a.py": "x\n"})
    assert names(result) == [("g.md", 4, "load_all"), ("g.md", 7, "save_all"),
                             ("g.md", 14, "two_lines"), ("g.md", 18, "in_tildes")]


def test_a_deleted_file_counts_by_its_full_path_anywhere(store):
    result = change(store, {"src/impact.py": "x\n", "docs/g.md":
                            "See [it](../src/impact.py#L3).\nAlso src/impact.py.\n",
                            "docs/h.md": "Only impact.py and xsrc/impact.py and src/impact.pyc.\n"},
                    {"src/impact.py": None})
    assert names(result) == [("docs/g.md", 1, "src/impact.py")]


def test_a_deleted_file_is_not_gone_when_its_path_may_mean_another(store):
    assert change(store, {"config.py": "x\n", "src/config.py": "y\n", "g.md": "`config.py`\n"},
                  {"config.py": None}) == NOTHING


def test_a_single_word_file_counts_only_as_code(store):
    result = change(store, {"Makefile": "x\n", "g.md": "A Makefile.\n\nThe `Makefile`.\n"},
                    {"Makefile": None})
    assert names(result) == [("g.md", 3, "Makefile")]


def test_documents_that_record_the_past_are_counted_apart(store):
    past = ["CHANGELOG.md", "docs/adr/0001.md", "docs/adr.md", "docs/hist/old.md"]
    result = change(store, {"a.py": "load_all()\n", "g.md": "`load_all`\n",
                            **{path: "`load_all`\n" for path in past}}, {"a.py": "x\n"})
    assert names(result) == [("g.md", 1, "load_all")] and result.past == sorted(past)


@pytest.mark.parametrize("path, past", [
    ("CHANGELOG.md", True), ("History.md", True), ("docs/Archive/a.md", True),
    ("docs/decisions/1.md", True), ("NEWS.md", True), ("docs/roadmap.md", True),
    ("docs/roadmap_2.md", False), ("docs/adrian.md", False), ("README.md", False),
    ("build-plan-api.md", True), ("plans/api.md", True), ("docs/Plan.md", True), ("my_plan.md", True),
    ("plan2.md", True), ("explanation.md", False), ("planets.md", False), ("docs/planning/api.md", False),
    ("airplane.md", False)])
def test_the_past_is_known_by_the_path(path, past):
    assert is_past(path) is past


def test_a_change_to_a_document_alone_removes_no_name(store):
    assert change(store, {"a.py": "x\n", "g.md": "`load_all`\n", "h.md": "`load_all`\n"},
                  {"h.md": "gone\n"}) == NOTHING


def test_the_working_folder_with_a_file_that_is_not_tracked(store):
    old = commit(store, {"a.py": "def load_all(): pass\n", "b.py": "x\n",
                         "g.md": "`load_all` in b.py\n"})
    write(store, "a.py", "x = 0\n")
    write(store, "new.py", "def load_all(): pass\n")
    assert gone(store.root, old, None) == NOTHING
    (store.root / "new.py").unlink()
    (store.root / "b.py").unlink()
    write(store, "new.md", "Call `load_all`.\n")
    assert names(gone(store.root, old, None)) == [
        ("g.md", 1, "b.py"), ("g.md", 1, "load_all"), ("new.md", 1, "load_all")]


def test_a_range_is_judged_by_its_end(store):
    old = commit(store, {"a.py": "load_all()\n", "g.md": "`load_all`\n"})
    commit(store, {"a.py": "x\n"})
    assert gone(store.root, old, commit(store, {"a.py": "load_all()\n"})) == NOTHING


def test_a_first_commit_removes_nothing(store):
    assert gone(store.root, None, run_git(store.root, "rev-parse", "HEAD").strip()) == NOTHING


def test_paths_with_a_space_and_binary_files(store):
    old = commit(store, {"my dir/old one.py": "load_all()\n", "my docs/a b.md":
                         "`load_all` of my dir/old one.py and `logo.bin`\n"})
    (store.root / "logo.bin").write_bytes(b"\0\1save_all")
    (store.root / "caf.py").write_bytes(b"# \xe9\n")
    middle = commit(store)
    new = commit(store, {"my dir/old one.py": None, "logo.bin": None, "caf.py": None})
    assert names(gone(store.root, middle, new)) == [
        ("my docs/a b.md", 1, "load_all"), ("my docs/a b.md", 1, "logo.bin"),
        ("my docs/a b.md", 1, "my dir/old one.py")]
    assert gone(store.root, old, middle) == NOTHING


@pytest.mark.parametrize("after", ["HEAD", None])
def test_a_passed_deadline_gives_nothing(store, after):
    old = commit(store, {"a.py": "load_all()\n", "g.md": "`load_all`\n"})
    commit(store, {"a.py": "x\n"})
    assert gone(store.root, old, after, time.monotonic() - 1) == NOTHING
    assert gone(store.root, old, after, time.monotonic() + 30).found


def test_a_slow_git_is_stopped_at_the_deadline(store, monkeypatch):
    real = documents.git_bytes

    def slow(*args, **kwargs):
        if args[0] == "cat-file":
            return real("-c", "alias.wait=!sleep 30", "wait", **kwargs)
        return real(*args, **kwargs)

    old = commit(store, {"a.py": "load_all()\n", "g.md": "`load_all`\n"})
    new = commit(store, {"a.py": "x\n"})
    monkeypatch.setattr(documents, "git_bytes", slow)
    began = time.monotonic()
    assert gone(store.root, old, new, began + 1) == NOTHING
    assert time.monotonic() - began < 10


def test_a_git_without_perl_expressions_searches_fixed_strings(store, monkeypatch):
    real = documents.git_bytes

    def without(*args, **kwargs):
        if "-P" in args:
            raise documents.GitError(args, 128, "no PCRE")
        return real(*args, **kwargs)

    started = documents.git_start
    monkeypatch.setattr(documents, "git_bytes", without)
    # the search beside the documents fails the same way
    monkeypatch.setattr(documents, "git_start",
                        lambda *a, **k: started("grep", "--no-such-option", **k))
    result = change(store, {"a.py": "load_all()\nsave_all()\n", "g.md": "`load_all` `save_all`\n"},
                    {"a.py": "save_all()\n"})
    assert names(result) == [("g.md", 1, "load_all")]


@pytest.mark.parametrize("document, waited", [("`load_all`\n", True), ("Nothing.\n", False)])
def test_the_search_beside_the_documents_never_outlives_the_call(store, monkeypatch, document,
                                                                waited):
    real, processes = documents.git_start, []

    def slow(*args, **kwargs):
        processes.append(real("-c", "alias.wait=!exec sleep 30", "wait", **kwargs))
        return processes[-1]

    old = commit(store, {"a.py": "load_all()\n", "g.md": document})
    new = commit(store, {"a.py": "x\n"})
    monkeypatch.setattr(documents, "git_start", slow)
    began = time.monotonic()
    assert gone(store.root, old, new, began + 1) == NOTHING
    assert time.monotonic() - began < 10
    assert (time.monotonic() - began >= 1) is waited
    [process] = processes
    assert process.returncode is not None and process.stdout.closed


def test_many_removed_names_are_searched_after_the_documents(store, monkeypatch):
    monkeypatch.setattr(documents, "git_start", None)  # calling it would fail
    removed = "".join(f"name_{i} = 1\n" for i in range(documents._EARLY + 2))
    result = change(store, {"a.py": removed, "g.md": "`name_0` `name_1`\n"}, {"a.py": "name_1\n"})
    assert names(result) == [("g.md", 1, "name_0")]


def test_a_deleted_document_counts_and_its_lines_do_not(store):
    result = change(store, {"old.md": "`load_all` load_all\n",
                            "g.md": "See old.md and `load_all`.\n"}, {"old.md": None})
    assert names(result) == [("g.md", 1, "old.md")]


def test_an_unknown_commit_raises(store):
    with pytest.raises(documents.GitError):
        gone(store.root, "nothing", None)


def test_nothing_else_runs_without_a_removed_name_or_a_deleted_file(store, monkeypatch):
    old = commit(store, {"a.py": "x = 1\n"})
    new = commit(store, {"a.py": "x = 2\n"})
    ran = []
    for helper in ("git_bytes", "git_start"):
        real = getattr(documents, helper)
        monkeypatch.setattr(documents, helper,
                            lambda *a, real=real, **k: ran.append(a[0]) or real(*a, **k))
    assert gone(store.root, old, new) == NOTHING
    assert ran == ["diff"]


def test_the_documents_that_name_a_changed_file(store):
    commit(store, {"one/cli/init.py": "x\n", "init.py": "x\n", "docs/b.md": "x\n",
                   "docs/a.md": "See cli/init.py, then one/cli/init.py and b.md.\n",
                   "c.md": "The init.py of the root.\n", "d.md": "Run init.\n",
                   "own.md": "one/cli/init.py\n"})
    changed = ["one/cli/init.py", "docs/b.md", "own.md", "removed.py"]
    documents_ = ["docs/a.md", "c.md", "d.md", "own.md", "missing.md"]
    assert naming(store.root, changed, documents_) == {"docs/a.md": ["one/cli/init.py"]}


def test_the_module_loads_only_the_standard_library():
    code = ("import sys\nbefore = set(sys.modules)\nimport wscontext.graph.documents\n"
            "new = set(sys.modules) - before\n"
            "print(sorted({m.split('.')[0] for m in new} - set(sys.stdlib_module_names)))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                          env=os.environ)
    assert done.stdout == "['wscontext']\n"


@pytest.mark.parametrize("text", [
    "b.py", "**src/b.py**, first", "[the code](../src/b.py#L3)", "at src/b.py:12.", "(./src/b.py)",
    "src\\b.py", "{root}/src/b.py", "'b.py'", "| b.py | new |"])
def test_the_ways_a_document_writes_a_path(store, text):
    commit(store, {"src/b.py": "x\n", "a.md": text.replace("{root}", str(store.root))})
    assert naming(store.root, ["src/b.py"], ["a.md"]) == {"a.md": ["src/b.py"]}


@pytest.mark.parametrize("text", ["See src/b.pyx, my-src/b.py and xb.py.", "Change /elsewhere/src/b.py.",
                                  "Run ctx map.", "Change init.py."])
def test_what_names_no_file(store, text):
    # `init.py` may mean either of two files, and `ctx` alone is a command
    commit(store, {"src/b.py": "x\n", "bin/ctx": "x\n", "one/init.py": "x\n", "two/init.py": "x\n",
                   "a.md": text})
    assert naming(store.root, ["src/b.py", "bin/ctx", "one/init.py", "two/init.py"], ["a.md"]) == {}
