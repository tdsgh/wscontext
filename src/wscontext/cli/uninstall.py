"""`ctx uninstall`: the reverse of `ctx init` for this clone. Captured data is kept.

`ctx uninstall --data` previews deleting it too and prints a token; `--offer TOKEN` deletes
(D4). Nothing here contacts a remote, and nothing is deleted through a link. State that cannot
be read refuses the deletion.
"""

import dataclasses
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path

from wscontext.capture.state import CAPTURE_KEY, last_activity
from wscontext.capture.worker import SWEEP_STALE_SECONDS
from wscontext.cli.init import remove_block
from wscontext.cli.output import Reply, error
from wscontext.config import Config
from wscontext.distill.worker import CLAIM_SLACK_SECONDS
from wscontext.githooks.install import uninstall
from wscontext.gitutil import GitError, git
from wscontext.graph.build import CLAIM_STALE_SECONDS, LOCK_STALE_SECONDS as GRAPH_STALE_SECONDS
from wscontext.history.branch import HISTORY_REF, LEGACY_REF, ls_blobs, read_blob
from wscontext.index.build import LOCK_STALE_SECONDS as INDEX_STALE_SECONDS
from wscontext.index.embed import DOWNLOAD_RETRY_SECONDS
from wscontext.stats.render import size
from wscontext.store.paths import StorePaths
from wscontext.store.records import atomic_write

SESSION_PATHS = (
    re.compile(r"records/sessions/(?P<sid>[^/]+)\.json"),
    re.compile(r"raw/sessions/\d{4}-\d{2}-\d{2}-(?:pc\d{8}T\d{6}Z-)?(?P<sid>[^/]+)\.jsonl"),
    re.compile(r"raw/subagents/(?P<sid>[^/]+)/[^/]+\.jsonl"),
)
CHECKPOINT_PATH = re.compile(r"records/checkpoints/[^/]+\.json")
DECISIONS_PATH = re.compile(r"records/decisions/[^/]+/[^/]+\.json")
TRACKING = "refs/wscontext/remotes/"
# where earlier builds kept their copies of remotes
OLD_TRACKING = re.compile(r"refs/remotes/.+/wscontext/(history|legacy-history)")
STALE = "the captured data changed; run `ctx uninstall --data` again"
SETTINGS = ".wscontext/config.toml"
NOTHING = "there is no captured data left to delete in this repository"
GC = "git gc --prune=now"


def add_arguments(parser) -> None:
    parser.add_argument("--data", action="store_true",
                        help="also delete this repository's captured data: a preview first")
    parser.add_argument("--offer", metavar="TOKEN",
                        help="with --data: delete what the preview that printed TOKEN listed")


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


def _is_link(path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


@dataclass
class Tree:
    """A folder's content. Links are listed with their targets and never entered."""
    files: dict[str, os.stat_result] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)

    @property
    def size(self) -> int:
        return sum(s.st_size for s in self.files.values())


def _walk(root: Path) -> Tree:
    """Raises OSError for anything that cannot be read."""
    tree = Tree()
    pending = [""]
    while pending:
        folder = pending.pop()
        try:
            names = os.listdir(os.path.join(root, folder))
        except FileNotFoundError:
            continue  # gone meanwhile, or no store yet
        for name in names:
            rel = f"{folder}/{name}" if folder else name
            path = os.path.join(root, rel)
            try:
                if _is_link(path):
                    tree.links[rel] = os.readlink(path)
                    continue
                status = os.lstat(path)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(status.st_mode):
                pending.append(rel)
            else:
                tree.files[rel] = status
    return tree


def _data_dir(store: StorePaths) -> tuple[StorePaths, str | None]:
    """The store with its folders where the files are, and the target when the store folder is
    itself a link. The target is read by name, not through the link."""
    if not _is_link(store.local):
        if os.path.lexists(store.local) and not os.path.isdir(store.local):
            raise OSError(f"{store.local} is not a folder")
        return store, None
    target = os.readlink(store.local).removeprefix("\\\\?\\")
    local = Path(os.path.normpath(os.path.join(store.local.parent, target)))
    moved = {name: local / getattr(store, name).name
             for name in ("raw", "records", "index", "state", "logs")}
    return dataclasses.replace(store, local=local, **moved), str(local)


