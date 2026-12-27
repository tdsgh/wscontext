"""The on/off benchmark of docs/wscontext-phase-3.md §11: each task of a subject folder headless, without wscontext and with it.

    .venv/bin/python acceptance/benchmark.py [--subject DIR] [--runs N] [--tasks a,b] [--max-budget-usd X] [--keep]
    .venv/bin/python acceptance/benchmark.py [--subject DIR] --dry-run [--runs N] [--tasks a,b]
    .venv/bin/python acceptance/benchmark.py [--subject DIR] --verify-checks [--tasks a,b]
    .venv/bin/python acceptance/benchmark.py [--subject DIR] --list

`--subject DIR` is a folder with subject.toml, tasks.toml, checks/ and solutions/ (default eval/bench,
the story). A subject can also be cut from a repository with acceptance/snapshot_subject.py.

Not part of the offline suite (pytest never collects `acceptance/`). Plays the subject's tasks.toml:
per run, per task, first "off" and then "on", one `claude -p` session in a fresh throwaway clone of
the subject's bundle at its branch. The default subject, eval/bench, is the stage 2 story repository
(eval/stage2/repo.bundle at main, corpus eval/stage2/corpus).

- on: the plugin enabled; the store holds the subject's recorded sessions; `ctx init`, then
  `ctx rebuild`, so the session starts from a built index and graph.
- off: a repository without wscontext: the plugin disabled and its `ctx` off PATH, no block in
  CLAUDE.md, no store, history ref or Git hooks. The AI-Session trailers are taken out of the
  clone's history, which gives its commits new SHAs; a SHA named in a check is replaced to match.
  The subject's .wscontext/config.toml stays, as one of its files.

In both arms Claude Code is denied reading the places outside the clone that hold the recorded
sessions; a session that names one in a tool call is listed in the report. After the session ends
the runner copies the task's check in and runs it with the subject's own suite (subject.toml); the
task is done when both pass. Tool calls, ctx calls, tokens and seconds are read from Claude Code's
own transcript through the adapter, the same way in both arms; turns and cost are from claude's
result line. Writes <subject>/runs/<date>-<plugin version>.json and .md, or into --out. Reports made
before the "off" arm ran without the plugin used another "off" and do not compare.

Spends API usage: one session per task, per arm, per run (10 tasks x 2 arms = 20 sessions per run
for the default subject), each capped by --max-budget-usd. `--dry-run`, `--list` and
`--verify-checks` make no claude call: `--dry-run` validates the tasks and prints the plan, with the
sessions the store holds;
`--verify-checks` runs each check against the untouched subject (it must fail) and with
<subject>/solutions/<task>.patch applied (it must pass), fails when a task's `absent` string is
in the subject's tracked files or commit log, and builds the "off" clone to see that nothing of
wscontext is left in it and that the subject's tests pass there; offline, without the plugin.

The sessions use the corpus recorder's isolation: no user settings, user CLAUDE.md or rules, auto
memory or MCP servers; no plugin but wscontext is enabled by the runner, and that one only in "on". The subject's own project settings,
CLAUDE.md and rules load (`--setting-sources project,local`). `ctx` runs through the installed
plugin's launcher, as in the acceptance runs, and only ever inside the temporary directory.
"""

import argparse
import dataclasses
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from record_corpus import ROOT, STORY_TOOLS, end_session, isolation
from stage1 import PLUGIN_ID, Acc, Fail, check, locate_plugin
from wscontext.adapters.base import ParsedTranscript, ToolUse
from wscontext.adapters.claude_code import ClaudeCodeAdapter
from wscontext.adapters.claude_home import projects_dir, transcripts
from wscontext.capture.kinds import ctx_call_key, ctx_invocations, tool_kind
from wscontext.cli.init import BLOCK_BEGIN, remove_block
from wscontext.stats.turns import duration

BENCH = ROOT / "eval" / "bench"  # the default subject
ARMS = ("off", "on")  # the order each task runs in
KINDS = {"where", "impact", "history"}
FIELDS = {"id", "kind", "prompt", "check"}
OPTIONAL_FIELDS = {"absent"}
SUBJECT_FIELDS = {"bundle", "branch", "store", "suite", "setup"}
SUBJECT_OPTIONAL = {"tools"}
SETUPS = ("none", "uv-venv")
# the recorder's tools, plus the search tools and the Git history commands an agent reaches for
BENCH_TOOLS = STORY_TOOLS + " Grep Glob Bash(git blame:*) Bash(git branch:*)"
UNATTENDED = ("This is an unattended run: nobody will answer questions or grant permissions. Run every "
              "command from the repository root, without cd or environment variable prefixes; plain rm, "
              "mkdir and cd are refused, and the Write tool creates directories. Do not commit. When you "
              "are done, reply with one sentence.")
