"""Stage-5 acceptance run: docs/hist/wscontext-phase-5.md §10 and §11 against the code of this working tree.

    .venv/bin/python acceptance/stage5.py [--only NAME ...] [--no-claude] [--list] [--keep]

Not part of the offline suite (pytest never collects `acceptance/`). The scenarios are independent
and run at the same time. Each has its own temporary folder, HOME, CLAUDE_CONFIG_DIR, Git config and
plugin data folder, and runs `ctx` from its own copy of the working tree. Nothing is taken from the
installed plugin, and the script stops when a scenario's config folder would be the real one. What is
shared, to be read: uv's package cache and Python installs (uv also adds the wheel it builds to its
cache) and, where a scenario needs it, a copy of the downloaded search model.

`first_answer` is the only scenario that spends API usage. Its headless sessions run in an empty
config folder, so they see no login: export CLAUDE_CODE_OAUTH_TOKEN (`claude setup-token`) or
ANTHROPIC_API_KEY for the run. `--no-claude` skips it.

`release_branch` and `first_answer` install the plugin with the real `claude plugin` commands, into
the scenario's own config folder. The commands are read from README.md. The GitHub address in them is
rewritten by the scenario's Git config to a local bare repository built from the working tree.

It reuses the throwaway-repository helpers of `stage1.py` to `stage4_sync.py`, which sit beside it.
"""

import argparse
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from stage1 import Acc, Fail, Plugin, check, launcher, wait_for
from stage2 import hook, push_session, set_config, shared_repo
from stage3 import write
from stage4 import Skip, decisions, distill_now, fake_claude, new_repo, run_session, tag, transcript
from stage4_sync import new_sid, wait_history, wait_remote

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
NAMES_FILE = ROOT / "acceptance" / "private-names.txt"
PUBLISHED_BASE = "origin/master"  # commit messages up to here are already public
PLUGIN_ID = "wscontext@wscontext"
DATA_DIR = "plugins/data/wscontext-wscontext"
OLD_VERSION = "0.6.0"  # the release an update starts from
MODEL_DIR = ".cache/huggingface/hub/models--Qdrant--bge-small-en-v1.5-onnx-Q"
AUTH_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN")
DEAD_PROXY = "http://127.0.0.1:9"  # nothing listens there: a connection is refused at once
FIXED_DATE = "2026-01-01T00:00:00Z"
INSTALL_HEADING = "Install and get a first answer"
UPDATE_HEADING = "Update to a newer version"
UNINSTALL_HEADING = "Remove wscontext from a repository"
DELETE_HEADING = "Delete the captured data too"
FIRST_ANSWER_CALLS = 3  # headless sessions of `first_answer`: set up, make a commit, ask


# --- isolation --------------------------------------------------------------------------------

def real_home() -> Path:
    """The account's home folder, whatever HOME says."""
    try:
        import pwd
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except ImportError:  # Windows
        return Path.home()


def real_config_dirs() -> set[Path]:
    """The operator's Claude Code config folders: `~/.claude` and, when set, CLAUDE_CONFIG_DIR."""
    found = {real_home() / ".claude"}
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        found.add(Path(os.environ["CLAUDE_CONFIG_DIR"]))
    return {p.resolve() for p in found}


def guard(env: dict[str, str], data: Path, real: set[Path] | None = None, home: Path | None = None) -> None:
    """Refuse an environment whose config, home or plugin data folder is the operator's own."""
    real = real_config_dirs() if real is None else {p.resolve() for p in real}
    home = (real_home() if home is None else home).resolve()
    check(env.get("CLAUDE_CONFIG_DIR") and env.get("HOME"), "isolation: CLAUDE_CONFIG_DIR and HOME must be set")
    check(Path(env["HOME"]).resolve() != home, f"isolation: HOME is the real home folder {home}")
    check("CLAUDE_CODE_PLUGIN_CACHE_DIR" not in env, "isolation: CLAUDE_CODE_PLUGIN_CACHE_DIR is set")
    for label, path in (("CLAUDE_CONFIG_DIR", Path(env["CLAUDE_CONFIG_DIR"])),
                        ("HOME", Path(env["HOME"])), ("the plugin data folder", Path(data))):
        path = path.resolve()
        for folder in real:
            check(path != folder and folder not in path.parents,
                  f"isolation: {label} is {path}, inside the real config folder {folder}")


