"""Stage-7 acceptance run: docs/hist/wscontext-phase-7.md §10, §12 and §13 against the code of this working tree.

    .venv/bin/python acceptance/stage7.py [--only NAME ...] [--no-claude] [--list] [--keep]
                                          [--model NAME] [--max-budget-usd N] [--installed]

Not part of the offline suite (pytest never collects `acceptance/`). Each scenario is isolated as in
`stage5.py`: its own temporary folder, HOME, CLAUDE_CONFIG_DIR, Git config and plugin data folder,
and its own copy of the working tree. `share_both_ways` has two of each, one for each clone. The
scenarios run at the same time, except those of `ALONE`: they check what a hook printed within its
time budget, so they run one after the other, after the rest.

The 0.8.0 code is `git archive` of the tag `v0.8.0`.

`plan_mode` is the only scenario that spends API usage. Its headless session runs in an empty config
folder, so it sees no login: export CLAUDE_CODE_OAUTH_TOKEN (`claude setup-token`) or
ANTHROPIC_API_KEY for the run. It installs the plugin with the README's commands, as `first_answer`
of `stage5.py` does. With `--installed` it uses the plugin and the login of this machine instead, as
`stage1.py` does; Claude Code then keeps the plan file and the transcript in the real config folder.
`--no-claude` skips it. Run it with `--keep`: a kept transcript can be read
again without paying for another session.
"""

import argparse
import json
import os
import shlex
import shutil
import sqlite3
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path

from stage1 import CLAUDE_TIMEOUT, Fail, check, init_repo, locate_plugin, wait_for
from stage2 import doctor_item, hook, push_session, shared_repo
from stage3 import commit_all, write
from stage4 import new_repo, run_session
from stage4_sync import new_sid, wait_history, wait_remote
from stage5 import (AUTH_VARS, INSTALL_HEADING, README, ROOT, Box, Plugin, Scenario, claude_plugin, copy_tree,
                    export_commit, installed, local_marketplace, make_box, nothing_installed, own_processes,
                    plugin_commands, plugin_version, real_config_dirs, real_home, run_one, select, session_cost, settle,
                    uv_dirs)
from stage6 import history_files, output, peer_of, quiet, session_of, shown, store_counts, use

OLD_TAG = "v0.8.0"
# the version the removed commands must name: what their message says, not what the manifest holds
REMOVED_IN = "0.9.0"
# these check a hook's output, which a loaded machine could lose to the hook's time budget
ALONE = {"hint_once", "hint_no_graph", "plan_mode"}
HINT_START = "files this plan does not name"
PLAN_TEXT = "Change how invoice totals are rounded in billing/totals.py.\n"
# the two steps the paid session takes: no file names in the first, so only the `Edit` can give the hint
FIRST_LINE = "Change how invoice totals are rounded."
SECOND_LINE = "Files that change: billing/totals.py"
PROMPT = f"""This checks one tool, so follow these steps exactly and do nothing else.

1. Use the Write tool to create the plan file that plan mode names, with exactly this one line as its content:
{FIRST_LINE}
2. Then use the Edit tool on the same plan file to add this second line below the first one:
{SECOND_LINE}
3. Then reply with the plan as text, in at most five lines.

Do not read other files, do not start agents and do not call ExitPlanMode."""
PAID_MODEL = "haiku"


# --- helpers -----------------------------------------------------------------------------------

def old_code(acc: Box) -> Path:
    found = acc.git(ROOT, "rev-parse", "-q", "--verify", f"refs/tags/{OLD_TAG}^{{commit}}", ok=False)
    check(found, f"this clone has no tag {OLD_TAG}")
    root = export_commit(found, acc.tmp / "old")
    check(plugin_version(root) == OLD_TAG[1:], f"{OLD_TAG} holds version {plugin_version(root)}")
    return root


def commit(acc: Box, repo: Path, message: str, files: dict[str, str]) -> None:
    """A person's commit of these files."""
    for rel, text in files.items():
        write(repo, rel, text)
    commit_all(acc, repo, message)


def graph_path(acc: Box, repo: Path) -> Path:
    return acc.store(repo) / "index" / "graph.db"


def graph_rows(path: Path, sql: str) -> list[tuple] | None:
    """Rows of the graph as it is, read without any command; None while it is not there to be read."""
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as conn:
            return conn.execute(sql).fetchall()
    except sqlite3.Error:
        return None


def graph_meta(path: Path) -> dict[str, str]:
    return dict(graph_rows(path, "SELECT key, value FROM meta") or [])


