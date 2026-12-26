import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from graph_support import config, store, uses, write  # noqa: F401
from wscontext.config import Config, GraphConfig
from wscontext.graph import db, parse
from wscontext.graph.build import refresh
from wscontext.graph.languages.base import Import, RepoFiles
from wscontext.graph.languages.python import PART
from wscontext.store.paths import StorePaths

SAMPLES = Path(__file__).resolve().parents[2] / "fixtures" / "graph" / "python"


def sample(name: str):
    return parse.facts(PART, (SAMPLES / name).read_bytes(), name)


def test_definitions_methods_nested_functions_and_decorators():
    defs = {d.qualname: d for d in sample("shapes.py").definitions}

    assert {q: d.kind for q, d in defs.items()} == {
        "helper": "function", "cached": "function", "cached.inner": "function",
        "Shape": "class", "Shape.__init__": "method", "Shape.area": "method",
        "Shape.fetch": "method", "Shape.Inner": "class", "Shape.Inner.method": "method",
        "Square": "class", "Square.area": "method"}
    # a decorated definition starts at its first decorator
    assert (defs["cached"].start, defs["cached"].end) == (10, 15)
    assert (defs["Shape.area"].start, defs["Square"].start) == (24, 39)
    assert defs["cached.inner"].parent == "cached"
    assert defs["Shape.Inner.method"].parent == "Shape.Inner"
    assert defs["Shape.fetch"].signature == "async def fetch(self, url: str,) -> bytes"
    assert defs["Shape"].signature == "class Shape(Base, metaclass=Meta)"


def test_calls_carry_their_enclosing_definition():
    calls = {(c.name, c.line): c.caller for c in sample("shapes.py").calls}

    assert calls[("normalize", 7)] == "helper"
    assert calls[("helper", 13)] == "cached.inner"
    # a default value and a decorator run in the enclosing scope
    assert calls[("helper", 11)] is None
    assert calls[("register", 39)] is None
    # a class body is its own caller; `obj.f()` and `Cls()` count by short name
    assert calls[("make_registry", 19)] == "Shape"
    assert calls[("get", 32)] == "Shape.fetch"
    assert calls[("Shape", 36)] == "Shape.Inner.method"
    assert calls[("strip", 22)] == "Shape.__init__"
    # `functools.cache` without parentheses is not a call
    assert ("cache", 9) not in calls


def test_imports_absolute_aliased_relative_wildcard_and_lazy():
    imports = [(i.spec, i.names, i.line) for i in sample("imports.py").imports]

    assert imports == [
        ("os", (), 3), ("os.path", (), 4), ("json", (), 4),
        ("pkg.core", ("Engine", "run"), 5), (".", ("sibling",), 6),
        (".util", ("tools",), 7), ("..parent.mod", ("*",), 8), ("pkg.lazy", (), 12)]


FILES = RepoFiles([
    "src/pkg/__init__.py", "src/pkg/core.py", "src/pkg/sub/__init__.py", "src/pkg/sub/a.py",
    "src/pkg/sub/b.py", "tests/fixtures/pkg/core.py", "ns/mod.py", "tool.py"])


def resolve(spec, names=(), from_path="src/pkg/sub/a.py"):
    return PART.resolve_import(Import(spec, tuple(names), 1), from_path, FILES)


def test_absolute_imports_resolve_by_path_suffix_so_src_layouts_resolve():
    # the shallowest match wins over a copy deeper in the tree
    assert resolve("pkg.core") == ["src/pkg/core.py"]
    assert resolve("pkg") == ["src/pkg/__init__.py"]
    assert resolve("pkg", ["core"]) == ["src/pkg/core.py"]
    assert resolve("pkg", ["Engine"]) == ["src/pkg/__init__.py"]
    assert resolve("pkg", ["core", "Engine"]) == ["src/pkg/__init__.py", "src/pkg/core.py"]
    assert resolve("pkg.sub", ["*"]) == ["src/pkg/sub/__init__.py"]
    # a namespace package has no module file, only submodules
    assert resolve("ns", ["mod"]) == ["ns/mod.py"]
    assert resolve("ns") == []
    assert resolve("tool") == ["tool.py"]
    assert resolve("os.path") == []


def test_relative_imports_resolve_from_the_importing_file():
    assert resolve(".", ["b"]) == ["src/pkg/sub/b.py"]
    assert resolve(".", ["name"]) == ["src/pkg/sub/__init__.py"]
    assert resolve(".b") == ["src/pkg/sub/b.py"]
    assert resolve("..", ["core"]) == ["src/pkg/core.py"]
    assert resolve("..core", ["Engine"]) == ["src/pkg/core.py"]
    assert resolve(".", ["a"], from_path="src/pkg/sub/__init__.py") == ["src/pkg/sub/a.py"]
    assert resolve("." * 9, ["x"]) == []
    assert resolve(".missing") == []