def box_env(base: dict[str, str], box: Path, shared: dict[str, str]) -> dict[str, str]:
    """The environment of one scenario: nothing of the operator's Claude, Git or SSH setup."""
    drop = ("CLAUDE", "ANTHROPIC", "GIT_", "XDG_", "UV_", "SSH_", "AI_AGENT")
    env = {k: v for k, v in base.items() if not k.startswith(drop) and k not in ("VIRTUAL_ENV", "PYTHONPATH")}
    real = [*real_config_dirs(), ROOT.resolve()]
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                  if p and not any(Path(p).resolve().is_relative_to(r) for r in real))
    home = box / "home"
    env |= shared | {
        "HOME": str(home), "USERPROFILE": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "TMPDIR": str(box / "tmp"), "CLAUDE_CODE_TMPDIR": str(box / "tmp"),
        "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "DISABLE_AUTOUPDATER": "1", "HF_HUB_OFFLINE": "1"}
    return env


# --- README -----------------------------------------------------------------------------------

def readme_section(text: str, heading: str) -> str:
    """The body under the heading named `heading`, up to the next heading of its level or higher."""
    body, level, fenced = [], 0, False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        head = None if fenced else re.match(r"(#+) +(.*?) *$", line)
        if head and level and len(head[1]) <= level:
            break
        if level:
            body.append(line)
        elif head and head[2] == heading:
            level = len(head[1])
    check(level, f"README.md has no heading {heading!r}")
    return "\n".join(body)


def code_blocks(section: str) -> list[list[str]]:
    """The fenced blocks of a section, each as its non-empty lines."""
    blocks, block = [], None
    for line in section.splitlines():
        if line.lstrip().startswith("```"):
            if block is None:
                block = []
            else:
                blocks.append(block)
                block = None
        elif block is not None and line.strip():
            block.append(line.strip())
    return blocks


def plugin_commands(text: str, heading: str) -> list[list[str]]:
    """The `claude plugin ...` commands of the first block under `heading`, as argument lists."""
    blocks = code_blocks(readme_section(text, heading))
    check(blocks, f"README § {heading} has no command block")
    commands = [shlex.split(line) for line in blocks[0]]
    for command in commands:
        check(command[:2] == ["claude", "plugin"], f"README § {heading}: not a `claude plugin` command: {command}")
    return commands


def launcher_commands(text: str, heading: str) -> list[list[str]]:
    """The stable-launcher commands of every block under `heading`, as argument lists."""
    lines = [line for block in code_blocks(readme_section(text, heading)) for line in block]
    commands = [shlex.split(line) for line in lines]
    check(commands, f"README § {heading} has no command block")
    for command in commands:
        check(command[0] == f"~/.claude/{DATA_DIR}/bin/ctx" and command[1:2] == ["uninstall"],
              f"README § {heading}: not the stable launcher's uninstall: {command}")
    return commands


@dataclass
class Step:
    number: int
    kind: str  # install | start | ctx | clear | prompt
    lines: list[str]


def first_answer_steps(text: str) -> list[Step]:
    """The numbered steps of the README's first answer. A step this script cannot drive fails."""
    section = readme_section(text, INSTALL_HEADING)
    parts = re.split(r"^\*\*(\d+)\. In ([^*]+)\*\*", section, flags=re.M)
    steps = []
    for number, place, body in zip(parts[1::3], parts[2::3], parts[3::3]):
        blocks = code_blocks(body)
        check(blocks, f"README step {number} has no command block")
        lines = blocks[0]
        if "terminal" in place and all(line.startswith("claude plugin ") for line in lines):
            kind = "install"
        elif "terminal" in place and lines[-1] == "claude" and all(line.startswith("cd ") for line in lines[:-1]):
            kind = "start"
        elif "Claude Code prompt" in place and lines == ["/clear"]:
            kind = "clear"
        elif "Claude Code prompt" in place and all(line.startswith("!ctx ") for line in lines):
            kind, lines = "ctx", [line[1:] for line in lines]
        elif "Claude Code prompt" in place and not lines[0].startswith(("!", "/")):
            kind = "prompt"
        else:
            raise Fail(f"README step {number} ({place.strip(' ,')}): this script cannot drive {lines}")
        steps.append(Step(int(number), kind, lines))
    check(steps and [s.number for s in steps] == list(range(1, len(steps) + 1)),
          f"README § {INSTALL_HEADING}: the numbered steps are {[s.number for s in steps]}")
    kinds = [s.kind for s in steps]
    check(kinds[:2] == ["install", "start"] and "prompt" in kinds
          and any(line.startswith("ctx why ") for s in steps if s.kind == "ctx" for line in s.lines),
          f"README § {INSTALL_HEADING}: expected install, start, a prompt and `ctx why`, found {kinds}")
    return steps


# --- private names ----------------------------------------------------------------------------

def load_names(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        raise Fail(f"{path} is missing: add one private name per line (# starts a comment)") from None
    names = [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]
    check(names, f"{path} holds no names: add one private name per line (# starts a comment)")
    return names


def name_pattern(names: list[str]) -> re.Pattern:
    """A name as a whole word, in any case. A hyphen is part of a word, as in repository names."""
    return re.compile(r"(?<![^\W_])(?<!-)(?:" + "|".join(map(re.escape, names)) + r")(?![^\W_])(?!-)", re.I)


def _git_bytes(root: Path, *args: str) -> bytes:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True)
    check(done.returncode == 0, f"git {args[0]} failed in {root}: {done.stderr.decode('utf-8', 'replace').strip()}")
    return done.stdout


def name_hits(root: Path, names: list[str], base: str = PUBLISHED_BASE) -> tuple[list[str], int, int]:
    """Where a name appears, never the name itself; with the number of files and messages read.
    Reads each tracked file as it is on disk and as HEAD holds it, its path, and the messages of the
    commits reachable from HEAD and not from `base`."""
    pattern = name_pattern(names)

    def lines_with(data: bytes) -> list[int]:
        text = data.decode("utf-8", "replace")
        return [n for n, line in enumerate(text.split("\n"), 1) if pattern.search(line)]

    def paths(*args: str) -> list[str]:
        return [p.decode("utf-8", "surrogateescape") for p in _git_bytes(root, *args).split(b"\0") if p]

    tracked = paths("ls-files", "-z")
    in_head = set(paths("ls-tree", "-r", "-z", "--name-only", "HEAD"))
    changed = set(paths("diff", "-z", "--name-only", "--no-renames", "HEAD"))
    hits = []
    for index, rel in enumerate(sorted({*tracked, *in_head}), 1):
        shown = rel
        if pattern.search(rel):
            shown = f"<path {index} of the tracked files>"
            hits.append(f"{shown}: the path itself")
        found: set[int] = set()
        path = root / rel
        if path.is_file() and not path.is_symlink():
            found.update(lines_with(path.read_bytes()))
        if rel in in_head and rel in changed:
            found.update(lines_with(_git_bytes(root, "show", f"HEAD:{rel}")))
        hits += [f"{shown}:{n}" for n in sorted(found)]
    log = _git_bytes(root, "log", "-z", "--format=%H%n%B", f"{base}..HEAD")
    messages = [m for m in log.split(b"\0") if m]
    for message in messages:
        sha, _, body = message.partition(b"\n")
        hits += [f"commit {sha.decode()[:12]}: message line {n}" for n in lines_with(body)]
    return hits, len(tracked), len(messages)


# --- the plugin's code ------------------------------------------------------------------------

def plugin_version(root: Path) -> str:
    return json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]


def set_version(root: Path, version: str) -> None:
    path = root / ".claude-plugin" / "plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8")) | {"version": version}
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def next_version(version: str) -> str:
    head, _, last = version.rpartition(".")
    return f"{head}.{int(last) + 1}"


def secret_shaped(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1].lower()
    return (name.startswith(".env") or "credentials" in name or ".tfstate" in name
            or name.endswith((".pem", ".key", ".tfvars")))


def copy_tree(dest: Path) -> Path:
    """The working tree as it is now (tracked and new files, nothing ignored) in `dest`."""
    listed = _git_bytes(ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    for raw in listed.split(b"\0"):
        rel = raw.decode("utf-8", "surrogateescape")
        source = ROOT / rel
        if not rel or secret_shaped(rel) or not source.is_file():
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest / rel)
    return dest


def version_commit(acc: Acc, version: str) -> str:
    """The commit that raised plugin.json to `version`."""
    manifest = ".claude-plugin/plugin.json"
    found = acc.git(ROOT, "log", "--reverse", "--format=%H", f'-S"version": "{version}"', "--", manifest).split()
    check(found, f"no commit of this repository raised {manifest} to {version}")
    text = acc.git(ROOT, "show", f"{found[0]}:{manifest}")
    check(json.loads(text)["version"] == version, f"{found[0][:12]} does not hold version {version}")
    return found[0]


def export_commit(sha: str, dest: Path) -> Path:
    with tarfile.open(fileobj=io.BytesIO(_git_bytes(ROOT, "archive", "--format=tar", sha))) as tar:
        tar.extractall(dest, filter="data")
    return dest


# --- one scenario's world ---------------------------------------------------------------------

