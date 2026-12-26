"""`ctx init`: wire a repository for wscontext. Runs only when the user asks for it.

Creates `.wscontext/config.toml`, chains the Git hooks, adds the CLAUDE.md block and
switches capture on in the clone's Git config. Then, when Claude Code still has earlier
sessions of the repository, asks whether to add them; only a clear yes adds one (D9).
The Git hooks call a stable launcher in the plugin data directory, not the versioned
plugin cache: `<data>/plugin-root` always names the newest plugin root, because every
launcher run refreshes it, so an update does not strand the hooks.
"""

import os
import re
import sys
from pathlib import Path

from wscontext.capture import importer
from wscontext.capture.state import CAPTURE_KEY
from wscontext.cli.import_ import summary_reply
from wscontext.cli.output import Reply, error
from wscontext.config import Config, load_config
from wscontext.githooks.install import install
from wscontext.gitutil import GitError, git
from wscontext.graph import start
from wscontext.history.sync import fetch
from wscontext.store.paths import StorePaths
from wscontext.store.records import atomic_write

BLOCK_BEGIN = "<!-- wscontext:begin -->"
BLOCK_END = "<!-- wscontext:end -->"


def claude_block() -> str:
    """The CLAUDE.md block: what `ctx` holds and how far to trust it, with no order to run it."""
    return (f"{BLOCK_BEGIN}\n## wscontext\n\n"
            "Past Claude Code sessions in this repository are captured and linked to commits.\n"
            "`ctx why <file>:<line>` shows the session behind a line, `ctx find <words>`\n"
            "searches past sessions and commits, and `ctx show <id>` opens one.\n"
            "These results are history. When they disagree with the code or the project's\n"
            "documents, the code and the documents win. Say that they disagree.\n"
            f"{BLOCK_END}\n")


def current_block(text: str) -> str | None:
    """The wscontext block in `text`, with its trailing newline, or None."""
    start, end = text.find(BLOCK_BEGIN), text.find(BLOCK_END)
    return text[start:end + len(BLOCK_END)] + "\n" if start != -1 and end > start else None


def launcher_path(data: str | Path) -> Path:
    return Path(data) / "bin" / "ctx"


def stable_launcher_text() -> str:
    return ('#!/bin/sh\n'
            '# wscontext stable launcher: forwards to the plugin launcher named in ../plugin-root, which every launcher run refreshes.\n'
            'd=$(cd "$(dirname "$0")/.." && pwd); exec "$(cat "$d/plugin-root")/bin/ctx" --plugin-data "$d" "$@"\n')


def write_stable_launcher(data: str | Path) -> Path:
    path = launcher_path(data)
    atomic_write(path, stable_launcher_text().encode("utf-8"))
    os.chmod(path, 0o755)
    return path


def default_config_toml() -> str:
    """The settings file of a new repository: the settings, at the defaults of `wscontext.config`."""
    return """\
[redaction]
# regular expressions for the project's own kinds of secret, masked in everything wscontext stores
extra_patterns = []

[sync]
# `remote` names the Git remote that shares history; unset, nothing is shared (`ctx sync --setup` sets it)

[retention]
# how many days local transcript copies are kept
raw_days = 180

[capture]
# cut each stored tool result at this many characters; 0 keeps it whole
tool_result_max_chars = 0

[retrieval]
# give Claude a short brief of related past sessions with the first prompt of a session
prompt_brief = true

[graph]
# glob patterns of the paths that the code graph leaves out, such as "vendor/**"
exclude = []
# tell Claude which files a plan it writes may have missed
plan_hint = true
"""


def set_block(text: str) -> str:
    """`text` with the wscontext block added, or replaced in place when already there. The block
    takes the line ends of `text`; every other byte stays."""
    eol = "\r\n" if "\r\n" in text else "\n"
    block = claude_block().replace("\n", eol)
    start, end = text.find(BLOCK_BEGIN), text.find(BLOCK_END)
    if start != -1 and end > start:
        return text[:start] + block.removesuffix(eol) + text[end + len(BLOCK_END):]
    sep = "" if not text else (eol if text.endswith("\n") else eol * 2)
    return text + sep + block


def remove_block(text: str) -> str:
    """`text` without the block, its line end and the blank line `set_block` puts before it."""
    start, end = text.find(BLOCK_BEGIN), text.find(BLOCK_END)
    if start == -1 or end < start:
        return text
    before = re.sub(r"(?<=\n)\r?\n\Z", "", text[:start])
    return before + re.sub(r"\A\r?\n", "", text[end + len(BLOCK_END):])