@pytest.mark.parametrize("path,expected", [
    ("test_x.py", True), ("pkg/x_test.py", True), ("tests/helpers.py", True),
    ("src/test/util.py", True), ("src/testing.py", False), ("src/contest.py", False),
    ("latest_tests.py", False)])
def test_is_test(path, expected):
    assert PART.is_test(path) is expected


def test_a_syntax_error_is_recorded_as_error_and_keeps_the_facts_around_it(git_repo):
    store = StorePaths.resolve(git_repo)
    (git_repo / "broken.py").write_bytes((SAMPLES / "broken.py").read_bytes())
    (git_repo / "good.py").write_text("def fine():\n    pass\n")

    result = refresh(store, Config(graph=GraphConfig(languages=("python",))))

    assert result.complete and result.parse_errors == ("broken.py",)
    conn = db.connect(store, readonly=True)
    try:
        assert conn.execute("SELECT path, status, error FROM files ORDER BY path").fetchall() == [
            ("broken.py", "error", "syntax error at line 5"), ("good.py", "ok", None)]
        assert conn.execute("SELECT qualname FROM symbols WHERE path='broken.py' "
                            "ORDER BY start_line").fetchall() == [("good",), ("bad",), ("after",)]
    finally:
        conn.close()


OWN = "def search():\n    pass\n\n\ndef load():\n    pass\n"


def test_imports_keep_the_local_names_they_create():
    assert [(i.spec, i.local) for i in sample("imports.py").imports] == [
        ("os", ("os",)), ("os.path", ("osp",)), ("json", ("json",)),
        ("pkg.core", ("Engine", "go")), (".", ("sibling",)), (".util", ("tools",)),
        ("..parent.mod", ("*",)), ("pkg.lazy", ("pkg.lazy",))]


def test_calls_keep_the_path_before_the_name():
    calls = parse.facts(PART, b"f()\nre.f()\na.b.f()\nself.x.f()\ng().f()\n''.f()\nd[0].f()\n",
                        "x.py").calls
    assert [c.via for c in calls if c.name == "f"] == [None, "re", "a.b", "self.x", "", "", ""]


def test_a_call_links_to_a_file_only_through_an_import_of_it(store):
    write(store, "own.py", OWN)
    write(store, "outside.py", "import re\nimport own\n\nre.search()\nitem.search()\n")
    write(store, "inside.py", "import own\n\nown.search()\n")
    write(store, "renamed.py", "import own as o\nfrom own import search as find\n\n"
                               "find()\no.load()\nsearch()\nown.load()\n")
    write(store, "nothing.py", "import re\n\nre.search()\nsearch()\n")
    refresh(store, config("python"))

    assert uses(store, "own.py") == {
        ("inside.py", "own.py"): [("search", 3)],
        # it imports the file, and its `search` is the one of `re`
        ("outside.py", "own.py"): [],
        ("renamed.py", "own.py"): [("find", 4), ("load", 5)]}


def test_a_local_function_hides_an_import_of_the_same_name_where_it_is_visible(store):
    write(store, "own.py", OWN)
    write(store, "hidden.py", "from own import search\n\n\ndef search():\n    pass\n\n\nsearch()\n")
    write(store, "nested.py", "from own import search\n\n\ndef f():\n    def search():\n"
                              "        pass\n    search()\n\n\ndef g():\n    search()\n")
    write(store, "method.py", "from own import search\n\n\nclass A:\n    def search(self):\n"
                              "        return search()\n")
    refresh(store, config("python"))

    assert uses(store, "own.py") == {
        ("hidden.py", "own.py"): [], ("nested.py", "own.py"): [("search", 11)],
        ("method.py", "own.py"): [("search", 6)]}


def test_an_import_inside_a_function_counts_there_only(store):
    write(store, "own.py", OWN)
    write(store, "lazy.py", "def search():\n    from own import search\n    search()\n\n\n"
                            "def g():\n    search()\n")
    write(store, "outer.py", "from own import search\n\n\ndef f():\n"
                             "    from re import search\n    search()\n\n\nsearch()\n")
    refresh(store, config("python"))

    assert uses(store, "own.py") == {
        ("lazy.py", "own.py"): [("search", 3)], ("outer.py", "own.py"): [("search", 9)]}


def test_a_dotted_import_and_a_wildcard_import(store):
    write(store, "pkg/__init__.py", "")
    write(store, "pkg/own.py", OWN)
    write(store, "dotted.py", "import pkg\nimport pkg.own\n\npkg.own.load()\npkg.other.load()\n")
    # a wildcard gives the names the file defines, unless this file has its own
    write(store, "star.py", "from pkg.own import *\n\n\ndef load():\n    pass\n\n\n"
                            "search()\nload()\nprint()\n")
    refresh(store, config("python"))

    assert uses(store, "pkg/own.py", "pkg/__init__.py") == {
        ("dotted.py", "pkg/__init__.py"): [("load", 5)],
        ("dotted.py", "pkg/own.py"): [("load", 4)],
        ("star.py", "pkg/own.py"): [("search", 8)]}