@dataclass
class Box(Acc):
    """An `Acc` of one scenario: its own folder, environment and copy of the plugin."""

    claude_bin: str | None = None

    def run(self, cmd: list[str], cwd: Path, stdin: str | None = None, timeout: float = 120,
            env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        guard(self.env, self.plugin.data)
        return super().run(cmd, cwd, stdin, timeout, env)

    @property
    def home(self) -> Path:
        return Path(self.env["HOME"])

    @property
    def config(self) -> Path:
        return Path(self.env["CLAUDE_CONFIG_DIR"])

    def build_env(self) -> None:
        """A hook never waits for the plugin's environment, so a command builds it first."""
        done = self.run([*self.plugin.ctx, "--help"], self.tmp, timeout=300)  # exits non-zero by design
        ran = self.plugin.data / "venv" / ".lock-hash"
        check(ran.is_file() and self.plugin.root.as_posix() in ran.read_text() and "usage: ctx" in done.stdout + done.stderr,
              f"the plugin environment was not built: {done.stderr.strip()[-600:]}")

    def claude_cmd(self, session: str, resume: bool, tools: str) -> list[str]:
        guard(self.env, self.plugin.data)
        cmd = [self.claude_bin, "-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
               "--permission-mode", "dontAsk", "--allowedTools", tools,
               "--max-budget-usd", str(self.budget), "--session-id", session]
        return cmd + (["--model", self.model] if self.model else [])


def make_box(tmp: Path, name: str, base: dict[str, str], shared: dict[str, str], budget: float,
             model: str | None) -> Box:
    box = tmp / name
    env = box_env(base, box, shared)
    data = Path(env["CLAUDE_CONFIG_DIR"]) / DATA_DIR
    guard(env, data)
    for folder in (Path(env["CLAUDE_CONFIG_DIR"]), box / "tmp"):
        folder.mkdir(parents=True)
    Path(env["GIT_CONFIG_GLOBAL"]).write_text("[init]\n\tdefaultBranch = master\n[gc]\n\tauto = 0\n")
    claude = shutil.which("claude", path=base.get("PATH"))
    return Box(box, Plugin(box / "plugin", data, {}), model, budget, env, claude_bin=claude)


def own_processes(folder: Path) -> list[str]:
    """The IDs of processes whose command line names `folder`: from /proc where it is there (a slim
    Linux has no `pgrep`), else from `pgrep`."""
    if Path("/proc/self/cmdline").is_file():
        found = []
        for entry in Path("/proc").glob("[0-9]*"):
            try:
                if str(folder).encode() in (entry / "cmdline").read_bytes():
                    found.append(entry.name)
            except OSError:
                continue
        return found
    if not shutil.which("pgrep"):
        return []
    return subprocess.run(["pgrep", "-f", re.escape(str(folder))], capture_output=True, text=True).stdout.split()


def settle(acc: Box, *repos: Path) -> None:
    """Wait until no detached worker of this scenario runs and no store holds a lock."""
    def quiet() -> bool:
        if own_processes(acc.tmp):
            return False
        # before 0.8.0, a failed model download keeps its claim for 15 minutes with no process behind it
        return not any(p for repo in repos for pattern in ("*.lock", "*.worker")
                       for p in acc.store(repo).rglob(pattern) if p.name != "embed.worker")

    wait_for(quiet, "the background workers to finish")


def tree_state(root: Path) -> dict[str, str]:
    """Every folder, file and link under `root`: relative path -> mode and content."""
    state = {}
    for folder, dirs, files in os.walk(root):
        for name in [*dirs, *files]:
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                state[rel] = f"link {os.readlink(path)}"
            elif path.is_dir():
                state[rel] = "folder"
            else:
                state[rel] = f"{path.stat().st_mode:o} {hashlib.sha256(path.read_bytes()).hexdigest()}"
    return state


def differences(before: dict, after: dict) -> str:
    changed = sorted(k for k in {*before, *after} if before.get(k) != after.get(k))
    return ", ".join(changed[:8]) + (f" and {len(changed) - 8} more" if len(changed) > 8 else "")


def same(before: dict, after: dict, what: str) -> None:
    check(before == after, f"{what} changed: {differences(before, after)}")


def whole_session(acc: Box, repo: Path, sid: str, prompt: str) -> None:
    """All six Claude Code hook events of one session, with a transcript, as Claude Code sends them."""
    extra = {"transcript_path": str(transcript(acc, repo, sid, prompt))}
    hook(acc, repo, "SessionStart", sid, source="startup", **extra)
    hook(acc, repo, "UserPromptSubmit", sid, prompt=prompt, **extra)
    hook(acc, repo, "PostToolUse", sid, tool_name="Bash", tool_input={"command": "ls"},
         tool_response={"stdout": "ok"}, **extra)
    hook(acc, repo, "PreCompact", sid, trigger="manual", **extra)
    hook(acc, repo, "Stop", sid, **extra)
    hook(acc, repo, "SessionEnd", sid, **extra)


# --- scenarios --------------------------------------------------------------------------------

def _git_work(acc: Box, repo: Path) -> None:
    """Commits that make Git run every hook wscontext installs."""
    write(repo, "a.txt", "one\n")
    acc.git(repo, "add", "a.txt")
    acc.git(repo, "commit", "-q", "-m", "add a")
    acc.git(repo, "switch", "-q", "-c", "side")
    write(repo, "side.txt", "side\n")
    acc.git(repo, "add", "side.txt")
    acc.git(repo, "commit", "-q", "-m", "side work")
    acc.git(repo, "switch", "-q", "master")
    write(repo, "a.txt", "two\n")
    acc.git(repo, "commit", "-q", "-a", "-m", "change a")
    acc.git(repo, "commit", "--amend", "-q", "-m", "change a, amended")
    acc.git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    acc.git(repo, "switch", "-q", "-c", "later", "HEAD~1")
    write(repo, "later.txt", "later\n")
    acc.git(repo, "add", "later.txt")
    acc.git(repo, "commit", "-q", "-m", "later work")
    acc.git(repo, "rebase", "-q", "master")
    acc.git(repo, "push", "-q", "origin", "master", "later")


def not_set_up(acc: Box) -> str:
    acc.build_env()
    donor = new_repo(acc, "donor")  # set up: the source of the Git hooks
    settle(acc, donor)
    acc.env |= {"GIT_AUTHOR_DATE": FIXED_DATE, "GIT_COMMITTER_DATE": FIXED_DATE}
    repos = []
    for name in ("subject", "control"):  # the same operations, with and without wscontext
        parent = acc.tmp / name
        (parent / "remote.git").mkdir(parents=True)
        acc.git(parent / "remote.git", "init", "-q", "--bare")
        repo = acc.repo(f"{name}/repo", "master")
        acc.git(repo, "remote", "add", "origin", "../remote.git")
        repos.append(repo)
    subject, control = repos

    before, config = tree_state(subject), (acc.home / ".gitconfig").read_bytes()
    whole_session(acc, subject, new_sid("ns"), "Nothing of this may be stored.")
    settle(acc, donor)
    same(before, tree_state(subject), "Claude Code hooks in a repository without setup: the repository")

    hooks = [p for p in (donor / ".git" / "hooks").iterdir() if p.suffix != ".sample"]
    check(len(hooks) == 7, f"the set-up repository has {len(hooks)} Git hooks, wanted 7")
    for path in hooks:
        shutil.copy2(path, subject / ".git" / "hooks" / path.name)
    open_sid = new_sid("ns")
    hook(acc, subject, "SessionStart", open_sid, source="startup")
    hook(acc, subject, "UserPromptSubmit", open_sid, prompt="commit while this session is open")
    for repo in repos:
        _git_work(acc, repo)
    hook(acc, subject, "SessionEnd", open_sid)
    settle(acc, donor)

    def without_ours(state: dict) -> dict:
        # the index holds file times; its content is compared through Git below
        return {k: v for k, v in state.items()
                if k != ".git/index" and not k.startswith(".git/hooks/")}

    same(without_ours(tree_state(control)), without_ours(tree_state(subject)),
         "against the same commits without wscontext, the working tree and Git folder")
    for args in (("ls-files", "-s"), ("status", "--porcelain"), ("for-each-ref",), ("config", "--list")):
        check(acc.git(subject, *args) == acc.git(control, *args), f"git {args[0]} differs from the control repository")
    same(tree_state(acc.tmp / "control" / "remote.git"), tree_state(acc.tmp / "subject" / "remote.git"),
         "against the control, the remote")
    check(config == (acc.home / ".gitconfig").read_bytes(), "the user's Git config changed")
    check(not (subject / ".git" / "wscontext").exists(), "a store was made")

    # positive control: the same hooks, the same repository, capture switched on
    acc.git(subject, "config", "wscontext.capture", "on")
    sid = new_sid("ns")
    hook(acc, subject, "SessionStart", sid, source="startup")
    acc.git(subject, "commit", "--allow-empty", "-q", "-m", "captured",
            env={"CLAUDE_CODE_SESSION_ID": sid})
    check(acc.trailers(subject) == [sid], "with capture on the copied Git hooks added no trailer: the check proved nothing")
    hook(acc, subject, "SessionEnd", sid)
    settle(acc, subject, donor)
    return ("6 Claude Code hook events left the repository byte-identical; commits, amend, merge, rebase and push "
            "with the Git hooks in place equal a repository without them; switched on, the same hooks capture")


def _word_hits(acc: Box, repo: Path, *args: str) -> list[tuple]:
    """What `ctx find` found by words. Scores and meaning-only hits are ranking, which changes between
    versions; decision records are gone since 0.8.0."""
    found = acc.ctx_json(repo, "find", *args)["results"]
    return sorted((r["type"], r.get("sha") or r["id"], r.get("snippet")) for r in found
                  if not r.get("by_meaning") and r["type"] != "decision")


def without_reason(block: dict) -> dict:
    """A `ctx why` result without the reason 0.10.0 puts first. A line that says the reason was not looked
    up stays, so it shows as a difference."""
    kept = {k: v for k, v in block.items() if k != "reason"}
    if "body" in kept:
        kept["body"] = [line for line in kept["body"]
                        if not line.startswith(("reason (", "no reason found in the user's words"))]
    return kept


def _answers(acc: Box, repo: Path, sids: list[str]) -> dict:
    """What the read commands answer about the captured work, without the decision records 0.8.0 removed
    and the reason 0.10.0 added."""
    listed = sorted(acc.ctx_json(repo, "sessions", "--full")["results"], key=lambda s: s["id"])
    ids = [s["id"] for s in listed]
    check(set(sids) <= set(ids), f"sessions {sorted(set(sids) - set(ids))} are not listed")
    return {
        "sessions": listed,
        "shown": {sid: acc.ctx_json(repo, "--full", "show", sid)["results"] for sid in ids},
        "why": {rel: [without_reason(r) for r in acc.ctx_json(repo, "--full", "why", f"{rel}:1")["results"]
                      if r["type"] != "decisions"]
                for rel in ("first.py", "second.py") if (repo / rel).exists()},
        "find": {query: _word_hits(acc, repo, *query.split())
                 for query in ("payment retries backoff", "invoice totals", "work")},
    }


def _stored(acc: Box, repo: Path) -> dict:
    """The store's records and transcript copies: what an update must not touch."""
    return {f"{part}/{k}": v for part in ("records", "raw")
            for k, v in tree_state(acc.store(repo) / part).items()}


def update_keeps_data(acc: Box) -> str:
    if os.name == "nt":
        raise Skip(f"{OLD_VERSION} did not run on Windows: its launcher looks for venv/bin/ctx")
    old_sha = version_commit(acc, OLD_VERSION)
    new_root = acc.plugin.root
    old_root = export_commit(old_sha, acc.tmp / "old")
    check(plugin_version(old_root) == OLD_VERSION, "the export holds another version")
    model = real_home() / MODEL_DIR
    semantic = (model / "snapshots").is_dir()
    if semantic:  # the files the links point to: newer caches keep the large one outside the model's folder
        shutil.copytree(model / "snapshots", acc.home / MODEL_DIR / "snapshots")

    acc.plugin.root = old_root
    acc.build_env()
    with fake_claude(acc):
        _, repo = shared_repo(acc, "kept")
        set_config(repo, "search", "semantic", "true" if semantic else "false")
        set_config(repo, "distill", "enabled", "true")
        set_config(repo, "retention", "raw_days", "99")
        set_config(repo, "retrieval", "prompt_brief", "false")
        set_config(repo, "redaction", "extra_patterns", '["ACME-[0-9]+"]')
        acc.git(repo, "commit", "-q", "-a", "-m", "settings")
        first, second = new_sid("up"), new_sid("up")
        run_session(acc, repo, first, "Payment retries. " + tag(
            "Payment retries use exponential backoff capped at five attempts", why="a flat retry overloaded it",
            files=("first.py",)), files={"first.py": "ATTEMPTS = 5\n"})
        run_session(acc, repo, second, "Round invoice totals half to even.",
                    files={"second.py": "ROUNDING = 'half-even'\n"})
        distill_now(acc, repo, first)
        made = decisions(acc, repo)
    # 0.6.0 captured without `ctx init`; such a store must stay readable
    plain = acc.repo("plain")
    plain_sid = new_sid("up")
    run_session(acc, plain, plain_sid, "Invoice totals in a repository that was never set up.")
    settle(acc, repo, plain)

    before = _answers(acc, repo, [first, second])
    plain_before = _answers(acc, plain, [plain_sid])
    check(made, f"{OLD_VERSION} code made no decision record")
    empty = [query for query, hits in before["find"].items() if not hits]
    check(all(before["why"].values()) and not empty, f"{OLD_VERSION} code answered ctx why, or ctx find {empty}, with nothing")
    settle(acc, repo, plain)
    stored, plain_stored = _stored(acc, repo), _stored(acc, plain)
    settings = (repo / ".wscontext" / "config.toml").read_bytes()
    git_config = (repo / ".git" / "config").read_bytes()
    refs = acc.git(repo, "for-each-ref")

    acc.plugin.root = new_root  # the update: the same data folder, other plugin code
    acc.build_env()
    check(Path((acc.plugin.data / "plugin-root").read_text()) == new_root, "the data folder does not name the new code")
    after = _answers(acc, repo, [first, second])
    for key in before:
        check(before[key] == after[key], f"after the update, `{key}` answers differ: "
              f"before {json.dumps(before[key])[:300]} after {json.dumps(after[key])[:300]}")
    check(plain_before == _answers(acc, plain, [plain_sid]), "the store captured without setup answers differently")
    settle(acc, repo, plain)
    same(stored, _stored(acc, repo), "records and transcript copies")
    same(plain_stored, _stored(acc, plain), "the store captured without setup")
    check(settings == (repo / ".wscontext" / "config.toml").read_bytes(), "config.toml changed")
    check(git_config == (repo / ".git" / "config").read_bytes(), "the Git config changed")
    check(refs == acc.git(repo, "for-each-ref"), "the Git refs changed")

    # capture goes on without a second `ctx init`, through the Git hooks 0.6.0 installed
    third = new_sid("up")
    with fake_claude(acc, forbid=True) as fake:  # `[distill] enabled` is still true in this repository
        run_session(acc, repo, third, "A session after the update.", files={"third.py": "AFTER = True\n"})
        settle(acc, repo)
        check(not fake.calls(), f"claude ran after the update: {fake.calls()}")
    # the record stays where 0.6.0 wrote it, and `ctx show` says where
    told = acc.ctx(repo, "show", made[0]["id"], code=1)
    # by its run: 0.6.0 may have distilled the session twice, each run in its own file
    file = acc.store(repo) / "records" / "decisions" / first / f"{made[0]['id'].rpartition('-')[0]}.json"
    check(file.is_file(), f"no file for the decision record {made[0]['id']}")
    check("removed in 0.8.0" in told.stdout + told.stderr and file.name in told.stdout + told.stderr,
          f"ctx show of a decision record: {(told.stdout + told.stderr)[:300]}")
    listed = [s["id"] for s in acc.ctx_json(repo, "sessions", "--full")["results"]]
    check({first, second, third} <= set(listed), f"after the update the sessions are {listed}")
    whole_session(acc, plain, new_sid("up"), "Not set up: not captured after the update.")
    listed = [s["id"] for s in acc.ctx_json(plain, "sessions", "--full")["results"]]
    check(listed == [plain_sid], f"the repository without setup was captured after the update: {listed}")
    settle(acc, repo, plain)
    return (f"store made by {OLD_VERSION} ({old_sha[:7]}): records, transcript copies, settings and refs unchanged; "
            "sessions, show, why and what ctx find matches by words are the same "
            f"({'with' if semantic else 'without'} the search model); a new session is captured without a second init "
            "and starts no distiller; ctx show names the file of the old decision record")


def _readme_launcher(acc: Box, repo: Path, command: list[str], token: str = "", code: int = 0) -> str:
    """Run one stable-launcher command of the README; `~` is the scenario's home."""
    argv = [*launcher(Path(str(acc.home) + command[0][1:])), *(token if a == "TOKEN" else a for a in command[1:])]
    done = acc.run(argv, repo, timeout=300)
    check(done.returncode == code, f"{' '.join(command[1:])} exited {done.returncode}, wanted {code}: "
          f"{(done.stdout + done.stderr).strip()[:500]}")
    return done.stdout + done.stderr


def _check_unwired(acc: Box, repo: Path, claude_md: str) -> None:
    hooks = repo / ".git" / "hooks"
    shims = [p.name for p in hooks.iterdir() if b"wscontext" in p.read_bytes()]
    check(not shims, f"Git hooks left: {shims}")
    check((repo / "CLAUDE.md").read_text() == claude_md, f"CLAUDE.md is {(repo / 'CLAUDE.md').read_text()!r}")
    check(acc.git(repo, "config", "wscontext.capture") == "off", "capture is not switched off")


def _committed_setup(acc: Box, repo: Path) -> None:
    """Give a set-up repository a CLAUDE.md of its own around the block, and commit the setup."""
    write(repo, "CLAUDE.md", "# mine\n\n" + (repo / "CLAUDE.md").read_text())
    acc.git(repo, "add", "-A")
    acc.git(repo, "commit", "-q", "-m", "settings")


def uninstall_keeps(acc: Box) -> str:
    [command] = launcher_commands(README.read_text(encoding="utf-8"), UNINSTALL_HEADING)
    acc.build_env()
    repo = new_repo(acc, "keeps")
    _committed_setup(acc, repo)
    sid = new_sid("uk")
    run_session(acc, repo, sid, "Keep this session.", files={"kept.py": "KEPT = 1\n"})
    settle(acc, repo)
    stored, settings = _stored(acc, repo), (repo / ".wscontext" / "config.toml").read_bytes()

    out = _readme_launcher(acc, repo, command)
    check("captured data kept: 1 session" in out, f"uninstall does not say what is kept: {out[:400]}")
    _check_unwired(acc, repo, "# mine\n")
    same(stored, _stored(acc, repo), "captured data")
    check(settings == (repo / ".wscontext" / "config.toml").read_bytes(), "config.toml changed")

    acc.git(repo, "commit", "-q", "-a", "-m", "remove the block")
    settle(acc, repo)
    store = tree_state(acc.store(repo))
    whole_session(acc, repo, new_sid("uk"), "After the uninstall.")
    write(repo, "after.py", "AFTER = 1\n")
    acc.git(repo, "add", "after.py")
    acc.git(repo, "commit", "-q", "-m", "after uninstall")
    settle(acc, repo)
    check(not acc.trailers(repo), f"a commit after uninstall has a trailer {acc.trailers(repo)}")
    same(store, tree_state(acc.store(repo)), "the store after hooks and a commit")
    check(sid in acc.ctx(repo, "why", "kept.py:1").stdout, "the kept session no longer answers ctx why")
    return "the README's command removed the Git hooks and the block, kept data and config; nothing captured afterwards"


def uninstall_data(acc: Box) -> str:
    text = README.read_text(encoding="utf-8")
    commands = launcher_commands(text, DELETE_HEADING)
    check(len(commands) == 2 and "--offer" not in commands[0] and "TOKEN" in commands[1],
          f"README § {DELETE_HEADING}: expected a preview command, then one with TOKEN: {commands}")
    preview, delete = commands
    acc.build_env()
    bare, repo = shared_repo(acc, "data")
    _committed_setup(acc, repo)
    shared_sid, local_sid = new_sid("ud"), new_sid("ud")
    sha = run_session(acc, repo, shared_sid, "A shared session.", files={"shared.py": "SHARED = 1\n"})
    wait_history(acc, repo, shared_sid, sha)
    push_session(acc, repo, shared_sid)
    wait_remote(acc, bare, shared_sid, True)
    settle(acc, repo)
    run_session(acc, repo, local_sid, "A session only this clone has.")
    settle(acc, repo)
    remote = tree_state(bare)
    settings = (repo / ".wscontext" / "config.toml").read_bytes()
    check(".wscontext/config.toml" in acc.git(repo, "ls-files"), "config.toml is not tracked")
    store = acc.store(repo)

    def token_of(out: str) -> str:
        found = re.search(r"--offer ([0-9a-f]+)", out)
        check(found, f"the preview prints no token: {out[-400:]}")
        return found[1]

    def unchanged(command: list[str], what: str, token: str = "", code: int = 0) -> str:
        before = tree_state(repo)
        out = _readme_launcher(acc, repo, command, token, code)
        same(before, tree_state(repo), what)
        return out

    active = new_sid("ud")
    hook(acc, repo, "SessionStart", active, source="startup")
    hook(acc, repo, "UserPromptSubmit", active, prompt="still open")
    settle(acc, repo)
    out = unchanged(preview, "a preview with an active session")
    check(active in out and "would be refused" in out, f"the preview does not name the active session: {out[-500:]}")
    refused = unchanged(delete, "a refused deletion", token_of(out), code=1)
    check("in use" in refused and active in refused, f"an active session did not refuse: {refused[:400]}")
    check(acc.git(repo, "config", "wscontext.capture") == "on", "the refusal switched capture off")
    hook(acc, repo, "Stop", active)
    hook(acc, repo, "SessionEnd", active)
    acc.wait_ended(repo, active)
    settle(acc, repo)

    for token in (token_of(out), "00000000"):
        refused = unchanged(delete, "a deletion with a wrong token", token, code=1)
        check("changed" in refused, f"token {token} was not refused as stale: {refused[:300]}")
    out = unchanged(preview, "the preview")
    check("sessions: 3" in out and "On no remote: 2 sessions" in out, f"the preview counts wrongly: {out[:600]}")

    gone = _readme_launcher(acc, repo, delete, token_of(out))
    check("deleted: 3 sessions" in gone, f"the deletion reports: {gone[:600]}")
    check(not os.path.lexists(store), "the store folder is still there")
    check("wscontext" not in acc.git(repo, "for-each-ref"), f"refs left: {acc.git(repo, 'for-each-ref')}")
    left = [k for k in tree_state(repo / ".git") if "wscontext" in k and not k.startswith("objects/")]
    check(not left, f"wscontext files left in the Git folder: {left}")
    _check_unwired(acc, repo, "# mine\n")
    check(settings == (repo / ".wscontext" / "config.toml").read_bytes(), "the committed config.toml changed")
    same(remote, tree_state(bare), "the bare remote")

    whole_session(acc, repo, new_sid("ud"), "After the deletion.")
    acc.git(repo, "commit", "--allow-empty", "-q", "-m", "after deletion")
    settle(acc, repo)
    check(not os.path.lexists(store) and not acc.trailers(repo), "something was captured again after the deletion")
    check("wscontext" not in acc.git(repo, "for-each-ref"), "a ref came back")
    return ("active session refused; preview changed nothing; old and wrong tokens refused; deletion removed store, "
            "refs, hooks and block, kept the tracked config.toml, left the bare remote byte-identical; nothing came back")


def local_marketplace(acc: Box, commands: list[list[str]]) -> tuple[Path, str]:
    """A bare repository with `master` and `release` at the working tree, standing in for the README's
    GitHub address through the scenario's Git config. Returns the working clone and the commit."""
    source = next((c[-1] for c in commands if c[2:4] == ["marketplace", "add"]), "")
    found = re.fullmatch(r"([\w.-]+/[\w.-]+)[@#]release", source)
    check(found, f"the README adds no marketplace at the `release` branch of a GitHub repository: {source!r}")
    slug = found[1]
    work = copy_tree(acc.tmp / "work")
    acc.git(work, "init", "-q", "-b", "master")
    acc.identify(work)
    acc.git(work, "add", "-A")
    acc.git(work, "commit", "-q", "-m", "the working tree")
    acc.git(work, "branch", "release")
    bare = acc.tmp / "remote.git"
    acc.git(acc.tmp, "clone", "-q", "--bare", str(work), str(bare))
    acc.git(work, "remote", "add", "origin", str(bare))
    url = bare.as_uri()
    for prefix in (f"https://github.com/{slug}", f"git@github.com:{slug}", f"ssh://git@github.com/{slug}"):
        for suffix, target in ((".git", url), ("", url.removesuffix(".git"))):
            acc.git(work, "config", "--global", "--add", f"url.{target}.insteadOf", prefix + suffix)
    # no SSH at all: ssh reads the real ~/.ssh whatever HOME says
    fake = acc.tmp / "bin" / "ssh"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexit 255\n")
    fake.chmod(0o755)
    acc.env["PATH"] = f"{fake.parent}{os.pathsep}{acc.env['PATH']}"
    acc.env["GIT_SSH_COMMAND"] = str(fake)
    return work, acc.git(work, "rev-parse", "release")


def claude_plugin(acc: Box, command: list[str]) -> str:
    check(command[:2] == ["claude", "plugin"], f"not a plugin command: {command}")
    done = acc.run([acc.claude_bin, *command[1:]], acc.tmp, timeout=300)
    check(done.returncode == 0, f"{' '.join(command)} exited {done.returncode}: "
          f"{(done.stdout + done.stderr).strip()[:600]}")
    return done.stdout


def nothing_installed(acc: Box) -> None:
    """Before anything is installed: in this environment Claude Code knows no marketplace and no
    plugin but the ones built into it."""
    for command in (["claude", "plugin", "list", "--json"], ["claude", "plugin", "marketplace", "list", "--json"]):
        out = claude_plugin(acc, command)
        known = [entry for entry in json.loads(out) if not str(entry.get("id", "")).endswith("@builtin")]
        check(not known, f"isolation: {' '.join(command)} is not empty in a new config folder: {json.dumps(known)[:300]}")


def installed(acc: Box, commit: str) -> tuple[str, Path]:
    """The installed plugin's version and folder; the marketplace checkout is at `commit`."""
    entry = next((p for p in json.loads(claude_plugin(acc, ["claude", "plugin", "list", "--json"]))
                  if p.get("id") == PLUGIN_ID), None)
    check(entry and entry.get("installPath"), f"{PLUGIN_ID} is not listed as installed: {entry}")
    path = Path(entry["installPath"])
    check(path.resolve().is_relative_to(acc.tmp.resolve()), f"isolation: the plugin was installed to {path}")
    checkout = acc.config / "plugins" / "marketplaces" / "wscontext"
    check((checkout / ".git").is_dir(), f"the marketplace has no Git checkout at {checkout}")
    head = acc.git(checkout, "rev-parse", "HEAD")
    check(head == commit, f"the marketplace checkout is at {head[:12]}, the local release is {commit[:12]}")
    return entry.get("version"), path


def release_branch(acc: Box) -> str:
    if not acc.claude_bin:
        raise Skip("claude is not on PATH")
    text = README.read_text(encoding="utf-8")
    install = plugin_commands(text, INSTALL_HEADING)
    update = plugin_commands(text, UPDATE_HEADING)
    given = dict(acc.env)
    # nothing here needs the network: a rewrite that did not apply must not reach the real GitHub
    acc.env |= {k: DEAD_PROXY for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy")}
    work, released = local_marketplace(acc, install)
    version = plugin_version(work)
    nothing_installed(acc)
    for command in install:
        claude_plugin(acc, command)
    seen, _ = installed(acc, released)
    check(seen == version, f"installed version {seen}, the release holds {version}")

    ahead = next_version(next_version(version))
    set_version(work, ahead)
    write(work, "only-on-master.txt", "work\n")
    acc.git(work, "add", "-A")
    acc.git(work, "commit", "-q", "-m", "work on master")
    acc.git(work, "push", "-q", "origin", "master")
    for command in update:
        claude_plugin(acc, command)
    seen, path = installed(acc, released)
    check(seen == version and not (path / "only-on-master.txt").exists(),
          f"a commit on master alone updated the plugin to {seen}")

    newer = next_version(version)
    acc.git(work, "switch", "-q", "release")
    set_version(work, newer)
    write(work, "released.txt", "release\n")
    acc.git(work, "add", "-A")
    acc.git(work, "commit", "-q", "-m", f"release {newer}")
    acc.git(work, "push", "-q", "origin", "release")
    for command in update:
        claude_plugin(acc, command)
    seen, path = installed(acc, acc.git(work, "rev-parse", "release"))
    check(seen == newer and (path / "released.txt").exists() and not (path / "only-on-master.txt").exists(),
          f"after a new version on release the installed one is {seen}, wanted {newer}")
    acc.plugin.root = path
    acc.env = given | {k: acc.env[k] for k in ("PATH", "GIT_SSH_COMMAND")}  # uv may need the network
    acc.build_env()
    return (f"installed {version} from release by the README's commands; {ahead} committed on master alone was no "
            f"update; {newer} on release was, and its ctx builds and runs")


def bash_outputs(stream: str) -> list[tuple[str, str]]:
    """(command, output) of every Bash call in a `claude -p` stream-json log."""
    commands, found = {}, []
    for line in stream.splitlines():
        try:
            content = json.loads(line)["message"]["content"]
        except (ValueError, KeyError, TypeError):
            continue
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use" and block.get("name") == "Bash":
                commands[block["id"]] = block["input"].get("command", "")
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in commands:
                out = block.get("content")
                if isinstance(out, list):
                    out = "\n".join(b.get("text", "") for b in out if isinstance(b, dict))
                found.append((commands[block["tool_use_id"]], str(out)))
    return found


def session_cost(stream: str) -> float:
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "result":
            return float(event.get("total_cost_usd") or 0)
    return 0.0


def first_answer(acc: Box) -> str:
    steps = first_answer_steps(README.read_text(encoding="utf-8"))
    check(acc.claude_bin, "claude is not on PATH")
    check(acc.env.get("ANTHROPIC_API_KEY") or acc.env.get("CLAUDE_CODE_OAUTH_TOKEN"),
          "no login in the isolated config folder: export CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) "
          "or ANTHROPIC_API_KEY for this run; nothing was installed or spent")
    install = [shlex.split(line) for line in steps[0].lines]
    _, released = local_marketplace(acc, install)
    check(not shutil.which("ctx", path=acc.env["PATH"]), "another `ctx` is on PATH; it would hide the plugin's")
    nothing_installed(acc)
    for command in install:
        claude_plugin(acc, command)
    _, path = installed(acc, released)
    acc.plugin.root = path
    repo = acc.repo("repository")  # stands for `cd path/to/your/repository`

    spent: list[float] = []
    pending: list[str] = []  # `!ctx` lines of the prompt, run by the next headless session
    outputs: dict[str, str] = {}
    change: tuple[str, str] | None = None

    def session(prompt: str, tools: str) -> tuple[str, str]:
        check(len(spent) < FIRST_ANSWER_CALLS, f"the README now needs more than {FIRST_ANSWER_CALLS} headless sessions")
        sid, proc, run = acc.claude_start(repo, prompt, tools=tools)
        try:
            done = acc.claude_finish(sid, proc, run)
        finally:
            stream = Path(f"{run}.out").read_text()
            spent.append(session_cost(stream))
            print(f"first_answer: session {len(spent)} cost ${spent[-1]:.4f}", flush=True)
        check(not done.is_error, f"claude reported an error: {done.text[:300]}")
        return done.session_id, stream

    def run_pending() -> None:
        """Headless mode has no `!` prompt: Claude runs the commands with its Bash tool, where the
        plugin's `ctx` is on PATH as it is for `!`. The tool's own output is checked."""
        if not pending:
            return
        listed = "\n".join(pending)
        _, stream = session("Run each of these commands with the Bash tool, one call per command, exactly as "
                            f"written, then reply done. Do nothing else.\n{listed}", "Bash(ctx:*)")
        ran = dict(bash_outputs(stream))
        missing = [c for c in pending if c not in ran]
        check(not missing, f"the session did not run {missing}; it ran {list(ran)}")
        outputs.update((c, ran[c]) for c in pending)
        pending.clear()

    for step in steps[2:]:
        if step.kind == "ctx":
            pending += step.lines
        elif step.kind == "clear":  # a new session
            run_pending()
        elif step.kind == "prompt":
            run_pending()
            head = acc.git(repo, "rev-parse", "HEAD")
            prompt = "\n".join(step.lines)
            sid, _ = session(prompt, "Write Edit Read Bash(git add:*) Bash(git commit:*) Bash(git status:*)")
            sha = acc.git(repo, "rev-parse", "HEAD")
            check(sha != head, "the session made no commit")
            acc.wait_ended(repo, sid)
            acc.checkpoint(repo, sha)
            change = sid, prompt
        else:
            raise Fail(f"README step {step.number}: a {step.kind!r} step after the start is not expected")
    run_pending()
    check(change, "no prompt step ran")
    sid, prompt = change
    why = next((out for command, out in outputs.items() if command.startswith("ctx why ")), "")
    check(sid in why and prompt[:40] in why, f"ctx why does not show session {sid} and its prompt: {why[:600]}")
    for command, out in outputs.items():
        check(not command.startswith("ctx find ") or sid[:8] in out, f"ctx find does not show the session: {out[:400]}")
    return (f"the README's steps 1 to {len(steps)} in {len(spent)} headless sessions: ctx why shows session "
            f"{sid[:8]} and its prompt; cost ${sum(spent):.4f}")


def no_private_names(acc: Box) -> str:
    names = load_names(NAMES_FILE)
    check(acc.git(ROOT, "rev-parse", "-q", "--verify", PUBLISHED_BASE, ok=False),
          f"{PUBLISHED_BASE} is not known here: the commit messages to check cannot be chosen")
    hits, files, messages = name_hits(ROOT, names)
    check(not hits, f"{len(hits)} places hold a listed name:\n  " + "\n  ".join(hits))
    return f"{len(names)} names: none in {files} tracked files or {messages} commit messages not on {PUBLISHED_BASE}"


@dataclass
class Scenario:
    name: str
    run: Callable[[Box], str]
    claude: bool
    what: str


SCENARIOS = [
    Scenario("not_set_up", not_set_up, False, "hooks in a repository without setup leave no trace"),
    Scenario("update_keeps_data", update_keeps_data, False, f"a store and settings made by {OLD_VERSION} code are complete and searchable with this code"),
    Scenario("uninstall_keeps", uninstall_keeps, False, "hooks and block gone, data kept, nothing captured afterwards"),
    Scenario("uninstall_data", uninstall_data, False, "preview, old token refused, deletion, remote unchanged"),
    Scenario("release_branch", release_branch, False, "install from a release branch in a local repository; master alone is no update"),
    Scenario("no_private_names", no_private_names, False, f"tracked files and unpublished commit messages hold no name of {NAMES_FILE.name}"),
    Scenario("first_answer", first_answer, True, "PAID: the README's commands from install to a correct ctx why, headless"),
]


def select(scenarios: list[Scenario], only: list[str], no_claude: bool,
           skips: dict[str, str]) -> tuple[list[Scenario], dict[str, str]]:
    """The scenarios to run, and the reason for each named one that is skipped."""
    chosen, skipped = [], {}
    for s in scenarios:
        if only and s.name not in only:
            continue
        if s.name in skips:
            skipped[s.name] = skips[s.name]
        elif no_claude and s.claude:
            skipped[s.name] = "spends API usage; left out by --no-claude"
        else:
            chosen.append(s)
    return chosen, skipped


def run_one(s: Scenario, make: Callable[[str], Box]) -> tuple[str, str, float]:
    started = time.monotonic()
    try:
        status, observed = "PASS", s.run(make(s.name))
    except Skip as e:
        status, observed = "SKIP", str(e)
    except Fail as e:
        status, observed = "FAIL", str(e)
    except Exception as e:  # a broken scenario is a failure, not a crash
        status, observed = "FAIL", f"{type(e).__name__}: {e}"
    return status, observed, time.monotonic() - started


def uv_dirs() -> dict[str, str]:
    """uv's package cache and Python installs, which every scenario shares with the operator."""
    found = {}
    for var, args in (("UV_CACHE_DIR", ("cache", "dir")), ("UV_PYTHON_INSTALL_DIR", ("python", "dir"))):
        done = subprocess.run(["uv", *args], capture_output=True, text=True)
        if done.returncode:
            sys.exit(f"uv {' '.join(args)} failed: {done.stderr.strip()}")
        found[var] = done.stdout.strip()
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", action="append", metavar="NAME", help="run only this scenario (repeatable; a comma-separated list works too)")
    parser.add_argument("--skip", action="append", metavar="NAME=REASON", help="report this scenario as skipped, with the reason (where it cannot run)")
    parser.add_argument("--no-claude", action="store_true", help="skip the scenarios that spend API usage")
    parser.add_argument("--list", action="store_true", help="list scenarios and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    parser.add_argument("--model", help="model for headless sessions (default: Claude Code's default)")
    parser.add_argument("--max-budget-usd", type=float, default=0.5, help="API spend cap per claude -p call")
    args = parser.parse_args(argv)
    only = [n for item in args.only or [] for n in item.split(",") if n]
    skips = {name: reason for name, _, reason in (item.partition("=") for item in args.skip or [])}
    names = {s.name for s in SCENARIOS}
    unknown = {*only, *skips} - names
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}; --list shows them")
    if not all(skips.values()):
        parser.error("--skip needs a reason: NAME=REASON")
    cap = (f"at most ${FIRST_ANSWER_CALLS * args.max_budget_usd:.2f} "
           f"({FIRST_ANSWER_CALLS} claude -p calls of ${args.max_budget_usd:.2f})")
    if args.list:
        for s in SCENARIOS:
            print(f"{s.name:20} {'claude -p' if s.claude else 'offline  '}  {s.what}")
        print(f"\nfirst_answer spends {cap}")
        return 0

    chosen, skipped = select(SCENARIOS, only, args.no_claude, skips)
    for tool in ("git", "uv") + (("claude",) if any(s.claude for s in chosen) else ()):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    shared = uv_dirs()
    base = Path(tempfile.gettempdir()).resolve()
    if any(base == d or d in base.parents for d in real_config_dirs()):
        sys.exit(f"isolation: the temporary folder {base} is inside the real config folder")
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance5-")).resolve()
    print(f"plugin code: the working tree of {ROOT}, version {plugin_version(ROOT)}\nworking directory: {tmp}")
    if any(s.claude for s in chosen):
        print(f"first_answer spends {cap}")
    print()

    def make(name: str) -> Box:
        box = make_box(tmp, name, dict(os.environ), shared, args.max_budget_usd, args.model)
        if name == "first_answer":
            box.env |= {k: os.environ[k] for k in AUTH_VARS if os.environ.get(k)}
        copy_tree(box.plugin.root)
        return box

    outcomes = [(name, "SKIP") for name in skipped]
    try:
        for name, reason in skipped.items():
            print(f"{'SKIP':6} {name}  {reason}  (0s)")
        with ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
            futures = {pool.submit(run_one, s, make): s.name for s in chosen}
            for future in as_completed(futures):
                status, observed, seconds = future.result()
                outcomes.append((futures[future], status))
                print(f"{status:6} {futures[future]}  {observed}  ({seconds:.0f}s)", flush=True)
    finally:
        try:
            wait_for(lambda: not own_processes(tmp), "the background workers to end", 20)
        except Fail:
            print(f"\nwarning: processes still name {tmp}: {own_processes(tmp)}")
        if args.keep:
            print(f"\nkept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, st in outcomes if st == "FAIL"]
    left_out = [n for n, st in outcomes if st == "SKIP"]
    print(f"\n{len(outcomes) - len(failed) - len(left_out)} of {len(outcomes)} scenarios passed; "
          f"failed: {', '.join(failed) or 'none'}; skipped: {', '.join(left_out) or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
