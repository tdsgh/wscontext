import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from graph_support import config, store, uses, write  # noqa: F401
from wscontext.config import Config, GraphConfig
from wscontext.graph import db, parse
from wscontext.graph.build import refresh
from wscontext.graph.languages.base import Import, RepoFiles
from wscontext.graph.languages.javascript import PART
from wscontext.store.paths import StorePaths

SAMPLES = Path(__file__).resolve().parents[2] / "fixtures" / "graph" / "javascript"


def sample(name: str):
    return parse.facts(PART, (SAMPLES / name).read_bytes(), name)


def test_definitions_methods_and_function_values():
    defs = {d.qualname: d for d in sample("shapes.js").definitions}

    assert {q: d.kind for q, d in defs.items()} == {
        "helper": "function", "ids": "function", "area": "function", "area.inner": "function",
        "short": "function", "a": "function", "b": "function", "Shape": "class",
        "Shape.handler": "method", "Shape.constructor": "method", "Shape.area": "method",
        "Shape.label": "method", "Shape.create": "method", "Shape.#secret": "method"}
    assert (defs["Shape"].start, defs["Shape"].end) == (20, 46)
    assert (defs["area"].start, defs["area"].end) == (9, 14)
    assert defs["area.inner"].parent == "area"
    assert defs["ids"].signature == "function* ids()"
    assert defs["a"].signature == "let a = ()"
    assert defs["Shape.handler"].signature == "handler = (e)"
    assert defs["Shape"].signature == "class Shape extends Base"
    # a computed method name is not a definition
    assert not [q for q in defs if "Symbol" in q]


def test_calls_carry_their_enclosing_definition():
    calls = {(c.name, c.line): c.caller for c in sample("shapes.js").calls}

    assert calls[("normalize", 1)] is None
    assert calls[("trim", 2)] == "helper"
    assert calls[("next", 6)] == "ids"
    assert calls[("helper", 11)] == "area.inner"
    assert calls[("double", 16)] == "short"
    assert calls[("make", 21)] == "Shape"
    assert calls[("onEvent", 22)] == "Shape.handler"
    assert calls[("add", 26)] == "Shape.constructor"
    assert calls[("Shape", 38)] == "Shape.create"
    assert calls[("Point3D", 42)] == "Shape.#secret"
    assert calls[("register", 50)] is None
    assert not [c for c in calls if c[0] == "super"]


def test_imports_exports_require_and_dynamic_import():
    facts = sample("imports.js")

    assert [(i.spec, i.names, i.line) for i in facts.imports] == [
        ("./default", ("default",), 1), ("./ns", ("*",), 2), ("./named", ("a", "b"), 3),
        ("./side-effect", (), 4), ("./all", ("*",), 5), ("./tools", ("*",), 6),
        ("./reexport", ("x", "y"), 7), ("./cjs", (), 9), ("./destructured", (), 10),
        ("./lazy", (), 14)]
    assert [(c.name, c.line) for c in facts.calls] == [("require", 11)]


def test_jsx_parses_with_the_javascript_grammar():
    facts = sample("view.jsx")

    assert facts.error is None
    assert [(d.qualname, d.kind) for d in facts.definitions] == [
        ("View", "function"), ("render", "function")]
    assert ("useState", 4, "View") in [(c.name, c.line, c.caller) for c in facts.calls]


FILES = RepoFiles([
    "src/app.js", "src/util.js", "src/lib/index.js", "src/lib/a.jsx", "src/old.mjs",
    "src/cjs.cjs", "src/typed.ts", "src/data.json"])


def resolve(spec, from_path="src/app.js"):
    return PART.resolve_import(Import(spec, (), 1), from_path, FILES)


def test_relative_specifiers_probe_extensions_and_index():
    assert resolve("./util") == ["src/util.js"]
    assert resolve("./util.js") == ["src/util.js"]
    assert resolve("./lib") == ["src/lib/index.js"]
    assert resolve("./lib/a") == ["src/lib/a.jsx"]
    assert resolve("./old.mjs") == ["src/old.mjs"]
    assert resolve("./cjs") == ["src/cjs.cjs"]
    assert resolve("../util", "src/lib/a.jsx") == ["src/util.js"]
    assert resolve("./typed") == ["src/typed.ts"]


