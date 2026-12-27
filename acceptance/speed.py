"""Stage-5 speed run: hooks, commits, the first graph build and the `ctx` commands in a large
repository (docs/hist/wscontext-phase-5.md §8).

    .venv/bin/python acceptance/speed.py (--repo PATH | --clone URL) [--work DIR] [--corpus DIR]
                                         [--runs N] [--commits N]

Not part of the offline suite (pytest never collects `acceptance/`). No Claude Code session, no API
usage, no push. The only network use is `--clone URL`, once, and what `uv` needs to build the
plugin environment when its cache does not hold the packages.

Everything is written under `--work` (default `~/.cache/wscontext-speed`): a clone of the given
repository with its remote removed, the first graph build, the `--clone` download, and a plugin
data folder. `--repo` is only read, and its Git directory is compared before and after. Every
process runs with its own HOME, Claude Code folder and Git configuration under `--work`.

Hooks run the command lines of `hooks/hooks.json`, commits run the Git hooks `ctx init` installed,
and commands run `bin/ctx`: separate processes through the launcher, against the code of this
checkout. A detached worker a timed call starts is waited for, outside the timer, before the next
call, so nothing of wscontext runs beside a measurement. Since 0.9.0 `ctx init` and a commit start
the graph worker: it is waited for too.

The plan hint (docs/hist/wscontext-phase-7.md §12) has a line of its own: the waiting `PostToolUse` hook
on a new plan each run, under the hooks' time budget on every run. A run without a hint fails, so
that the line never times a hook that had nothing to do. To compare the other lines with 0.8.0, run
the `speed.py` of the `v0.8.0` tree on the same source, with a `--work` of its own.

The notice after a commit (docs/hist/wscontext-phase-9.md § 11) has two lines: commits that remove a
function a document names, with `graph.commit_notice` on and off, in turn. Every commit must give the
notice when it is on, and none when it is off. The run fails when the notice adds over 0.1 seconds.
"""

import argparse
import hashlib
import json
import math
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from wscontext.adapters.claude_code import ClaudeCodeAdapter, prompt_without_wrappers  # noqa: E402
from wscontext.config import Config  # noqa: E402
from wscontext.index import embed  # noqa: E402
from wscontext.graph import rank  # noqa: E402
from wscontext.index.db import db_path  # noqa: E402
from wscontext.store.paths import StorePaths  # noqa: E402
from wscontext.store.records import (CheckpointRecord, read_session, write_checkpoint,  # noqa: E402
                                     write_session)

CORPUS = ROOT / "eval" / "stage2" / "corpus"
HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PreCompact", "Stop", "SessionEnd")
GIT_HOOKS = ("prepare-commit-msg", "commit-msg", "post-commit")
RUNS = 50
COMMITS = 20
COLD_RUNS = 3
WARM_RUNS = 5
LINKED = 5  # sessions linked to commits of the clone
PLANNED = 5  # files the measured plan names, at most
NOTICE_ADDS_MS = 100  # the most the notice may add to a commit, at the median
WORKER_WAIT = 600
COMMENT = {".py": "#"}  # every other language of the graph takes `//`
GRAPH_FLAGS = {"graph-incomplete", "graph-busy"}


class Fail(Exception):
    """The run cannot go on; a measurement over budget is collected instead."""


@dataclass
class Figure:
    name: str
    walls: list[float] = field(default_factory=list)  # ms of the whole process
    inner: list[float] = field(default_factory=list)  # ms the hook or command logged itself
    note: str = ""


@dataclass
class Target:
    """A function of the clone with a linked session: what `why` and `map` ask about."""
    path: str
    name: str
    line: int  # where the newest inserted comment sits
    session_id: str
    prompt: str


@dataclass
class Work:
    root: Path  # --work
    repo: Path  # the folder of this source
    clone: Path
    home: Path
    data: Path  # the plugin data folder
    env: dict[str, str]
    sh: str

    @property
    def store(self) -> Path:
        return self.clone / ".git" / "wscontext"


# --- pure logic ----------------------------------------------------------------------------------

def percentile(values: list[float], share: float) -> float:
    """Nearest rank: the smallest value with at least `share` of the values at or below it."""
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)) - 1, 0)]


def figure_line(f: Figure) -> str:
    line = (f"  {f.name:<34} n={len(f.walls):<3} median {statistics.median(f.walls):>7.0f} ms"
            f"   p95 {percentile(f.walls, 0.95):>7.0f} ms")
    if f.inner:
        line += (f"   | logged inside: median {statistics.median(f.inner):>5.0f}"
                 f" max {max(f.inner):>5.0f} ms")
    return line + (f"   {f.note}" if f.note else "")


def hook_failures(name: str, entries: list[dict], wanted: int, budget_ms: int) -> list[str]:
    """What is wrong with the log lines of `wanted` calls of one hook. A hook exits 0 whatever
    happens, so only its log line says that it timed out or did nothing."""
    out = []
    if len(entries) != wanted:
        out.append(f"{name}: {len(entries)} log lines for {wanted} calls")
    over = [e for e in entries if e.get("ms", 0) >= budget_ms
            or str(e.get("error", "")).startswith("timeout")]
    if over:
        out.append(f"{name}: {len(over)} of {wanted} calls passed the {budget_ms} ms time budget "
                   f"(longest {max(e.get('ms', 0) for e in over)} ms)")
    broken = [e for e in entries if not e.get("ok") and e not in over]
    if broken:
        out.append(f"{name}: {len(broken)} calls logged an error: {broken[0].get('error')}")
    return out


