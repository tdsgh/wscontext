"""One handler per Git hook. Each stays cheap: checkpoints and history pushes go to the worker."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from wscontext.adapters.claude_home import calling_session
from wscontext.capture.state import (active_path, commit_notices_path, drop_edits, edits_path,
                                     git_value, read_json, sweep_due, update_json, worktree_key)
from wscontext.capture.worker import spawn_worker
from wscontext.config import Config
from wscontext.gitutil import GitError, git, git_bytes
from wscontext.graph import start
from wscontext.logs import now_iso
from wscontext.redact.redactor import redact_text
from wscontext.store.locks import LockTimeout
from wscontext.store.paths import StorePaths, is_safe_name
from wscontext.store.records import atomic_write, checkpoint_path

TRAILER = "AI-Session"
WORKER = "wscontext.githooks.worker"
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# The characters Git chooses from for `core.commentChar = auto`.
AUTO_COMMENT_CHARS = "#;@!$%^&|:"
# the longest the notice after a commit may take, far below the hook's time budget
NOTICE_SECONDS = 0.3
# names the notice shows: with its first and last line it has at most five lines
NOTICE_NAMES = 3


def spawn(store: StorePaths, *args: str) -> None:
    spawn_worker([args[0], str(store.root), *args[1:]], store.root, module=WORKER)


def commit_links(store: StorePaths, revs: list[str]) -> dict[str, tuple[str, list[str]]]:
    """For each commit, by full SHA: its author email and the session IDs in its trailers."""
    out = git("log", "--no-walk=unsorted", "--no-show-signature", "--stdin",
              f"--format=%H%n%ae%n%(trailers:key={TRAILER},valueonly)%x00",
              cwd=store.root, input="".join(f"{rev}\n" for rev in revs))
    links = {}
    for chunk in out.split("\0"):
        lines = chunk.strip("\n").split("\n")
        if len(lines) >= 2 and SHA.fullmatch(lines[0]):
            links[lines[0]] = (lines[1], [s.strip() for s in lines[2:] if is_safe_name(s.strip())])
    return links


def _listed_edits(store: StorePaths, config: Config) -> dict[str, dict[str, str]]:
    """This worktree's uncommitted edits: {path: {session ID: time}}."""
    edits = read_json(edits_path(store)).get(worktree_key(store, config))
    return edits if isinstance(edits, dict) else {}


def _in_commit(listed: dict[str, dict[str, str]], files: set[str],
               config: Config) -> dict[str, dict[str, str]]:
    """The listed edits of `files`. The list holds redacted paths."""
    if any("[REDACTED:" in path for path in listed):
        files = files | {redact_text(f, config)[0] for f in files}
    return {path: sessions for path, sessions in listed.items() if path in files}


def _names(out: bytes) -> set[str]:
    return {os.fsdecode(name) for name in out.split(b"\0") if name}


def _staged_files(store: StorePaths) -> set[str]:
    """The files of the commit being made. Of a merge, only those that differ from every side:
    the others were committed on one of them. Git's `GIT_INDEX_FILE` names the index to read."""

    def differing(rev: str) -> set[str]:
        return _names(git_bytes("diff-index", "--cached", "--name-only", "-z", "--no-renames", rev,
                                "--", cwd=store.root))

    try:
        files = differing("HEAD")
    except GitError:
        if git_value(store, "rev-parse", "--verify", "--quiet", "HEAD"):
            raise
        # a first commit: everything differs from the empty tree
        return differing(git("hash-object", "-t", "tree", "--stdin", cwd=store.root, input="").strip())
    merge_head = store.git_dir / "MERGE_HEAD"
    if merge_head.is_file():
        for side in merge_head.read_text(encoding="utf-8").split():
            files &= differing(side)
    return files


def linked_sessions(caller: str | None, listed: dict[str, dict[str, str]], files: set[str],
                    config: Config) -> list[str]:
    """The sessions a commit of `files` links to: `caller`, the one that makes it, then those with
    an edit of one of the files on the list of uncommitted ones, by edit time.
    `acceptance/commit_links.py` applies it to past commits."""
    edits = _in_commit(listed, files, config).values()
    times = sorted((at, sid) for ids in edits for sid, at in ids.items() if is_safe_name(sid))
    return list(dict.fromkeys([*([caller] if caller else []), *(sid for _, sid in times)]))


