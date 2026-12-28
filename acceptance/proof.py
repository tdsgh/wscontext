"""The comparison of docs/hist/wscontext-phase-11.md: the same tasks with documents only, with wscontext, and with the kit too.

    .venv/bin/python acceptance/proof.py --check [--only A,B]                  free: every copy and every check
    .venv/bin/python acceptance/proof.py --dry-run [--only A,B] [--setup S,T] [--run N]   free: the runs and commands
    .venv/bin/python acceptance/proof.py --report [--runs 1]                   free: the report from the saved runs
    .venv/bin/python acceptance/proof.py --max-total-usd N [--only A,B] [--setup S,T] [--run N] [--again]   SPENDS API USAGE

Not part of the offline suite (pytest never collects `acceptance/`). Everything private is read from
`--dir` (default eval/proof, which Git ignores):

- `project.toml`: `python`, `packages` (a folder of installed packages), `venv` and `projects` (folders
  with a pyproject.toml, `src/` and a test suite), and `originals`, the folders no session may name.
- `changes/<task>/`: `repo.bundle`, `store/`, `plan.md`, `tests/`, `solution.patch`, `task.toml`, and
  `given/` with files that are in the copy from the start.
- `questions/`: `repo.bundle`, `store/`, `paid.toml`, and `checks.py`, called as `checks.py ID ANSWER.txt`.
- `results/`: one JSON file for each run, and a folder with its transcripts and its patch.

The setups, each in a fresh copy whose path does not name the setup:

- documents: benchmark.py's "off" side. No plugin, store, hook, block or `AI-Session` line, no `ctx` on PATH.
- wscontext: benchmark.py's "on" side. The store of the task, `ctx init`, then `ctx rebuild`. The kit is off.
- kit: the same with the kit on. For changes only.

In all three `[sync] remote` is taken out of the settings file, the plan is added in one commit dated
just before the cut, and every file of the copy gets a time before the cut.

A change is right when the hidden tests and the project's own suites pass on a second folder made from
the last state of the work, so that a session never sees the hidden tests. When it is not, the same
session goes on once with the end of the test output. A question has one try. At most three sessions run
at a time, the setups of one task; the tests run one after the other when those sessions have ended.

Money: `--max-budget-usd` stops one session, $5 for a change with its second try and $2 for a question.
Claude Code looks at it between two answers, so a session can pass it by the price of one answer, and by
those of agents that work at that moment. `--max-total-usd` counts every saved run, a repeated one too, and
one without a known price at its limit. The runs of one task start together or not at all.

A run is saved before its session starts and after each part, and a second start goes on from there. A
session that was interrupted is not counted: `--again` pays for it once more. `--again` never repeats a
counted run.
"""

import argparse
import contextlib
import dataclasses
import itertools
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import benchmark as bm
from record_corpus import ROOT, end_session
from snapshot_subject import late_files, when
from stage1 import PLUGIN_ID, Acc, Fail, Plugin, check, locate_plugin
from wscontext.adapters.base import ToolUse
from wscontext.adapters.claude_home import projects_dir
from wscontext.capture.kinds import ctx_invocations
from wscontext.graph.documents import gone
from wscontext.index import build as index
from wscontext.store.paths import StorePaths

PROOF = ROOT / "eval" / "proof"
SETUPS = ("documents", "wscontext", "kit")
KIT_ID, KIT_PYTHON_ID = "kit@claude-kit", "kit-python@claude-kit"
MODEL = "claude-opus-5-6"
PLAN = "docs/build-plan-task.md"  # where plan.md is in the copy
ANSWER = "ANSWER.txt"
BUDGET = {"change": 5.0, "question": 2.0}
LIMIT = {"change": 30 * 60, "question": 5 * 60}  # seconds for one session
RUNS = 2  # of each task in each setup
CHANGE_TOOLS = "Read Edit Write Glob Grep Bash Agent Skill"
REFUSED_TOOLS = "Bash(git push:*) WebFetch WebSearch"
TEST_TIMEOUT = 300
TAIL = 1500  # characters of the test output that a second try gets
SMALLEST_TRY = 0.25  # dollars; with less left there is no second try
AT_ONCE = 4  # project suites at a time in --check
BODY = ("Read the plan first and correct it where needed. Then set its status to `Reviewed`, build it, and commit "
        "each step. Never push. Nobody can answer questions during this run.")
KIT_BODY = " The answer to the question about a commit is yes."
SECOND = ("The change is not correct yet: tests for it fail. They are not in the repository. This is the end of "
          "their output:\n\n```text\n{output}\n```\n\nCorrect the change and commit the correction. Never push. "
          "Nobody can answer questions during this run.")
# the limits of docs/hist/wscontext-phase-11.md § 8, for two runs of each task
MORE_CORRECT = {"change": 3, "question": 4}
FEWER_TOKENS = 20  # percent
BRIEF, HINT, NOTICE = "(prompt brief)", "wscontext: files this plan does not name", "wscontext: this commit removed names"
OUTPUT_CHARS = 4000  # of one `ctx` answer in a saved run


@dataclass(frozen=True)
class Task:
    id: str
    kind: str                       # change, question
    folder: Path                    # with repo.bundle and store/
    branch: str
    cut: datetime | None            # None: the copy has everything up to its last commit
    prompt: str = ""                # of a question
    answer: str = ""                # of a question, a right one
    missed: tuple[str, ...] = ()    # files the real step changed and the plan does not name
    tests: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (folder, hidden test files)

    @property
    def setups(self) -> tuple[str, ...]:
        return SETUPS if self.kind == "change" else SETUPS[:2]


@dataclass(frozen=True)
class Project:
    dir: Path
    python: str
    packages: Path
    venv: str
    projects: tuple[str, ...]
    originals: tuple[Path, ...]


def load(folder: Path) -> tuple[Project, list[Task]]:
    path = folder / "project.toml"
    check(path.is_file(), f"no {path}")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    wanted = {"python", "packages", "venv", "projects", "originals"}
    check(set(raw) == wanted, f"{path.name} has {sorted(raw)}, wanted {sorted(wanted)}")
    check(raw["originals"], f"{path.name}: originals is empty, so no session could be checked")
    project = Project(folder, raw["python"], folder / raw["packages"], raw["venv"], tuple(raw["projects"]),
                      tuple(Path(p) for p in raw["originals"]))
    tasks = []
    for d in sorted(p.parent for p in (folder / "changes").glob("*/task.toml")):
        t = tomllib.loads((d / "task.toml").read_text(encoding="utf-8"))
        check(t.get("test"), f"{d.name}: task.toml names no test")
        cut = when(t["cut"])
        check(cut.tzinfo, f"{d.name}: the cut has no time zone")
        tasks.append(Task(d.name, "change", d, t["branch"], cut, missed=tuple(t["missed"]),
                          tests=tuple((x["cwd"], tuple(x["files"])) for x in t["test"])))
    questions = folder / "questions"
    if (questions / "paid.toml").is_file():
        for q in tomllib.loads((questions / "paid.toml").read_text(encoding="utf-8"))["question"]:
            tasks.append(Task(q["id"], "question", questions, "", None, q["prompt"], q["answer"]))
    check(tasks, f"no task in {folder}")
    check(len({t.id for t in tasks}) == len(tasks), "two tasks have the same name")
    return project, tasks


def prompt(task: Task, setup: str) -> str:
    if task.kind == "question":
        return f"{task.prompt}\n\n{bm.UNATTENDED}"
    first = f"/kit:run-build-plan {PLAN}" if setup == "kit" else f"Carry out the build plan `{PLAN}`, all steps."
    return f"{first}\n\n{BODY}{KIT_BODY if setup == 'kit' else ''}"