def test_bare_packages_and_missing_files_resolve_to_nothing():
    assert resolve("react") == []
    assert resolve("lodash/fp") == []
    assert resolve("./missing") == []
    assert resolve("./data.json") == []
    assert resolve("../../../escape") == []


@pytest.mark.parametrize("path,expected", [
    ("src/util.test.js", True), ("a/b.spec.jsx", True), ("src/__tests__/x.js", True),
    ("src/util.js", False), ("src/test/util.js", False), ("src/contest.js", False),
    ("src/spec.js", False)])
def test_is_test(path, expected):
    assert PART.is_test(path) is expected


def test_a_syntax_error_is_recorded_as_error_and_keeps_the_facts_around_it(git_repo):
    store = StorePaths.resolve(git_repo)
    (git_repo / "broken.js").write_bytes((SAMPLES / "broken.js").read_bytes())
    (git_repo / "good.js").write_text("export function fine() {}\n")

    result = refresh(store, Config(graph=GraphConfig(languages=("javascript",))))

    assert result.complete and result.parse_errors == ("broken.js",)
    conn = db.connect(store, readonly=True)
    try:
        assert conn.execute("SELECT path, status, error FROM files ORDER BY path").fetchall() == [
            ("broken.js", "error", "syntax error at line 6"), ("good.js", "ok", None)]
        assert conn.execute("SELECT qualname FROM symbols WHERE path='broken.js' "
                            "ORDER BY start_line").fetchall() == [("good",)]
    finally:
        conn.close()


OWN = "export default function make() {}\nexport function search() {}\nexport function load() {}\n"


def test_imports_keep_the_local_names_they_create():
    assert [(i.spec, i.local) for i in sample("imports.js").imports] == [
        ("./default", ("def",)), ("./ns", ("ns",)), ("./named", ("a", "c")),
        ("./side-effect", ()), ("./all", ()), ("./tools", ()), ("./reexport", ()),
        ("./cjs", ("m",)), ("./destructured", ("q",)), ("./lazy", ("mod",))]
    facts = parse.facts(PART, b"const { a, b: c, d = 1, ...e } = require('./x');\n"
                              b"const y = require('./y').z;\nrequire('./w').run();\n", "x.js")
    assert [i.local for i in facts.imports] == [("a", "c", "d", "e"), ("y",), ()]


def test_calls_keep_the_path_before_the_name():
    calls = parse.facts(PART, b"f(); ns.f(); a.b.f(); a?.b.f(); this.x.f(); g().f(); d[0].f(); "
                              b"new ns.f();", "x.js").calls
    assert [c.via for c in calls if c.name == "f"] == [
        None, "ns", "a.b", "a.b", "this.x", "", "", "ns"]


def test_a_call_links_to_a_file_only_through_an_import_of_it(store):
    write(store, "own.js", OWN)
    write(store, "outside.js", "import lib from 'lib';\nimport './own';\nlib.search();\n"
                              "item.search();\n")
    write(store, "inside.js", "import make, { search } from './own';\nmake();\nsearch();\n")
    write(store, "renamed.js", "import { search as find } from './own';\nfind();\nsearch();\n")
    write(store, "space.js", "import * as own from './own';\nown.load();\nload();\n")
    write(store, "cjs.js", "const own = require('./own');\nconst { load: l } = require('./own');\n"
                          "own.search();\nl();\n")
    write(store, "nothing.js", "import { search } from 'lib';\nsearch();\n")
    refresh(store, config("javascript"))

    assert uses(store, "own.js") == {
        ("cjs.js", "own.js"): [("search", 3), ("l", 4)],
        ("inside.js", "own.js"): [("make", 2), ("search", 3)],
        ("outside.js", "own.js"): [],
        ("renamed.js", "own.js"): [("find", 2)],
        ("space.js", "own.js"): [("load", 2)]}


def test_a_local_function_hides_an_import_and_a_wildcard_reexport_creates_no_name(store):
    write(store, "own.js", OWN)
    write(store, "hidden.js", "import { search } from './own';\nfunction f() {\n"
                             "  const search = () => 1;\n  search();\n}\n"
                             "function g() {\n  search();\n}\n")
    write(store, "all.js", "export * from './own';\nsearch();\n")
    refresh(store, config("javascript"))

    assert uses(store, "own.js") == {
        ("all.js", "own.js"): [], ("hidden.js", "own.js"): [("search", 7)]}