def silent_graph_overrun(name: str, call: dict, budget_ms: int) -> str | None:
    """A graph command that took longer than its graph budget without saying that its
    answer may be incomplete."""
    if call.get("ms", 0) > budget_ms and not GRAPH_FLAGS & set(call.get("flags", [])):
        return (f"{name}: took {call['ms']} ms, over its {budget_ms} ms graph budget, "
                "and did not say so")
    return None


def answered(command: str, output: str, results: int, session_id: str) -> bool:
    """Whether a command gave the answer it was asked for, not an empty one."""
    if not results:
        return False
    if command == "why":
        return f"session {session_id}" in output and "record not available" not in output
    if command == "find":
        return "[session " in output
    return ("[file " in output or "[test " in output) and f"[session {session_id}]" in output


def folder_name(source: str) -> str:
    base = source.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".git") or "repo"
    return f"{base}-{hashlib.sha256(source.encode()).hexdigest()[:8]}"


def snapshot(directory: Path) -> dict[str, tuple[int, int]]:
    """Size and mtime of every file under `directory`."""
    found = {}
    for folder, _, names in os.walk(directory):
        for name in names:
            path = Path(folder) / name
            st = path.lstat()
            found[path.relative_to(directory).as_posix()] = (st.st_size, st.st_mtime_ns)
    return found


def read_log(path: Path) -> list[dict]:
    """A store JSONL log with its rotated generation, oldest first."""
    entries = []
    for part in (path.with_name(path.name + ".1"), path):
        if part.is_file():
            for line in part.read_text(encoding="utf-8").splitlines():
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    pass  # a line still being written
    return entries


def pick_targets(graph: Path, limit: int) -> list[tuple[str, str, int]]:
    """(path, name, first line) of functions whose name is defined once and called from another
    file, the most called first, one per file."""
    with closing(sqlite3.connect(graph)) as conn:
        rows = conn.execute(
            "SELECT s.path, s.name, s.start_line FROM symbols s "
            "JOIN (SELECT name FROM symbols GROUP BY name HAVING count(*) = 1) u ON u.name = s.name "
            "JOIN calls c ON c.name = s.name AND c.path != s.path "
            "WHERE s.kind = 'function' AND s.parent_id IS NULL AND s.test = 0 "
            "AND length(s.name) > 5 GROUP BY s.id "
            "ORDER BY count(DISTINCT c.path) DESC, s.path").fetchall()
    found: dict[str, tuple[str, str, int]] = {}
    for path, name, line in rows:
        found.setdefault(path, (path, name, line))
    # past the most called names: those are answered with hundreds of callers
    ordered = list(found.values())
    skip = min(20, max(len(ordered) - limit, 0))
    return ordered[skip:skip + limit]


def pick_planned(graph: Path, root: Path, limit: int) -> list[str]:
    """Files for a plan that gets a hint: each has a strong partner that the plan does not name, by
    the bar of the ranking; those with the most partners first, the most work for the hint."""
    with closing(sqlite3.connect(graph)) as conn:
        rows = conn.execute(
            "SELECT c.path, p.b, p.count, c.commits FROM cochange p JOIN cochange_commits c ON c.path = p.a "
            "UNION ALL "
            "SELECT c.path, p.a, p.count, c.commits FROM cochange p JOIN cochange_commits c ON c.path = p.b").fetchall()
    partners: dict[str, set[str]] = {}
    for path, other, count, commits in rows:
        if count < rank.STRONG_COUNT or count / (commits + rank.SMOOTHING) < rank.STRONG_SHARE:
            continue
        if all(not rank.is_document(p) and (root / p).is_file() for p in (path, other)):
            partners.setdefault(path, set()).add(other)
    picked: list[str] = []
    wanted: set[str] = set()  # the partners the plan must leave out
    for path in sorted(partners, key=lambda p: (-len(partners[p]), p)):
        free = partners[path] - set(picked)
        if len(picked) < limit and path not in wanted and free:
            picked.append(path)
            wanted.add(min(free))
    return picked


# --- processes -----------------------------------------------------------------------------------

def find_sh() -> str:
    """`sh`: on Windows the one of Git, which Claude Code and Git use to start hooks."""
    if os.name != "nt":
        return shutil.which("sh") or "/bin/sh"
    exec_path = subprocess.run(["git", "--exec-path"], check=True, capture_output=True,
                               text=True).stdout.strip()
    return str(Path(exec_path).parents[2] / "bin" / "sh.exe")