def wait_graph(acc: Box, repo: Path) -> None:
    """Wait, without a graph command, until the graph is complete at `HEAD` and no worker holds it."""
    path, head = graph_path(acc, repo), acc.git(repo, "rev-parse", "HEAD")
    wait_for(lambda: not path.with_name("graph.worker").exists() and graph_meta(path).get("cochange_head") == head,
             f"the graph of {repo.name} to be built up to {head[:12]} in the background")


def log_entries(acc: Box, repo: Path, event: str) -> list[dict]:
    """The lines of one event in the hooks log, oldest first."""
    try:
        lines = (acc.store(repo) / "logs" / "hooks.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [entry for line in lines if (entry := json.loads(line)).get("event") == event]


def has_symbol(acc: Box, repo: Path, name: str) -> bool:
    return bool(graph_rows(graph_path(acc, repo), f"SELECT 1 FROM symbols WHERE name = '{name}'"))


def set_up(acc: Box, name: str) -> Path:
    """A repository set up with `ctx init`, its setup files committed."""
    repo = new_repo(acc, name)
    commit_all(acc, repo, "wscontext setup")
    return repo


def pair_repo(acc: Box, name: str) -> Path:
    """`billing/totals.py` and `billing/report.py` changed in the same three commits, with the
    README: a plan that names the first one gets a hint for the second."""
    repo = set_up(acc, name)
    for i in (1, 2, 3):
        commit(acc, repo, f"round totals {i}", {
            "billing/totals.py": f"def total(rows):\n    return round(sum(rows), {i})\n",
            "billing/report.py": f"def report(rows):\n    return 'total {i}'\n",
            "README.md": f"# billing {i}\n"})
    settle(acc, repo)
    wait_graph(acc, repo)
    return repo


def hint_command(acc: Box, tool: str) -> str:
    """The command of the waiting `PostToolUse` entry for `tool`, as the plugin's `hooks.json` has it."""
    hooks = json.loads((acc.plugin.root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    handlers = hooks["PostToolUse"][1]["hooks"]
    found = [h["command"] for h in handlers if h.get("if", "").startswith(f"{tool}(")]
    check(len(found) == 1, f"hooks.json has no one waiting handler for {tool}: {handlers}")
    return found[0]


def plan_hook(acc: Box, repo: Path, sid: str, tool: str, path: Path, mode: str = "plan") -> str:
    """Run the hint's hook command line as Claude Code does after `tool` wrote `path`; returns the
    text for Claude, empty when there is none. A silent hook must have logged a run that worked."""
    before = len(log_entries(acc, repo, "PlanHint"))
    payload = {"session_id": sid, "cwd": str(repo), "transcript_path": "", "hook_event_name": "PostToolUse",
               "permission_mode": mode, "tool_name": tool, "tool_input": {"file_path": str(path)},
               "tool_response": {"success": True}}
    done = acc.run(["sh", "-c", hint_command(acc, tool)], repo, stdin=json.dumps(payload),
                   env={"CLAUDE_PLUGIN_ROOT": acc.plugin.root.as_posix(),
                        "CLAUDE_PLUGIN_DATA": acc.plugin.data.as_posix()})
    check(done.returncode == 0, f"the hint hook exited {done.returncode}: {output(done)[:400]}")
    runs = log_entries(acc, repo, "PlanHint")[before:]
    check(len(runs) == 1 and runs[0]["ok"] and runs[0]["ms"] < 2000,
          f"the hint hook did not log one good run within its 2000 ms: {runs}")
    if not done.stdout.strip():
        return ""
    said = json.loads(done.stdout)["hookSpecificOutput"]
    check(said["hookEventName"] == "PostToolUse", f"the hint names the event {said['hookEventName']}")
    return said["additionalContext"]


def check_hint(text: str) -> None:
    for part in (HINT_START, "A suggestion, not a rule.",
                 "- billing/report.py: changed together with billing/totals.py in 3 of its 3 commits",
                 "Full map: ctx map billing/totals.py"):
        check(part in text, f"the hint lacks {part!r}: {text!r}")


def plan_run(entries: list[dict]) -> str:
    """What the transcript of the paid session must show: one hint, given for the `Edit` of the plan
    after a `Write` that named no file, and in Claude's context before its final answer."""
    uses: dict[str, tuple[int, str, dict]] = {}
    hints, answers, kinds = [], [], set()
    for at, entry in enumerate(entries):
        if entry.get("isSidechain"):
            continue
        attached = entry.get("attachment") or {}
        if entry.get("type") == "attachment":
            kinds.add(f"{attached.get('type')}:{attached.get('hookName')}")
            if attached.get("type") == "hook_additional_context":
                content = attached.get("content")
                text = "\n".join(content) if isinstance(content, list) else str(content)
                if HINT_START in text:
                    hints.append((at, attached.get("toolUseID"), text))
        if entry.get("type") == "assistant":
            content = entry.get("message", {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_use":
                    uses[block["id"]] = (at, block.get("name", "?"), block.get("input") or {})
                elif block.get("type") == "text" and block.get("text", "").strip():
                    answers.append(at)
    called = [f"{name} {given.get('file_path', '')}".strip() for _, name, given in uses.values()]
    check(len(hints) == 1, f"{len(hints)} hints reached Claude, wanted one; it called {called}; the transcript "
          f"has these attachments: {sorted(kinds)}")
    at, use_id, text = hints[0]
    before = [u for u in uses.values() if u[0] < at]
    check(use_id in uses or before, "the hint follows no tool call")
    _, tool, given = uses[use_id] if use_id in uses else before[-1]
    plan = given.get("file_path", "")
    check(tool == "Edit" and plan.endswith(".md"), f"the hint answers {tool} {plan}, not the Edit of the plan: {called}")
    written = [i.get("content", "") for _, name, i in uses.values()
               if name == "Write" and i.get("file_path") == plan]
    check(written and "totals.py" not in written[0],
          f"the plan was not first written without file names, so the Edit handler was not shown: {written[:1]}")
    for part in ("- billing/report.py:", "ctx map billing/totals.py"):
        check(part in text, f"the hint lacks {part!r}: {text!r}")
    check(answers and answers[-1] > at, "the hint did not reach Claude before its final answer")
    return f"one hint after the Edit of {Path(plan).name}, before the final answer"


# --- scenarios ---------------------------------------------------------------------------------

def outside_calls(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "calls")
    write(repo, "textlib/__init__.py", "")
    commit_all(acc, repo, "a package")
    body = "def find(text):\n    return {}('a', text)\n"
    sids = {}
    for rel, text in (("textlib/search.py", "def search(pattern, text):\n    return pattern in text\n"),
                      ("app/outside.py", "import re\n\n\n" + body.format("re.search")),
                      ("app/package.py", "from elsewhere import search\n\n\n" + body.format("search")),
                      ("app/inside.py", "from textlib.search import search\n\n\n" + body.format("search"))):
        sids[rel] = new_sid("oc")
        run_session(acc, repo, sids[rel], f"Write {rel}.", files={rel: text})
    settle(acc, repo)
    wait_graph(acc, repo)

    doc = acc.ctx_json(repo, "--full", "map", "textlib/search.py")
    check(not doc["flags"], f"the map is not complete: {doc['flags']}")
    files = {r["id"]: r for r in doc["results"] if r["type"] == "file"}
    check("app/inside.py" in files and files["app/inside.py"]["imports"] ==
          [{"path": "textlib/search.py", "calls": ["search"]}], f"the map misses the real call: {files}")
    wrong = {"app/outside.py", "app/package.py"} & set(files)
    check(not wrong, f"the map links a call into other code to the project's search(): {sorted(wrong)}")
    for target in ("textlib/search.py#search", "#search"):
        said = acc.ctx(repo, "--full", "why", target).stdout
        check(sids["textlib/search.py"] in said, f"ctx why {target} does not show the session that wrote it: {said[:500]}")
        wrong = [rel for rel in ("app/outside.py", "app/package.py") if sids[rel] in said or rel in said]
        check(not wrong, f"ctx why {target} links {wrong} to the project's search(): {said[:800]}")
    return "re.search() and a package's search() are not linked in the map or ctx why; the real call is"


def map_sections(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "map")
    commit(acc, repo, "core", {"core.py": "def load():\n    return 0\n"})
    call = "from core import load\n\n\ndef {}():\n    return load()\n"
    importers = [f"importer_{i:02}.py" for i in range(12)]
    tests = ["tests/test_core.py", *(f"tests/test_other_{i}.py" for i in range(5))]
    commit(acc, repo, "users of core", {
        **{rel: call.format(f"use{i}") for i, rel in enumerate(importers)},
        **{rel: call.format(f"test_{i}") for i, rel in enumerate(tests)}})
    sids = []
    for i in range(1, 7):
        sids.append(new_sid("ms"))
        run_session(acc, repo, sids[-1], f"Tune how core loads, step {i}.", files={
            "core.py": f"def load():\n    return {i}\n", "friend.py": f"LEVEL = {i}\n",
            "both.py": call.format(f"both{i}"), "notes.md": f"core.py step {i}\n"})
    settle(acc, repo)
    wait_graph(acc, repo)

    def mapped(*args: str) -> tuple[dict, dict[str, list[str]]]:
        doc = acc.ctx_json(repo, *args, "map", "core.py")
        check(not doc["flags"], f"the map is not complete: {doc['flags']}")
        found = {kind: [r["id"] for r in doc["results"] if r["type"] == kind] for kind in ("file", "test", "session")}
        check([r["id"] for r in doc["results"]] == [*found["file"], *found["test"], *found["session"]],
              f"the sections are not files, tests, sessions: {doc['results']}")
        return doc, found

    started = {sid: json.loads((acc.store(repo) / "records" / "sessions" / f"{sid}.json").read_text())["started_at"]
               for sid in sids}

    def newest(found: list[str]) -> None:
        dates = [started[sid] for sid in found]
        left = [started[sid] for sid in sids if sid not in found]
        check(dates == sorted(dates, reverse=True) and all(d <= min(dates) for d in left),
              f"the sessions are not the newest first: {dates}, left out {left}")

    all_files = ["both.py", "friend.py", *importers]
    doc, found = mapped()
    check(found["file"] == all_files[:10], f"files: {found['file']}")
    check(found["test"][:1] == ["tests/test_core.py"] and len(found["test"]) == 5 and set(found["test"]) <= set(tests),
          f"tests: {found['test']}")
    check(len(found["session"]) == 5, f"sessions: {found['session']}")
    newest(found["session"])
    check(doc["left_out"] == {"files": 4, "tests": 1, "sessions": 1}, f"left out: {doc['left_out']}")

    said = acc.ctx(repo, "map", "core.py").stdout
    in_text = [line.split("]")[0].split(" ", 1)[1] for line in said.splitlines()
               if line.startswith(("[file ", "[test ", "[session "))]
    check(in_text == [r["id"] for r in doc["results"]], f"text and JSON differ: {in_text}")
    together = "changed together with `core.py` in 6 of its 7 commits"
    imports = "imports `core.py` and calls `load()`"
    for part in (f"[file both.py] {together}; {imports}", f"[file friend.py] {together}\n",
                 f"[file importer_00.py] {imports}", f"ctx show {found['session'][0]}",
                 "Tune how core loads, step", "Left out: 4 files, 1 test, 1 session."):
        check(part in said, f"ctx map core.py lacks {part!r}: {said}")
    check("notes.md" not in said and "README" not in said, f"the map suggests a document: {said}")

    doc, found = mapped("--full")
    check(found["file"] == all_files and sorted(found["test"]) == sorted(tests)
          and sorted(found["session"]) == sorted(sids), f"--full: {found}")
    newest(found["session"])
    check(not any(doc["left_out"].values()), f"--full left out {doc['left_out']}")
    doc, found = mapped("--limit", "2")
    check([len(v) for v in found.values()] == [2, 2, 2]
          and doc["left_out"] == {"files": 12, "tests": 4, "sessions": 4}, f"--limit 2: {found} {doc['left_out']}")
    return ("both signals listed once and first, then importers; tests apart; sessions newest first; "
            "10, 5 and 5 with the rest counted; --full, --limit and --json agree")


def init_builds_graph(acc: Box) -> str:
    acc.build_env()
    repo = acc.repo("init")
    commit(acc, repo, "code", {"billing/totals.py": "def total(rows):\n    return sum(rows)\n"})
    check(not graph_path(acc, repo).exists(), "a graph is there before ctx init")
    said = acc.ctx(repo, "init").stdout
    check("The code graph is built in the background." in said, f"init does not say so: {said[-500:]}")
    wait_graph(acc, repo)
    check(has_symbol(acc, repo, "total"), "the graph lacks the function of the repository")
    settle(acc, repo)
    runs = log_entries(acc, repo, "worker:graph")
    check(runs and all(r["ok"] for r in runs), f"the graph worker: {runs}")
    item = doctor_item(acc, repo, "code graph")
    check(item["status"] == "ok" and "0 stale files" in item["detail"], f"doctor: {item}")
    return "after ctx init the graph was there without a graph command; doctor calls it current"


def commit_keeps_current(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "current")
    commit(acc, repo, "code", {"billing/totals.py": "def total(rows):\n    return sum(rows)\n"})
    wait_graph(acc, repo)
    check(has_symbol(acc, repo, "total") and not has_symbol(acc, repo, "fresh"), "the graph before the commit")
    commit(acc, repo, "a new function", {"billing/fresh.py": "def fresh():\n    return 1\n"})
    wait_graph(acc, repo)
    check(has_symbol(acc, repo, "fresh"), "the graph lacks the committed function")
    settle(acc, repo)
    item = doctor_item(acc, repo, "code graph")
    check(item["status"] == "ok" and "0 stale files" in item["detail"] and "behind" not in item["detail"],
          f"doctor: {item}")
    return "a commit left the graph current without a graph command"


def hint_once(acc: Box) -> str:
    acc.build_env()
    repo = pair_repo(acc, "once")
    sid = new_sid("ho")
    plan = acc.config / "plans" / "quiet-river.md"  # a plan by its mode and folder, not by its name
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text(PLAN_TEXT)
    check_hint(plan_hook(acc, repo, sid, "Write", plan))
    plan.write_text(PLAN_TEXT + "Also update the callers of billing/totals.py.\n")
    again = [plan_hook(acc, repo, sid, "Edit", plan), plan_hook(acc, repo, sid, "Write", plan)]
    check(again == ["", ""], f"a second hint for the same plan: {again}")
    for rel in ("README.md", "docs/architecture.md"):
        write(repo, rel, PLAN_TEXT)
        said = plan_hook(acc, repo, sid, "Write", repo / rel, mode="default")
        check(not said, f"a hint for {rel}: {said}")
    write(repo, "my-Plan.md", PLAN_TEXT)  # the same text and session, so only the plan rule kept the others silent
    check_hint(plan_hook(acc, repo, sid, "Write", repo / "my-Plan.md", mode="default"))
    listed = acc.ctx_json(repo, "map", "billing/totals.py")["results"]
    check(any(r["id"] == "billing/report.py" for r in listed), f"the command of the hint: {listed}")
    settle(acc, repo)
    return "one hint for a plan, none for its second edit, a README or an architecture document"


def hint_no_graph(acc: Box) -> str:
    acc.build_env()
    repo = pair_repo(acc, "nograph")
    path = graph_path(acc, repo)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    runs = len(log_entries(acc, repo, "worker:graph"))
    sid = new_sid("hn")
    plan = repo / "plan.md"
    plan.write_text(PLAN_TEXT)
    said = plan_hook(acc, repo, sid, "Write", plan)
    check(not said, f"a hint without a graph: {said}")
    wait_graph(acc, repo)
    built = wait_for(lambda: log_entries(acc, repo, "worker:graph")[runs:], "the log of the graph worker")
    check(built[-1]["ok"], f"the graph worker: {built}")
    check_hint(plan_hook(acc, repo, sid, "Edit", plan))  # the silent run left no mark
    settle(acc, repo)
    return "without a graph no hint; the hook started the build, and the next edit of the plan got the hint"


def removed_commands(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "removed")
    for name, args in (("code", ["total"]), ("impact", ["billing/totals.py#total"])):
        for flags in ([], ["--json"]):
            done = acc.ctx(repo, *flags, name, *args, code=2)
            said = json.loads(done.stdout)["error"] if flags else done.stderr
            check(f"`ctx {name}` was removed in {REMOVED_IN}." in said and "`ctx map <file>...`" in said
                  and "Traceback" not in output(done), f"ctx {name}: {output(done)[:400]}")
    settle(acc, repo)
    return f"ctx code and ctx impact say they were removed in {REMOVED_IN} and name ctx map"


def update_keeps_data(acc: Box) -> str:
    new_root, old_root = acc.plugin.root, old_code(acc)
    use(acc, old_root)
    bare, repo = shared_repo(acc, "kept")
    first, second, empty = new_sid("up"), new_sid("up"), new_sid("up")
    run_session(acc, repo, first, "Payment retries with backoff.",
                files={"first.py": "def attempts():\n    return 5\n"})
    sha = run_session(acc, repo, second, "Round invoice totals half to even.",
                      files={"second.py": "ROUNDING = 'half-even'\n"})
    hook(acc, repo, "SessionStart", empty, source="startup")
    hook(acc, repo, "SessionEnd", empty)
    wait_history(acc, repo, second, sha)
    push_session(acc, repo, second)
    wait_remote(acc, bare, second, True)
    acc.ctx(repo, "code", "attempts")  # 0.8.0 builds its graph at the first graph command
    settle(acc, repo)
    old_format = int(graph_meta(graph_path(acc, repo))["schema_version"])
    before, history = store_counts(acc, repo), history_files(acc, repo)
    check({first, second, empty} <= before["sessions"] and len(before["links"]) >= 2,
          f"the {OLD_TAG} store is not what the scenario needs: {shown(before)}")

    use(acc, new_root)
    for args in (("sessions",), ("stats",), ("doctor",), ("find", "payment", "retries"),
                 ("why", "first.py:1"), ("rebuild", "--index"), ("sync",)):
        quiet(acc, repo, *args)
    settle(acc, repo)
    after = store_counts(acc, repo)
    for key in before:
        check(before[key] == after[key], f"after the update the {key} differ: {len(before[key])} before, "
              f"{len(after[key])} after; gone {str(before[key] - after[key])[:300]}")
    check(history <= history_files(acc, repo), f"gone from the history ref: {history - history_files(acc, repo)}")
    check(session_of(acc, repo, "first.py") == {first}, "ctx why first.py lost its session")

    # §10: the new format is built by itself, at a session start, without `ctx rebuild` or a graph command
    check(int(graph_meta(graph_path(acc, repo))["schema_version"]) == old_format,
          "the graph changed before a session start, so this would prove nothing")
    third = new_sid("up")
    hook(acc, repo, "SessionStart", third, source="startup")
    wait_for(lambda: int(graph_meta(graph_path(acc, repo)).get("schema_version", 0)) > old_format,
             "the session start to rebuild the graph")
    settle(acc, repo)
    run_session(acc, repo, third, "A session after the update.", files={"third.py": "AFTER = True\n"})
    push_session(acc, repo, third)
    wait_remote(acc, bare, third, True)
    settle(acc, repo)
    later = store_counts(acc, repo)
    check(later["sessions"] == before["sessions"] | {third} and len(later["links"]) == len(before["links"]) + 1,
          f"after a new session: {shown(later)}, wanted one session and one link more than {shown(before)}")
    said = quiet(acc, repo, "map", "first.py")
    check(f"ctx show {first}" in said, f"ctx map does not show the old session: {said[:500]}")
    return (f"store made by {OLD_TAG} code: {len(before['sessions'])} sessions and {len(before['links'])} links, the "
            "same after the update; a session start rebuilt the graph; a new session was linked without a second init")


def share_both_ways(acc: Box) -> str:
    """`acc` is the teammate who stays on 0.8.0; `peer` works on 0.8.0, updates, and goes on."""
    peer = peer_of(acc)
    new_root, peer.plugin.root = peer.plugin.root, old_code(peer)
    use(acc, old_code(acc))
    bare, a = shared_repo(acc, "team")
    a1 = new_sid("sa")
    run_session(acc, a, a1, "Payment retries are capped at five.", files={"a1.py": "A = 1\n"})
    push_session(acc, a, a1)
    wait_remote(acc, bare, a1, True)

    peer.build_env()
    b = peer.tmp / "team"
    peer.git(peer.tmp, "clone", "-q", str(bare), str(b))
    peer.identify(b)
    init_repo(peer, b)
    quiet(peer, b, "sync")
    b1 = new_sid("sb")
    run_session(peer, b, b1, "Invoice totals are rounded half to even.", files={"b1.py": "B = 1\n"})
    settle(peer, b)

    use(peer, new_root)
    b2 = new_sid("sb")
    run_session(peer, b, b2, "A session on the new version.", files={"b2.py": "B = 2\n"})
    push_session(peer, b, b2)
    quiet(peer, b, "sync")
    wait_remote(peer, bare, b1, True)
    wait_remote(peer, bare, b2, True)

    # new -> old
    acc.git(a, "pull", "-q", "--no-rebase", "origin", "main")
    quiet(acc, a, "sync")
    for rel, sid in (("b1.py", b1), ("b2.py", b2)):
        check(session_of(acc, a, rel) == {sid}, f"{OLD_TAG} does not show the session behind {rel}")

    # old -> new, after the updated clone has written to the shared history
    a2 = new_sid("sa")
    run_session(acc, a, a2, "Another session on the old version.", files={"a2.py": "A = 2\n"})
    push_session(acc, a, a2)
    quiet(acc, a, "sync")
    wait_remote(acc, bare, a2, True)
    peer.git(b, "pull", "-q", "--no-rebase", "origin", "main")
    quiet(peer, b, "sync")
    for rel, sid in (("a1.py", a1), ("a2.py", a2), ("b1.py", b1), ("b2.py", b2)):
        check(session_of(peer, b, rel) == {sid}, f"the updated clone does not show the session behind {rel}")
    settle(acc, a)
    settle(peer, b)
    old, new = store_counts(acc, a), store_counts(peer, b)
    for key in old:
        check(old[key] == new[key], f"the clones hold different {key}: only on {OLD_TAG} "
              f"{str(old[key] - new[key])[:300]}; only on this code {str(new[key] - old[key])[:300]}")
    check({a1, a2, b1, b2} <= new["sessions"], f"the {OLD_TAG} clone's work did not arrive: {shown(new)}")
    return (f"a clone on {OLD_TAG} and one updated to this code hold the same {len(new['sessions'])} sessions and "
            f"{len(new['links'])} links, which arrived in both directions")


class ThisMachine(Box):
    """The installed plugin and the login of this machine, for `plan_mode --installed`; only the
    repository is a throwaway one."""

    def run(self, *args, **kwargs):
        return super(Box, self).run(*args, **kwargs)

    @property
    def config(self) -> Path:
        return Path(self.env.get("CLAUDE_CONFIG_DIR") or real_home() / ".claude")

    def claude_cmd(self, session: str, resume: bool, tools: str) -> list[str]:
        return [*super(Box, self).claude_cmd(session, resume, tools), "--strict-mcp-config"]


def install_plugin(acc: Box) -> None:
    check(acc.env.get("ANTHROPIC_API_KEY") or acc.env.get("CLAUDE_CODE_OAUTH_TOKEN"),
          "no login in the isolated config folder: export CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) "
          "or ANTHROPIC_API_KEY for this run; nothing was installed or spent")
    install = plugin_commands(README.read_text(encoding="utf-8"), INSTALL_HEADING)
    _, released = local_marketplace(acc, install)
    nothing_installed(acc)
    for command in install:
        claude_plugin(acc, command)
    _, path = installed(acc, released)
    acc.plugin.root = path
    acc.build_env()


def plan_mode(acc: Box) -> str:
    check(acc.claude_bin, "claude is not on PATH")
    if isinstance(acc, ThisMachine):
        check(acc.plugin.version == plugin_version(ROOT),
              f"the installed plugin is {acc.plugin.version}, this tree is {plugin_version(ROOT)}; nothing was spent")
    else:
        install_plugin(acc)
    repo = pair_repo(acc, "plan")
    # before anything is paid: the installed hook gives this repository's hint, in another session
    probe = repo / "plan-probe.md"
    probe.write_text(PLAN_TEXT)
    check_hint(plan_hook(acc, repo, new_sid("probe"), "Write", probe))
    probe.unlink()
    settle(acc, repo)

    sid = str(uuid.uuid4())
    cmd = acc.claude_cmd(sid, False, "Read Write Edit")
    cmd[cmd.index("dontAsk")] = "plan"
    cmd += ["--disallowedTools", "Agent,Task,Bash,Skill,AskUserQuestion,WebSearch,WebFetch,ToolSearch"]
    print(f"plan_mode: {shlex.join(cmd)}", flush=True)
    done = acc.run(cmd, repo, stdin=PROMPT, timeout=CLAUDE_TIMEOUT)
    (acc.tmp / "claude.out").write_text(done.stdout)
    (acc.tmp / "claude.err").write_text(done.stderr)
    cost = session_cost(done.stdout)
    print(f"plan_mode: the session cost ${cost:.4f}", flush=True)
    result = next((e for line in done.stdout.splitlines() if line.startswith("{")
                   and (e := json.loads(line)).get("type") == "result"), None)
    check(result and not result.get("is_error"),
          f"claude -p failed (exit {done.returncode}): {(result or {}).get('result') or done.stderr[-400:]}")
    found = list((acc.config / "projects").glob(f"*/{sid}.jsonl"))
    check(len(found) == 1, f"no transcript of the session under {acc.config / 'projects'}: {found}")
    seen = plan_run([json.loads(line) for line in found[0].read_text(encoding="utf-8").splitlines() if line])
    runs = [e for e in log_entries(acc, repo, "PlanHint") if e.get("session_id") == sid]
    check(len(runs) >= 2 and all(e["ok"] for e in runs), f"the hint hook for the Write and the Edit: {runs}")
    settle(acc, repo)
    return f"{seen}; cost ${cost:.4f}"


SCENARIOS = [
    Scenario("outside_calls", outside_calls, False, "re.search() next to an own search(): no link in the map or ctx why (§12)"),
    Scenario("map_sections", map_sections, False, "order, reasons, limits, --full, --json (§4)"),
    Scenario("init_builds_graph", init_builds_graph, False, "after ctx init the graph appears without a graph command (§7)"),
    Scenario("commit_keeps_current", commit_keeps_current, False, "the graph is current after a commit (§7)"),
    Scenario("hint_once", hint_once, False, "one hint through the real hook command line, then none (§6, §12)"),
    Scenario("hint_no_graph", hint_no_graph, False, "no hint without a graph, and the graph is built (§12)"),
    Scenario("removed_commands", removed_commands, False, f"ctx code and ctx impact name {REMOVED_IN} and ctx map (§8)"),
    Scenario("update_keeps_data", update_keeps_data, False, f"a store made by {OLD_TAG} code keeps its sessions and links (§10)"),
    Scenario("share_both_ways", share_both_ways, False, f"one clone on {OLD_TAG}, one updated: records arrive in both directions (§10)"),
    Scenario("plan_mode", plan_mode, True, "PAID: a real session writes a plan in plan mode and gets the hint (§12)"),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", action="append", metavar="NAME", help="run only this scenario (repeatable; a comma-separated list works too)")
    parser.add_argument("--no-claude", action="store_true", help="skip the scenario that spends API usage")
    parser.add_argument("--list", action="store_true", help="list scenarios and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    parser.add_argument("--model", default=PAID_MODEL, help="model of the paid session (default: %(default)s)")
    parser.add_argument("--max-budget-usd", type=float, default=0.5, help="API spend cap of the paid session")
    parser.add_argument("--installed", action="store_true",
                        help="run plan_mode with the plugin and the login of this machine")
    args = parser.parse_args(argv)
    only = [n for item in args.only or [] for n in item.split(",") if n]
    unknown = set(only) - {s.name for s in SCENARIOS}
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}; --list shows them")
    if args.installed and only != ["plan_mode"]:
        parser.error("--installed is for `--only plan_mode`")
    cap = f"at most ${args.max_budget_usd:.2f} (one claude -p call)"
    if args.list:
        for s in SCENARIOS:
            print(f"{s.name:22} {'claude -p' if s.claude else 'offline  '}  {s.what}")
        print(f"\nplan_mode spends {cap}")
        return 0

    chosen, skipped = select(SCENARIOS, only, args.no_claude, {})
    for tool in ("git", "uv", "sh") + (("claude",) if any(s.claude for s in chosen) else ()):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    shared = uv_dirs()
    base = Path(tempfile.gettempdir()).resolve()
    if any(base == d or d in base.parents for d in real_config_dirs()):
        sys.exit(f"isolation: the temporary folder {base} is inside the real config folder")
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance7-")).resolve()
    print(f"plugin code: the working tree of {ROOT}, version {plugin_version(ROOT)}\nworking directory: {tmp}")
    if any(s.claude for s in chosen):
        print(f"plan_mode spends {cap}")
    print()

    def make(name: str) -> Box:
        if args.installed:
            (tmp / name).mkdir()
            # not the session that runs this script
            env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID")} | {
                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            return ThisMachine(tmp / name, locate_plugin(None, None), args.model, args.max_budget_usd, env,
                               claude_bin=shutil.which("claude"))
        box = make_box(tmp, name, dict(os.environ), shared, args.max_budget_usd, args.model)
        if name == "plan_mode":
            box.env |= {k: os.environ[k] for k in AUTH_VARS if os.environ.get(k)}
        copy_tree(box.plugin.root)
        return box

    outcomes = [(name, "SKIP") for name in skipped]

    def report(name: str, status: str, observed: str, seconds: float) -> None:
        outcomes.append((name, status))
        print(f"{status:6} {name}  {observed}  ({seconds:.0f}s)", flush=True)

    def workers_ended() -> None:
        try:
            wait_for(lambda: not own_processes(tmp), "the background workers to end", 20)
        except Fail:
            print(f"\nwarning: processes still name {tmp}: {own_processes(tmp)}")

    try:
        for name, reason in skipped.items():
            print(f"{'SKIP':6} {name}  {reason}  (0s)")
        together = [s for s in chosen if s.name not in ALONE]
        with ThreadPoolExecutor(max_workers=max(1, len(together))) as pool:
            futures = {pool.submit(run_one, s, make): s.name for s in together}
            for future in as_completed(futures):
                report(futures[future], *future.result())
        for s in chosen:
            if s.name in ALONE:
                workers_ended()
                report(s.name, *run_one(s, make))
    finally:
        workers_ended()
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