def _common_dir(store: StorePaths) -> Path:
    return store.local.parent


def _refs(store: StorePaths) -> dict[str, str]:
    """Every wscontext ref: name -> SHA. Raises for a ref file Git cannot read."""
    out = git("for-each-ref", "--format=%(refname) %(objectname)", "refs/wscontext",
              LEGACY_REF, "refs/remotes", cwd=store.root)
    refs = {}
    for line in out.splitlines():
        name, sha = line.rsplit(" ", 1)
        if name.startswith("refs/wscontext/") or name == LEGACY_REF or OLD_TRACKING.fullmatch(name):
            refs[name] = sha
    common = _common_dir(store)
    loose = [p for p in (common / "refs" / "wscontext").rglob("*") if p.is_file()]
    loose += [p for p in [common.joinpath(*LEGACY_REF.split("/"))] if p.is_file()]
    for path in loose:
        name = path.relative_to(common).as_posix()
        if name not in refs and not name.endswith(".lock"):
            raise OSError(f"Git cannot read the ref {name} ({path})")
    return refs


@dataclass
class Survey:
    """What a deletion would remove, and what it would lose."""
    data: StorePaths
    link: str | None  # the target, when the store folder is a link
    tree: Tree
    refs: dict[str, str]
    present: bool
    settings: bytes | None = None  # the settings file, when Git does not track it
    sessions: dict[str, str] = field(default_factory=dict)  # ID -> "shared", "part" or "none"
    links: int = 0
    links_unshared: int = 0
    decisions: int = 0
    decisions_unshared: int = 0
    token: str = ""

    @property
    def empty(self) -> bool:
        return not self.present and not self.refs and self.settings is None

    def of(self, state: str) -> int:
        return sum(s == state for s in self.sessions.values())


def _decisions_in(store: StorePaths, on_disk: bool, rel: str) -> int:
    """Decision records in one run file; an unreadable run counts as one."""
    try:
        raw = store.local.joinpath(*rel.split("/")).read_bytes() if on_disk else read_blob(store, rel)
        return len(json.loads(raw)["decisions"])
    except (OSError, ValueError, KeyError, TypeError):
        return 1