def run_process(work: Work, cmd: list[str], cwd: Path, stdin: str = "",
                ok: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(cmd, cwd=cwd, input=stdin.encode("utf-8"), capture_output=True,
                          env=work.env, timeout=3600)
    done.stdout = done.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
    done.stderr = done.stderr.decode("utf-8", "replace").replace("\r\n", "\n")
    if ok and done.returncode != 0:
        raise Fail(f"{' '.join(cmd)} exited {done.returncode}: "
                   f"{(done.stdout + done.stderr).strip()[-600:]}")
    return done


def timed(work: Work, cmd: list[str], cwd: Path, stdin: str = "") -> tuple[float, str]:
    started = time.perf_counter()
    done = run_process(work, cmd, cwd, stdin)
    return (time.perf_counter() - started) * 1000, done.stdout


def git(work: Work, cwd: Path, *args: str) -> str:
    return run_process(work, ["git", *args], cwd).stdout.strip()


def ctx_cmd(work: Work, *args: str) -> list[str]:
    return [work.sh, (ROOT / "bin" / "ctx").as_posix(), "--plugin-root", ROOT.as_posix(),
            "--plugin-data", work.data.as_posix(), *args]


def hooks_log(work: Work) -> list[dict]:
    return read_log(work.store / "logs" / "hooks.jsonl")


def count_events(work: Work, event: str) -> int:
    return sum(e.get("event") == event for e in hooks_log(work))


def wait_worker(work: Work, event: str, before: int) -> None:
    """Wait for the log line a detached worker writes as its last step."""
    end = time.monotonic() + WORKER_WAIT
    while count_events(work, event) <= before:
        if time.monotonic() > end:
            raise Fail(f"no {event} line in {work.store / 'logs' / 'hooks.jsonl'} after "
                       f"{WORKER_WAIT} s: the worker did not finish")
        time.sleep(0.02)
    failed = [e for e in hooks_log(work) if e.get("event") == event and not e.get("ok")]
    if failed:
        raise Fail(f"{event} failed: {failed[-1].get('error')}")


def settle_graph(work: Work) -> None:
    """Wait until the graph worker that `ctx init`, a commit or a hook started is done. Without
    this it runs beside the next measurement, and its log line is taken for a later run."""
    claim = work.store / "index" / "graph.worker"
    if not claim.exists():
        return
    end = time.monotonic() + WORKER_WAIT
    while claim.exists():
        if time.monotonic() > end:
            raise Fail(f"{claim} is still there after {WORKER_WAIT} s: the graph worker did not finish")
        time.sleep(0.02)
    time.sleep(0.2)  # the worker writes its log line after it gives up the claim
    failed = [e for e in hooks_log(work) if e.get("event") == "worker:graph" and not e.get("ok")]
    if failed:
        raise Fail(f"worker:graph failed: {failed[-1].get('error')}")


def ctx_call(work: Work, *args: str) -> tuple[float, str, dict]:
    """One `ctx` command: wall ms, output and its line in the call log. Waits for the graph worker
    it started, if any."""
    settle_graph(work)
    graph_workers = count_events(work, "worker:graph")
    ms, out = timed(work, ctx_cmd(work, *args), work.clone)
    call = read_log(work.store / "logs" / "ctx-calls.jsonl")[-1]
    if "graph-incomplete" in call.get("flags", []):
        wait_worker(work, "worker:graph", graph_workers)
    return ms, out, call


def hook_command(event: str, entry: int = 0) -> str:
    """The first command of one entry of `event` in `hooks.json`."""
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    return hooks[event][entry]["hooks"][0]["command"]


def hook_call(work: Work, event: str, payload: dict, entry: int = 0) -> tuple[float, str]:
    """One Claude Code hook as `hooks.json` has it, run by `sh`. Waits for its worker."""
    command = hook_command(event, entry)
    worker = {"Stop": "worker:copy", "SessionEnd": "worker:final"}.get(event)
    before = count_events(work, worker) if worker else 0
    body = {"cwd": str(work.clone), "hook_event_name": event, **payload}
    ms, out = timed(work, [work.sh, "-c", command], work.clone, json.dumps(body))
    if worker:
        wait_worker(work, worker, before)
    return ms, out


# --- the work folder -----------------------------------------------------------------------------

def make_env(home: Path, data: Path) -> dict[str, str]:
    """The environment of every process: its own home, Claude Code folder and Git configuration.
    `uv` keeps its real cache and Python installs, so the environment build downloads nothing
    it already has."""
    kept = {}
    for name, args in (("UV_CACHE_DIR", ["cache", "dir"]), ("UV_PYTHON_INSTALL_DIR", ["python", "dir"])):
        done = subprocess.run(["uv", *args], capture_output=True, text=True, check=True)
        kept[name] = done.stdout.strip()
    config = home / "gitconfig"
    home.mkdir(parents=True, exist_ok=True)
    config.write_text("[user]\n\tname = Speed\n\temail = speed@example.invalid\n"
                      "[commit]\n\tgpgsign = false\n[core]\n\tlongpaths = true\n"
                      "[gc]\n\tauto = 0\n[maintenance]\n\tauto = false\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CLAUDE"))}
    return {**env, **kept, "HOME": str(home), "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"), "CLAUDE_CONFIG_DIR": str(home / ".claude"),
            "CLAUDE_PLUGIN_ROOT": ROOT.as_posix(), "CLAUDE_PLUGIN_DATA": data.as_posix(), "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "HF_HUB_OFFLINE": "1"}


def copy_model(home: Path) -> bool:
    """Copy the embedding model this machine already has into the run's home. Never downloads."""
    spec = embed.spec_for(Config().search.model)
    folder = embed.snapshot(spec) if spec else None
    if folder is None or not embed.runtime_installed():
        return False
    target = home / ".cache" / "huggingface" / "hub" / folder.parents[1].name / "snapshots" / folder.name
    if not target.is_dir():
        shutil.copytree(folder, target)
    trees = folder.parents[1] / "trees"  # the file list `ctx meaning add` reads when it may not ask the network
    if trees.is_dir():
        shutil.copytree(trees, target.parents[1] / "trees", dirs_exist_ok=True)
    return True