CTX_TOOL = " Bash(ctx:*)"  # in STORY_TOOLS; the "off" arm goes without
TRAILER = b"AI-Session:"
CHECK_FILE = "bench_check.py"  # where a task's check is copied, at the repository root
CHECK_TIMEOUT = 300
OUTPUT_TAIL = 1500
DEFAULT_BUDGET = 2.0
# report columns: (row key, heading); every row puts "done" before them
FIGURES = (("turns", "turns"), ("tool_calls", "tool calls"), ("search", "search"), ("read", "read"),
           ("edit", "edit"), ("shell", "shell"), ("ctx", "ctx"), ("tokens", "tokens"),
           ("output_tokens", "output tokens"), ("seconds", "seconds"), ("cost_usd", "cost $"))
GROUPS = ("search", "read", "edit", "shell")  # tool-call kinds with their own column; the rest is "other"


@dataclass
class Task:
    id: str
    kind: str
    prompt: str
    check: str  # relative to the tasks file's folder
    absent: tuple[str, ...] = ()  # strings the answer contains; none may be in the subject's files or log


@dataclass
class Subject:
    dir: Path
    bundle: Path
    branch: str
    store: Path
    suite: str
    setup: str
    tools: str

    @property
    def tools_allowed(self) -> str:
        return f"{BENCH_TOOLS} {self.tools}".strip() if self.tools else BENCH_TOOLS


def rel(path: Path) -> str:
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


def load_subject(folder: Path) -> Subject:
    path = folder / "subject.toml"
    check(path.is_file(), f"no {path}")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    unknown, missing = set(raw) - SUBJECT_FIELDS - SUBJECT_OPTIONAL, SUBJECT_FIELDS - set(raw)
    check(not unknown, f"{path.name}: unknown fields {sorted(unknown)}")
    check(not missing, f"{path.name}: lacks {sorted(missing)}")
    for key, value in raw.items():
        check(isinstance(value, str), f"{path.name}: {key} must be a string")
    check(raw["setup"] in SETUPS, f"{path.name}: setup is {raw['setup']!r}, wanted one of {list(SETUPS)}")
    check(raw["suite"].strip(), f"{path.name}: suite is empty")
    return Subject(folder, (folder / raw["bundle"]).resolve(), raw["branch"], (folder / raw["store"]).resolve(), raw["suite"],
                   raw["setup"], raw.get("tools", ""))


def load_tasks(path: Path) -> list[Task]:
    tasks = []
    for raw in tomllib.loads(path.read_text(encoding="utf-8")).get("task", []):
        unknown, missing = set(raw) - FIELDS - OPTIONAL_FIELDS, FIELDS - set(raw)
        check(not unknown, f"{path.name}: task {raw.get('id')!r} has unknown fields {sorted(unknown)}")
        check(not missing, f"{path.name}: task {raw.get('id')!r} lacks {sorted(missing)}")
        absent = raw.get("absent", [])
        check(isinstance(absent, list) and all(isinstance(a, str) and a for a in absent),
              f"{path.name}: task {raw.get('id')!r}: absent must be a list of non-empty strings")
        tasks.append(Task(**{k: str(v) for k, v in raw.items() if k != "absent"}, absent=tuple(absent)))
    check(tasks, f"{path.name} holds no tasks")
    ids = [t.id for t in tasks]
    check(len(set(ids)) == len(ids), f"{path.name}: duplicate task ids")
    for t in tasks:
        check(t.id and "," not in t.id and "/" not in t.id, f"{path.name}: task id {t.id!r}: no commas or slashes")
        check(t.kind in KINDS, f"{path.name}: task {t.id!r} has kind {t.kind!r}, wanted one of {sorted(KINDS)}")
        check(t.prompt.strip(), f"{path.name}: task {t.id!r} has an empty prompt")
        source = (path.parent / t.check).resolve()
        check(source.is_relative_to(path.parent.resolve()) and source.is_file(),
              f"{path.name}: task {t.id!r}: no check file {t.check}")
        text = source.read_text(encoding="utf-8")
        try:
            compile(text, str(source), "exec")
        except SyntaxError as e:
            raise Fail(f"{path.name}: task {t.id!r}: {t.check} does not compile: {e}")
        check("unittest.main()" in text, f"{path.name}: task {t.id!r}: {t.check} is not a runnable unittest file")
    return tasks


def select(tasks: list[Task], names: str | None) -> list[Task]:
    if not names:
        return tasks
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    unknown = sorted(set(wanted) - {t.id for t in tasks})
    check(not unknown, f"unknown task(s): {', '.join(unknown)}; --list shows them")
    return [t for t in tasks if t.id in wanted]


def prompt(task: Task) -> str:
    return f"{task.prompt}\n\n{UNATTENDED}"


# --- one session ---------------------------------------------------------------------------------

def venv_python(repo: Path) -> Path | None:
    for name in ("bin/python", "Scripts/python.exe"):
        if (repo / ".venv" / name).exists():
            return repo / ".venv" / name
    return None