def survey(store: StorePaths) -> Survey:
    """Read the store and its refs. Writes nothing. Raises OSError or GitError."""
    data, link = _data_dir(store)
    present = os.path.lexists(store.local)
    found = Survey(data, link, _walk(data.local) if present else Tree(), _refs(store), present)
    if SETTINGS in _untracked(store):
        found.settings = (store.root / SETTINGS).read_bytes()

    # path -> the contents this clone holds of it, as blob SHAs
    held: dict[str, set[str]] = {}
    for ref in (HISTORY_REF, LEGACY_REF):
        if ref in found.refs:
            for path, (_, sha, _) in ls_blobs(store, ref).items():
                held.setdefault(path, set()).add(sha)
    on_disk = [rel for rel in found.tree.files
               if CHECKPOINT_PATH.fullmatch(rel) or DECISIONS_PATH.fullmatch(rel)
               or any(p.fullmatch(rel) for p in SESSION_PATHS)]
    if on_disk:
        shas = git("hash-object", "--no-filters", "--stdin-paths", cwd=store.root,
                   input="".join(f"{data.local.joinpath(*r.split('/')).resolve()}\n"
                                 for r in on_disk)).split()
        for path, sha in zip(on_disk, shas, strict=True):
            held.setdefault(path, set()).add(sha)

    # a copy of a remote that is no longer configured proves nothing
    remotes = set(git("remote", cwd=store.root).split())
    shared: dict[str, set[str]] = {}
    for ref in found.refs:
        if ref.startswith(TRACKING) and ref.removeprefix(TRACKING).rpartition("/")[0] in remotes:
            for path, (_, sha, _) in ls_blobs(store, ref).items():
                shared.setdefault(path, set()).add(sha)

    sessions: dict[str, list[str]] = {}
    present_on_disk = set(on_disk)
    for path, versions in held.items():
        safe = versions <= shared.get(path, set())
        match = next((m for p in SESSION_PATHS if (m := p.fullmatch(path))), None)
        if match:
            sessions.setdefault(match["sid"], []).append(path)
        elif CHECKPOINT_PATH.fullmatch(path):
            found.links += 1
            found.links_unshared += not safe
        elif DECISIONS_PATH.fullmatch(path):
            n = _decisions_in(data, path in present_on_disk, path)
            found.decisions += n
            found.decisions_unshared += 0 if safe else n
    for sid, paths in sessions.items():
        if all(held[p] <= shared.get(p, set()) for p in paths):
            found.sessions[sid] = "shared"
        else:
            found.sessions[sid] = "part" if any(p in shared for p in paths) else "none"

    digest = hashlib.sha256()
    lines = [f"file {rel} {s.st_size} {s.st_mtime_ns}" for rel, s in found.tree.files.items()
             if rel.startswith(("raw/", "records/"))]
    lines += [f"link {rel} {target}" for rel, target in found.tree.links.items()]
    lines += [f"ref {name} {sha}" for name, sha in found.refs.items()]
    lines.append(f"store {link}")
    if found.settings is not None:
        lines.append(f"settings {hashlib.sha256(found.settings).hexdigest()}")
    digest.update("\n".join(sorted(lines)).encode("utf-8", "surrogateescape"))
    found.token = digest.hexdigest()[:8]
    return found


def _stale_after(rel: str, config: Config) -> int | None:
    """How long the lock or claim file `rel` counts as held; None when it is neither."""
    fixed = {"state/locks/sweep.lock": SWEEP_STALE_SECONDS,
             "state/locks/githooks.lock": 300,
             "index/index.lock": INDEX_STALE_SECONDS,
             "index/graph.lock": GRAPH_STALE_SECONDS,
             "index/graph.worker": CLAIM_STALE_SECONDS,
             "index/distill.worker": config.distill.timeout_s + CLAIM_SLACK_SECONDS,
             "index/embed.worker": DOWNLOAD_RETRY_SECONDS}
    if rel in fixed:
        return fixed[rel]
    if rel.startswith("state/locks/"):
        return 300  # one session's worker
    return 10 if rel.endswith(".lock") else None  # a state file being rewritten


def busy(found: Survey, config: Config) -> list[str]:
    """What stops a deletion now: active sessions and held locks. Raises OSError or ValueError
    when the list of sessions cannot be read."""
    now = time.time()
    out = []
    path = found.data.state / "active.json"
    try:
        active = json.loads(path.read_bytes())
    except FileNotFoundError:
        active = {}
    except ValueError:
        raise ValueError(f"{path} is not valid JSON") from None
    if not isinstance(active, dict) or not all(isinstance(v, dict) for v in active.values()):
        raise ValueError(f"{path} does not hold the list of sessions")
    window = config.capture.stale_session_minutes
    for worktree, sessions in active.items():
        for sid, started in sessions.items():
            last = last_activity(found.data, sid, started)
            if not last:
                raise ValueError(f"{path}: cannot tell when session {sid} was last active")
            idle = max(0, int((now - last) / 60))
            if idle < window:
                out.append(f"session {sid} in {worktree} is active (last activity "
                           f"{_count(idle, 'minute')} ago). End it; a session that already ended "
                           f"without being captured stops counting in {_count(window - idle, 'minute')}")
    for rel, status in found.tree.files.items():
        stale_after = _stale_after(rel, config)
        left = None if stale_after is None else stale_after - (now - status.st_mtime)
        if left is not None and left >= 0:
            out.append(f"a worker holds {rel}. Wait for it; a lock left behind stops counting in "
                       f"{_count(int(left) // 60 + 1, 'minute')}")
    return out