def taking_part(store: StorePaths, config: Config) -> list[str]:
    """The sessions that take part in the commit being made: the one that makes it, when it is
    active in any worktree of this clone, then those with an uncommitted edit in it."""
    caller = calling_session()
    if not (caller and any(isinstance(ids, dict) and caller in ids
                           for ids in read_json(active_path(store)).values())):
        caller = None
    listed = _listed_edits(store, config)
    return linked_sessions(caller, listed, _staged_files(store) if listed else set(), config)


def _rebasing(store: StorePaths) -> bool:
    """During a rebase or `git am`."""
    return any((store.git_dir / name).is_dir() for name in ("rebase-merge", "rebase-apply"))


def _comment_prefixes(store: StorePaths) -> tuple[str, ...]:
    out = git_value(store, "config", "--get-regexp", r"^core\.comment(string|char)$") or ""
    found = dict(line.split(" ", 1) for line in out.splitlines() if " " in line)
    value = found.get("core.commentstring") or found.get("core.commentchar") or "#"
    return tuple(AUTO_COMMENT_CHARS) if value == "auto" else (value,)


def _is_empty(message: str, comment: tuple[str, ...]) -> bool:
    for line in message.splitlines():
        if line.startswith(comment):
            if " >8 " in line:
                break  # scissors: the rest is the `commit -v` diff
            continue
        if line.strip():
            return False
    return True


def link_sessions(store: StorePaths, config: Config, args: list[str], stdin: str) -> None:
    """`prepare-commit-msg` and `commit-msg`: an `AI-Session` trailer per session that takes part."""
    if not args or not (calling_session() or _listed_edits(store, config)):
        return
    # A rebase or `git am` replays commits that already carry their own trailers.
    if _rebasing(store):
        return
    message = Path(args[0]).resolve()
    # Git does not count a trailer-only message as empty: an aborted editor would commit it.
    # The editor flow is linked by `commit-msg` instead, once the message has text.
    if _is_empty(message.read_text(encoding="utf-8", errors="replace"), _comment_prefixes(store)):
        return
    sessions = taking_part(store, config)
    if not sessions:
        return
    git("interpret-trailers", "--in-place", "--if-exists", "addIfDifferent",
        *(f"--trailer={TRAILER}: {sid}" for sid in sessions), str(message), cwd=store.root)


def _stashed(store: StorePaths) -> set[str]:
    """Files whose changes a stash entry holds, `git stash -u` included, or `--autostash` set
    aside: Git puts those back only after its hooks. Runs Git only when there is one of them."""
    revs = []
    for name in ("rebase-merge/autostash", "rebase-apply/autostash", "MERGE_AUTOSTASH"):
        try:
            revs.append((store.git_dir / name).read_text(encoding="utf-8").strip())
        except OSError:
            pass
    names = set()
    common = store.local.parent
    # A `reftable` repository keeps no file per ref; `stash list` prints nothing without a stash.
    if (common / "logs" / "refs" / "stash").exists() or (common / "reftable").is_dir():
        for name in _names(git_bytes("stash", "list", "-z", "--name-only", "--no-renames",
                                     "--format=%P", cwd=store.root)):
            name = name.removeprefix("\n")
            names.add(name)
            parents = name.split(" ")
            if len(parents) == 3 and all(map(SHA.fullmatch, parents)):
                revs.append(parents[2])  # the untracked files, as a commit of their own
    if revs:
        names |= {name.removeprefix("\n") for name in _names(git_bytes(
            "-c", "log.showRoot=true", "log", "--no-walk", "--no-show-signature", "-z",
            "--name-only", "--no-renames", "--diff-merges=first-parent", "--format=", "--stdin",
            cwd=store.root, input="".join(f"{rev}\n" for rev in revs).encode()))}
    return names


def _clean_edits(store: StorePaths, config: Config, listed: dict[str, dict[str, str]],
                 files: set[str] | None) -> None:
    """Take the edits of `files` off the list, or every edit when None. A file with changes left
    in the working folder, as after `git add -p`, stays on it."""
    done = listed if files is None else _in_commit(listed, files, config)
    if not done:
        return
    # Outside the commit's files, one that Git does not track yet or ignores is an open edit too.
    # `matching` names an ignored folder without listing what is in it.
    others = ("--untracked-files=no",) if files is not None else (
        "--untracked-files=all", "--ignored=matching")
    # `status --porcelain -z` prints `XY <path>`
    left = {os.fsdecode(entry[3:]) for entry in git_bytes(
        "--no-optional-locks", "status", "--porcelain", "-z", "--no-renames", *others,
        "--ignore-submodules=all", cwd=store.root).split(b"\0") if entry}
    if files is None:
        left |= _stashed(store)
    kept = set(_in_commit(done, left, config))
    folders = tuple(f for name in left if name.endswith("/")
                    for f in (name, redact_text(name, config)[0]))
    kept |= {path for path in done if path.startswith(folders)}
    here = worktree_key(store, config)
    # Only the edits read before: a session may have changed a file again since.
    drop_edits(store, config, lambda key, path, sid, at: key == here and path not in kept
               and done.get(path, {}).get(sid) == at)


