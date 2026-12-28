"""The documents to check after a change: those that write a name the change removed, and those
that name a changed file. Stdlib and Git only (hook path)."""

import re
import subprocess
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from wscontext.gitutil import GitError, git_bytes, git_start

_MARKDOWN = {".markdown", ".md", ".mdx"}
# every other file counts as code: a name that one still has is not gone
_PROSE = (*sorted(_MARKDOWN), ".rst", ".adoc")
_CODE = (".", *(f":(exclude,icase)*{suffix}" for suffix in _PROSE))
# more names than this are searched for only once the documents have narrowed them down
_EARLY = 100
# file and folder names of the documents that record the past
_PAST = {"adr", "archive", "changelog", "decisions", "hist", "history", "news", "roadmap"}
# a plan too, by a word of such a name; a word ends at anything that is not a letter
_PLAN = re.compile(r"(?<![^\W\d_])plans?(?![^\W\d_])")

# an option with its dashes, or a word as code writes one
_NAME = re.compile(r"(?<![\w-])--[A-Za-z0-9](?:[\w-]*\w)?|(?<!\w)[A-Za-z_]\w*")
_DEFINED = re.compile(
    r"\s*(?:(?:export|default|pub(?:\([^)]*\))?|public|private|protected|static|final|abstract|"
    r"async|unsafe|const)\s+)*"
    r"(?:def|class|fn|func|function|struct|enum|trait|interface)\b\s*(?:\([^)]*\)\s*)?"
    r"([A-Za-z_]\w*)")
_FENCE = re.compile(r"\s*(`{3,}|~{3,})")
_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
_LIST_ITEM = re.compile(r"\s*([-*+]|\d+[.)])\s")
_DOT_FOLDERS = re.compile(r"(?<![\w.@+$%~/-])(\.\.?/)+")
# a path as a text writes it, without the characters that Markdown and prose put around one
_WRITTEN = re.compile(r"[\w.@+$%~/-]+")


@dataclass(frozen=True)
class Finding:
    document: str
    # the first line of the document that writes the name, from 1
    line: int
    name: str


@dataclass(frozen=True)
class Gone:
    # in the order of document, line and name; one for each document and name
    found: list[Finding]
    # the documents that record the past and write such a name: left out of `found`
    past: list[str]


def is_past(path: str) -> bool:
    """A document that records the past, a plan too, known by a folder name or its file name."""
    parts = PurePosixPath(path.lower()).parts
    return any(part in _PAST or _PLAN.search(part)
               for part in (*parts[:-1], PurePosixPath(parts[-1]).stem))


def gone(root: Path, before: str | None, after: str | None, deadline: float | None = None) -> Gone:
    """The names that are on a removed line or are a deleted file's path, that a Markdown document
    still writes, and that the code at `after` no longer has. A name other than a path counts only
    between backticks or in a code block. `after` is a commit, or None for the working folder with
    its untracked files. `before` is None for a first commit, which removes nothing. `deadline`
    is a `time.monotonic()` value; after it the answer is empty. A commit that Git does not know
    raises `GitError`."""
    if before is None:
        return Gone([], [])
    try:
        return _gone(root, before, after, deadline)
    except subprocess.TimeoutExpired:
        return Gone([], [])


def _git(root: Path, deadline: float | None, *args: str, input: bytes | None = None) -> str:
    left = None if deadline is None else deadline - time.monotonic()
    if left is not None and left <= 0:
        raise subprocess.TimeoutExpired("git", 0)
    return git_bytes(*args, cwd=root, input=input, timeout=left).decode("utf-8", "replace")