def source_repo(work: Work, repo: str | None, url: str | None) -> Path:
    if repo:
        return Path(repo).resolve()
    source = work.repo / "source"
    if source.is_dir():
        print(f"Using the KEPT download of {url}: {source}")
        return source
    partial = work.repo / "source.partial"
    remove_tree(partial)
    print(f"Downloading {url} (once) ...", flush=True)
    subprocess.run(["git", "clone", url, str(partial)], env=work.env, check=True)
    partial.rename(source)
    return source


def prepare_clone(work: Work, source: Path) -> dict:
    """The kept clone and first graph build, made when they are missing. Returns the facts of
    the build."""
    facts_path, kept_graph = work.repo / "first-build.json", work.repo / "first-graph.db"
    if facts_path.is_file() and kept_graph.is_file() and (work.clone / ".git").is_dir():
        facts = json.loads(facts_path.read_text(encoding="utf-8"))
        print(f"REUSING the kept clone and first graph build of {facts['built_at']} "
              f"(wscontext {facts['wscontext']}): {work.clone}\n"
              f"  the first graph build took {facts['seconds']:.1f} s then; it is not repeated now")
        head = git(work, source, "rev-parse", "HEAD")
        if head != facts["base"]:
            print(f"  the source is now at {head[:12]}, the kept clone stays at {facts['base'][:12]}; "
                  f"delete {work.repo} to start over")
        return facts
    remove_tree(work.clone)  # left by a run that stopped before the build finished
    print(f"Cloning {source} into {work.clone} ...", flush=True)
    git(work, work.repo, "clone", "--quiet", str(source), str(work.clone))
    git(work, work.clone, "remote", "remove", "origin")
    base = git(work, work.clone, "rev-parse", "HEAD")
    print("Building the code graph for the first time ...", flush=True)
    ms, out = timed(work, ctx_cmd(work, "rebuild", "--graph"), work.clone)
    print("  " + out.strip())
    graph = work.store / "index" / "graph.db"
    with closing(sqlite3.connect(graph)) as conn, closing(sqlite3.connect(kept_graph)) as copy:
        conn.backup(copy)
    facts = {"base": base, "seconds": ms / 1000,
             "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
             "wscontext": git(work, ROOT, "rev-parse", "--short", "HEAD")}
    facts_path.write_text(json.dumps(facts, indent=2), encoding="utf-8")
    print(f"  the first graph build took {facts['seconds']:.1f} s")
    return facts


def remove_tree(path: Path) -> None:
    def writable(function, name, _):  # Git's object files are read-only, which stops Windows
        os.chmod(name, 0o700)
        function(name)

    if path.exists():
        shutil.rmtree(path, onexc=writable)


def reset_clone(work: Work, base: str) -> None:
    """The clone as it was after the first graph build, then set up with `ctx init`."""
    no_hooks = ["-c", f"core.hooksPath={work.home / 'no-hooks'}"]
    git(work, work.clone, *no_hooks, "reset", "--quiet", "--hard", base)
    git(work, work.clone, "clean", "-qfdx")
    git(work, work.clone, "update-ref", "-d", "refs/wscontext/history")
    remove_tree(work.store)
    (work.store / "index").mkdir(parents=True)
    shutil.copy(work.repo / "first-graph.db", work.store / "index" / "graph.db")
    run_process(work, ctx_cmd(work, "init"), work.clone)
    settle_graph(work)
    git(work, work.clone, "add", "-f", ".wscontext/config.toml", "CLAUDE.md")
    git(work, work.clone, *no_hooks, "commit", "--quiet", "-m", "speed: wscontext setup")


# --- sessions linked to the clone ----------------------------------------------------------------

def corpus_sessions(corpus: Path) -> list[tuple[str, str, Path]]:
    """(session ID, first prompt, transcript) of each corpus session that has both."""
    found = []
    for path in sorted((corpus / "raw" / "sessions").glob("*.jsonl")):
        sid = path.stem[11:]
        if not (corpus / "records" / "sessions" / f"{sid}.json").is_file():
            continue
        parsed = ClaudeCodeAdapter().parse(path)
        prompts = [prompt_without_wrappers(t.prompt) for t in parsed.turns if t.prompt]
        if parsed.supported and prompts and len(prompts[0].split()) >= 6:
            found.append((sid, prompts[0], path))
    return found


def change_target(work: Work, store: StorePaths, target: Target, serial: int) -> None:
    """Commit a comment line inside the target, linked to its session by trailer and checkpoint."""
    path = work.clone / target.path
    lines = path.read_bytes().split(b"\n")
    mark = COMMENT.get(path.suffix, "//")
    lines.insert(target.line, f"    {mark} speed run {serial}".encode())
    path.write_bytes(b"\n".join(lines))
    git(work, work.clone, "add", target.path)
    git(work, work.clone, "-c", f"core.hooksPath={work.home / 'no-hooks'}", "commit", "--quiet",
        "-m", f"speed: change {target.name}\n\nAI-Session: {target.session_id}")
    sha = git(work, work.clone, "rev-parse", "HEAD")
    write_checkpoint(store, CheckpointRecord(
        sha=sha, author="speed@example.invalid", session_ids=[target.session_id],
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), files_changed=1,
        insertions=1), Config())