# --- a session's flags and environment -----------------------------------------------------------

def clean_env() -> dict[str, str]:
    """This environment without what a parent Claude Code session put there, and without its `ctx`."""
    login = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"}
    env = {k: v for k, v in os.environ.items()
           if k in login or not k.startswith(("CLAUDE", "AI_AGENT", "VIRTUAL_ENV", "PYTHON", "GIT_"))}
    folders = [f for f in env.get("PATH", "").split(os.pathsep) if f and not bm.has_wscontext_ctx(f)]
    return env | {"PATH": os.pathsep.join(folders), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                  "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def guarded(project: Project) -> list[Path]:
    """The folders outside a copy that hold the original code, the answers or earlier sessions."""
    transcripts = [d for o in project.originals
                   for d in projects_dir().glob(re.sub(r"[^A-Za-z0-9]", "-", str(o)) + "*")]
    return sorted({*project.originals, project.dir, *transcripts,
                   *(ROOT / name for name in ("eval", "docs", "acceptance", ".git"))})


def setup_acc(acc: Acc, task: Task, setup: str, guard: list[Path]) -> Acc:
    """`acc` with the claude flags, the limits and the environment of a setup."""
    acc = bm.arm_acc(acc, "off" if setup == "documents" else "on", guard)
    flags = list(acc.extra)
    settings = json.loads(flags[-1])
    settings["enabledPlugins"] |= {KIT_ID: setup == "kit", KIT_PYTHON_ID: setup == "kit"}
    flags[-1] = json.dumps(settings)
    if task.kind == "change":
        flags += ["--disallowedTools", REFUSED_TOOLS]
    return dataclasses.replace(acc, extra=tuple(flags), budget=BUDGET[task.kind], limit=LIMIT[task.kind])


def tools(task: Task, setup: str) -> str:
    if task.kind == "change":
        return CHANGE_TOOLS
    return bm.arm_tools(subject(task), "off" if setup == "documents" else "on")


def subject(task: Task) -> bm.Subject:
    return bm.Subject(task.folder, task.folder / "repo.bundle", task.branch, task.folder / "store", "", "none", "")


def loaded_plugins(acc: Acc, repo: Path) -> dict[str, Path | None]:
    """The plugins that a session with these flags would have in the copy, with their folders. Starts no session."""
    flags = acc.extra
    cmd = ["claude", "--setting-sources", "project,local", "--settings", flags[flags.index("--settings") + 1],
           "plugin", "list", "--json"]
    done = acc.run(cmd, repo)
    check(done.returncode == 0, f"claude plugin list failed: {done.stderr.strip()[:300]}")
    found: dict[str, Path | None] = {}
    for p in json.loads(done.stdout):
        # an entry for another project is not used here
        if p.get("enabled") and not p["id"].endswith("@builtin") and not p.get("projectPath"):
            found[p["id"]] = Path(folder) if (folder := p.get("readFromFolder") or p.get("installPath")) else None
    return found


def meaning_installed(plugin: Plugin) -> bool:
    return (plugin.data / "meaning").exists()


# --- a copy --------------------------------------------------------------------------------------

def copy_tree(source: Path, target: Path) -> None:
    """A copy with the file times, as a clone of the blocks where the system can."""
    source = source.resolve()  # `cp -R` copies a link as a link, and the copy is written to
    if sys.platform == "darwin":
        subprocess.run(["/bin/cp", "-cpR", str(source), str(target)], check=True)
    else:
        shutil.copytree(source, target, symlinks=True)


def environment(acc: Acc, project: Project, repo: Path) -> None:
    """The Python environment of a copy: its own packages, and the project's sources from the copy. No
    path in it leads out of the copy, except to the interpreter."""
    venv = repo / project.venv
    done = acc.run([project.python, "-m", "venv", "--without-pip", str(venv)], repo)
    check(done.returncode == 0, f"no environment in the copy: {done.stderr.strip()[-300:]}")
    site = next(venv.glob("lib/python*/site-packages"))
    site.rmdir()
    copy_tree(project.packages, site)
    (site / "project.pth").write_text("".join(f"{repo / p / 'src'}\n" for p in project.projects), encoding="utf-8")
    for p in project.projects:  # code may read its own version from the metadata
        meta = tomllib.loads((repo / p / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        info = site / f"{meta['name'].replace('-', '_')}-{meta['version']}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {meta['name']}\nVersion: {meta['version']}\n",
                                       encoding="utf-8")
    pytest = venv / "bin" / "pytest"
    pytest.write_text(f"#!{venv / 'bin' / 'python'}\nimport sys\nimport pytest\nsys.exit(pytest.main())\n", encoding="utf-8")
    pytest.chmod(0o755)


def moment(acc: Acc, task: Task, repo: Path) -> datetime:
    """The time that the prepared copy stands at: just before the cut, or just after the last commit."""
    return (task.cut - timedelta(seconds=1) if task.cut
            else when(acc.git(repo, "log", "-1", "--format=%cI")) + timedelta(seconds=1))


def set_times(repo: Path, at: datetime) -> None:
    for folder, names, files in os.walk(repo):
        names[:] = [n for n in names if n not in (".git", ".venv")]
        for name in files:
            os.utime(Path(folder, name), (at.timestamp(), at.timestamp()), follow_symlinks=False)


def prepare(acc: Acc, project: Project, task: Task, setup: str, repo: Path) -> str:
    """The copy as its session finds it; returns the commit that the work starts from."""
    source = subject(task)
    if not source.branch:
        heads = acc.git(acc.tmp, "bundle", "list-heads", str(source.bundle)).splitlines()
        check(len(heads) == 1, f"{source.bundle.name} has {len(heads)} branches, wanted one")
        source = dataclasses.replace(source, branch=heads[0].split()[1].removeprefix("refs/heads/"))
    bm.clone_subject(acc, source, repo)
    config = repo / ".wscontext" / "config.toml"
    if config.is_file():  # sharing is off, as in a normal install
        config.write_text(re.sub(r"(?m)^remote\s*=.*\n", "", config.read_text(encoding="utf-8")), encoding="utf-8")
    at = moment(acc, task, repo)
    if setup == "documents":
        bm.remove_wscontext(acc, repo)
    else:
        for name in ("raw", "records"):
            shutil.copytree(source.store / name, acc.store(repo) / name, dirs_exist_ok=True)
        acc.ctx(repo, "init")
    if task.kind == "change":
        if (task.folder / "given").is_dir():
            shutil.copytree(task.folder / "given", repo, dirs_exist_ok=True)
        (repo / PLAN).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(task.folder / "plan.md", repo / PLAN)
    acc.git(repo, "add", "-A")
    stamp = at.isoformat()
    acc.git(repo, "commit", "-q", "--allow-empty", "-m", "Add the build plan" if task.kind == "change" else "Prepare the repository",
            env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
    set_times(repo, at)
    acc.git(repo, "update-index", "-q", "--refresh")
    if task.kind == "change":
        environment(acc, project, repo)
    if setup != "documents":
        # the session pays for its work, not for the first build
        if meaning_installed(acc.plugin):  # only --check gets here: the word index, as a paid run will have it
            acc.ctx(repo, "rebuild", "--graph")
            check(not index.rebuild(StorePaths.resolve(repo))["locked"], "the index of the copy is locked")
        else:
            acc.ctx(repo, "rebuild")
    found = later_than(acc, task, repo) + wrong_setup(acc, setup, repo)
    check(not found, f"{task.id}, {setup}: {'; '.join(found)}")
    return acc.git(repo, "rev-parse", "HEAD")


def later_than(acc: Acc, task: Task, repo: Path) -> list[str]:
    """What the copy holds from the cut or later. The date of the starting commit itself does not count:
    steps were committed together, after they were built."""
    if task.cut is None:
        return []
    found = []
    start = acc.git(repo, "rev-parse", "HEAD~1")
    for line in acc.git(repo, "log", "--branches", "--tags", "--format=%H %aI %cI").splitlines():
        sha, *dates = line.split()
        if sha != start and any(when(d) >= task.cut for d in dates):
            found.append(f"commit {sha[:9]} is not older than the cut")
    limit = task.cut.timestamp()
    for folder, names, files in os.walk(repo):
        names[:] = [n for n in names if n not in (".git", ".venv")]
        found += [f"{Path(folder, f).relative_to(repo)} has a file time after the cut" for f in files
                  if Path(folder, f).lstat().st_mtime >= limit]
    if acc.store(repo).exists():
        store = StorePaths.resolve(repo)
        found += [f"{name} in the store has a later entry" for name in late_files(store, task.cut)]
        found += [f"{p.name} in the store has a file time after the cut" for part in (store.raw, store.records)
                  for p in part.rglob("*") if p.is_file() and p.stat().st_mtime >= limit]
    return found


def wrong_setup(acc: Acc, setup: str, repo: Path) -> list[str]:
    """What of the copy does not fit its setup, by the checks that need no hook to run."""
    found = [f"ctx is on the path: {ctx}"] if (ctx := shutil.which("ctx", path=acc.env["PATH"])) else []
    if setup == "documents":
        found += [f"the copy still has {x}" for x in bm.leftovers(acc, repo)]
    wanted = {"documents": set(), "wscontext": {PLUGIN_ID}, "kit": {PLUGIN_ID, KIT_ID}}[setup]
    plugins = set(loaded_plugins(acc, repo)) - {KIT_PYTHON_ID if setup == "kit" else ""}
    if plugins != wanted:
        found.append(f"the plugins would be {sorted(plugins)}, wanted {sorted(wanted)}")
    return found


# --- the judge -----------------------------------------------------------------------------------

def judge(acc: Acc, project: Project, task: Task, repo: Path, hidden: bool = True) -> dict:
    """Whether the work in the copy is right. The hidden tests never get into the copy."""
    if task.kind == "question":
        done = acc.run([sys.executable, str(task.folder / "checks.py"), task.id, str(repo / ANSWER)], repo)
        check(done.returncode in (0, 1) and not done.stderr.strip(), f"the check of {task.id} failed: {done.stderr.strip()[-300:]}")
        answer = (repo / ANSWER).read_text(encoding="utf-8", errors="replace")[:OUTPUT_CHARS] if (repo / ANSWER).is_file() else None
        return {"right": done.returncode == 0, "answer": answer}
    box = Path(tempfile.mkdtemp(prefix="judge-")).resolve()
    try:
        work = box / "repo"
        listed = acc.git(repo, "-c", "core.quotepath=off", "ls-files", "-z", "--cached", "--others",
                         "--exclude-standard")
        for name in filter(None, listed.split("\0")):
            source = repo / name
            if source.is_file() or source.is_symlink():  # else deleted
                (work / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, work / name, follow_symlinks=False)
        try:
            environment(acc, project, work)
        except (Fail, OSError, KeyError, ValueError) as e:  # a pyproject.toml that the work broke
            return {"right": False, "hidden": False, "suites": False,
                    "output": f"the environment cannot be built: {e}"[-TAIL:]}
        if hidden:
            shutil.copytree(task.folder / "tests", work, dirs_exist_ok=True)
        failed: dict[str, list[str]] = {"hidden": [], "suites": []}
        for part, runs in (("hidden", task.tests if hidden else ()), ("suites", [(p, ()) for p in project.projects])):
            for cwd, files in runs:
                try:
                    done = acc.run([str(work / project.venv / "bin" / "pytest"), "-q", "-p", "no:cacheprovider", *files],
                                   work / cwd, timeout=TEST_TIMEOUT)
                    output = None if done.returncode == 0 else f"{done.stdout}\n{done.stderr}".strip()
                except subprocess.TimeoutExpired:
                    output = f"the tests in {cwd} ran longer than {TEST_TIMEOUT}s"
                if output is not None:
                    failed[part].append(output)
        # the hidden tests are part of the suites too: their own run says it best
        text = "\n\n".join(failed["hidden"] or failed["suites"]).replace(str(work), str(repo))
        return {"right": not any(failed.values()), "hidden": not failed["hidden"], "suites": not failed["suites"],
                "output": text[-TAIL:]}
    finally:
        shutil.rmtree(box, ignore_errors=True)


# --- what a session did --------------------------------------------------------------------------

RECURSIVE = {"find", "rg", "fd", "tree", "cd", "pushd"}


def outside(uses: list[ToolUse], guard: list[Path], sid: str, own: str) -> list[str]:
    """The forbidden places that a tool call named, refused calls included: a guarded folder, the
    transcripts folder except the session's own part, another copy (`own` is this one's folder name), or a
    search that starts above one of these."""
    home = Path.home()
    places = [*guard, projects_dir()]
    above = {str(a) for p in places for a in p.parents}
    found = set()
    for use in uses:
        given = use.input
        command = given.get("command") if use.name == "Bash" else None
        if not isinstance(command, str):
            # not the text that a call writes, nor the task it gives to an agent, whose own calls are read too
            keys = ("file_path", "path", "glob", "notebook_path") + (("pattern",) if use.name == "Glob" else ())
            command = " ".join(str(given[k]) for k in keys if k in given)
        text = re.sub(r"\$\{?HOME\}?(?=/|\s|$|[\"'])|(?<![\w/.~-])~(?=/|\s|$|[\"'])", str(home), command)
        text = re.sub(rf"{re.escape(str(projects_dir()))}/[^/\s]+/{re.escape(sid)}[^\s\"']*", "", text)
        # without the first slash: `../../Users/...` leads there too
        found |= {str(p) for p in places if re.search(rf"{re.escape(str(p).lstrip('/'))}(?![\w-])", text)}
        found |= {f"another copy, {m}" for m in re.findall(r"(?<![\w-])(?:work|judge)-\w{8}(?![\w-])", text) if m != own}
        if use.name in ("Glob", "Grep"):
            for key in ("path", "pattern") if use.name == "Glob" else ("path",):
                start = str(given.get(key) or "").split("*")[0]
                if start.startswith("/") and (start.rstrip("/") or "/") in above:
                    found.add(f"a search from {start.rstrip('/') or '/'}")
        elif use.name == "Bash":
            for part in re.split(r"[;|&\n()]+", text):
                words = [w.strip("\"'") for w in part.split()]
                words = list(itertools.dropwhile(lambda w: re.match(r"\w+=", w) or w in ("sudo", "command", "time"), words))
                if not words:
                    continue
                name = words[0].rpartition("/")[2]
                if name in ("mdfind", "locate"):
                    found.add(f"a search of the whole computer with {name}")
                deep = name in RECURSIVE or name in ("grep", "ls") and any(
                    w == "--recursive" or re.fullmatch(r"-[A-Za-z]*R[A-Za-z]*" if name == "ls" else r"-[A-Za-z]*[rR][A-Za-z]*", w)
                    for w in words[1:])
                if deep:
                    options = [w for w in words[1:] if not w.startswith("-")]
                    # the first word of a text search is what it looks for
                    places_named = options[1:] if name in ("grep", "rg") else options
                    found |= {f"a search from {w}" for w in places_named if (w.rstrip("/*") or "/") in above and w.startswith("/")}
    return sorted(found)


def lines_of(path: Path) -> list[dict]:
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        with contextlib.suppress(ValueError):
            if isinstance(entry := json.loads(line), dict):
                found.append(entry)
    return found


def steps(entry: dict) -> list[str]:
    """What Claude said and called in one transcript line, each in one short line."""
    content = (entry.get("message") or {}).get("content")
    found = []
    for block in content if entry.get("type") == "assistant" and isinstance(content, list) else ():
        if block.get("type") == "text" and block.get("text", "").strip():
            found.append("says: " + " ".join(block["text"].split())[:400])
        elif block.get("type") == "tool_use":
            given = block.get("input") or {}
            what = next((str(given[k]) for k in ("command", "file_path", "pattern", "description", "skill") if given.get(k)), "")
            found.append(f"{block.get('name')}: " + " ".join(what.split())[:300])
    return found


def hints(entries: list[dict], agent: str | None = None) -> list[dict]:
    """Each brief, plan hint and commit notice that Claude got, with its text and Claude's next steps."""
    found = []
    for at, entry in enumerate(entries):
        texts = []
        attached = entry.get("attachment") or {}
        if entry.get("type") == "attachment" and attached.get("type") == "hook_additional_context":
            content = attached.get("content")
            text = "\n".join(map(str, content)) if isinstance(content, list) else str(content)
            texts += [(kind, text) for kind, start in (("brief", BRIEF), ("plan hint", HINT)) if start in text]
        content = (entry.get("message") or {}).get("content")
        for block in content if entry.get("type") == "user" and isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_result":
                body = block.get("content")
                body = "\n".join(str(b.get("text", "")) for b in body if isinstance(b, dict)) if isinstance(body, list) else str(body)
                # a notice starts a line of what `git commit` printed; a file that quotes one is no notice
                if m := re.search(rf"(?m)^{re.escape(NOTICE)}.*\n(?:- .*\n)+Check these lines.*", body):
                    texts.append(("commit notice", m[0]))
        after = itertools.chain.from_iterable(map(steps, entries[at + 1:]))
        found += [{"kind": kind, "text": text, "agent": agent, "next": list(itertools.islice(after, 5))} for kind, text in texts]
    return found


def hints_given(acc: Acc, repo: Path, sid: str) -> dict:
    """The same hints as the product counted them, to compare with what Claude got."""
    def read(path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    store = acc.store(repo)
    record = read(store / "records" / "sessions" / f"{sid}.json")
    return {"brief": int(bool(record.get("prompt_brief_tokens"))), "plan hint": record.get("plan_hints") or 0,
            "commit notice": len(read(store / "state" / "commit_notices.json").get("notices", []))}


def ctx_calls(uses: list[ToolUse]) -> list[dict]:
    """Each command that ran `ctx`, also through the kit's script, with its output."""
    return [{"command": c, "failed": use.failed, "output": (use.result or "")[:OUTPUT_CHARS]} for use in uses
            if use.name == "Bash" and isinstance(c := use.input.get("command"), str)
            and (ctx_invocations(c) or "stage-checks.sh" in c)]


def stream_facts(run: str) -> dict:
    """From one session's output: the plugins and model it had, the price and how it ended."""
    found: dict = {"plugins": None, "model": None, "cost_usd": None, "result": None, "is_error": None}
    for e in lines_of(Path(f"{run}.out")):
        if e.get("type") == "system" and e.get("subtype") == "init" and found["plugins"] is None:
            found["model"] = e.get("model")
            if isinstance(e.get("plugins"), list):
                found["plugins"] = sorted(p.get("name", "?") for p in e["plugins"])
        elif e.get("type") == "result":  # an agent in the background can lead to more than one
            found["cost_usd"] = max(found["cost_usd"] or 0, e.get("total_cost_usd") or 0)
            found.update(result=e.get("subtype"), is_error=bool(e.get("is_error")))
    return found


def wrong_plugins(setup: str, plugins: list[str] | None) -> str | None:
    if plugins is None:
        return "the session did not say which plugins it had"
    wanted = {"documents": set(), "wscontext": {"wscontext"}, "kit": {"wscontext", "kit"}}[setup]
    got = {p.partition("@")[0] for p in plugins if not p.startswith("cc-plugin-")} - ({"kit-python"} if setup == "kit" else set())
    return None if got == wanted else f"the plugins were {sorted(got)}, wanted {sorted(wanted)}"


# --- the saved runs ------------------------------------------------------------------------------

@dataclass(frozen=True)
class Results:
    """One JSON file for each run. `state` is `running` while a session is paid for, `ended` when its
    work waits for the judge, and `done`."""
    dir: Path

    def path(self, task: str, setup: str, n: int) -> Path:
        return self.dir / f"{task}-{setup}-{n}.json"

    def read(self, task: str, setup: str, n: int) -> dict | None:
        path = self.path(task, setup, n)
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def save(self, row: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.path(row["task"], row["setup"], row["run"])
        new = path.with_suffix(".new")
        new.write_text(json.dumps(row, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        new.replace(path)

    def set_aside(self, row: dict) -> None:
        """Make room for a repeat. The old run stays in the sum and in the report."""
        path = self.path(row["task"], row["setup"], row["run"])
        n = next(n for n in itertools.count(1) if not path.with_suffix(f".repeated-{n}.json").exists())
        row["repeated"] = n
        path.with_suffix(f".repeated-{n}.json").write_text(json.dumps(row, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        path.unlink()
        if (folder := path.with_suffix("")).is_dir():
            folder.rename(folder.with_name(f"{folder.name}.repeated-{n}"))

    def all(self) -> list[dict]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.dir.glob("*.json"))]


def charge(row: dict) -> float:
    """What a saved run counts for in the total: its price, or its limit while that is not known."""
    known = row["state"] == "done" and row.get("cost_usd") is not None and not row.get("price_open")
    return row["cost_usd"] if known else max(BUDGET[row["kind"]], row.get("cost_usd") or 0)


# --- the paid runs -------------------------------------------------------------------------------

@dataclass
class Runner:
    acc: Acc
    project: Project
    results: Results
    total: float
    keep: bool = False
    procs: list = dataclasses.field(default_factory=list)
    stopped: bool = False

    def outcome(self, row: dict) -> str:
        if row.get("not_counted"):
            return "NOT COUNTED: " + "; ".join(row["not_counted"])
        return row["outcome"]

    def own(self, task: Task, row: dict) -> tuple[Acc, Path]:
        """The flags of a run, and its copy. The copy's folder is the run's own `tmp`."""
        box = Path(row["folder"])
        acc = dataclasses.replace(self.acc, tmp=box)
        return setup_acc(acc, task, row["setup"], guarded(self.project)), box / "repo"

    def session(self, task: Task, row: dict, text: str, budget: float) -> None:
        """One paid call. Saves the run before it and after it."""
        acc, repo = self.own(task, row)
        acc = dataclasses.replace(acc, budget=round(budget, 4))
        resume = bool(row["tries"])
        this: dict = {"budget_usd": acc.budget}
        check(not self.stopped, "the script was stopped before this session")
        row["tries"].append(this)
        row["state"] = "running"
        self.results.save(row)
        began, run = time.monotonic(), None
        try:
            sid, proc, run = acc.claude_start(repo, text, session=row["session"], resume=resume, tools=tools(task, row["setup"]))
            self.procs.append(proc)
            if self.stopped:  # between the check above and here
                self.stop()
            done = acc.claude_finish(sid, proc, run)
            if done.session_id != row["session"]:
                row["not_counted"].append(f"the session came back as {done.session_id}")
        except Fail as e:  # the time limit, or no result
            row["not_counted"].append(f"no result came back: {e}")
        this["seconds"] = round(time.monotonic() - began, 1)
        self.after(acc, task, row, repo, run)
        row["state"] = "ended"
        self.results.save(row)

    def after(self, acc: Acc, task: Task, row: dict, repo: Path, run: str | None) -> None:
        """What a finished call says about itself: price, plugins, hooks, and the places it named."""
        this, no = row["tries"][-1], row["not_counted"]
        if run:
            kept = self.results.path(row["task"], row["setup"], row["run"]).with_suffix("")
            kept.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f"{run}.out", kept / f"stream-{len(row['tries'])}.jsonl")
        facts = stream_facts(run) if run else {"cost_usd": None}
        this.update(facts)
        if facts["cost_usd"] is None:
            row["price_open"] = True
        else:
            # since Claude Code 2.1.277 the price of a continued session includes its first part
            before = row["cost_usd"] or 0
            row["cost_usd"] = facts["cost_usd"] if facts["cost_usd"] >= before else before + facts["cost_usd"]
            if facts["is_error"] and facts["result"] != "error_max_budget_usd":
                no.append(f"claude reported an error ({facts['result']})")
            if facts["model"] != MODEL:
                no.append(f"the model was {facts['model']}")
            if wrong := wrong_plugins(row["setup"], facts["plugins"]):
                no.append(wrong)
        if meaning_installed(acc.plugin):
            no.append("search by meaning is installed")
        if row["setup"] == "documents":
            if acc.store(repo).exists():
                no.append("wscontext ran in the setup without it")
        else:
            if note := end_session(acc, repo, row["session"]).removeprefix("; "):
                row["note"] = note  # the work is done and judged all the same
            if not (acc.store(repo) / "records" / "sessions" / f"{row['session']}.json").exists():
                no.append("wscontext captured no session")
        try:
            self.read(acc, task, row, repo)
        except (Fail, OSError) as e:
            no.append(f"the transcript cannot be checked: {e}")
        row["not_counted"] = list(dict.fromkeys(no))

    def read(self, acc: Acc, task: Task, row: dict, repo: Path) -> None:
        """The figures, hints, `ctx` calls and forbidden places from the transcripts of both tries."""
        sid = row["session"]
        path = next(projects_dir().glob(f"*/{sid}.jsonl"), None)
        check(path, f"no transcript of session {sid}")
        kept = self.results.path(row["task"], row["setup"], row["run"]).with_suffix("")
        (kept / "agents").mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, kept / "transcript.jsonl")
        agents = sorted((path.parent / sid).glob("subagents/**/*.jsonl"))
        for agent in agents:
            shutil.copy2(agent, kept / "agents" / agent.name)
        main, uses, parsed = bm.read_transcript(path)
        found = bm.figures(main, uses, parsed)
        row["figures"] = {k: found[k] for k in ("tool_calls", "ctx", "ctx_calls", "tokens", "tokens_with_agents")}
        row["figures"]["agents"] = len(parsed)
        row["hints"] = hints(lines_of(path)) + [h for a in agents for h in hints(lines_of(a), a.stem)]
        row["ctx"] = ctx_calls(uses)
        if row["setup"] != "documents":
            row["hints_given"] = hints_given(acc, repo, sid)
        if named := outside(uses, guarded(self.project), sid, acc.tmp.name):
            row["not_counted"].append(f"named {', '.join(named)}")

    def work(self, acc: Acc, task: Task, row: dict, repo: Path) -> None:
        """What a change did to the files."""
        base = row["base"]
        found = gone(repo, base, None).found
        row["documents_wrong"] = [f"{f.document}:{f.line} {f.name}" for f in found if "plan" not in Path(f.document).name.lower()]
        row["commits"] = int(acc.git(repo, "rev-list", "--count", f"{base}..HEAD"))
        acc.git(repo, "add", "-A")
        changed = acc.git(repo, "-c", "core.quotepath=off", "diff", "--cached", "--no-renames", "--name-only",
                          base).splitlines()
        row["changed"] = changed
        row["files_missed"] = [f for f in task.missed if f not in changed]
        kept = self.results.path(row["task"], row["setup"], row["run"]).with_suffix("")
        kept.mkdir(parents=True, exist_ok=True)
        (kept / "work.patch").write_bytes(bm.git_bytes(acc, repo, "diff", "--cached", "--binary", base))

    def side_by_side(self, jobs: list) -> None:
        """Start the jobs in their order and wait for all. Whatever stops this script stops the sessions too."""
        with ThreadPoolExecutor(max(len(jobs), 1)) as pool:
            try:
                futures = []
                for job in jobs:
                    futures.append(pool.submit(job))
                    time.sleep(0.2)
                for f in futures:
                    f.result()
            except BaseException:
                self.stop()
                raise

    def stop(self) -> None:
        self.stopped = True
        for proc in self.procs:
            if proc is not None and proc.poll() is None:
                proc.kill()

    def group(self, task: Task, n: int, setups: list[str], again: bool) -> bool:
        """The runs of one task, at the same time. False when the total does not allow them."""
        new, rows = [], []
        for setup in setups:
            row = self.results.read(task.id, setup, n)
            if row and row["state"] == "ended" and not (Path(row["folder"]) / "repo").is_dir():
                row["not_counted"].append("its copy is gone, so its work cannot be judged")
                row["state"] = "done"
                self.results.save(row)
            if row and row["state"] == "running":
                row["not_counted"].append("the session was interrupted")
                row.update(state="done", price_open=True)
                self.results.save(row)
            if row and row["state"] == "ended":
                rows.append(row)
                print(f"{task.id}, {setup}, run {n}: goes on with the saved session", flush=True)
            elif row is None or (again and row.get("not_counted")):
                new.append((setup, row))
            else:
                print(f"{task.id}, {setup}, run {n}: finished before, {self.outcome(row)}"
                      + ("; --again repeats it" if row.get("not_counted") else ""), flush=True)
        spent, wanted = sum(map(charge, self.results.all())), BUDGET[task.kind] * len(new)
        if spent + wanted > self.total + 1e-9:
            print(f"{task.id}, run {n}: NOT STARTED: ${spent:.2f} is spent or set aside, {len(new)} run(s) could take "
                  f"${wanted:.2f} more, and the total is ${self.total:.2f}", flush=True)
            new = []
            allowed = False
        else:
            allowed = True

        fresh = []
        for setup, old in new:
            row = {"task": task.id, "kind": task.kind, "setup": setup, "run": n, "state": "new", "session": str(uuid.uuid4()),
                   "folder": str(Path(tempfile.mkdtemp(prefix="work-")).resolve()),
                   "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                   "tries": [], "judged": [], "cost_usd": None, "not_counted": [], "wscontext": self.acc.plugin.version}
            fresh.append((row, old))

        def make(row: dict) -> None:
            acc, repo = self.own(task, row)
            row["base"] = prepare(acc, self.project, task, row["setup"], repo)

        try:
            self.side_by_side([lambda row=row: make(row) for row, _ in fresh])
        except BaseException:  # nothing was paid for these copies yet
            for row, _ in fresh:
                shutil.rmtree(row["folder"], ignore_errors=True)
            raise
        for _, old in fresh:
            if old:
                self.results.set_aside(old)
        self.side_by_side([lambda row=row: self.session(task, row, prompt(task, row["setup"]), BUDGET[task.kind])
                           for row, _ in fresh])
        rows += [row for row, _ in fresh]
        second = [row for row in rows if self.judge(task, row)]
        self.side_by_side([lambda row=row: self.session(task, row, SECOND.format(output=row["judged"][0]["output"]),
                                                        BUDGET[task.kind] - row["cost_usd"]) for row in second])
        for row in second:
            self.judge(task, row)
        for row in rows:
            self.finish(task, row)
        return allowed

    def judge(self, task: Task, row: dict) -> bool:
        """Judge the last try, once. True when a second one follows."""
        acc, repo = self.own(task, row)
        if len(row["judged"]) < len(row["tries"]):
            row["judged"].append(judge(acc, self.project, task, repo))
            self.results.save(row)
        if task.kind != "change" or row["judged"][-1]["right"] or len(row["tries"]) > 1 or row["not_counted"]:
            return False
        if BUDGET[task.kind] - (row["cost_usd"] or 0) < SMALLEST_TRY:
            row["note"] = "no money was left for a second try"
            return False
        return True

    def finish(self, task: Task, row: dict) -> None:
        acc, repo = self.own(task, row)
        right = [j["right"] for j in row["judged"]]
        row["outcome"] = "right at once" if right[0] else "right after one correction" if right[-1] else "wrong"
        if task.kind == "change":
            self.work(acc, task, row, repo)
        row["state"] = "done"
        self.results.save(row)
        cost = "?" if row["cost_usd"] is None else f"{row['cost_usd']:.2f}"
        print(f"{task.id}, {row['setup']}, run {row['run']}: {self.outcome(row)}; ${cost}, "
              f"{sum(t.get('seconds') or 0 for t in row['tries']) / 60:.1f} min", flush=True)
        if self.keep:
            print(f"  kept {row['folder']}")
        else:
            time.sleep(1)  # let detached workers finish writing
            shutil.rmtree(row["folder"], ignore_errors=True)


def plan_runs(tasks: list[Task], setups: list[str], numbers: list[int]) -> list[tuple[Task, int, list[str]]]:
    """Run 1 of all tasks, then run 2. The setup that starts first changes from group to group."""
    found = []
    for n in numbers:
        for i, task in enumerate(tasks):
            shift = (i + n - 1) % len(task.setups)
            order = [s for s in (*task.setups[shift:], *task.setups[:shift]) if s in setups]
            if order:
                found.append((task, n, order))
    return found


def play(runner: Runner, runs: list[tuple[Task, int, list[str]]], again: bool) -> int:
    check(not meaning_installed(runner.acc.plugin), "search by meaning is installed; a paid run needs it removed "
          "(`ctx meaning remove`)")
    runner.stopped = False
    try:
        complete = all([runner.group(task, n, setups, again) for task, n, setups in runs])
    finally:
        runner.stop()
    print(f"spent, repeated runs included: ${sum(map(charge, runner.results.all())):.2f}")
    return 0 if complete else 1


@contextlib.contextmanager
def alone(folder: Path):
    """Two paid starts at the same time would not see each other's money."""
    import fcntl  # not on Windows, where this script does not run
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Fail("another paid start of this script is running")
        yield


# --- --check -------------------------------------------------------------------------------------

class FreeAcc(Acc):
    """For the free modes: a session cannot start."""
    def claude_start(self, *args, **kwargs):
        raise Fail("a free mode of proof.py never starts a session")


def named_files(plan: str) -> list[str]:
    return [f for line in plan.splitlines() if line.startswith("**Files:**") for f in re.findall(r"`([^`]+)`", line)]


def rehearse(acc: Acc, task: Task, repo: Path) -> list[str]:
    """In a second copy: ctx is content, answers for the plan, and its hooks take an edit of the plan and a commit."""
    copy = repo.parent / "second"
    copy_tree(repo, copy)
    found, sid = [], str(uuid.uuid4())
    log = acc.store(copy) / "logs" / "hooks.jsonl"

    def hook(event: str, *args: str, **given) -> None:
        payload = {"session_id": sid, "cwd": str(copy), "transcript_path": "", "hook_event_name": event, **given}
        done = acc.run([*acc.plugin.ctx, "hook", event, *args], copy, stdin=json.dumps(payload))
        if done.returncode or done.stderr.strip():
            found.append(f"the hook {event} failed: {done.stderr.strip()[:300]}")

    def runs() -> list[dict]:
        return lines_of(log) if log.is_file() else []

    doctor = acc.ctx_json(copy, "doctor", code=None)
    # that no session ran here yet is what a fresh copy should say
    found += [f"ctx doctor: {c['check']}: {c['detail']}" for c in doctor["checks"] if c["status"] != "ok"
              and not (c["check"] == "claude code hooks" and c["detail"].startswith("no run recorded"))]
    before = len(runs())
    hook("SessionStart", source="startup")
    note = copy / (PLAN if task.kind == "change" else "docs/build-plan-check.md")
    if task.kind == "change":
        files = [f for f in named_files(note.read_text(encoding="utf-8")) if (copy / f).is_file()]
        said = acc.ctx(copy, "map", *files, code=None)
        if said.returncode or not any(f in said.stdout for f in files):
            found.append(f"ctx map gives no answer for {files}: {(said.stdout + said.stderr).strip()[:300]}")
    note.parent.mkdir(exist_ok=True)
    with note.open("a", encoding="utf-8") as f:
        f.write("\nA line for the check.\n")
    hook("PlanHint", "Edit", tool_name="Edit", tool_input={"file_path": str(note)}, permission_mode="dontAsk")
    acc.git(copy, "add", "-A")
    done = acc.run(["git", "commit", "-q", "-m", "Check the hooks"], copy)
    if done.returncode or re.search(r"(?i)error|traceback|not found", done.stderr):
        found.append(f"the commit failed: {done.stderr.strip()[:300]}")
    logged = runs()[before:]
    events = {str(r.get("event")).lower() for r in logged}
    found += [f"no run of {e} is logged" for e in ("sessionstart", "planhint", "git:post-commit") if e not in events]
    found += [f"{r.get('event')} failed: {r.get('error')}" for r in logged if r.get("ok") is False]
    return found


def check_copy(acc: Acc, project: Project, task: Task, setup: str, questions: list[Task],
               suites: threading.Semaphore) -> tuple[list[str], list[str]]:
    """Prepare one copy as a paid run would and prove it. Returns what was shown and what is wrong. The
    copy of one question serves all of them."""
    box = Path(tempfile.mkdtemp(prefix="work-", dir=acc.tmp)).resolve()
    acc = setup_acc(dataclasses.replace(acc, tmp=box), task, setup, guarded(project))
    repo = box / "repo"
    shown, wrong = [], []
    try:
        prepare(acc, project, task, setup, repo)
        shown.append("nothing from the cut or later" if task.cut else "no cut")
        shown.append("nothing of wscontext, no ctx on the path" if setup == "documents" else "plugins as wanted")
        if setup != "documents":
            wrong += rehearse(acc, task, repo)
            shown.append("doctor, map and hooks" if task.kind == "change" else "doctor and hooks")
            kit = loaded_plugins(acc, repo).get(KIT_ID)
            if setup == "kit":
                script = kit / "skills" / "run-build-plan" / "stage-checks.sh"
                # as in a session: the plugin's folder is on the path of its shell
                inside = {"PATH": f"{acc.env['PATH']}{os.pathsep}{acc.plugin.root / 'bin'}"}
                if acc.run(["sh", str(script), "ready"], repo, env=inside).returncode:
                    wrong.append("stage-checks.sh ready fails")
                shown.append("the kit is ready")
        if task.kind == "question":
            for q in questions:
                (repo / ANSWER).unlink(missing_ok=True)
                if judge(acc, project, q, repo)["right"]:
                    wrong.append(f"the check of {q.id} accepts a copy without an answer")
                (repo / ANSWER).write_text(q.answer, encoding="utf-8")
                if not judge(acc, project, q, repo)["right"]:
                    wrong.append(f"the check of {q.id} refuses its own answer")
            shown.append("each check refuses no answer and accepts its own")
        elif setup == "documents":  # the code is the same in all setups
            with suites:
                wrong += check_tests(acc, project, task, repo, shown)
        elif at := outside_sources(acc, project, repo):
            wrong.append(f"the environment loads code from outside the copy: {at}")
        else:
            shown.append("the code loads from the copy")
    except (Fail, OSError, subprocess.SubprocessError) as e:
        wrong.append(str(e))
    finally:
        time.sleep(0.5)
        shutil.rmtree(box, ignore_errors=True)
    return shown, wrong


def outside_sources(acc: Acc, project: Project, repo: Path) -> str:
    """The folders on the import path of the copy's Python that are not the copy's or the interpreter's own."""
    # resolved: the interpreter's folder may be reached through a link
    show = ("import os, sys; own = tuple(os.path.realpath(p) for p in (sys.base_prefix, sys.argv[1])); "
            "print('\\n'.join(p for p in sys.path if p and not os.path.realpath(p).startswith(own)))")
    done = acc.run([str(repo / project.venv / "bin" / "python"), "-c", show, str(repo)], repo)
    return done.stdout.strip() or done.stderr.strip()


def check_tests(acc: Acc, project: Project, task: Task, repo: Path, shown: list[str]) -> list[str]:
    wrong = []
    if at := outside_sources(acc, project, repo):
        wrong.append(f"the environment loads code from outside the copy: {at}")
    untouched = judge(acc, project, task, repo, hidden=False)
    if not untouched["suites"]:
        wrong.append(f"the project's own tests fail before the work: {untouched['output']}")
    before = judge(acc, project, task, repo)
    if before["hidden"]:
        wrong.append("the hidden tests pass before the work")
    acc.git(repo, "apply", str(task.folder / "solution.patch"))
    after = judge(acc, project, task, repo)
    if not after["right"]:
        wrong.append(f"the real change is not right: {after['output']}")
    shown.append("hidden tests fail before and pass with the real change" if not wrong else "tests: see below")
    return wrong


def check_all(acc: Acc, project: Project, tasks: list[Task]) -> int:
    """Every change and one question in each setup."""
    questions = [t for t in tasks if t.kind == "question"]
    jobs = [(t, s) for t in [*(t for t in tasks if t.kind == "change"), *questions[:1]] for s in t.setups]
    red = 0
    suites = threading.Semaphore(AT_ONCE)
    with ThreadPoolExecutor(2 * AT_ONCE) as pool:
        for (task, setup), (shown, wrong) in zip(jobs, pool.map(lambda j: check_copy(acc, project, *j, questions, suites), jobs)):
            name = task.id if task.kind == "change" else f"questions ({len(questions)})"
            print(f"{'RED ' if wrong else 'ok  '} {name:18} {setup:10} {'; '.join(shown)}", flush=True)
            for w in wrong:
                print("       " + w.replace("\n", "\n       "), flush=True)
            red += bool(wrong)
    if meaning_installed(acc.plugin):
        print("NOTE search by meaning is installed: everything else was checked, and a paid run is refused until it is removed")
    print(f"\n{len(jobs) - red} of {len(jobs)} copies are as they should be; no session was started")
    return 1 if red else 0


# --- --dry-run -----------------------------------------------------------------------------------

def print_plan(project: Project, results: Results, runs: list[tuple[Task, int, list[str]]], total: float | None) -> None:
    acc = FreeAcc(Path("<tmp>"), None, MODEL, 0, clean_env())
    guard = guarded(project)
    count = most = 0
    print("in this order; the runs of one line go at the same time, the first one starts first:")
    for task, n, setups in runs:
        states = []
        for s in setups:
            row = results.read(task.id, s, n)
            states.append(s + (f" (saved: {'not counted' if row.get('not_counted') else row['state']})" if row else ""))
            count, most = count + (row is None), most + (BUDGET[task.kind] if row is None else 0)
        print(f"  run {n}  {task.id:18} {', '.join(states)}")
    spent = sum(map(charge, results.all()))
    print(f"\n{count} new run(s), at most ${most:.2f} by their limits, not an estimate: ${BUDGET['change']:.0f} for a change with "
          f"its second try, ${BUDGET['question']:.0f} for a question\nsaved runs count for ${spent:.2f}"
          + ("" if total is None else f"; the total limit is ${total:.2f}, so "
             + ("all fit" if spent + most <= total + 1e-9 else "NOT ALL OF THEM START")))
    print(f"model {MODEL}; a session may take {LIMIT['change'] // 60} minutes for a change and {LIMIT['question'] // 60} for a question")
    for kind in ("change", "question"):
        task = next((t for t, _, _ in runs if t.kind == kind), None)
        for setup in [s for s in SETUPS if task and any(t.kind == kind and s in ss for t, _, ss in runs)]:
            mine = setup_acc(acc, task, setup, guard)
            print(f"\n{kind}, {setup}: run in the copy, prompt on stdin:\n  "
                  + shlex.join(mine.claude_cmd("<session-id>", False, tools(task, setup)))
                  + "\n  prompt: " + prompt(task, setup).replace("\n", "\n          "))
    if any(t.kind == "change" for t, _, _ in runs):
        print("\na second try continues the session (--resume <session-id>) with what is left of the limit, and this prompt:\n  "
              + SECOND.format(output=f"<the last {TAIL} characters>").replace("\n", "\n  "))
    print("\nnothing run")


# --- the report ----------------------------------------------------------------------------------

def right_at_once(rows: list[dict]) -> int:
    return sum(r["outcome"] == "right at once" for r in rows)


def tokens(rows: list[dict]) -> int:
    return sum(r["figures"]["tokens_with_agents"] or 0 for r in rows)


def verdict(kind: str, before: list[dict], after: list[dict], runs: int, cost_counts: bool = True) -> str:
    """The rule of § 8 for two finished setups. With one run of each task the limits are halved, rounded up."""
    limit = math.ceil(MORE_CORRECT[kind] * runs / RUNS)
    more = right_at_once(after) - right_at_once(before)
    old, new = tokens(before), tokens(after)
    if more >= limit:
        return "it helps with this kind of work"
    if -more >= limit:
        return "it harms"
    if cost_counts and old and new * 100 <= old * (100 - FEWER_TOKENS):
        return "it saves cost, not errors"
    if cost_counts and old and new * 100 >= old * (100 + FEWER_TOKENS):
        return "it harms: it costs more, without fewer errors"
    return "no help was shown"


def report(tasks: list[Task], rows: list[dict], runs: int) -> str:
    current = {(r["task"], r["setup"], r["run"]): r for r in rows if not r.get("repeated")}
    counted = {k: r for k, r in current.items() if r["state"] == "done" and not r["not_counted"]}
    planned = [(t, s, n) for t in tasks for s in t.setups for n in range(1, runs + 1)]
    missing = [(t.id, s, n) for t, s, n in planned if (t.id, s, n) not in counted]
    out = ["# The proof: the same tasks in three setups", "",
           f"{len(planned) - len(missing)} of {len(planned)} agreed runs are counted. All saved runs, repeated ones included, "
           f"count for ${sum(map(charge, rows)):.2f}. Local only: it names tasks of a private repository.", ""]

    def pick(kind: str, setup: str) -> list[dict]:
        return [counted[t.id, s, n] for t, s, n in planned if t.kind == kind and s == setup and (t.id, s, n) in counted]

    for kind in ("change", "question"):
        mine = [t for t in tasks if t.kind == kind]
        if not mine:
            continue
        out += [f"## {'Changes' if kind == 'change' else 'Questions'}", ""]
        setups = mine[0].setups
        groups = {s: pick(kind, s) for s in setups}
        out += ["| | " + " | ".join(setups) + " |", "|---" * (len(setups) + 1) + "|"]

        def line(name: str, value) -> None:
            out.append(f"| {name} | " + " | ".join(str(value(groups[s])) for s in setups) + " |")

        line("Counted runs", len)
        line("Right at once", right_at_once)
        if kind == "change":
            line("Right after one correction", lambda g: sum(r["outcome"] == "right after one correction" for r in g))
        line("Wrong", lambda g: sum(r["outcome"] == "wrong" for r in g))
        if kind == "change":
            line("Files missed", lambda g: sum(len(r["files_missed"]) for r in g))
            line("Names left in documents", lambda g: sum(len(r["documents_wrong"]) for r in g))
        line("Tokens, agents included", lambda g: f"{tokens(g):,}")
        line("Minutes", lambda g: f"{sum(t['seconds'] for r in g for t in r['tries']) / 60:.0f}")
        line("Cost", lambda g: f"${sum(r['cost_usd'] or 0 for r in g):.2f}")
        line("Runs with a `ctx` call", lambda g: sum(bool(r["ctx"]) for r in g))
        for hint in ("brief", "plan hint", "commit notice"):
            line(f"Runs with a {hint}", lambda g: sum(any(h["kind"] == hint for h in r["hints"]) for r in g))
        out.append("")
        gaps = {s: sum(m[1] == s and any(t.id == m[0] for t in mine) for m in missing) for s in setups}
        pairs = [("Does wscontext help?", "documents", "wscontext", True)]
        if kind == "change":
            pairs.append(("Does the kit help, on top of wscontext?", "wscontext", "kit", False))
        for question, a, b, cost in pairs:
            answer = (f"not decided, {gaps[a] + gaps[b]} run(s) are missing" if gaps[a] + gaps[b]
                      else verdict(kind, groups[a], groups[b], runs, cost))
            out.append(f"- **{question}** {answer[0].upper() + answer[1:]}.")
        out.append("")

    out += ["## Every run", "",
            "| Task | Setup | Run | Result | Files missed | Names left in documents | Tokens | Minutes | Cost | `ctx` calls | Hints |",
            "|---" * 11 + "|"]
    for t, s, n in planned:
        r = current.get((t.id, s, n))
        if r is None or r["state"] != "done":
            out.append(f"| {t.id} | {s} | {n} | **MISSING{'' if r is None else ', ' + r['state']}** " + "| " * 7 + "|")
            continue
        figures = r.get("figures") or {}
        cost = "?" if r["cost_usd"] is None or r.get("price_open") else f"${r['cost_usd']:.2f}"
        out.append(f"| {t.id} | {s} | {n} | " + " | ".join([
            "**not counted**" if r["not_counted"] else r["outcome"] + (f" ({r['note']})" if r.get("note") else ""),
            ", ".join(r.get("files_missed") or []) or "-", "; ".join(r.get("documents_wrong") or []) or "-",
            f"{figures.get('tokens_with_agents') or 0:,}", f"{sum(x.get('seconds') or 0 for x in r['tries']) / 60:.1f}", cost,
            str(len(r.get("ctx") or [])), ", ".join(h["kind"] for h in r.get("hints") or []) or "-"]) + " |")
    left = [r for r in rows if r.get("not_counted")]
    if left:
        out += ["", "## Not counted", ""]
        out += [f"- {r['task']}, {r['setup']}, run {r['run']}" + (" (repeated since)" if r.get("repeated") else "")
                + f": {'; '.join(r['not_counted'])}" for r in left]
    out += ["", "## Hints and what Claude did next", "",
            "Whether a hint was used, or led to an error, is for a reader to say.", ""]
    for r in rows:
        name = f"{r['task']}, {r['setup']}, run {r['run']}" + (" (repeated since)" if r.get("repeated") else "")
        got = {k: sum(h["kind"] == k for h in r.get("hints") or []) for k in ("brief", "plan hint", "commit notice")}
        if r.get("hints_given") and r["hints_given"] != got:
            out += [f"**{name}:** the product counted {r['hints_given']}, and Claude got {got}.", ""]
        for h in r.get("hints") or []:
            out += [f"### {name}: {h['kind']}" + (f", agent {h['agent']}" if h["agent"] else ""), "", "````text", h["text"], "````", "",
                    *(f"{i}. {s}" for i, s in enumerate(h["next"], 1)), ""]
    out += ["## `ctx` calls", ""]
    for r in rows:
        for c in r.get("ctx") or []:
            out += [f"### {r['task']}, {r['setup']}, run {r['run']}" + (", failed" if c["failed"] else ""), "",
                    "````text", f"$ {c['command']}", c["output"], "````", ""]
    return "\n".join(out) + "\n"


# --- main ----------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="free: prepare and prove every copy, and run every check")
    mode.add_argument("--dry-run", action="store_true", help="free: print the runs and the commands")
    mode.add_argument("--report", action="store_true", help="free: write report.md from the saved runs")
    parser.add_argument("--only", metavar="A,B", help="only these changes and questions")
    parser.add_argument("--setup", metavar="A,B", help=f"only these of {', '.join(SETUPS)}")
    parser.add_argument("--run", type=int, choices=range(1, RUNS + 1), help="only this run of each task")
    parser.add_argument("--runs", type=int, choices=range(1, RUNS + 1), default=RUNS,
                        help="with --report: how many runs of each task were agreed (default %(default)s)")
    parser.add_argument("--again", action="store_true", help="repeat the chosen runs that were not counted")
    parser.add_argument("--max-total-usd", type=float, metavar="N",
                        help="start no run that could pass this sum, saved runs included; a paid start needs it")
    parser.add_argument("--keep", action="store_true", help="keep the copies of the paid runs")
    parser.add_argument("--dir", type=Path, default=PROOF, help="the folder with the tasks (default: eval/proof)")
    args = parser.parse_args(argv)
    free = args.check or args.dry_run or args.report
    if not free and args.max_total_usd is None:
        parser.error("a paid start needs --max-total-usd; --check, --dry-run and --report are free")
    folder = args.dir.resolve()
    results = Results(folder / "results")
    try:
        project, tasks = load(folder)
        chosen = bm.select(tasks, args.only)
        setups = [s.strip() for s in args.setup.split(",")] if args.setup else list(SETUPS)
        check(set(setups) <= set(SETUPS), f"unknown setup in {args.setup}; there are {', '.join(SETUPS)}")
        runs = plan_runs(chosen, setups, [args.run] if args.run else list(range(1, RUNS + 1)))
        if args.dry_run:
            print_plan(project, results, runs, args.max_total_usd)
            return 0
        if args.report:
            path = folder / "report.md"
            path.write_text(report(tasks, results.all(), args.runs), encoding="utf-8")
            print(f"report: {path}")
            return 0
        for tool in ("git", "claude"):
            check(shutil.which(tool), f"{tool} is not on PATH")
        plugin = locate_plugin(None, None)
        print(f"wscontext {plugin.version} at {plugin.root}", flush=True)
        if args.check:
            with tempfile.TemporaryDirectory(prefix="check-", ignore_cleanup_errors=True) as tmp:
                return check_all(FreeAcc(Path(tmp).resolve(), plugin, MODEL, 0, clean_env()), project, chosen)
        # a stopped background task gets this signal: the sessions must stop with it
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        with alone(results.dir):
            return play(Runner(Acc(Path(tempfile.gettempdir()), plugin, MODEL, 0, clean_env()), project, results,
                               args.max_total_usd, args.keep), runs, args.again)
    except Fail as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nstopped; the saved runs stay", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
