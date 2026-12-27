"""Picks past changes to older code and collects what a reviewer needs to judge each one
(docs/hist/wscontext-phase-8.md § 4).

    .venv/bin/python acceptance/reason_check.py pick
    .venv/bin/python acceptance/reason_check.py write

No Claude Code session, no API usage, no network. Everything it
writes goes to `--out` (default `~/.cache/wscontext-reason-check`), never into the repository: the
cases quote stored sessions.

A case is one file in one commit, where the commit changed or removed lines that a commit of other
sessions wrote. Sessions come from the commit message and from the checkpoint record. Markdown
documents, new files, deleted files, merges and pure additions give no case.

`pick` takes 40 cases with a fixed seed, at most 3 of one commit, and writes `cases.json`: commits
and paths, no text. It never replaces an existing `cases.json`.

`write` reads `cases.json` and writes `case-01.md` to `case-40.md`: the parent commit, the reason, the
change and the code before it. It makes the reasons again in a temporary copy of the store, so the
repository's own index stays as it is. The reason is that of the first commit in the case's `behind`
that has one. It also makes `clone`, a local clone for the comments, commit messages and documents of
that time. It never replaces files either.
"""

import argparse
import json
import random
import re
import shutil
import sys
import tempfile
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from wscontext.gitutil import git, git_bytes  # noqa: E402
from wscontext.history import trace  # noqa: E402
from wscontext.index import build, db  # noqa: E402
from wscontext.index.reasons import Quote, reasons_for  # noqa: E402
from wscontext.store.paths import StorePaths  # noqa: E402
from wscontext.store.records import RecordError, read_checkpoint  # noqa: E402

CASES, PER_COMMIT, SEED = 40, 3, 8
OUT = Path.home() / ".cache" / "wscontext-reason-check"
PROCESSES = 8
AROUND = 30  # lines of the old code shown on each side of a changed line
MOST_LINES = 600  # of the change and of the old code, each
_HUNK = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+")
_BLAMED = re.compile(rb"([0-9a-f]{40}|[0-9a-f]{64}) \d+ \d+")


@dataclass(frozen=True)
class Case:
    commit: str
    path: str
    old_path: str  # the file's name before the commit
    behind: list[str]  # the commits of other sessions that wrote the changed lines, most lines first


def linked(store: StorePaths, shas: list[str]) -> dict[str, set[str]]:
    """The sessions of each commit: its trailers and its checkpoint."""
    sessions = {sha: set(info.sessions) for sha, info in trace.commits(store, shas).items()}
    for sha in shas:
        try:
            sessions[sha].update(read_checkpoint(store, sha).session_ids)
        except (OSError, RecordError):
            pass
    return sessions


def changes(store: StorePaths, rev: str) -> list[tuple[str, str, str, list[tuple[int, int]]]]:
    """(commit, path, path before, changed old lines as first and last) of every file a commit up
    to `rev` changed. Of a file with only added lines, the list is empty."""
    out = git_bytes("-c", "core.quotepath=off", "-c", "diff.noprefix=false",
                    "-c", "diff.mnemonicPrefix=false", "log", "--no-merges", "--no-show-signature",
                    "-p", "-U0", "-M", "--diff-filter=MR", "--no-color", "--no-ext-diff",
                    "--no-textconv", "--format=%x01%H", rev, cwd=store.root)
    found: list[tuple[str, str, str, list[tuple[int, int]]]] = []
    sha, before, in_header = "", "", False
    for line in out.split(b"\n"):
        if line.startswith(b"\x01"):
            sha = line[1:].decode()
        elif line.startswith(b"diff --git "):
            in_header = True
        elif in_header and line.startswith(b"--- a/"):
            before = line[6:].rstrip(b"\t").decode("utf-8", "replace")
        elif in_header and line.startswith(b"+++ b/"):
            found.append((sha, line[6:].rstrip(b"\t").decode("utf-8", "replace"), before, []))
        elif (hunk := _HUNK.match(line)) and found:
            in_header = False
            first, count = int(hunk[1]), int(hunk[2] or 1)
            if count:
                found[-1][3].append((first, first + count - 1))
    return found


def candidates(store: StorePaths, rev: str = "HEAD") -> list[Case]:
    """Every case up to `rev`, in the order of `git log`."""
    sessions = linked(store, git("rev-list", rev, cwd=store.root).split())

    def case(change: tuple[str, str, str, list[tuple[int, int]]]) -> Case | None:
        sha, path, before, lines = change
        if not lines or not sessions[sha] or path.lower().endswith((".md", ".markdown")):
            return None
        out = git_bytes("blame", "--porcelain", *(f"-L{a},{b}" for a, b in lines), sha + "^", "--",
                        before, cwd=store.root)
        wrote: dict[str, int] = {}
        for row in out.split(b"\n"):
            if blamed := _BLAMED.match(row):
                behind = blamed[1].decode()
                wrote[behind] = wrote.get(behind, 0) + 1
        others = [b for b in sorted(wrote, key=lambda b: (-wrote[b], b))
                  if sessions[b] and not sessions[b] & sessions[sha]]
        return Case(sha, path, before, others) if others else None

    with ThreadPoolExecutor(PROCESSES) as pool:
        return [c for c in pool.map(case, changes(store, rev)) if c is not None]


def pick(found: list[Case], seed: int = SEED) -> list[Case]:
    """At most `CASES` cases, at most `PER_COMMIT` of one commit."""
    order = sorted(found, key=lambda c: (c.commit, c.path))
    random.Random(seed).shuffle(order)
    picked: list[Case] = []
    for case in order:
        if len(picked) < CASES and sum(p.commit == case.commit for p in picked) < PER_COMMIT:
            picked.append(case)
    return picked