def load_sessions(work: Work, corpus: Path) -> list[Target]:
    """Copy the corpus sessions into the store and link some to functions of the clone."""
    for part in ("raw", "records/sessions"):
        shutil.copytree(corpus / part, work.store / part, dirs_exist_ok=True)
    sessions = corpus_sessions(corpus)
    picked = pick_targets(work.store / "index" / "graph.db", min(LINKED, len(sessions)))
    if not picked:
        raise Fail("the graph holds no function that is called from another file: nothing to ask about")
    store = StorePaths.resolve(work.clone)
    branch = git(work, work.clone, "rev-parse", "--abbrev-ref", "HEAD")
    targets = []
    for serial, ((path, name, line), (sid, prompt, _)) in enumerate(zip(picked, sessions)):
        record = read_session(store, sid)
        record.branch = branch
        record.files_touched = [path]
        write_session(store, record, Config())
        target = Target(path, name, line, sid, prompt)
        change_target(work, store, target, serial)
        targets.append(target)
    # no sweep during the run: none is due for a day after this
    (work.store / "state").mkdir(exist_ok=True)
    (work.store / "state" / "last_sweep").write_text(f"{time.time()}\n", encoding="utf-8")
    return targets


# --- measurements --------------------------------------------------------------------------------

def index_file(work: Work) -> Path:
    return db_path(StorePaths.resolve(work.clone))


def unembedded(work: Work) -> int:
    """Index rows that have no vector yet."""
    with closing(sqlite3.connect(index_file(work))) as conn:
        return conn.execute(
            "SELECT count(*) FROM docs_fts WHERE rowid NOT IN (SELECT docid FROM vectors "
            "WHERE docid IS NOT NULL)").fetchone()[0]


def measure_commands(work: Work, targets: list[Target], semantic: bool,
                     failures: list[str]) -> list[Figure]:
    target = targets[0]
    store = StorePaths.resolve(work.clone)
    words = sorted(dict.fromkeys(w.strip(".,:;()`'\"") for w in target.prompt.split()),
                   key=len, reverse=True)
    commands = {
        "find": ["find", *[w for w in words if w.isalpha()][:4]],
        "why": ["why", None],
        "map": ["map", target.path],
    }
    graph_budget = Config().graph.query_budget_ms
    figures = []

    def run_one(name: str, figure: Figure) -> dict:
        args = commands[name]
        if name == "why":
            args = ["why", f"{target.path}:{target.line + 1}"]
        ms, out, call = ctx_call(work, *args)
        if not answered(name, out, call.get("results") or 0, target.session_id):
            raise Fail(f"ctx {' '.join(args)} gave no real answer, so its time means nothing:\n{out[:1500]}")
        figure.walls.append(ms)
        figure.inner.append(call["ms"])
        if GRAPH_FLAGS & set(call.get("flags", [])):
            figure.note = "some answers said: " + ", ".join(sorted(GRAPH_FLAGS & set(call["flags"])))
        if name == "map":
            problem = silent_graph_overrun(f"ctx {name}", call, graph_budget)
            if problem:
                failures.append(problem)
        return call

    serial = 100
    unsaid: list[int] = []  # rows a cold `find` left unembedded without saying
    for name in commands:
        cold, warm = Figure(f"ctx {name} (cold)"), Figure(f"ctx {name} (warm)")
        for _ in range(COLD_RUNS):
            if name == "find":
                for suffix in ("", "-wal", "-shm"):
                    Path(f"{index_file(work)}{suffix}").unlink(missing_ok=True)
            else:
                serial += 1
                change_target(work, store, target, serial)
            call = run_one(name, cold)
            if name == "find" and semantic:
                left = unembedded(work)
                if left and not any("embed" in f or "meaning" in f for f in call.get("flags", [])):
                    unsaid.append(left)
        if name == "find" and semantic:
            if unsaid:
                cold.note = f"up to {max(unsaid)} rows left without a vector, not said"
                failures.append(f"ctx find: stopped embedding at its budget "
                                f"({Config().search.embed_budget_ms} ms) and did not say so: up to "
                                f"{max(unsaid)} rows left without a vector, in {len(unsaid)} of "
                                f"{COLD_RUNS} cold runs")
            calls = 0
            while unembedded(work) and calls < 200:
                run_process(work, ctx_cmd(work, *commands[name]), work.clone)
                calls += 1
            print(f"  (before the warm `ctx find` runs, {calls} more calls finished the embedding)")
        for _ in range(WARM_RUNS):
            run_one(name, warm)
        figures += [cold, warm]
    return figures