def _drop_link(path: str) -> None:
    """Remove a link or a junction itself; its target is not touched."""
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)


def _delete(path: str, errors: list[str], top: bool = True) -> None:
    """Remove `path` and what is in it, never through a link. Goes on after a failure."""
    before = len(errors)
    for attempt in range(5):
        try:
            if _is_link(path):
                _drop_link(path)
            elif os.path.isdir(path):
                names = os.listdir(path)
                # the store's state goes last: it says which sessions and locks are still there
                for name in sorted(names, key=lambda n: (top and n == "state", n)):
                    _delete(os.path.join(path, name), errors, top=False)
                if len(errors) > before:
                    return  # the folder cannot be empty; what stayed is already named
                os.rmdir(path)
            else:
                os.unlink(path)
            return
        except FileNotFoundError:
            return
        except OSError as e:
            # read-only, or on Windows open in another program. Permissions are widened only
            # inside the store, and never on a link.
            for item in [path] if top else [path, os.path.dirname(path)]:
                try:
                    if not _is_link(item):
                        mode = os.lstat(item).st_mode
                        os.chmod(item, stat.S_IMODE(mode) | stat.S_IWUSR
                                 | (stat.S_IRWXU if stat.S_ISDIR(mode) else 0))
                except OSError:
                    pass
            if attempt == 4:
                errors.append(f"{path}: {e.strerror or e}")
            time.sleep(0.02 * attempt)


def _delete_refs(store: StorePaths, refs: dict[str, str]) -> list[str]:
    errors = []
    # copies of remotes last: after a failure the next preview still knows what is shared
    for name in sorted(refs, key=lambda n: (n.startswith(TRACKING), n != HISTORY_REF, n)):
        try:
            git("update-ref", "--no-deref", "-d", name, refs[name], cwd=store.root)
        except GitError as e:
            errors.append(f"{name}: {e.stderr.strip()}")
    common = _common_dir(store)
    folders = {name.rpartition("/")[0] for name in refs} | {"refs/wscontext"}
    for folder in folders:
        parts = folder.split("/")
        # the ref folders and their reflog folders, up to the `wscontext` one, when empty
        for base in (common.joinpath(*parts), common.joinpath("logs", *parts)):
            if "wscontext" not in parts or not base.is_dir() or _is_link(base):
                continue
            keep = base.parents[len(parts) - parts.index("wscontext") - 1]
            for inner, _, _ in os.walk(base, topdown=False):
                try:
                    os.rmdir(inner)
                except OSError:
                    pass
            for parent in base.parents:
                if parent == keep:
                    break
                try:
                    os.rmdir(parent)
                except OSError:
                    break
    return errors


def _unwire(store: StorePaths) -> list[str]:
    """Remove the Git hooks and the CLAUDE.md block."""
    lines = []
    done = uninstall(store.root)
    for hook, what in done.items():
        lines.append(f"Git hook {hook}: {what}")
    if not done:
        lines.append("no wscontext Git hooks found")
    claude_md = store.root / "CLAUDE.md"
    if claude_md.exists():
        before = claude_md.read_bytes().decode("utf-8")
        after = remove_block(before)
        if after != before:
            if after:
                atomic_write(claude_md, after.encode("utf-8"))
            else:
                claude_md.unlink()
            lines.append("CLAUDE.md block removed")
    return lines


def _switch_off(store: StorePaths) -> str:
    git("config", "--local", CAPTURE_KEY, "off", cwd=store.root)
    return f"capture is off for this clone (Git config {CAPTURE_KEY}); `ctx init` turns it on again"


