"""Installs the wscontext Git hooks as `sh` shims chained to any existing hook.

Git runs every hook file through `sh`, Git for Windows included, so the shim is
`sh` on every platform; only the launcher path it embeds differs.
"""

import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

from wscontext.gitutil import git
from wscontext.store.records import atomic_write

HOOKS = ("prepare-commit-msg", "commit-msg", "post-commit", "post-rewrite", "pre-push",
         "post-checkout", "post-merge")
STDIN_HOOKS = frozenset({"post-rewrite", "pre-push"})
# These talk to the person: their stderr reaches the terminal.
PRINTING_HOOKS = frozenset({"post-commit", "pre-push"})
# How the `post-commit` shim up to 0.10.0 ran wscontext, with its stderr thrown away.
SILENT = b'git-hook post-commit "$@" </dev/null >/dev/null 2>&1; fi'
# The stable launcher that `ctx init` writes, up to 0.10.0 and now. A plugin that is gone is no
# error of a commit, and `post-commit` prints since 0.11.0: that call ends without a word.
OLD_STABLE_LAUNCHER = (
    b'#!/bin/sh\n'
    b'# wscontext stable launcher: forwards to the plugin launcher named in ../plugin-root, which every launcher run refreshes.\n'
    b'd=$(cd "$(dirname "$0")/.." && pwd); exec "$(cat "$d/plugin-root")/bin/ctx" --plugin-data "$d" "$@"\n')
STABLE_LAUNCHER = OLD_STABLE_LAUNCHER.replace(b'exec ', (
    b'[ "$1 $2" = "git-hook post-commit" ] && [ ! -x "$(cat "$d/plugin-root" 2>/dev/null)/bin/ctx" ] && exit 0\nexec '))
# the launcher in a shim, as `_quote` writes it
SHIM_LAUNCHER = re.compile(rb"""\bl='((?:[^']|'\\'')*)'; if""")
CHAINED_SUFFIX = ".pre-wscontext"
MARKER = b"wscontext Git hook shim"
SHIMS = Path(__file__).resolve().parent / "shims"


@dataclass
class InstallReport:
    hooks_dir: Path
    installed: list[str] = field(default_factory=list)
    chained: list[str] = field(default_factory=list)
    # hook -> the line to add by hand, when the hooks directory is not wscontext's to edit
    manual: dict[str, str] = field(default_factory=dict)
    # an original is already parked as `<hook>.pre-wscontext` and another hook replaced the shim
    conflicts: list[str] = field(default_factory=list)


def _quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def _launcher(launcher: str | Path, platform: str) -> str:
    # Git for Windows' sh takes `C:/...` paths; backslashes would need escaping.
    path = str(launcher)
    return _quote(path.replace("\\", "/") if platform == "win32" else path)


def shim_text(hook: str, launcher: str | Path, platform: str) -> str:
    template = "hook-stdin.sh" if hook in STDIN_HOOKS else "hook.sh"
    text = (SHIMS / template).read_text(encoding="utf-8")
    # A failed pre-push means the user's push is not happening: history must not go out either.
    when = "[ $r -eq 0 ] && " if hook == "pre-push" else ""
    out = ">/dev/null" if hook in PRINTING_HOOKS else ">/dev/null 2>&1"
    return (text.replace("@WHEN@", when).replace("@OUT@", out).replace("@HOOK@", hook)
            .replace("@LAUNCHER@", _launcher(launcher, platform)))


def manual_line(hook: str, launcher: str | Path, platform: str) -> str:
    path = _launcher(launcher, platform)
    out = ">/dev/null" if hook in PRINTING_HOOKS else ">/dev/null 2>&1"
    return f'[ -x {path} ] && {path} git-hook {hook} "$@" {out} || true'


def hooks_dir(repo: Path) -> tuple[Path, bool]:
    """The directory Git reads hooks from, and whether wscontext may edit it.

    Only a hooks directory inside the Git common dir is edited; a `core.hooksPath`
    in the working tree (husky) or shared between repositories is left alone.
    """
    out = git("rev-parse", "--path-format=absolute", "--git-path", "hooks", "--git-common-dir",
              cwd=repo).splitlines()
    hooks, common = Path(out[0]).resolve(), Path(out[1]).resolve()
    return hooks, hooks.is_relative_to(common)


def _is_shim(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return MARKER in f.read(512)
    except OSError:
        return False


def install(repo: Path, launcher: str | Path, platform: str = sys.platform) -> InstallReport:
    directory, managed = hooks_dir(repo)
    report = InstallReport(directory)
    if not managed:
        report.manual = {hook: manual_line(hook, launcher, platform) for hook in HOOKS}
        return report
    directory.mkdir(parents=True, exist_ok=True)
    for hook in HOOKS:
        path = directory / hook
        chained = directory / (hook + CHAINED_SUFFIX)
        if not _is_shim(path) and (path.exists() or path.is_symlink()):
            if chained.exists() or chained.is_symlink():
                report.conflicts.append(hook)
                continue
            os.replace(path, chained)
            report.chained.append(hook)
        atomic_write(path, shim_text(hook, launcher, platform).encode("utf-8"), mode=0o755)
        report.installed.append(hook)
    return report


def shim_launcher(shim: bytes) -> str | None:
    """The launcher path a shim names, without its quoting; None when it names none."""
    found = SHIM_LAUNCHER.search(shim)
    return os.fsdecode(found[1].replace(b"'\\''", b"'")) if found else None


def _renew(path: Path, text: bytes) -> None:
    """Replace a file in one step, with its mode already set: a commit may be running it."""
    atomic_write(path, text, mode=stat.S_IMODE(path.stat().st_mode))


def _renew_launcher(shim: bytes) -> None:
    """Replace the launcher that a shim names when it is the stable one of 0.10.0 or older."""
    if (launcher := shim_launcher(shim)) is None:
        return
    path = Path(launcher)
    if path.is_file() and not path.is_symlink() and path.read_bytes() == OLD_STABLE_LAUNCHER:
        _renew(path, STABLE_LAUNCHER)


def renew_post_commit(repo: Path, common: Path) -> None:
    """Let a `post-commit` shim of 0.10.0 or older print, as a new one does, after its stable
    launcher can be silent. Only the redirect of the shim changes. `common` is the Git common dir: a
    shim there that prints already costs no Git call."""
    usual = common / "hooks" / "post-commit"
    if _is_shim(usual) and SILENT not in (text := usual.read_bytes()):
        _renew_launcher(text)
        return
    directory, managed = hooks_dir(repo)
    path = directory / "post-commit"
    if not managed or path.is_symlink() or not _is_shim(path):
        return
    text = path.read_bytes()
    _renew_launcher(text)
    if text.count(SILENT) == 1:
        _renew(path, text.replace(SILENT, SILENT.replace(b" 2>&1", b"")))


def uninstall(repo: Path) -> dict[str, str]:
    """Remove the shims and put chained originals back; returns hook -> `removed` or `restored`."""
    directory, managed = hooks_dir(repo)
    done: dict[str, str] = {}
    if not managed:
        return done
    for hook in HOOKS:
        path = directory / hook
        if not _is_shim(path):
            continue
        path.unlink()
        done[hook] = "removed"
        chained = directory / (hook + CHAINED_SUFFIX)
        if chained.exists() or chained.is_symlink():
            os.replace(chained, path)
            done[hook] = "restored"
    return done