def measure_commits(work: Work, target: Target, count: int,
                    failures: list[str]) -> list[Figure]:
    """Commits with and without the Git hooks, interleaved; with them, one session
    edited the file."""
    sid = f"speed-commit-{uuid.uuid4().hex[:8]}"
    hook_call(work, "SessionStart", {"session_id": sid, "source": "resume"})
    with_hooks, without = Figure("git commit with the Git hooks"), Figure("git commit without them")
    budget = Config().hooks.time_budget_ms
    start = len(hooks_log(work))
    no_hooks = ["-c", f"core.hooksPath={work.home / 'no-hooks'}"]
    for i in range(count * 2):
        hooked = i % 4 in (0, 3)  # with, without, without, with: neither always goes first
        path = work.clone / target.path
        with path.open("ab") as f:
            f.write(f"{COMMENT.get(path.suffix, '//')} speed commit {i}\n".encode())
        if hooked:
            hook_call(work, "PostToolUse", {"session_id": sid, "tool_name": "Edit",
                                            "tool_input": {"file_path": str(path)},
                                            "tool_response": {"success": True}})
        git(work, work.clone, "add", target.path)
        checkpoints = count_events(work, "worker:git-checkpoint")
        cmd = ["git", *([] if hooked else no_hooks), "commit", "--quiet", "-m", f"speed: commit {i}"]
        ms, _ = timed(work, cmd, work.clone)
        if hooked:
            if sid not in git(work, work.clone, "log", "-1", "--format=%B"):
                raise Fail("a commit with the Git hooks got no AI-Session trailer: the hooks did not run")
            wait_worker(work, "worker:git-checkpoint", checkpoints)
            settle_graph(work)
        (with_hooks if hooked else without).walls.append(ms)
    entries = hooks_log(work)[start:]
    for hook in GIT_HOOKS:
        mine = [e for e in entries if e.get("event") == f"git:{hook}"]
        failures += hook_failures(f"Git hook {hook}", mine, count, budget)
        with_hooks.inner += [e["ms"] for e in mine]
    added = statistics.median(with_hooks.walls) - statistics.median(without.walls)
    with_hooks.note = f"(hooks add {added:.0f} ms at the median; inside: each of the {len(GIT_HOOKS)} hooks)"
    hook_call(work, "SessionEnd", {"session_id": sid})
    return [without, with_hooks]


def measure_notice(work: Work, target: Target, count: int, failures: list[str]) -> list[Figure]:
    """Commits that each remove another function that a document names, with the notice on and off,
    in turn."""
    names = [f"speed_removed_{i}" for i in range(count * 2)]
    mark = COMMENT.get(Path(target.path).suffix, "//")
    code, document = work.clone / target.path, work.clone / "speed-notice.md"
    before = code.read_text(encoding="utf-8")
    config = work.clone / ".wscontext" / "config.toml"
    switched_on = config.read_text(encoding="utf-8")
    switched_off = switched_on.replace("commit_notice = true", "commit_notice = false")
    if switched_off == switched_on:
        raise Fail("`ctx init` wrote no `commit_notice = true`: the notice cannot be switched off")

    def write(left: list[str]) -> None:
        code.write_text(before + "".join(f"{mark} {n}\n" for n in left), encoding="utf-8")

    write(names)
    document.write_text("".join(f"- `{n}`\n" for n in names), encoding="utf-8")
    git(work, work.clone, "add", target.path, document.name)
    git(work, work.clone, "-c", f"core.hooksPath={work.home / 'no-hooks'}", "commit", "--quiet",
        "-m", "speed: names for the notice")
    on, off = Figure("git commit with the notice"), Figure("git commit, the notice switched off")
    given = unwanted = 0
    start = len(hooks_log(work))
    for i, name in enumerate(names):
        noticed = i % 4 in (0, 3)
        config.write_text(switched_on if noticed else switched_off, encoding="utf-8")
        write(names[i + 1:])
        git(work, work.clone, "add", target.path)
        started = time.perf_counter()
        done = run_process(work, ["git", "commit", "--quiet", "-m", f"speed: remove {i}"], work.clone)
        (on if noticed else off).walls.append((time.perf_counter() - started) * 1000)
        shown = f"`{name}`" in done.stderr
        given += noticed and shown
        unwanted += not noticed and shown
        settle_graph(work)
    config.write_text(switched_on, encoding="utf-8")
    failures += hook_failures("Git hook post-commit with a notice", [
        e for e in hooks_log(work)[start:] if e.get("event") == "git:post-commit"],
        count * 2, Config().hooks.time_budget_ms)
    added = statistics.median(on.walls) - statistics.median(off.walls)
    on.note = f"(the notice adds {added:.0f} ms at the median; given in {given} of {count})"
    if given != count or unwanted:
        failures.append(f"notice: given in {given} of {count} commits, and in {unwanted} with it off")
    if added > NOTICE_ADDS_MS:
        failures.append(f"notice: adds {added:.0f} ms to a commit, over {NOTICE_ADDS_MS} ms")
    return [off, on]