def _left(store: StorePaths) -> str:
    """What plain `ctx uninstall` says about the data it keeps."""
    try:
        found = survey(store)
    except (OSError, GitError, ValueError) as e:
        return f"captured data kept in {store.local}; it could not be read ({e})"
    if found.empty:
        return "no captured data in this repository"
    where = f"{store.local}" + (f" (a link to {found.link})" if found.link else "")
    return (f"captured data kept: {_count(len(found.sessions), 'session')}, "
            f"{size(found.tree.size)} in {where}\n"
            "to delete it: `ctx uninstall --data` (a preview comes first)")


def _untracked(store: StorePaths) -> list[str]:
    """Files under `.wscontext/` that Git does not track, ignored ones included."""
    out = git("ls-files", "-z", "--others", "--", ".wscontext", cwd=store.root)
    return [p for p in out.split("\0") if p]


def _left_over(store: StorePaths) -> list[str]:
    """A line for each untracked file that the deletion leaves."""
    return [f"Not committed, and left for you to delete: {p}" for p in _untracked(store)
            if p != SETTINGS]


def _delete_settings(store: StorePaths) -> list[str]:
    errors: list[str] = []
    _delete(str(store.root / SETTINGS), errors)
    try:
        store.committed.rmdir()
    except OSError:
        pass  # other files are in it
    return errors


def _lost(found: Survey) -> list[str]:
    if found.link:
        return [f"The store folder is a link to {found.link}. Only the link and the history in "
                "Git are deleted; the files there stay, and you delete them yourself."]
    none, part = found.of("none"), found.of("part")
    lines = [f"On no remote: {_count(none, 'session')}"
             + (". It is lost for good." if none == 1 else
                ". They are lost for good." if none else ".")]
    if part:
        lines.append(f"On a remote only in part: {_count(part, 'session')}. What the remote does "
                     "not have is lost for good.")
    if found.links_unshared or found.decisions_unshared:
        lines.append(f"Also on no remote: {_count(found.links_unshared, 'commit link')}, "
                     f"{_count(found.decisions_unshared, 'decision record')}.")
    lines.append('"On a remote" is as of the last fetch or push; no remote is contacted.')
    return lines


def _preview(store: StorePaths, found: Survey, stop: list[str], as_json: bool) -> Reply:
    if as_json:
        return Reply(json.dumps({
            "command": "ctx uninstall", "token": found.token, "store": str(store.local),
            "link_target": found.link, "bytes": found.tree.size, "refs": sorted(found.refs),
            "sessions": len(found.sessions), "sessions_on_no_remote": found.of("none"),
            "sessions_partly_on_a_remote": found.of("part"), "commit_links": found.links,
            "decision_records": found.decisions, "links_in_store": found.tree.links,
            "settings_file_deleted": found.settings is not None,
            "uncommitted_files_left": [p for p in _untracked(store) if p != SETTINGS], "busy": stop}, indent=2), log=False)
    lines = ["Preview of deleting the captured data of this repository. Nothing has changed.",
             f"  sessions: {len(found.sessions)}",
             f"  commit links: {found.links}",
             f"  decision records: {found.decisions}",
             f"  size: {size(found.tree.size)} in {store.local}"]
    if found.refs:
        lines.append("  Git refs: " + ", ".join(sorted(found.refs)))
    lines += [f"  link {rel} -> {target}: only the link is removed"
              for rel, target in sorted(found.tree.links.items())]
    lines += ["", *_lost(found), "",
              "Deleting also switches capture off and removes the Git hooks and the CLAUDE.md block.",
              "It does not touch other committed files or any remote."]
    if found.settings is not None:
        lines.append(f"It also deletes {SETTINGS}: Git does not track it, so its settings are lost.")
    lines += _left_over(store)
    if stop:
        lines += ["", "The deletion would be refused now:", *(f"  {s}" for s in stop)]
    lines += ["", "To delete:", f"  ctx uninstall --data --offer {found.token}"]
    return Reply("\n".join(lines), log=False)


