import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "wscontext"
BAD_MODULES = {"fcntl", "pwd", "grp", "termios", "resource"}
BAD_CALLS = {("os", "fork"), ("os", "setsid"), ("os", "killpg"), ("os", "getuid")}


def _names_no_encoding(call: ast.Call) -> bool:
    """A text read or write that leaves the encoding to the system: a code page on Windows."""
    f, keywords = call.func, {kw.arg: kw.value for kw in call.keywords}
    if "encoding" in keywords:
        return False
    name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
    owner = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
    if name in ("read_text", "write_text"):
        return len(call.args) <= (name == "write_text")
    if name in ("open", "fdopen") and (owner, name) != ("os", "open"):
        position = 0 if name == "open" and isinstance(f, ast.Attribute) else 1
        mode = keywords.get("mode") or (call.args[position] if len(call.args) > position else None)
        return not (isinstance(mode, ast.Constant) and "b" in str(mode.value))
    return any(isinstance(v, ast.Constant) and v.value is True
               for v in (keywords.get("text"), keywords.get("universal_newlines")))


def _problems(tree: ast.AST) -> list[str]:
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out += [f"import {a.name}" for a in n.names if a.name.split(".")[0] in BAD_MODULES]
        elif isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] in BAD_MODULES:
            out.append(f"from {n.module} import")
        elif isinstance(n, ast.Call):
            f = n.func
            if (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                    and (f.value.id, f.attr) in BAD_CALLS):
                out.append(f"{f.value.id}.{f.attr}()")
            if _names_no_encoding(n):
                out.append(f"line {n.lineno}: text read or write without an encoding")
            for kw in n.keywords:
                if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value:
                    out.append("shell=True")
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div):
            for side in (n.left, n.right):
                if isinstance(side, ast.Constant) and isinstance(side.value, str) \
                        and "/" in side.value:
                    out.append(f"string path join with '/': {side.value!r}")
        elif isinstance(n, ast.JoinedStr):
            pass
    return out


def test_no_posix_only_code():
    found = {}
    for py in SRC.rglob("*.py"):
        p = _problems(ast.parse(py.read_text(encoding="utf-8")))
        if p:
            found[str(py.relative_to(SRC))] = p
    assert not found, found


def test_guard_detects_violations():
    bad = ast.parse("import fcntl\nimport os\nos.fork()\nsubprocess.run(x, shell=True)\n"
                    "p = base / 'a/b'\n")
    assert len(_problems(bad)) == 4


def test_guard_refuses_text_io_without_an_encoding():
    for bad in ("p.read_text()", "p.write_text(x)", "p.read_text(errors='replace')", "open(p)",
                "open(p, 'w')", "p.open()", "p.open('a')", "p.open(mode='r')", "os.fdopen(fd, 'w')",
                "subprocess.run(x, text=True)"):
        assert len(_problems(ast.parse(bad))) == 1, bad
    for good in ("p.read_text(encoding='utf-8')", "p.read_text('utf-8')", "p.write_text(x, encoding='utf-8')",
                 "open(p, 'rb')", "p.open('rb')", "p.open('a', encoding='utf-8')", "os.fdopen(fd, 'wb')",
                 "os.open(p, os.O_RDONLY)", "p.read_bytes()", "subprocess.run(x)",
                 "subprocess.run(x, text=True, encoding='utf-8')"):
        assert _problems(ast.parse(good)) == [], good