def measure_hooks(work: Work, targets: list[Target], transcript: Path, runs: int,
                  failures: list[str]) -> list[Figure]:
    """`runs` sessions, each firing every hook once, in the order a session does."""
    figures = {e: Figure(f"{e} hook" + (" (async)" if e == "PostToolUse" else ""))
               for e in HOOK_EVENTS}
    briefs = 0
    start = len(hooks_log(work))
    for i in range(runs):
        target = targets[i % len(targets)]
        base = {"session_id": f"speed-{uuid.uuid4().hex}", "transcript_path": str(transcript)}
        extra = {
            "SessionStart": {"source": "startup"},
            "UserPromptSubmit": {"prompt": target.prompt},
            "PostToolUse": {"tool_name": "Edit", "tool_input": {"file_path": str(work.clone / target.path)},
                            "tool_response": {"filePath": str(work.clone / target.path)}},
            "PreCompact": {"trigger": "auto"},
            "Stop": {},
            "SessionEnd": {"reason": "exit"},
        }
        for event in HOOK_EVENTS:
            ms, out = hook_call(work, event, {**base, **extra[event]})
            figures[event].walls.append(ms)
            if event == "UserPromptSubmit":
                briefs += "RETRIEVED DATA" in out
    entries = hooks_log(work)[start:]
    budget = Config().hooks.time_budget_ms
    for event, figure in figures.items():
        mine = [e for e in entries if e.get("event") == event]
        figure.inner = [e.get("ms", 0) for e in mine]
        failures += hook_failures(f"{event} hook", mine, runs, budget)
        if event == "UserPromptSubmit":
            figure.note = f"(a brief in {briefs} of {runs})"
            if not briefs:
                failures.append(f"{event} hook: never gave a brief, so its brief was not timed")
        if max(figure.walls) >= budget:
            figure.note += f" WARNING: longest whole process {max(figure.walls):.0f} ms"
    return list(figures.values())


def measure_hint(work: Work, runs: int, failures: list[str]) -> Figure:
    """The waiting `PostToolUse` hook on a plan, a new plan file and session each run, so that each
    one is the run that gives the hint."""
    graph = work.store / "index" / "graph.db"
    planned = pick_planned(graph, work.clone, PLANNED)
    if not planned:
        raise Fail("no two files of the clone change together often enough: no plan would get a hint")
    ctx_call(work, "map", *planned)  # untimed: the graph takes in the last commits
    text = "# Plan\n\n" + "Change the behaviour and keep the other callers working.\n" * 100
    text += "".join(f"- change `{path}`\n" for path in planned)
    plans = Path(work.env["CLAUDE_CONFIG_DIR"]) / "plans"
    plans.mkdir(parents=True, exist_ok=True)
    figure = Figure("PlanHint hook (PostToolUse, waits)")
    given = 0
    start = len(hooks_log(work))
    for i in range(runs):
        plan = plans / f"speed-{i}.md"
        plan.write_text(text, encoding="utf-8")
        ms, out = hook_call(work, "PostToolUse", {
            "session_id": f"speed-{uuid.uuid4().hex}", "permission_mode": "plan", "tool_name": "Write",
            "tool_input": {"file_path": str(plan)}, "tool_response": {"success": True}}, entry=1)
        settle_graph(work)
        figure.walls.append(ms)
        given += "files this plan does not name" in out
    mine = [e for e in hooks_log(work)[start:] if e.get("event") == "PlanHint"]
    budget = Config().hooks.time_budget_ms
    figure.inner = [e.get("ms", 0) for e in mine]
    failures += hook_failures("PlanHint hook", mine, runs, budget)
    figure.note = f"(a hint in {given} of {runs}; {len(planned)} files named; budget {budget} ms)"
    if given != runs:
        failures.append(f"PlanHint hook: a hint in only {given} of {runs} runs")
    if max(figure.walls) >= budget:
        figure.note += f" WARNING: longest whole process {max(figure.walls):.0f} ms"
    return figure


def store_size(work: Work) -> str:
    parts = {}
    for name, (size, _) in snapshot(work.store).items():
        top = name.split("/", 1)[0]
        parts[top] = parts.get(top, 0) + size
    detail = ", ".join(f"{k} {v / 1e6:.1f}" for k, v in sorted(parts.items()))
    return f"{sum(parts.values()) / 1e6:.1f} MB ({detail})"


