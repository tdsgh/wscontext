"""The plan hint: the files a plan does not name although they often change with those it names.
Stdlib only (hook path)."""

import os
import re
import shlex
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from wscontext.adapters import claude_home
from wscontext.config import Config
from wscontext.graph import db, start
from wscontext.store.paths import StorePaths

# the longest the graph may take, far below the hook's time budget
GRAPH_SECONDS = 0.5
# characters read from a plan
PLAN_CHARS = 200_000
# a path as a plan writes it, without the characters that Markdown and prose put around one
_WRITTEN = re.compile(r"[\w.@+$%~/-]+")


def plan_file(config: Config, payload: dict) -> Path | None:
    """The plan that a tool call wrote. A Markdown file is a plan in plan mode, in Claude Code's
    `plans` folder, or with `plan` in its name. None for any other file, and with the hint off."""
    tool_input = payload.get("tool_input")
    written = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not config.graph.plan_hint or not isinstance(written, str) \
            or not written.lower().endswith(".md"):
        return None
    path = Path(written).resolve()
    if payload.get("permission_mode") == "plan" or "plan" in path.name.lower() \
            or path.is_relative_to((claude_home.config_dir() / "plans").resolve()):
        return path
    return None


def _named(text: str, root: Path, known: set[str]) -> tuple[list[str], set[str]]:
    """The files of `known` that the text names, in its order: by the full path, or by an ending
    that only one of them has. Then the files that an ending of more than one may mean."""
    text = text.replace("\\", "/").replace(f"{root.as_posix()}/", "")
    text = re.sub(r"(?<![\w.@+$%~/-])(\.\.?/)+", "", text)
    written: list[tuple[int, str]] = []
    # a path with a space or a bracket is no single word of the text: it is searched as a whole
    endings = {"/".join(parts[i:]) for path in known if not _WRITTEN.fullmatch(path)
               for parts in [path.split("/")] for i in range(len(parts))}
    for ending in sorted(endings, key=lambda e: (-len(e), e)):
        if ending in text and not _WRITTEN.fullmatch(ending):
            found = re.compile(rf"(?<![\w/-]){re.escape(ending)}(?!\.?[\w/-])")
            written += [(m.start(), ending) for m in found.finditer(text)]
            text = found.sub(lambda m: "\n" * len(m[0]), text)
    # a single word without a dot, such as `build`, is no file name
    written += [(m.start(), name) for m in _WRITTEN.finditer(text)
                if "/" in (name := m[0].rstrip("./")) or "." in name]

    names = {name.rpartition("/")[2] for _, name in written}
    by_name: dict[str, list[str]] = {}
    for path in known:
        if (name := path.rpartition("/")[2]) in names:
            by_name.setdefault(name, []).append(path)
    named: dict[str, None] = {}
    unclear: set[str] = set()
    for _, name in sorted(written):
        # the history also knows files that are gone
        fits = [p for p in by_name.get(name.rpartition("/")[2], [])
                if (p == name or p.endswith("/" + name)) and (root / p).is_file()]
        if "/" in name and name in fits:
            fits = [name]
        if len(fits) == 1:
            named[fits[0]] = None
        else:
            unclear.update(fits)
    return list(named), unclear


def _suggest(store: StorePaths, conn: sqlite3.Connection, text: str) -> tuple[list[str], list]:
    """The code files the text names, and the strong suggestions it does not name."""
    from wscontext.graph import rank  # only a plan loads the ranking, no other hook

    # a name with a line break or another control character could leave its line of the hint
    known = {path for (path,) in conn.execute(
        "SELECT path FROM files UNION SELECT path FROM cochange_commits") if path.isprintable()}
    named, unclear = _named(text, store.root, known)
    named = [path for path in named if not rank.is_document(path)]
    if not named:
        return [], []
    return named, [s for s in rank.suggest(conn, store.root, named).strong
                   if s.path in known and s.path not in unclear]


def build(store: StorePaths, plan: Path, cwd: Path) -> str | None:
    """The hint for a plan, or None: it names no code file, nothing strong is missing, or the graph
    is not there or takes too long. Starts the graph worker when the graph is not there or is
    behind `HEAD`. `cwd` is the folder that the paths of the command start from."""
    try:
        with plan.open(encoding="utf-8", errors="replace") as f:
            text = f.read(PLAN_CHARS)
    except OSError:
        return None  # gone again
    try:
        with closing(db.connect(store, readonly=True, timeout=start.READ_TIMEOUT)) as conn:
            behind = start.behind(store, conn)
            deadline = time.monotonic() + GRAPH_SECONDS
            conn.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
            named, strong = _suggest(store, conn, text)
    except (db.GraphUnavailable, sqlite3.Error):
        start.start_worker(store)
        return None
    if behind:
        start.start_worker(store)
    if not strong:
        return None

    lines = ["wscontext: files this plan does not name that may need a change too.",
             "From past commits and links in the code. A suggestion, not a rule."]
    for found in strong:
        best = found.together[0]
        reason = (f"changed together with {shlex.quote(best.path)} in {best.count} of its "
                  f"{best.commits} commits")
        if found.imports:
            reason += f"; imports {shlex.quote(found.imports[0].target)}"
        lines.append(f"- {shlex.quote(found.path)}: {reason}")
    root = store.root.resolve()
    paths = [Path(os.path.relpath(root / path, cwd.resolve())).as_posix() for path in named]
    # `./` keeps a name that starts with a dash from being read as an option
    return "\n".join([*lines, "Full map: ctx map " + " ".join(
        shlex.quote(f"./{path}" if path.startswith("-") else path) for path in paths)])