def _committed(store: StorePaths, config: Config) -> tuple[str, list[str]]:
    """`HEAD` is a commit made here: its checkpoint, a sweep that is due, and the list of edits.
    Returns its SHA and those of its parents."""
    listed = _listed_edits(store, config)
    # The files come with the one Git call that reads the trailers.
    files = ("--name-only", "--no-renames") if listed else ("--no-patch",)
    out = git_bytes("-c", "log.showRoot=true", "log", "-1", "--no-show-signature", "-z",
                    f"--format=%H%n%P%n%(trailers:key={TRAILER},valueonly)%x00", *files, "HEAD",
                    cwd=store.root)
    link, _, names = out.partition(b"\0")
    sha, parents, *trailers = link.decode("utf-8", "replace").split("\n")
    if any(is_safe_name(s.strip()) for s in trailers):
        spawn(store, "checkpoint", sha)
    # a commit also finalizes sessions that went idle (§ 7)
    if sweep_due(store, config):
        spawn_worker(["sweep", "", "", str(store.root)], store.root)
    # During a rebase the working folder is not the one the edits were made in.
    if listed and not _rebasing(store):
        # A conflict solved with one side unchanged leaves the file out of the merge commit.
        _clean_edits(store, config, listed, None if " " in parents
                     else _names(names.lstrip(b"\0").removeprefix(b"\n")))
    return sha, parents.split()


def _stderr_is_read() -> bool:
    """Whether stderr is not the null device. A hook file of 0.10.0 or older sends it there, and a
    name that nobody could see must not be remembered as reported."""
    try:
        null, err = os.stat(os.devnull), os.fstat(sys.stderr.fileno())
    except (OSError, ValueError):
        return True
    return not (null.st_ino and os.path.samestat(null, err))  # no inode: Windows, not known


def _give_notice(store: StorePaths, config: Config, sha: str, parent: str, deadline: float) -> None:
    """Print the names that the commit removed and documents still use, each once for each document.
    None for a cherry-pick, which the reflog tells apart, and none without a reflog."""
    from wscontext.graph.documents import gone  # only a commit loads this, no other hook

    found = gone(store.root, parent, sha, deadline).found
    if not found:
        return
    out = git_bytes("log", "--walk-reflogs", "-1", "--no-show-signature", "--no-color",
                    "--format=%H%n%h%n%gs", "HEAD", cwd=store.root,
                    timeout=max(deadline - time.monotonic(), 0)).decode("utf-8", "replace")
    logged, short, action = out.split("\n")[:3] if out else ("", "", "")
    # `cherry-pick: <subject>`, or `commit (cherry-pick): <subject>` after a conflict
    if logged != sha or "cherry-pick" in action.partition(":")[0]:
        return
    if action.startswith("commit (amend)"):
        # an amend answers for its own change only, also when it rewords a cherry-pick
        found = gone(store.root, "HEAD@{1}", sha, deadline).found
        if not found:
            return
    pairs = {hit: [redact_text(hit.document, config)[0], redact_text(hit.name, config)[0]]
             for hit in found}
    new = []

    def remember(d: dict) -> None:
        notices = d.setdefault("notices", [])
        known = [pair for notice in notices for pair in notice["names"]]
        new.extend(hit for hit in found if pairs[hit] not in known)
        if new:
            notices.append({"at": now_iso(), "commit": sha, "names": [pairs[hit] for hit in new]})

    update_json(commit_notices_path(store), remember, config,
                timeout=max(deadline - time.monotonic(), 0))
    if not new:
        return
    more = f" and {len(new) - NOTICE_NAMES} more" if len(new) > NOTICE_NAMES else ""
    # `gone` leaves out a path with a control character, so each name stays on its line
    print("\n".join(["wscontext: this commit removed names that documents still use.",
                     *(f"- {hit.document}:{hit.line} `{hit.name}`" for hit in new[:NOTICE_NAMES]),
                     f"Check these lines{more}. All documents to check: ctx after {short}"]),
          file=sys.stderr, flush=True)