def clone_subject(acc: Acc, subject: Subject, repo: Path) -> None:
    """A clone of the subject's bundle at its branch, with the other branches as local branches and no remote."""
    acc.git(acc.tmp, "clone", "-q", "--branch", subject.branch, str(subject.bundle), str(repo))
    for ref in acc.git(repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/").split():
        branch = ref.removeprefix("origin/")
        if branch not in ("HEAD", "origin", subject.branch):
            acc.git(repo, "branch", "-q", branch, ref)
    acc.git(repo, "remote", "remove", "origin")
    acc.identify(repo)
    if subject.setup == "uv-venv":
        check(shutil.which("uv"), "setup uv-venv needs uv on PATH")
        # its own throwaway venv, never the repository's; kept out of the commits
        with (repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as f:
            f.write("/.venv/\n")
        # the runner's own interpreter, never whatever Python uv would find on PATH
        for cmd in (["uv", "venv", "-q", "--python", sys.executable, ".venv"],
                    ["uv", "pip", "install", "-q", "--python", str(Path(".venv", "bin", "python")), "-e", ".", "--group", "dev"]):
            done = acc.run(cmd, repo, timeout=600, env={"VIRTUAL_ENV": ""})
            check(done.returncode == 0, f"{' '.join(cmd[:3])} failed in the clone: {(done.stdout + done.stderr).strip()[-400:]}")


def git_bytes(acc: Acc, repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    done = subprocess.run(["git", *args], cwd=repo, input=stdin, capture_output=True, env=acc.env)
    check(done.returncode == 0, f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def strip_trailers(acc: Acc, repo: Path) -> dict[str, str]:
    """Rewrite the clone's history without its AI-Session lines and drop the old commits; returns
    {old SHA: new SHA} of the commits that changed."""
    new: dict[str, str] = {}
    for sha in acc.git(repo, "rev-list", "--all", "--reverse", "--topo-order").split():
        raw = git_bytes(acc, repo, "cat-file", "commit", sha)
        head, _, message = raw.partition(b"\n\n")
        lines = [b"parent " + new.get(line[7:].decode(), line[7:].decode()).encode()
                 if line.startswith(b"parent ") else line for line in head.split(b"\n")]
        kept = b"".join(line for line in message.splitlines(keepends=True) if not line.startswith(TRAILER))
        rebuilt = b"\n".join(lines) + b"\n\n" + kept
        if rebuilt != raw:
            new[sha] = git_bytes(acc, repo, "hash-object", "-t", "commit", "-w", "--stdin", stdin=rebuilt).decode().strip()
    for line in acc.git(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags").splitlines():
        sha, ref = line.split(" ", 1)
        if sha in new:
            acc.git(repo, "update-ref", ref, new[sha])
    acc.git(repo, "reflog", "expire", "--expire=now", "--all")
    acc.git(repo, "gc", "-q", "--prune=now")
    return new


def remove_wscontext(acc: Acc, repo: Path) -> dict[str, str]:
    """Make a fresh clone a repository without wscontext; returns the changed SHAs, old to new."""
    shas = strip_trailers(acc, repo)
    for name in acc.git(repo, "ls-files", "--", "*CLAUDE.md", "*CLAUDE.local.md").splitlines():
        path = repo / name
        text = path.read_bytes().decode("utf-8")
        if BLOCK_BEGIN in text:
            path.write_bytes(remove_block(text).encode("utf-8"))
    return shas


def leftovers(acc: Acc, repo: Path) -> list[str]:
    """What of wscontext a session in the clone could still reach; empty for the "off" arm."""
    found = []
    if acc.store(repo).exists():
        found.append("a store")
    if any("wscontext" in ref for ref in acc.git(repo, "for-each-ref", "--format=%(refname)").split()):
        found.append("a wscontext ref")
    hooks = Path(acc.git(repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
    if hooks.is_dir() and any(p.suffix != ".sample" for p in hooks.iterdir()):
        found.append("Git hooks")
    if acc.git(repo, "config", "--local", "--get-regexp", r"^wscontext\.", ok=False):
        found.append("wscontext Git config")
    if acc.git(repo, "log", "--all", f"--grep=^{TRAILER.decode()}", "--format=%h"):
        found.append("AI-Session trailers")
    if acc.git(repo, "grep", "-l", "-F", "-e", BLOCK_BEGIN, "--", "*CLAUDE.md", "*CLAUDE.local.md", ok=False):
        found.append("the CLAUDE.md block")
    return found


def prepare(acc: Acc, subject: Subject, repo: Path, arm: str) -> tuple[str, dict[str, str]]:
    """Clone and set up for the arm; returns the subject's head and the SHAs the arm changed."""
    clone_subject(acc, subject, repo)
    head = acc.git(repo, "rev-parse", "HEAD")
    shas: dict[str, str] = {}
    if arm == "on":
        store = acc.store(repo)
        for name in ("raw", "records"):
            shutil.copytree(subject.store / name, store / name, dirs_exist_ok=True)
        acc.ctx(repo, "init")
    else:
        shas = remove_wscontext(acc, repo)
    acc.git(repo, "add", "-A")
    acc.git(repo, "commit", "-q", "--allow-empty", "-m", "Prepare the repository")
    if arm == "on":
        acc.ctx(repo, "rebuild")  # the session pays for answers, not for the first build
    else:
        left = leftovers(acc, repo)
        check(not left, f"the off clone still has {', '.join(left)}")
    return head, shas


# --- what keeps a session away from the recorded sessions ----------------------------------------

def guarded(subject: Subject) -> list[Path]:
    """The folders outside a clone that hold the subject's recorded sessions or its answers."""
    recorded = {p.stem for p in (subject.store / "records" / "sessions").glob("*.json")}
    found = {subject.dir, subject.store, ROOT / "eval", ROOT / ".git"}
    found |= {t.path.parent for t in transcripts() if t.session_id in recorded}
    return sorted(found)


def has_wscontext_ctx(folder: str) -> bool:
    return any((path := Path(folder, name)).is_file() and b"wscontext" in path.read_bytes()
               for name in ("ctx", "ctx.cmd", "ctx.exe"))


def arm_acc(acc: Acc, arm: str, guard: list[Path]) -> Acc:
    """`acc` with the arm's claude flags and environment."""
    flags = list(isolation(PLUGIN_ID))
    settings = json.loads(flags[-1])
    settings["enabledPlugins"][PLUGIN_ID] = arm == "on"
    settings["permissions"] = {"deny": [f"Read(/{path.as_posix()}/**)" for path in guard]}
    flags[-1] = json.dumps(settings)
    env = acc.env
    if arm == "off":  # a runner started from Claude Code, or from the venv, has a `ctx` on PATH
        folders = env.get("PATH", "").split(os.pathsep)
        env = {**env, "PATH": os.pathsep.join(f for f in folders if not has_wscontext_ctx(f))}
    return dataclasses.replace(acc, extra=tuple(flags), env=env)


def arm_tools(subject: Subject, arm: str) -> str:
    return subject.tools_allowed if arm == "on" else subject.tools_allowed.replace(CTX_TOOL, "")


def reached(uses: list[ToolUse], guard: list[Path], sid: str) -> list[str]:
    """The guarded folders a tool call named, refused calls included. The transcripts folder as a
    whole counts too, except for the session's own files in it."""
    home, found = Path.home(), set()
    for use in uses:
        text = json.dumps(use.input, ensure_ascii=False)
        for path in [*guard, projects_dir()]:
            names = [str(path)] + ([f"~/{path.relative_to(home).as_posix()}"] if path.is_relative_to(home) else [])
            if any(n in text for n in names) and not (path == projects_dir() and sid in text):
                found.add(str(path))
    return sorted(found)


def run_check(acc: Acc, subject: Subject, repo: Path, source: Path, shas: dict[str, str] | None = None) -> dict:
    """Copy the check in and run it, then the repository's own tests; done when both pass.

    With the clone's own .venv both run on its interpreter, never the runner's: the clone's code wins."""
    text = source.read_bytes()
    for old, new in (shas or {}).items():
        text = text.replace(old.encode(), new.encode())
    (repo / CHECK_FILE).write_bytes(text)
    # bytecode compiled before an edit of the same size in the same second would still be used
    fresh = {"PYTHONPYCACHEPREFIX": tempfile.mkdtemp(prefix="pycache-", dir=acc.tmp)}
    out: dict = {}
    python = str(venv_python(repo) or sys.executable)
    suite = shlex.split(subject.suite)
    suite[0] = python if suite[0] == "python" else suite[0]
    for name, cmd in (("check", [python, CHECK_FILE]), ("suite", suite)):
        try:
            done = acc.run(cmd, repo, timeout=CHECK_TIMEOUT, env=fresh)
            out[name], text = done.returncode == 0, done.stdout + done.stderr
        except subprocess.TimeoutExpired:
            out[name], text = False, f"timed out after {CHECK_TIMEOUT}s"
        if not out[name]:
            out[f"{name}_output"] = text[-OUTPUT_TAIL:]
    out["done"] = out["check"] and out["suite"]
    return out


def claude_result(run: str | None) -> dict:
    """The model, agent turns, cost and duration from claude's stream-json output."""
    found: dict = {"model": None, "turns": None, "cost_usd": None, "wall_seconds": None, "result": None}
    if run is None:
        return found
    try:
        lines = Path(f"{run}.out").read_text().splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            found["model"] = event.get("model")
        elif event.get("type") == "result":
            ms = event.get("duration_ms")
            found.update(turns=event.get("num_turns"), cost_usd=event.get("total_cost_usd"),
                         wall_seconds=ms / 1000 if isinstance(ms, (int, float)) else None,
                         result=event.get("subtype"))
    return found


def read_transcript(path: Path) -> tuple[ParsedTranscript, list[ToolUse], list[ParsedTranscript]]:
    """A session's parsed transcript, its tool calls with those of its subagents, and the subagents' transcripts."""
    adapter = ClaudeCodeAdapter()
    main = adapter.parse(path)
    check(main.supported, f"the adapter does not support transcript version {main.format_version}")
    uses = adapter.tool_uses(path)
    refs, seen, agents = list(main.subagents), set(), []
    while refs:
        ref = refs.pop(0)
        if ref.agent_id in seen:
            continue
        seen.add(ref.agent_id)
        check(ref.path, f"no transcript of subagent {ref.agent_id}")
        uses += adapter.tool_uses(ref.path, sidechain=True)
        agents.append(adapter.parse(ref.path, sidechain=True))
        refs += agents[-1].subagents
    return main, uses, agents


def figures(main: ParsedTranscript, uses: list[ToolUse], agents: list[ParsedTranscript]) -> dict:
    """The per-session figures, by the rules of the store's session record: a tool call counts when
    it returned without an error, subagents' included; tokens and seconds are the main session's.
    `tokens_with_agents` adds the subagents' tokens; the report of this script does not show it."""
    kinds = dict.fromkeys(GROUPS + ("other",), 0)
    tool_kinds: dict[str, int] = {}
    ctx_calls: dict[str, int] = {}
    for use in uses:
        if use.failed or use.result is None:
            continue
        command = use.input.get("command") if isinstance(use.input.get("command"), str) else None
        kind = tool_kind(use.name, command)  # a Bash call that ran ctx is "ctx"
        tool_kinds[kind] = tool_kinds.get(kind, 0) + 1
        kinds[kind if kind in GROUPS else "other"] += 1
        for name, argv in ctx_invocations(command) if kind == "ctx" else ():
            key = ctx_call_key(name, argv)
            ctx_calls[key] = ctx_calls.get(key, 0) + 1
    tokens: dict[str, int] = {}
    for turn in main.turns:
        for key, n in (turn.tokens or {}).items():
            tokens[key] = tokens.get(key, 0) + n
    of_agents = [n for a in agents for turn in a.turns for n in (turn.tokens or {}).values()]
    times = [t for turn in main.turns if (t := duration(turn)) is not None]
    return {"prompts": len(main.turns), "tool_calls": sum(kinds.values()), **kinds, "tool_kinds": tool_kinds,
            "ctx": sum(ctx_calls.values()), "ctx_calls": ctx_calls,
            "tokens": sum(tokens.values()) if tokens else None,
            "tokens_with_agents": sum([*tokens.values(), *of_agents]) if tokens or of_agents else None,
            "output_tokens": tokens.get("output"), "token_kinds": tokens or None,
            "seconds": sum(times) if times else None}


def run_session(acc: Acc, subject: Subject, task: Task, arm: str, n: int, guard: list[Path]) -> dict:
    repo = acc.tmp / f"{task.id}-{arm}-{n}"
    acc = arm_acc(acc, arm, guard)
    head, shas = prepare(acc, subject, repo, arm)
    sid = str(uuid.uuid4())
    row: dict = {"task": task.id, "kind": task.kind, "arm": arm, "run": n, "session": sid,
                 "story_head": head, "error": None}
    run, failed = None, False
    try:
        sid, proc, run = acc.claude_start(repo, prompt(task), session=sid, tools=arm_tools(subject, arm))
        done = acc.claude_finish(sid, proc, run)
        row["session"] = sid = done.session_id
        failed = done.is_error
    except Fail as e:  # a timeout, or no result
        row["error"] = f"claude: {e}"
    row.update(claude_result(run))
    if failed:  # the spend cap ends a session this way too
        row["error"] = f"claude reported an error ({row['result']})"
    errors = [row["error"]]
    if arm == "off":
        errors.append("the plugin ran in the off arm" if acc.store(repo).exists() else None)
    else:
        errors.append(end_session(acc, repo, sid).removeprefix("; "))
        if not (acc.store(repo) / "records" / "sessions" / f"{sid}.json").exists():
            errors.append("the plugin captured no session")
    row.update(run_check(acc, subject, repo, subject.dir / task.check, shas))
    try:
        path = next(projects_dir().glob(f"*/{sid}.jsonl"), None)
        check(path, f"no transcript of session {sid} under {projects_dir()}")
        main, uses, agents = read_transcript(path)
        row.update(figures(main, uses, agents), reached=reached(uses, guard, sid))
    except Fail as e:
        errors.append(f"no session figures: {e}")
    row["error"] = "; ".join(filter(None, errors)) or None
    return row


# --- the report ----------------------------------------------------------------------------------

def mean(values: list) -> float | None:
    found = [v for v in values if v is not None]
    return sum(found) / len(found) if found else None


def aggregate(rows: list[dict]) -> dict:
    """One task and arm over its runs: runs, runs done, and the mean of each figure."""
    return {"runs": len(rows), "done": sum(bool(r.get("done")) for r in rows),
            **{key: mean([r.get(key) for r in rows]) for key, _ in FIGURES}}


def total(per_task: list[dict]) -> dict:
    """Over tasks: runs done of runs, and each figure summed over the tasks' means."""
    return {"runs": sum(a["runs"] for a in per_task), "done": sum(a["done"] for a in per_task),
            **{key: (sum(v for a in per_task if (v := a[key]) is not None)
                     if any(a[key] is not None for a in per_task) else None) for key, _ in FIGURES}}


def summarize(rows: list[dict]) -> dict:
    tasks = list(dict.fromkeys(r["task"] for r in rows))
    by = {t: {arm: aggregate([r for r in rows if r["task"] == t and r["arm"] == arm]) for arm in ARMS}
          for t in tasks}
    both = [t for t in tasks if all(by[t][arm]["runs"] and by[t][arm]["done"] == by[t][arm]["runs"] for arm in ARMS)]
    return {"tasks": by,
            "total": {arm: total([by[t][arm] for t in tasks if by[t][arm]["runs"]]) for arm in ARMS},
            "done_in_both": {"tasks": both, **{arm: total([by[t][arm] for t in both]) for arm in ARMS}}}


def cell(key: str, value) -> str:
    if value is None:
        return "-"
    if key == "cost_usd":
        return f"{value:.2f}"
    if key == "seconds":
        return f"{value:.0f}"
    return f"{value:,.0f}" if float(value).is_integer() or value >= 100 else f"{value:.1f}"


def markdown(doc: dict) -> str:
    meta, summary = doc["meta"], doc["summary"]
    heads = " | ".join(h for _, h in FIGURES)
    line = "|" + " --- |" * (len(FIGURES) + 2)

    def row(label: str, a: dict) -> str:
        return f"| {label} | {a['done']}/{a['runs']} | " + " | ".join(cell(k, a[k]) for k, _ in FIGURES) + " |"

    out = [f"# wscontext on/off benchmark, {meta['date'][:10]}, plugin {meta['plugin_version']}", "",
           f"Model {meta['model'] or 'Claude Code default'}; {meta['runs']} run(s) per task and arm; "
           f"{len(meta['tasks'])} tasks; spend cap ${meta['max_budget_usd']:.2f} per session; "
           f"story {meta['story']} at {(meta['story_head'] or '?')[:7]}"
           + ("; **interrupted, partial**" if not meta["complete"] else "") + ".", "",
           "Done means the task's check and the repository's own tests passed after the session. "
           "Every figure is a mean over the runs of a task; totals add the tasks up.", "",
           "## Totals", "", f"| arm | done | {heads} |", line]
    out += [row(arm, summary["total"][arm]) for arm in ARMS]
    both = summary["done_in_both"]
    out += ["", f"Tasks done in every run of both arms ({len(both['tasks'])}: "
                f"{', '.join(both['tasks']) or 'none'}):", "", f"| arm | done | {heads} |", line]
    out += [row(arm, both[arm]) for arm in ARMS]
    out += ["", "## Per task", "", f"| task | arm | done | {heads} |", "|" + " --- |" * (len(FIGURES) + 3)]
    for task, arms in summary["tasks"].items():
        out += [row(f"{task} | {arm}", arms[arm]) for arm in ARMS if arms[arm]["runs"]]
    outside = [r for r in doc["runs"] if r.get("reached")]
    if outside:
        out += ["", "## Sessions that named a place outside the clone that holds recorded sessions", ""]
        out += [f"- {r['task']}, {r['arm']}, run {r['run']} (session {r['session']}): {', '.join(r['reached'])}"
                for r in outside]
    missed = [r for r in doc["runs"] if not r.get("done") or r.get("error")]
    if missed:
        out += ["", "## Sessions not done or with an error", ""]
        for r in missed:
            why = [x for x in (r.get("error"), None if r.get("check") else "check failed",
                               None if r.get("suite") else "repository tests failed") if x]
            out.append(f"- {r['task']}, {r['arm']}, run {r['run']} (session {r['session']}): {'; '.join(why)}")
    out += ["", "\"off\" is the repository without wscontext: the plugin disabled, no CLAUDE.md block, store, "
                "history ref, Git hooks or AI-Session trailers. Reports made before 0.8.0 used another \"off\", "
                "with the plugin and the store present and only search switched off; they do not compare with "
                "this one.",
            "", "Tool calls, ctx, tokens and seconds are read from Claude Code's transcript in both arms. A tool "
                "call that failed or was refused is not counted. Tool and ctx calls include subagents'; tokens "
                "and seconds are the main session's.",
            "", "Turns are the agent's turns as claude reports them. Search is Grep, Glob, WebSearch and "
                "ToolSearch; read is Read, LS and WebFetch; shell is a Bash call that ran no ctx; tool calls "
                "include the Bash calls that ran ctx; ctx counts ctx invocations. Tokens add input, output, cache read and cache "
                "creation. Seconds are the session's turn time.", ""]
    return "\n".join(out)


def report(rows: list[dict], meta: dict) -> dict:
    return {"version": 2, "meta": meta, "summary": summarize(rows), "runs": rows}


def write_report(doc: dict, out: Path) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{doc['meta']['date'][:10]}-{doc['meta']['plugin_version']}"
    name, n = stem, 1
    while (out / f"{name}.json").exists() or (out / f"{name}.md").exists():
        n += 1
        name = f"{stem}-{n}"
    paths = out / f"{name}.json", out / f"{name}.md"
    paths[0].write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    paths[1].write_text(markdown(doc), encoding="utf-8")
    return paths


# --- offline modes -------------------------------------------------------------------------------

def present(acc: Acc, repo: Path, text: str) -> list[str]:
    """Where `text` appears in the clone: its tracked files, its commit messages."""
    where = []
    if acc.run(["git", "grep", "-q", "-F", "-e", text], repo).returncode == 0:
        where.append("tracked files")
    if acc.git(repo, "log", "--all", "-F", f"--grep={text}", "--format=%h"):
        where.append("commit messages")
    return where


def verify_checks(acc: Acc, subject: Subject, tasks: list[Task]) -> list[str]:
    """Each check fails on the untouched subject and passes with its solution, and no `absent` string
    of a task is in the clone's files or log; returns the problems."""
    problems = []
    for t in tasks:
        patch = subject.dir / "solutions" / f"{t.id}.patch"
        repo = acc.tmp / t.id
        clone_subject(acc, subject, repo)
        leaks = [f"the answer string {a!r} is in the {w}" for a in t.absent for w in present(acc, repo, a)]
        before = run_check(acc, subject, repo, subject.dir / t.check)
        if patch.is_file():
            acc.git(repo, "apply", str(patch))
            after = run_check(acc, subject, repo, subject.dir / t.check)
        else:
            after = {"done": False, "check": False, "suite": False, "check_output": f"no {patch.name}"}
        found = [x for x in (None if before["suite"] else "the untouched subject's tests fail",
                             "the check passes on the untouched subject" if before["check"] else None,
                             None if after["check"] else "the check fails with the solution",
                             None if after["suite"] else "the subject's tests fail with the solution") if x] + leaks
        problems += [f"{t.id}: {p}" for p in found]
        print(f"{'ok  ' if not found else 'FAIL'} {t.id:22} untouched: check {'passes' if before['check'] else 'fails'}"
              f"; with solution: check {'passes' if after['check'] else 'fails'}, tests "
              f"{'pass' if after['suite'] else 'fail'}" + (f"  ({'; '.join(found)})" if found else ""), flush=True)
        for key in ("check_output", "suite_output"):
            if found and after.get(key):
                print("    " + after[key].strip().replace("\n", "\n    "))
    return problems


def verify_off(acc: Acc, subject: Subject, task: Task) -> list[str]:
    """Build the "off" clone as a run would; nothing of wscontext is left and the tests pass."""
    repo = acc.tmp / "off-side"
    _, shas = prepare(acc, subject, repo, "off")
    found = [] if run_check(acc, subject, repo, subject.dir / task.check, shas)["suite"] else [
        "the subject's tests fail"]
    print(f"{'ok  ' if not found else 'FAIL'} off side: no store, wscontext ref, Git hooks, CLAUDE.md block or "
          f"AI-Session trailer; {len(shas)} commits rewritten; tests {'fail' if found else 'pass'}", flush=True)
    return [f"off side: {p}" for p in found]


def print_plan(subject: Subject, tasks: list[Task], runs: int, budget: float, model: str | None, env: dict,
               out: Path) -> None:
    sessions = len(tasks) * len(ARMS) * runs
    print(f"{len(tasks)} task(s) x {len(ARMS)} arms ({' then '.join(ARMS)}) x {runs} run(s) = "
          f"{sessions} claude -p session(s)")
    print(f"spend cap ${budget:.2f} per session, ${budget * sessions:.2f} at most in total "
          "(an upper bound, not an estimate)")
    sessions = len(list((subject.store / "records" / "sessions").glob("*.json")))
    print(f"subject: {rel(subject.dir)}\n  bundle: {rel(subject.bundle)} at {subject.branch}\n"
          f"  store: {sessions} recorded sessions from {rel(subject.store)}\n"
          f"  suite: {subject.suite}\n"
          f"  setup: {subject.setup}\n  extra tools: {subject.tools or 'none'}\n\ntasks:")
    for t in tasks:
        print(f"  {t.id:22} {t.kind:8} {t.check}")
    print("\nper task, arm and run, in a fresh clone under one temporary directory:\n"
          f"  1. clone the bundle at {subject.branch}, its branches as local branches, no remote"
          + (", then .venv with uv" if subject.setup == "uv-venv" else "") + "\n"
          "  2. on: copy the store's raw/ and records/ into the clone's store, ctx init\n"
          "     off: take the AI-Session trailers out of the history and the block out of CLAUDE.md\n"
          "  3. commit; on: ctx rebuild (search index and code graph)\n"
          "  4. claude -p with the task's prompt\n"
          f"  5. copy the check in as {CHECK_FILE}; run it and the suite ({subject.suite})\n"
          "  6. read the figures from Claude Code's transcript of the session\n"
          f"report: {rel(out)}/<date>-<plugin version>.json and .md")
    guard = guarded(subject)
    for arm in ARMS:
        acc = arm_acc(Acc(Path("<tmp>"), None, model, budget, env), arm, guard)
        print(f"\nclaude command of the {arm} arm, run in the clone, prompt on stdin:\n  "
              + shlex.join(acc.claude_cmd("<session-id>", False, arm_tools(subject, arm))))
    print(f"\nadded to every prompt:\n  {UNATTENDED}")


# --- main ----------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=1, help="runs per task and arm (default 1)")
    parser.add_argument("--tasks", metavar="A,B", help="run only these tasks")
    parser.add_argument("--dry-run", action="store_true", help="validate the tasks and print the plan; no claude call")
    parser.add_argument("--verify-checks", action="store_true",
                        help="run each check on the untouched story and with its solution; no claude call")
    parser.add_argument("--list", action="store_true", help="list the tasks and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    parser.add_argument("--subject", type=Path, default=BENCH,
                        help="folder with subject.toml, tasks.toml, checks/, solutions/ (default: eval/bench)")
    parser.add_argument("--out", type=Path, help="where the report goes (default: <subject>/runs)")
    parser.add_argument("--model", help="model for the sessions (default: Claude Code's default)")
    parser.add_argument("--max-budget-usd", type=float, default=DEFAULT_BUDGET,
                        help=f"API spend cap per claude -p session (default {DEFAULT_BUDGET})")
    parser.add_argument("--plugin-root", help="plugin root to run ctx from (default: detected)")
    parser.add_argument("--plugin-data", help="plugin data directory (default: ~/.claude/plugins/data/wscontext-wscontext)")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs wants at least 1")
    out = args.out or args.subject.resolve() / "runs"
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    try:
        subject = load_subject(args.subject.resolve())
        tasks = select(load_tasks(subject.dir / "tasks.toml"), args.tasks)
        check(subject.bundle.is_file() and (subject.store / "records").is_dir(),
              f"no bundle {subject.bundle} or store {subject.store}/records")
    except Fail as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    if args.list:
        for t in tasks:
            print(f"{t.id:22} {t.kind:8} {t.prompt}")
        return 0
    if args.dry_run:
        print_plan(subject, tasks, args.runs, args.max_budget_usd, args.model, env, out)
        print("\nnothing run")
        return 0

    tmp = Path(tempfile.mkdtemp(prefix="wscontext-bench-")).resolve()
    try:
        if args.verify_checks:
            acc = Acc(tmp, None, None, 0, env)
            problems = verify_checks(acc, subject, tasks)
            behave = len(tasks) - len({p.split(':')[0] for p in problems})
            problems += verify_off(acc, subject, tasks[0])
            print(f"\n{behave} of {len(tasks)} checks behave; "
                  f"problems: {'; '.join(problems) or 'none'}")
            return 1 if problems else 0
        for tool in ("git", "uv", "claude"):
            if shutil.which(tool) is None:
                sys.exit(f"{tool} is not on PATH")
        plugin = locate_plugin(args.plugin_root, args.plugin_data)
        print(f"plugin root: {plugin.root}\nplugin version: {plugin.version}\nplugin data: {plugin.data}")
        print(f"working directory: {tmp}\n")
        acc = Acc(tmp, plugin, args.model, args.max_budget_usd, env)
        guard = guarded(subject)
        rows: list[dict] = []
        complete, code = False, 0
        total_sessions = len(tasks) * len(ARMS) * args.runs
        try:
            for n in range(1, args.runs + 1):
                for t in tasks:
                    for arm in ARMS:
                        started = time.monotonic()
                        r = run_session(acc, subject, t, arm, n, guard)
                        rows.append(r)
                        print(f"{len(rows):3}/{total_sessions} {t.id:22} {arm:3} run {n}: "
                              f"{'done    ' if r['done'] else 'not done'} turns {cell('turns', r.get('turns'))}, "
                              f"tools {cell('tool_calls', r.get('tool_calls'))}, ctx {cell('ctx', r.get('ctx'))}, "
                              f"${cell('cost_usd', r.get('cost_usd'))} ({time.monotonic() - started:.0f}s)"
                              + (f"  {r['error']}" if r.get("error") else ""), flush=True)
                        if not args.keep:
                            time.sleep(1)  # let detached workers finish writing
                            shutil.rmtree(tmp / f"{t.id}-{arm}-{n}", ignore_errors=True)
            complete = True
        except (Fail, KeyboardInterrupt) as e:
            print(f"\nstopped: {e or 'interrupted'}", file=sys.stderr)
            code = 130 if isinstance(e, KeyboardInterrupt) else 1
        acc.plugin.reconcile()
        if rows:
            meta = {"date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "plugin_version": acc.plugin.version, "plugin_root": str(acc.plugin.root),
                    "model": next((r["model"] for r in rows if r.get("model")), args.model),
                    "runs": args.runs, "tasks": [t.id for t in tasks], "arms": list(ARMS),
                    "max_budget_usd": args.max_budget_usd, "story": rel(subject.bundle),
                    "story_head": rows[0]["story_head"], "complete": complete}
            doc = report(rows, meta)
            paths = write_report(doc, out)
            both = doc["summary"]["total"]
            print("\n" + "\n".join(f"{arm}: {both[arm]['done']}/{both[arm]['runs']} done, "
                                   f"${cell('cost_usd', both[arm]['cost_usd'])}" for arm in ARMS))
            print(f"report: {paths[0]}\n        {paths[1]}")
        return code
    except Fail as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    finally:
        if args.keep:
            print(f"\nkept {tmp}")
        else:
            time.sleep(1)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
