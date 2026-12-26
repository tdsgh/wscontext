"""The files likely to change with a list of files, from the graph as it is: those that changed in
the same commits and those that import them. The change map and the plan hint use this one ranking.

A hook runs this module: it and what it imports use the standard library only.
"""

import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from wscontext.graph import query

# The values come from `acceptance/map_replay.py`; run it after a change to one of them.
# The share of a listed file's commits that also changed the other file is
# count / (commits + SMOOTHING), so a file with one or two commits proves little.
SMOOTHING = 2
# enters the map with this share, or with an import of a listed file
MAP_SHARE = 0.35
# a strong suggestion: this share, and at least this many common commits with one listed file
STRONG_SHARE = 0.4
STRONG_COUNT = 2
STRONG_LIMIT = 5
# added to the best share: for the part of the listed files it changed with, for each listed file
# it imports, and for a test named after a listed file
COVERAGE_WEIGHT = 0.3
IMPORT_WEIGHT = 0.1
IMPORTS_COUNTED = 3
NAMED_TEST_WEIGHT = 0.3

_DOCUMENTS = {".adoc", ".markdown", ".md", ".mdx", ".rst", ".txt"}
_TEST_MARK = re.compile(r"^test_|_test$|\.(test|spec)$")


@dataclass(frozen=True)
class Together:
    # the listed file
    path: str
    # commits that changed both files
    count: int
    # commits that changed the listed file
    commits: int


@dataclass(frozen=True)
class Suggestion:
    path: str
    # best share first; empty when no commit changed it with a listed file
    together: list[Together]
    # one entry for each listed file it imports
    imports: list[query.Dependent]


@dataclass(frozen=True)
class Suggestions:
    # each in order, best first
    files: list[Suggestion]
    tests: list[Suggestion]
    # the first `STRONG_LIMIT` of both lists together that pass the higher bar
    strong: list[Suggestion]


def is_document(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in _DOCUMENTS


def _share(together: Together) -> float:
    return together.count / (together.commits + SMOOTHING)


def suggest(conn: sqlite3.Connection, root: Path, paths: Iterable[str]) -> Suggestions:
    """`paths` are repository paths with `/`; one the graph does not know adds nothing. `root` is
    the worktree: the history also names files that are gone from it, and those are left out."""
    listed = set(paths)
    together: dict[str, list[Together]] = {}
    for path, other, count, commits in conn.execute(
            "SELECT c.path, p.b, p.count, c.commits FROM cochange p "
            "JOIN cochange_commits c ON c.path = p.a WHERE p.a IN (SELECT value FROM json_each(?1)) "
            "UNION ALL SELECT c.path, p.a, p.count, c.commits FROM cochange p "
            "JOIN cochange_commits c ON c.path = p.b WHERE p.b IN (SELECT value FROM json_each(?1))",
            (json.dumps(sorted(listed)),)):
        together.setdefault(other, []).append(Together(path, count, commits))
    imports: dict[str, list[query.Dependent]] = {}
    for dependent in query.dependents(conn, listed):
        imports.setdefault(dependent.path, []).append(dependent)
    tests = {path for (path,) in conn.execute("SELECT path FROM files WHERE test")}
    listed_stems = {PurePosixPath(path).stem for path in listed}

    ranked: list[tuple[float, Suggestion]] = []
    for path in (together.keys() | imports.keys()) - listed:
        found = Suggestion(path, sorted(together.get(path, []), key=lambda t: (-_share(t), t.path)),
                           imports.get(path, []))
        share = _share(found.together[0]) if found.together else 0.0
        if share < MAP_SHARE and not found.imports or is_document(path) \
                or not (root / path).is_file():
            continue
        score = (share + COVERAGE_WEIGHT * len(found.together) / len(listed)
                 + IMPORT_WEIGHT * min(len(found.imports), IMPORTS_COUNTED))
        if path in tests and _TEST_MARK.sub("", PurePosixPath(path).stem) in listed_stems:
            score += NAMED_TEST_WEIGHT
        ranked.append((score, found))
    # a file that only imports a listed file comes after every file that changed with one
    order = [s for _, s in sorted(ranked, key=lambda r: (not r[1].together, -r[0], r[1].path))]
    return Suggestions(
        files=[s for s in order if s.path not in tests],
        tests=[s for s in order if s.path in tests],
        strong=[s for s in order if any(_share(t) >= STRONG_SHARE and t.count >= STRONG_COUNT
                                        for t in s.together)][:STRONG_LIMIT])