def post_commit(store: StorePaths, config: Config, args: list[str], stdin: str) -> None:
    sha, parents = _committed(store, config)
    if _rebasing(store):  # the end of the rebase starts the worker
        return
    start.start_worker(store)
    if config.graph.commit_notice and len(parents) == 1 and _stderr_is_read():
        try:
            _give_notice(store, config, sha, parents[0], time.monotonic() + NOTICE_SECONDS)
        except (subprocess.TimeoutExpired, LockTimeout):
            pass  # no notice, and nothing is remembered


def _queue_rewrites(store: StorePaths, config: Config, stdin: str) -> None:
    """Old -> new pairs on stdin; queued for the worker when either side is linked."""
    pairs = []
    for line in stdin.splitlines():
        fields = line.split()
        if len(fields) >= 2 and SHA.fullmatch(fields[0]) and SHA.fullmatch(fields[1]):
            pairs.append((fields[0], fields[1]))
    if not pairs:
        return
    if not (any(checkpoint_path(store, old).exists() for old, _ in pairs)
            or any(ids for _, ids in commit_links(store, [new for _, new in pairs]).values())):
        return
    queue = store.state / "rewrites" / f"{time.time_ns()}-{os.getpid()}.txt"
    text, _ = redact_text("".join(f"{old} {new}\n" for old, new in pairs), config)
    atomic_write(queue, text.encode("utf-8"))
    spawn(store, "rewrite", str(queue))


def post_rewrite(store: StorePaths, config: Config, args: list[str], stdin: str) -> None:
    """After an amend (argument "amend") and at the end of a rebase ("rebase")."""
    _queue_rewrites(store, config, stdin)
    if args[:1] == ["rebase"]:
        # its commits left the list alone; Git's state folder is still there
        _clean_edits(store, config, _listed_edits(store, config), None)
        start.start_worker(store)


def pre_push(store: StorePaths, config: Config, args: list[str], stdin: str) -> None:
    if config.sync.remote:
        try:
            last = json.loads((store.state / "sync.json").read_bytes()).get("push")
            if isinstance(last, dict) and last.get("ok") is False:
                print(f"wscontext: the last history push to {last.get('remote') or config.sync.remote}"
                      f" failed ({last.get('error') or 'no reason recorded'}). "
                      "Run `ctx sync` in this terminal to push it.", file=sys.stderr)
        except (OSError, ValueError, AttributeError):
            pass
        spawn(store, "push")


def post_merge(store: StorePaths, config: Config, args: list[str], stdin: str) -> None:
    """Starts the graph worker; a merge commit made here also gets what `post-commit` does."""
    start.start_worker(store)
    # `--squash` (argument "1") commits later through `post-commit`.
    if args[:1] == ["1"]:
        return
    # A fast-forward leaves HEAD at a commit this merge did not create: its first parent is
    # ORIG_HEAD only for a new merge commit, and a one-step fast-forward onto someone else's
    # merge commit is told apart by the reflog.
    out = git("rev-list", "--parents", "-1", "HEAD", cwd=store.root).split()
    if len(out) < 3 or out[1] != git("rev-parse", "--verify", "ORIG_HEAD", cwd=store.root).strip():
        return
    if git("reflog", "-1", "--format=%gs", "HEAD", cwd=store.root).strip().endswith("Fast-forward"):
        return
    _committed(store, config)


def post_checkout(store: StorePaths, config: Config, args: list[str], stdin: str) -> None:
    """Arguments: old HEAD, new HEAD, and "1" for a branch checkout, "0" for a file checkout."""
    if args[2:3] != ["1"]:
        return
    try:
        # A rebase checks out its base first. With nothing to replay, as when it only moves the
        # branch forward, that is also its end: `post-rewrite` does not run.
        todo = (store.git_dir / "rebase-merge" / "git-rebase-todo").read_text(encoding="utf-8")
    except OSError:
        todo = ""
    if todo.strip() in ("", "noop"):
        start.start_worker(store)


HANDLERS = {
    "prepare-commit-msg": link_sessions,
    "commit-msg": link_sessions,
    "post-commit": post_commit,
    "post-rewrite": post_rewrite,
    "pre-push": pre_push,
    "post-checkout": post_checkout,
    "post-merge": post_merge,
}