def run_pick(store: StorePaths, out: Path) -> int:
    target = out / "cases.json"
    if target.exists():
        print(f"{target} exists: the cases are fixed", file=sys.stderr)
        return 1
    rev = git("rev-parse", "HEAD", cwd=store.root).strip()
    found = candidates(store, rev)
    picked = pick(found)
    out.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"head": rev, "seed": SEED, "cases": [asdict(c) for c in picked]},
                                 indent=1) + "\n", encoding="utf-8")
    for name, cases in (("found", found), ("picked", picked)):
        print(f"{name}: {len(cases)} cases in {len({c.commit for c in cases})} commits and "
              f"{len({c.path for c in cases})} files")
    print(target)
    return 0


def reasons(store: StorePaths, shas: set[str]) -> dict[str, list[Quote]]:
    """The reason of each commit, from an index made in a temporary copy of the store."""
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp)
        for part in ("raw/sessions", "records"):
            if (store.local / part).is_dir():
                shutil.copytree(store.local / part, local / part)
        copy = replace(store, local=local, raw=local / "raw", records=local / "records",
                       index=local / "index", state=local / "state", logs=local / "logs")
        build.refresh(copy)
        with closing(db.connect(copy, readonly=True)) as conn:
            return reasons_for(conn, shas)


def _cut(lines: list[str], whole: str) -> str:
    if len(lines) > MOST_LINES:
        lines = [*lines[:MOST_LINES], f"… {len(lines) - MOST_LINES} more lines: see {whole}"]
    return "\n".join(lines)


def _quoted(quote: Quote) -> str:
    asked = f"> Claude asked: {quote.question}\n>\n> The user answered: " if quote.question else "> "
    return f"{quote.date[:10]}\n\n{asked}{quote.text}"


def case_text(store: StorePaths, number: int, case: Case, found: dict[str, list[Quote]]) -> str:
    parent = git("rev-parse", case.commit + "^", cwd=store.root).strip()
    info = trace.commits(store, [case.commit, *case.behind])
    change = git_bytes("diff", "-M", "--no-color", "--no-ext-diff", "--no-textconv", parent,
                       case.commit, "--", case.old_path, case.path, cwd=store.root
                       ).decode("utf-8", "replace").splitlines()
    before = git_bytes("show", "--no-textconv", f"{parent}:{case.old_path}", cwd=store.root
                       ).decode("utf-8", "replace").splitlines()
    near: set[int] = set()
    for line in change:
        if hunk := _HUNK.match(line.encode()):
            first, count = int(hunk[1]), int(hunk[2] or 1)
            near.update(range(max(1, first - AROUND), min(len(before), first + count + AROUND) + 1))
    old = []
    for n in sorted(near):
        if n > 1 and n - 1 not in near:
            old.append("…")
        old.append(f"{n:5} {before[n - 1]}")
    sha = next((b for b in case.behind if found.get(b)), None)
    reason = "There is no reason to show." if sha is None else (
        f"From commit {sha[:12]} of {info[sha].date[:10]}, \"{info[sha].subject}\", which wrote some "
        "of the changed lines. The user's words in the session behind that commit:\n\n"
        + "\n\n".join(map(_quoted, found[sha])))
    return (f"# Case {number:02}\n\n"
            f"- File: `{case.path}`" + (f", before `{case.old_path}`" if case.old_path != case.path
                                        else "")
            + f"\n- Changed by commit {case.commit} of {info[case.commit].date[:10]}\n"
            f"- The state before the change is commit {parent}. "
            f"`git -C clone show {parent}:<path>` shows a file of that time.\n\n"
            f"## Reason\n\n{reason}\n\n## Change\n\n~~~~diff\n"
            + _cut(change, f"git -C clone show {case.commit} -- {case.path}")
            + "\n~~~~\n\n## Code before the change\n\n~~~~\n"
            + _cut(old, f"git -C clone show {parent}:{case.old_path}") + "\n~~~~\n")


def run_write(store: StorePaths, out: Path) -> int:
    source = out / "cases.json"
    if not source.is_file():
        print(f"{source} is missing: run `pick` first", file=sys.stderr)
        return 1
    if any(out.glob("case-*.md")) or (out / "clone").exists():
        print(f"{out} has case files or a clone already", file=sys.stderr)
        return 1
    cases = [Case(**c) for c in json.loads(source.read_text(encoding="utf-8"))["cases"]]
    found = reasons(store, {b for c in cases for b in c.behind})
    if missing := {b for c in cases for b in c.behind} - set(found):
        print(f"no answer for commits {', '.join(sorted(missing))}: the index is not complete",
              file=sys.stderr)
        return 1
    for n, case in enumerate(cases, 1):
        (out / f"case-{n:02}.md").write_text(case_text(store, n, case, found), encoding="utf-8")
    git("clone", "-q", "--no-checkout", str(store.root), str(out / "clone"), cwd=out)
    shown = sum(any(found.get(b) for b in c.behind) for c in cases)
    print(f"{len(cases)} case files, {shown} with a reason, in {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("pick", "write"))
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    store, out = StorePaths.resolve(args.repo), args.out.resolve()
    if any(out.is_relative_to(root) for root in (ROOT, store.root.resolve())):
        parser.error("--out must be outside the repository")
    return (run_pick if args.action == "pick" else run_write)(store, out)


if __name__ == "__main__":
    sys.exit(main())