def run(args, work: Work, semantic: bool) -> list[str]:
    """The whole run; returns the budget failures."""
    source = source_repo(work, args.repo, args.clone)
    if git(work, source, "rev-parse", "--is-shallow-repository") == "true":
        raise Fail(f"{source} is a shallow clone: its history is not the real one")
    git_dir = Path(git(work, source, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    before = snapshot(git_dir)
    try:
        # the launcher rebuilds only when uv.lock or plugin.json change: force it, or old code is timed
        (work.data / "venv" / ".lock-hash").unlink(missing_ok=True)
        print("Preparing the plugin environment from this checkout ...", flush=True)
        run_process(work, ctx_cmd(work, "sessions"), scratch_repo(work))
        # with the model copied, `add` only installs packages; a kept work folder may hold them already
        run_process(work, ctx_cmd(work, "meaning", "add" if semantic else "remove"), work.root)
        facts = prepare_clone(work, source)
        print("Resetting the clone and copying in the corpus sessions ...", flush=True)
        reset_clone(work, facts["base"])
        targets = load_sessions(work, Path(args.corpus))
        # untimed: the graph takes in the linked commits
        ctx_call(work, "map", targets[0].path)
        graph = work.store / "index" / "graph.db"
        with closing(sqlite3.connect(graph)) as conn:
            graph_files = conn.execute("SELECT count(*) FROM files").fetchone()[0]
            symbols = conn.execute("SELECT count(*) FROM symbols").fetchone()[0]
        files = len(git(work, work.clone, "ls-files", "-z").split("\0")) - 1
        commits = git(work, work.clone, "rev-list", "--count", facts["base"])
        sessions = len(list((work.store / "records" / "sessions").glob("*.json")))
        size_before = store_size(work)
        transcripts = sorted((p for _, _, p in corpus_sessions(Path(args.corpus))
                              if p.stem[11:] not in {t.session_id for t in targets}),
                             key=lambda p: p.stat().st_size)
        transcript = transcripts[len(transcripts) // 2]

        print("Measuring the commands ...", flush=True)
        started = time.monotonic()
        failures: list[str] = []
        commands = measure_commands(work, targets, semantic, failures)
        print("Measuring commits ...", flush=True)
        commit_figures = measure_commits(work, targets[1 % len(targets)], args.commits, failures)
        commit_figures += measure_notice(work, targets[2 % len(targets)], args.commits, failures)
        print(f"Measuring the Claude Code hooks, {args.runs} times each ...", flush=True)
        hooks = measure_hooks(work, targets, transcript, args.runs, failures)
        hooks.append(measure_hint(work, args.runs, failures))
        elapsed = time.monotonic() - started
    finally:
        if snapshot(git_dir) != before:
            raise Fail(f"the Git directory of the source changed during the run: {git_dir} "
                       "(this script does not write there; was something else using it?)")

    config = Config()
    print(f"""
=== wscontext speed, {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC} ===
Repository   {args.repo or args.clone} at {facts['base'][:12]}
Size         {files} files ({graph_files} in the graph), {commits} commits, {symbols} symbols
Store        {size_before} with {sessions} sessions, before the measurements
             {store_size(work)} after them
Machine      {sys.platform}, {os.cpu_count()} CPUs
First graph build   {facts['seconds']:.1f} s (`ctx rebuild --graph`, built {facts['built_at']})
Search by meaning   {'on' if semantic else 'OFF (no embedding model on this machine): `ctx find` matches words only'}

Claude Code hooks (whole process: sh, the hooks.json command, launcher, Python; inside: the hook's
own log, which its {config.hooks.time_budget_ms} ms time budget bounds). Claude Code does not wait for PostToolUse;
it does wait for PlanHint, which runs only after a Markdown file is written.""")
    print("\n".join(figure_line(f) for f in hooks))
    print("\nCommits (whole `git commit`; the checkpoint worker it starts is detached and not timed)")
    print("\n".join(figure_line(f) for f in commit_figures))
    print(f"""
Commands (whole process: sh, launcher, Python; inside: the command's own log)
  cold: for find, the search index is deleted before each run, so it is built again (and embedded
        for up to its embedding budget); for why and map, a commit is made before each
        run. The operating system's file cache is NOT cleared, so this is not a cold disk.
  warm: the same call repeated with nothing changed.
  budgets: map, {config.graph.query_budget_ms} ms for the graph refresh; find,
        {config.search.embed_budget_ms} ms for embedding; why FILE:LINE has none, and no command has
        a budget for its whole run.""")
    print("\n".join(figure_line(f) for f in commands))
    print(f"\nThe measurements took {elapsed:.0f} s. Figures hold only if nothing else ran meanwhile.")
    return failures


def scratch_repo(work: Work) -> Path:
    """A repository to run the first `ctx` call in, which builds the plugin environment."""
    path = work.root / "scratch-repo"
    if not (path / ".git").is_dir():
        path.mkdir(exist_ok=True)
        git(work, path, "init", "--quiet")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    given = parser.add_mutually_exclusive_group(required=True)
    given.add_argument("--repo", help="an existing full clone; it is only read")
    given.add_argument("--clone", help="a URL to clone once and keep")
    parser.add_argument("--work", default=str(Path.home() / ".cache" / "wscontext-speed"),
                        help="where the kept files go (default: %(default)s)")
    parser.add_argument("--corpus", default=str(CORPUS), help="raw/ and records/ to copy into the store")
    parser.add_argument("--runs", type=int, default=RUNS, help="calls of each hook (default: %(default)s)")
    parser.add_argument("--commits", type=int, default=COMMITS,
                        help="commits with and without hooks, each (default: %(default)s)")
    args = parser.parse_args(argv)
    if args.runs < 1 or args.commits < 1:
        parser.error("--runs and --commits take at least 1")
    if args.repo and not Path(args.repo).is_dir():
        parser.error(f"--repo {args.repo} is not a folder")

    root = Path(args.work).resolve()
    repo = root / folder_name(args.clone or str(Path(args.repo).resolve()))
    repo.mkdir(parents=True, exist_ok=True)
    home, data = root / "home", root / "plugin-data"
    work = Work(root, repo, repo / "clone", home, data, make_env(home, data), find_sh())
    semantic = copy_model(home)  # before HOME is replaced: it reads this machine's model cache
    saved = dict(os.environ)
    # the script's own Git calls through wscontext use the same isolation
    os.environ.clear()
    os.environ.update(work.env)
    try:
        failures = run(args, work, semantic)
    except Fail as e:
        print(f"\nFAIL: {e}", file=sys.stderr)
        return 1
    finally:
        os.environ.clear()
        os.environ.update(saved)
        print(f"\nKept for a rerun under {root}: the clone and first graph build in {repo}, the plugin "
              f"environment in {root / 'plugin-data'}.\nDelete {repo} to start over with this repository, "
              f"or {root} to remove everything.")
    if args.runs != RUNS or args.commits != COMMITS:
        print(f"Run counts differ from the plan's {RUNS} and {COMMITS}: not a result to record.")
    if failures:
        print("\nFAIL")
        for failure in failures:
            print(f"  {failure}")
        return 1
    print("\nPASS: no hook passed its time budget, and no command went over a budget without saying so.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