def _gone(root: Path, before: str, after: str | None, deadline: float | None) -> Gone:
    states = [before] if after is None else [before, after]
    # one call for both: the paths of the changed files, then, past an empty field, the patch
    out = _git(root, deadline, "diff", "--no-color", "--no-ext-diff", "--no-textconv",
               "--no-renames", "--raw", "-z", "-p", "-U0", *states, "--")
    raw, _, patch = out.partition("\0\0")
    removed: set[str] = set()
    defined: set[str] = set()
    added: set[str] = set()
    hunk = prose = False
    for line in patch.split("\n"):
        if line.startswith("diff "):
            hunk = False
            prose = line.rstrip('"').lower().endswith(_PROSE)  # a quoted path ends with `"`
        elif line.startswith("@@"):
            hunk = not prose
        elif hunk and line.startswith("-"):
            removed.update(_NAME.findall(line, 1))
            if match := _DEFINED.match(line, 1):
                defined.add(match[1])
        elif hunk and line.startswith("+"):
            added.update(_NAME.findall(line, 1))
    names = {n for n in removed - added if n in defined or _looks_like_a_name(n)}
    fields = raw.split("\0")
    paths = {p for status, p in zip(fields[::2], fields[1::2])
             if status.endswith("D") and p.isprintable()
             and not (after is None and (root / p).is_file())}
    if not names and not paths:
        return Gone([], [])

    # the search of the code takes longest, so it runs while the documents are read
    search = None
    if 0 < len(names) <= _EARLY:
        search = git_start(*_search(after, _perl(sorted(names))), cwd=root)
    try:
        listed = ("ls-files", "-z", "--cached", "--others", "--exclude-standard") if after is None \
            else ("ls-tree", "-r", "-z", "--name-only", after)
        files = [p for p in _git(root, deadline, *listed).split("\0") if p]
        # an ending that another file has too may well mean that file
        paths = {p for p in paths if not any(f.endswith("/" + p) for f in files)}
        documents = [p for p in files
                     if PurePosixPath(p).suffix.lower() in _MARKDOWN and p.isprintable()]
        hits = []
        for document, text in _read(root, after, documents, deadline):
            if deadline is not None and time.monotonic() > deadline:
                return Gone([], [])
            hits += [Finding(document, line, name)
                     for name, line in mentions(text, names, paths).items()]

        wanted = sorted({hit.name for hit in hits} - paths)
        if wanted:
            kept = set(_NAME.findall(_lines_with(root, after, wanted, search, deadline)))
            hits = [hit for hit in hits if hit.name not in kept]
    finally:
        if search:  # nothing to do when it was read to its end
            search.kill()
            search.stdout.close()
            search.wait()
    hits.sort(key=lambda hit: (hit.document, hit.line, hit.name))
    return Gone([hit for hit in hits if not is_past(hit.document)],
                sorted({hit.document for hit in hits if is_past(hit.document)}))


def _search(after: str | None, pattern: list[str]) -> list[str]:
    """The `git grep` of the code at `after`."""
    return ["grep", "-I", "-h", "--no-color", *pattern,
            *(["--untracked"] if after is None else [after]), "--", *_CODE]


def _perl(names: list[str]) -> list[str]:
    # one Perl expression is several times faster than many fixed strings
    return ["-P", "-e", rf"(?<!\w)(?:{'|'.join(map(re.escape, names))})(?!\w)"]


def _lines_with(root: Path, after: str | None, names: list[str], started: subprocess.Popen | None,
                deadline: float | None) -> str:
    """The lines of the code at `after` that have one of `names` as a word. `started` searches for
    these and maybe more names; a line too many changes nothing."""
    if started:
        left = None if deadline is None else max(deadline - time.monotonic(), 0)
        out = started.communicate(timeout=left)[0]
        if started.returncode in (0, 1):  # 1: no line has any of them
            return out.decode("utf-8", "replace")
    fixed = ["-w", "-F", *(arg for name in names for arg in ("-e", name))]
    for pattern in (_perl(names), fixed):
        try:
            return _git(root, deadline, *_search(after, pattern))
        except GitError as e:
            if e.returncode == 1:
                return ""
            if pattern is fixed:  # else: this Git is built without Perl expressions
                raise


def _looks_like_a_name(name: str) -> bool:
    if name.startswith("--"):
        return True
    if not name.strip("_"):
        return False
    return "_" in name or (any(c.isupper() for c in name[1:]) and any(c.islower() for c in name))


def _read(root: Path, after: str | None, documents: list[str],
          deadline: float | None) -> Iterable[tuple[str, str]]:
    if after is None:
        for path in documents:
            file = root / path
            # a link may point out of the repository
            if file.is_file() and not file.is_symlink():
                yield path, file.read_text(encoding="utf-8", errors="replace")
        return
    if not documents:
        return
    left = None if deadline is None else max(deadline - time.monotonic(), 0)
    data = git_bytes("cat-file", "--batch", cwd=root, timeout=left,
                     input="".join(f"{after}:{path}\n" for path in documents).encode("utf-8"))
    at = 0
    for path in documents:
        end = data.index(b"\n", at)
        header = data[at:end].split()
        at = end + 1
        if header[-1] == b"missing":
            continue
        size = int(header[-1])
        yield path, data[at:at + size].decode("utf-8", "replace")
        at += size + 1


