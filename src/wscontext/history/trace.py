"""Read-only Git queries: blame for a line range, commit metadata (`ctx why`), and the commits and
files of a change (`ctx after`)."""

import re
from dataclasses import dataclass, field

from wscontext.gitutil import GitError, git, git_bytes
from wscontext.store.paths import StorePaths, is_safe_name

TRAILER = "AI-Session"
UNCOMMITTED = "0" * 40
_HEADER = re.compile(r"([0-9a-f]{40}|[0-9a-f]{64}) \d+ (\d+)(?: \d+)?")


class NotTracked(Exception):
    """The file has no history: it is not in `HEAD`."""


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    date: str
    author: str
    subject: str
    sessions: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Change:
    before: str | None  # None: the change starts with a first commit
    after: str | None  # None: the working folder
    commits: list[str]  # newest first
    files: list[str]  # changed between the two states; renames count as both names


def change(store: StorePaths, spec: str | None = None, start: str | None = None) -> Change:
    """The change `spec` names: a commit, a range `A..B` (an empty side is `HEAD`), or None for the
    commits that the upstream branch does not have together with the working folder. `start`, given
    without `spec`, takes the commit's place of the upstream branch. A range starts at the last
    commit that both sides have. ValueError says why there is no answer."""
    ends = [] if spec is None else [end or "HEAD" for end in re.split(r"\.\.\.?", spec, maxsplit=1)]
    if start is not None:
        ends, after = [start, "HEAD"], None
    elif spec is None:
        upstream = _commit(store, "@{upstream}")
        if upstream is None:
            raise ValueError("this branch has no remote branch to compare with; give a commit or "
                             "a range, for example `ctx after HEAD~3..HEAD`")
        ends, after = [upstream, "HEAD"], None
    shas = []
    for end in ends:
        sha = _commit(store, end)
        if sha is None:
            raise ValueError(f"`{end}` is not a commit that Git knows")
        shas.append(sha)
    head = shas[-1]
    if len(shas) == 1:
        before = _commit(store, f"{head}^1")
    else:
        try:
            before = git("merge-base", *shas, cwd=store.root).strip()
        except GitError as e:
            if e.returncode != 1:
                raise
            raise ValueError("the two commits have no history in common") from None
    if spec is not None:
        after = head
    commits_ = git("rev-list", f"{before}..{head}" if before else head, cwd=store.root).split()
    if before is None:
        files = _names(store, "ls-tree", "-r", "-z", "--name-only", head)
    else:
        files = _names(store, "diff", "--name-only", "--no-renames", "--no-ext-diff", "-z", before,
                       *([after] if after else []), "--")
        if after is None:
            files += _names(store, "ls-files", "-z", "--others", "--exclude-standard")
    return Change(before, after, commits_, sorted(set(files)))


def markdown_files(store: StorePaths) -> list[str]:
    """The Markdown files of the working folder, the untracked ones too."""
    found = _names(store, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
                   ":(icase)*.md", ":(icase)*.markdown", ":(icase)*.mdx")
    return sorted({f for f in found if f.isprintable()})


def _names(store: StorePaths, *args: str) -> list[str]:
    """The file names of a `-z` listing. A name that is not UTF-8 is still one name."""
    out = git_bytes(*args, cwd=store.root).decode("utf-8", "replace")
    return [name for name in out.split("\0") if name]


def _commit(store: StorePaths, name: str) -> str | None:
    try:
        return git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}",
                   cwd=store.root).strip()
    except GitError:
        return None


def blame(store: StorePaths, rel: str, start: int | None = None,
          end: int | None = None) -> dict[str, list[int]]:
    """Commit SHA -> the file's line numbers it last changed; uncommitted lines map to zeros.

    Raises NotTracked for a file Git has no history for, ValueError for a bad line range.
    """
    args = ["blame", "--porcelain"]
    if start is not None:
        args += ["-L", f"{start},{end if end is not None else start}"]
    try:
        out = git(*args, "--", rel, cwd=store.root)
    except GitError as e:
        if "no such path" in e.stderr:
            raise NotTracked(rel) from None
        if "has only" in e.stderr or "invalid line" in e.stderr:
            raise ValueError(e.stderr.strip()) from None
        raise
    lines: dict[str, list[int]] = {}
    for row in out.split("\n"):
        if row.startswith("\t"):
            continue
        m = _HEADER.fullmatch(row)
        if m:
            lines.setdefault(m.group(1), []).append(int(m.group(2)))
    return lines


def commits(store: StorePaths, shas: list[str]) -> dict[str, CommitInfo]:
    """Date, author, subject and `AI-Session` trailers of each commit, by full SHA."""
    if not shas:
        return {}
    out = git("log", "--no-walk=unsorted", "--no-show-signature", "--stdin",
              f"--format=%H%x1f%aI%x1f%ae%x1f%s%x1f%(trailers:key={TRAILER},valueonly,separator=%x2c)%x00",
              cwd=store.root, input="".join(f"{s}\n" for s in shas))
    found = {}
    for chunk in out.split("\0"):
        fields = chunk.strip("\n").split("\x1f")
        if len(fields) == 5:
            sessions = [s.strip() for s in fields[4].split(",") if is_safe_name(s.strip())]
            found[fields[0]] = CommitInfo(fields[0], fields[1], fields[2], fields[3], sessions)
    return found