def _refusal(stop: list[str], note: str, as_json: bool) -> Reply:
    message = f"not deleted: the data is in use. {note}\n" + "\n".join(f"  {s}" for s in stop)
    reply = error(message, as_json, busy=stop)
    reply.log = False
    return reply


def _fail(message: str, as_json: bool) -> Reply:
    reply = error(message, as_json)
    reply.log = False
    return reply


def _data(args, store: StorePaths, config: Config) -> Reply:
    try:
        found = survey(store)
        if found.empty:
            return Reply(json.dumps({"command": "ctx uninstall", "note": NOTHING}, indent=2)
                         if args.json else NOTHING, log=False)
        stop = busy(found, config)
        if not args.offer:
            return _preview(store, found, stop, args.json)
    except (OSError, GitError, ValueError) as e:
        return _fail(f"nothing was deleted: the captured data cannot be read: {e}", args.json)
    if args.offer != found.token:
        return _fail(STALE, args.json)
    if stop:
        return _refusal(stop, "Nothing has changed.", args.json)

    # Off first: from here no hook starts anything that would write the store again.
    try:
        lines = [_switch_off(store)]
        # once more: a session or a worker may have started between the first look and the switch
        found = survey(store)
        stop = busy(found, config)
        if stop:
            return _refusal(stop, "Capture is off now; the data is all there.", args.json)
        if args.offer != found.token:
            return _fail(f"{STALE}. Capture is off now; the data is all there.", args.json)
        lines += _unwire(store)
    except (OSError, GitError, ValueError) as e:
        return _fail(f"nothing was deleted: {e}", args.json)

    errors: list[str] = []
    if found.present:
        _delete(str(store.local), errors)
    if not errors:  # the history stays until the files are gone
        errors = _delete_refs(store, found.refs)
    if not errors and found.settings is not None:
        errors = _delete_settings(store)
    if not errors:
        try:
            after = survey(store)
            if not after.empty:
                errors = [f"something wrote again while deleting: {name}"
                          for name in [*after.tree.files, *after.refs,
                                       *([SETTINGS] if after.settings is not None else [])] or [str(store.local)]]
        except (OSError, GitError, ValueError) as e:
            errors = [f"could not check the result: {e}"]
    deleted = not errors
    if deleted:
        lines.append(f"deleted: {_count(len(found.sessions), 'session')}, "
                     f"{_count(found.links, 'commit link')}, "
                     f"{_count(found.decisions, 'decision record')}; "
                     + (f"the link {store.local} (the files in {found.link} stay)" if found.link
                        else f"{size(found.tree.size)} in {store.local}"))
        lines += [f"deleted ref {name}" for name in sorted(found.refs)]
        if found.settings is not None:
            lines.append(f"deleted {SETTINGS} (not tracked by Git)")
        other = "other " if "CLAUDE.md block removed" in lines else ""
        lines += [f"Remotes and {other}committed files are unchanged.",
                  "Git keeps the deleted history's objects until its own clean-up. To remove them "
                  f"now, with every other unreachable object of this repository: {GC}"]
        lines += _left_over(store)
    else:
        lines += ["not finished. These could not be deleted:", *(f"  {e}" for e in errors),
                  "Capture stays off. Close what holds them, then run `ctx uninstall --data` again."]
    if args.json:
        return Reply(json.dumps({"command": "ctx uninstall", "deleted": deleted, "errors": errors,
                                 "steps": lines}, indent=2), int(not deleted), report=True, log=False)
    return Reply("\n".join(lines), int(not deleted), report=True, log=False)


def run(args, store: StorePaths, config: Config) -> Reply:
    if args.data:
        return _data(args, store, config)
    if args.offer:
        return error("--offer goes with --data", args.json)
    # a repository with no store gets none, not even for the line that logs this call
    had_store = os.path.lexists(store.local)
    lines = [_switch_off(store), *_unwire(store), _left(store),
             "kept: .wscontext/config.toml (committed, shared with the team)"]
    return Reply("\n".join(lines), log=had_store)