def mentions(text: str, names: set[str], paths: set[str]) -> dict[str, int]:
    """The first line of a Markdown text that writes each of `names` as code, between backticks or
    in a code block, and each of `paths` anywhere."""
    found: dict[str, int] = {}
    lines = text.split("\n")
    bare = _DOT_FOLDERS.sub("", text).split("\n") if paths else []
    for path in paths:
        if path not in text:
            continue
        # a single word without a dot, such as `build`, is a path only when it is code
        if "/" not in path and "." not in path:
            names = names | {path}
            continue
        whole = re.compile(rf"(?<![\w./-]){re.escape(path)}(?!\.?[\w/-])")
        for number, line in enumerate(bare, 1):
            if whole.search(line):
                found[path] = number
                break
    if not any(name in text for name in names):
        return found

    def code(part: str, number: int) -> None:
        for name in _NAME.findall(part):
            if name in names:
                found[name] = min(found.get(name, number), number)

    paragraph: list[str] = []
    fence = None
    indented = in_list = False
    after_blank = True
    # the last, empty line closes a paragraph
    for number, line in enumerate([*lines, ""], 1):
        blank = not line.strip()
        opened = _FENCE.match(line)
        deep = line.startswith(("    ", "\t"))
        indented = fence is None and deep and not in_list and (indented and not blank
                                                              or after_blank and not blank)
        if paragraph and (blank or opened or indented or fence):
            joined = "\n".join(paragraph)
            first = number - len(paragraph)
            for span in _SPAN.finditer(joined):
                at = first + joined.count("\n", 0, span.start(2))
                for offset, part in enumerate(span[2].split("\n")):
                    code(part, at + offset)
            paragraph = []
        if fence:
            if opened and opened[1].startswith(fence) and not line[opened.end():].strip():
                fence = None
            else:
                code(line, number)
        elif opened:
            fence = opened[1]
        elif indented:
            code(line, number)
        elif not blank:
            paragraph.append(line)
            if not deep:
                in_list = bool(_LIST_ITEM.match(line))
        after_blank = blank
    return found


def named(text: str, root: Path, known: set[str]) -> tuple[list[str], set[str]]:
    """The files of `known` that the text names, in its order: by the full path, or by an ending
    that only one of them has. Then the files that an ending of more than one may mean."""
    text = text.replace("\\", "/").replace(f"{root.as_posix()}/", "")
    text = _DOT_FOLDERS.sub("", text)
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
    found_files: dict[str, None] = {}
    unclear: set[str] = set()
    for _, name in sorted(written):
        # the history also knows files that are gone
        fits = [p for p in by_name.get(name.rpartition("/")[2], [])
                if (p == name or p.endswith("/" + name)) and (root / p).is_file()]
        if "/" in name and name in fits:
            fits = [name]
        if len(fits) == 1:
            found_files[fits[0]] = None
        else:
            unclear.update(fits)
    return list(found_files), unclear


def naming(root: Path, changed: Iterable[str], documents: Iterable[str]) -> dict[str, list[str]]:
    """Of `documents`, each one that names a file of `changed`, with those files in the order it
    names them. A document that is itself in `changed` is left out, and a changed Markdown file is
    not looked for. Paths are repository paths with `/`; the documents are read in the working
    folder."""
    changed = set(changed)
    listed = git_bytes("ls-files", "-z", "--cached", "--others", "--exclude-standard", cwd=root)
    known = {p for p in listed.decode("utf-8", "replace").split("\0") if p.isprintable()}
    wanted = {p for p in changed if PurePosixPath(p).suffix.lower() not in _MARKDOWN}
    out: dict[str, list[str]] = {}
    for document in documents:
        file = root / document
        if document in changed or not wanted or not file.is_file() or file.is_symlink():
            continue
        files, _ = named(file.read_text(encoding="utf-8", errors="replace"), root, known)
        if hit := [p for p in files if p in wanted]:
            out[document] = hit
    return out