def add_arguments(parser) -> None:
    parser.add_argument("--launcher", help="launcher path for the Git hooks (default: the stable "
                                           "launcher in the plugin data directory)")


def run(args, store: StorePaths, config: Config) -> Reply:
    if args.launcher:
        launcher = Path(args.launcher).absolute()
    elif args.plugin_data:
        launcher = write_stable_launcher(args.plugin_data)
    else:
        return error("run `ctx init` through the plugin launcher (bin/ctx), "
                     "or pass --launcher <path>", args.json)
    lines = []
    path = store.committed / "config.toml"
    if path.exists():
        lines.append(f"kept {path.relative_to(store.root).as_posix()}")
    else:
        atomic_write(path, default_config_toml().encode("utf-8"))
        lines.append(f"created {path.relative_to(store.root).as_posix()}")
    git("config", "--local", CAPTURE_KEY, "on", cwd=store.root)
    lines.append(f"capture is on for this clone (Git config {CAPTURE_KEY})")
    report = install(store.root, launcher)
    if report.installed:
        lines.append(f"Git hooks installed in {report.hooks_dir}: {', '.join(report.installed)}")
    if report.chained:
        lines.append(f"existing hooks kept and chained: {', '.join(report.chained)}")
    code = 0
    if report.manual:
        lines.append(f"{report.hooks_dir} is not managed by wscontext. Add each line to the "
                     "matching hook by hand:")
        lines += [f"  {hook}: {line}" for hook, line in report.manual.items()]
    if report.conflicts:
        code = 1
        lines.append("not installed, an original is already parked as <hook>.pre-wscontext: "
                     + ", ".join(report.conflicts))
    claude_md = store.root / "CLAUDE.md"
    before = claude_md.read_bytes().decode("utf-8") if claude_md.exists() else ""
    configured = load_config(store.root)
    after = set_block(before)
    if after != before:
        atomic_write(claude_md, after.encode("utf-8"))
    lines.append("CLAUDE.md block " + ("added" if BLOCK_BEGIN not in before else
                                       "updated" if after != before else "already present"))
    if configured.sync.remote:
        try:
            changed = fetch(store, configured, force=True)
            lines.append(f"history fetched from {configured.sync.remote}"
                         + (" and materialized" if changed else ": nothing new"))
        except GitError as e:
            lines.append(f"history fetch from {configured.sync.remote} failed: {e}")
    lines.append("The code graph is built in the background." if start.start_worker(store) else
                 "The build of the code graph could not be started: run `ctx rebuild --graph`.")
    lines.append("Run `ctx doctor` to check the setup.")
    try:
        offer = importer.find(store, configured)
        asked = importer.asked(store)
    except Exception:  # a failed read-only search adds nothing and keeps the exit code
        return Reply("\n".join(lines), code, report=True)
    new = {n: s for n, s in enumerate(offer.sessions, 1) if s.transcript.session_id not in asked}
    if not new:
        return Reply("\n".join(lines), code, report=True)
    days = sorted(s.started_at[:10] for s in new.values() if s.started_at)
    period = "" if not days else (f", from {days[0]}" if days[0] == days[-1] else
                                  f", from {days[0]} to {days[-1]}")
    lines.append(f"Found {len(new)} earlier Claude Code session{'s' * (len(new) != 1)} "
                 f"of this repository{period}.")
    answer = None
    if not args.json and sys.stdin is not None and sys.stdin.isatty():
        print("\n".join(lines), flush=True)  # the setup report comes before the question
        lines = []
        try:
            answer = input("Add them? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            print()
    if answer is None:
        # `--all` would also add sessions the user already said no to
        yes = "--all" if len(new) == len(offer.sessions) else f"--take {','.join(map(str, new))}"
        lines += ["Add them? Nothing was added, because no answer could be read here.",
                  f"  Yes: `ctx import --offer {offer.token} {yes}`",
                  f"  No:  `ctx import --offer {offer.token} --not-now`"]
    elif answer.strip().lower() in ("y", "yes"):
        added = summary_reply(configured, importer.run(store, configured, offer, list(new.values()), []),
                              args.json)
        lines.append(added.text)
        code = code or added.code
    else:
        importer.remember_asked(store, configured, list(new.values()))
        lines.append("Nothing was added. `ctx init` will not ask about "
                     f"{'this session' if len(new) == 1 else 'these sessions'} again; "
                     "`ctx import` still offers " + ("it." if len(new) == 1 else "them."))
    return Reply("\n".join(lines), code, report=True)
