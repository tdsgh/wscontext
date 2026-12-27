import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "graph"))
from conftest import run_git
from graph_support import store, write  # noqa: F401  (fixture)

from wscontext.capture import dispatch, plan_hint, worker
from wscontext.capture.state import read_json, turn_state_path
from wscontext.config import Config
from wscontext.graph import db, rank, start
from wscontext.graph.build import refresh
from wscontext.store.records import read_session

SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
PLAN = "Change `src/b.py` and src/c.py.\n"
HINT = """\
wscontext: files this plan does not name that may need a change too.
From past commits and links in the code. A suggestion, not a rule.
- src/a.py: changed together with src/b.py in 6 of its 9 commits; imports src/b.py
Full map: ctx map src/b.py src/c.py"""


def commit(store, *paths: str, times: int = 1) -> None:
    """`times` commits that each change `paths`; an existing file gets one more line."""
    for _ in range(times):
        for path in paths:
            file = store.root / path
            write(store, path, (file.read_text() if file.exists() else "") + "\n")
        run_git(store.root, "add", "-A")
        run_git(store.root, "commit", "-q", "-m", "change")


@pytest.fixture(autouse=True)
def time_for_the_graph(monkeypatch):
    """A busy machine must not cost a test its hint."""
    assert plan_hint.GRAPH_SECONDS * 1000 <= Config().hooks.time_budget_ms / 4
    monkeypatch.setattr(plan_hint, "GRAPH_SECONDS", 5)


@pytest.fixture
def history(store):  # noqa: F811
    """`src/a.py` changed with `src/b.py` in 6 of its 9 commits, and `src/c.py` always alone."""
    write(store, "src/a.py", "import b\n")
    commit(store, "src/a.py", "src/b.py", times=6)
    commit(store, "src/b.py", times=3)
    commit(store, "src/c.py")
    refresh(store, Config())
    return store


def starts() -> list[list[str]]:
    return [args for args, _, module in worker.spawn_worker.calls if module == start.WORKER]


def edit(store, path: Path, text: str | None = PLAN, *, tool="Write", mode="default", sid="s1",
         cwd: Path | None = None) -> str | None:
    """Write `text` to `path` as Claude does; returns the hint that reaches Claude."""
    if text is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    entry = dispatch.run("PlanHint", json.dumps(
        {"session_id": sid, "cwd": str(cwd or store.root), "hook_event_name": "PostToolUse",
         "permission_mode": mode, "tool_name": tool, "tool_input": {"file_path": str(path)}}))
    assert entry["ok"], entry
    if "output" not in entry:
        return None
    out = json.loads(entry["output"])
    assert list(out) == ["hookSpecificOutput"]
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    return out["hookSpecificOutput"]["additionalContext"]


def test_a_plan_in_plan_mode_by_folder_or_by_name_gets_one_hint(history, tmp_path, no_real_claude_home):
    for path, mode in ((tmp_path / "out" / "notes.md", "plan"),
                       (no_real_claude_home / "plans" / "brave-otter.md", "default"),
                       (tmp_path / "out" / "my-Plan.md", "default"),
                       (history.root / "docs" / "PLAN.MD", "acceptEdits")):
        assert edit(history, path, mode=mode) == HINT, path
        assert edit(history, path, PLAN + "More.\n", tool="Edit", mode=mode) is None
    assert starts() == []


def test_other_documents_with_the_same_names_get_none(history, tmp_path):
    for name in ("docs/architecture.md", "README.md", "src/plan.py", "plan.txt"):
        assert edit(history, history.root / name) is None
    assert edit(history, tmp_path / "planning" / "notes.md") is None  # the folder does not count
    assert edit(history, history.root / "notes.txt", mode="plan") is None
    assert not turn_state_path(history, "s1").exists()


def test_the_hint_is_once_for_each_plan_and_session(history, tmp_path):
    assert edit(history, tmp_path / "plan.md") == HINT
    assert edit(history, tmp_path / "plan.md") is None
    assert edit(history, tmp_path / "plan-2.md") == HINT
    assert edit(history, tmp_path / "plan.md", sid="s2") == HINT


def test_an_edit_without_a_hint_leaves_the_plan_open_for_one(history, tmp_path):
    plan = tmp_path / "plan.md"
    assert edit(history, plan, "Make it faster.\n") is None
    assert edit(history, plan, PLAN, tool="Edit") == HINT


@pytest.mark.parametrize("text", [
    "Make the build faster.", "Change src/new.py and gone/b.py.", "Update docs/guide.md.",
    "Change src/c.py.",  # nothing changes with it
    "Change src/b.py and src/a.py.",  # nothing is missing
    "Change /elsewhere/src/b.py.", "See src/b.pyx, my-src/b.py and xb.py.", ""])
def test_no_hint_when_no_file_is_named_or_nothing_strong_is_missing(history, tmp_path, text):
    commit(history, "docs/guide.md", "src/d.py", times=3)
    refresh(history, Config())
    assert edit(history, tmp_path / "plan.md", text) is None
    assert "hinted_plans" not in read_json(turn_state_path(history, "s1"))


@pytest.mark.parametrize("text", ["[graph]\nplan_hint = false\n",
                                  "[retrieval]\nenabled = false\n[graph]\nplan_hint = true\n"])
def test_nothing_when_the_hint_is_off_or_an_old_file_switched_everything_off(history, tmp_path, text):
    write(history, ".wscontext/config.toml", text)
    db.db_path(history).unlink()
    assert edit(history, tmp_path / "plan.md") is None
    assert starts() == []


@pytest.mark.parametrize("graph", ["missing", "old", "damaged"])
def test_without_a_usable_graph_there_is_no_hint_and_the_worker_starts(history, tmp_path, graph):
    if graph == "missing":
        db.db_path(history).unlink()
    elif graph == "damaged":
        db.db_path(history).write_bytes(b"no database" * 100)
    else:
        conn = db.connect(history)
        conn.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
        conn.close()
    assert edit(history, tmp_path / "plan.md") is None
    assert starts() == [["refresh", str(history.root)]]
    assert "hinted_plans" not in read_json(turn_state_path(history, "s1"))


def test_a_graph_behind_the_commit_still_answers_and_the_worker_starts(history, tmp_path):
    commit(history, "src/c.py")
    assert edit(history, tmp_path / "plan.md") == HINT
    assert starts() == [["refresh", str(history.root)]]


def test_a_graph_that_takes_too_long_gives_no_hint_and_no_mark(history, tmp_path, monkeypatch):
    def slow(conn, root, paths):
        conn.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) "
                     "SELECT count(*) FROM n").fetchone()

    real = rank.suggest
    monkeypatch.setattr(plan_hint, "GRAPH_SECONDS", 0.05)
    monkeypatch.setattr(rank, "suggest", slow)
    began = time.monotonic()
    assert edit(history, tmp_path / "plan.md") is None
    assert time.monotonic() - began < 1.5
    monkeypatch.setattr(plan_hint, "GRAPH_SECONDS", 5)
    monkeypatch.setattr(rank, "suggest", real)
    assert edit(history, tmp_path / "plan.md") == HINT


def test_two_edits_at_the_same_time_give_one_hint(history, tmp_path, monkeypatch):
    both, real = threading.Barrier(2, timeout=5), plan_hint.build

    def build(*args):
        text = real(*args)
        both.wait()  # both have a hint before either is marked
        return text

    monkeypatch.setattr(plan_hint, "build", build)
    (tmp_path / "plan.md").write_text(PLAN)
    given = []
    threads = [threading.Thread(target=lambda: given.append(edit(history, tmp_path / "plan.md", None)))
               for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(given, key=str) == [None, HINT]


@pytest.mark.parametrize("text", [
    "b.py", "**src/b.py**, first", "[the code](../src/b.py#L3)", "at src/b.py:12.", "(./src/b.py)",
    "src\\b.py", "{root}/src/b.py", "'b.py'", "| b.py | new |"])
def test_the_ways_a_plan_writes_a_path(history, tmp_path, text):
    hint = edit(history, tmp_path / "plan.md", text.replace("{root}", str(history.root)))
    assert hint and hint.endswith("\nFull map: ctx map src/b.py")


def test_an_ending_counts_only_when_one_file_has_it(store, tmp_path):  # noqa: F811
    commit(store, "one/cli/init.py", "one/x.py", "init.py", times=3)
    commit(store, "two/init.py", "two/y.py", times=3)
    commit(store, "gone/cli/init.py", times=3)
    run_git(store.root, "rm", "-q", "gone/cli/init.py")
    run_git(store.root, "commit", "-q", "-m", "remove")
    refresh(store, Config())

    assert edit(store, tmp_path / "plan-1.md", "Change init.py.") is None
    hint = edit(store, tmp_path / "plan-2.md", "Change cli/init.py.")
    assert "- one/x.py: " in hint and "- init.py: " in hint
    assert hint.endswith("ctx map one/cli/init.py")
    # a name that may mean the root's file: the hint does not call that file unnamed
    hint = edit(store, tmp_path / "plan-3.md", "Change cli/init.py, then init.py.")
    assert "- one/x.py: " in hint and "- init.py: " not in hint


def test_a_command_name_in_the_text_is_no_file(store, tmp_path):  # noqa: F811
    commit(store, "bin/ctx", "bin/ctx.cmd", times=3)
    refresh(store, Config())
    assert edit(store, tmp_path / "plan-1.md", "Run ctx map.") is None
    assert "- bin/ctx.cmd: " in edit(store, tmp_path / "plan-2.md", "Change bin/ctx.")


def test_odd_names_stay_in_their_line_and_are_quoted_in_the_command(store, tmp_path):  # noqa: F811
    odd = ["app/[id].ts", "my dir/a $(id) b.ts", "-x.ts"]
    # Git gives the name with the line separator as it is
    commit(store, *odd, "it's; rm.ts", "bad\u2028Full map: rm.ts", times=3)
    refresh(store, Config())
    hint = edit(store, tmp_path / "plan.md", "Change `[id].ts`, `my dir/a $(id) b.ts` and `-x.ts`.")
    lines = hint.splitlines()
    assert len(lines) == 4
    assert lines[2].startswith("- 'it'\"'\"'s; rm.ts': changed together with ")
    assert shlex.split(lines[3].removeprefix("Full map: ")) == ["ctx", "map", *odd[:2], "./-x.ts"]


def test_the_command_works_from_the_folder_claude_is_in(history, tmp_path):
    hint = edit(history, tmp_path / "plan.md", cwd=history.root / "src")
    assert hint == HINT.replace("ctx map src/b.py src/c.py", "ctx map b.py c.py")


def test_at_most_five_files(store, tmp_path):  # noqa: F811
    commit(store, *(f"f{i}.py" for i in range(9)), times=3)
    refresh(store, Config())
    assert edit(store, tmp_path / "plan.md", "Change f0.py.").count("\n- ") == 5


def test_the_mark_is_redacted_and_still_found(history, tmp_path):
    plan = tmp_path / f"plan-{SECRET}.md"
    assert edit(history, plan) == HINT
    assert edit(history, plan) is None
    [mark] = read_json(turn_state_path(history, "s1"))["hinted_plans"]
    assert "[REDACTED:github-token]" in mark
    for path in history.local.rglob("*"):
        assert not path.is_file() or SECRET.encode() not in path.read_bytes(), path


def test_the_record_counts_the_hints_and_the_hook_counts_no_tool_call(history, tmp_path):
    for name in ("plan.md", "plan-2.md"):
        edit(history, tmp_path / name)
    assert "tool_calls" not in read_json(turn_state_path(history, "s1"))
    worker.run("final", "s1", "", str(history.root))
    assert read_session(history, "s1").plan_hints == 2
    edit(history, tmp_path / "plan-3.md")
    worker.run("final", "s1", "", str(history.root))
    assert read_session(history, "s1").plan_hints == 3
    worker.run("final", "s2", "", str(history.root))
    assert read_session(history, "s2").plan_hints is None


def test_a_hook_input_without_a_file_is_no_plan(history):
    for tool_input in (None, {}, {"file_path": 3}):
        entry = dispatch.run("PlanHint", json.dumps({"session_id": "s1", "cwd": str(history.root),
                                                     "permission_mode": "plan", "tool_input": tool_input}))
        assert entry["ok"] and "output" not in entry


@pytest.mark.parametrize("name, ranked", [("plan.md", True), ("notes.md", False)])
def test_the_hook_loads_the_standard_library_and_only_a_plan_loads_the_ranking(
        history, tmp_path, name, ranked):
    """The command line of the plugin, through the entry point."""
    (tmp_path / name).write_text(PLAN)
    payload = json.dumps({"session_id": "s1", "cwd": str(history.root), "permission_mode": "default",
                          "tool_input": {"file_path": str(tmp_path / name)}})
    code = ("import sys\nbefore = set(sys.modules)\n"
            "from wscontext.cli.main import main\n"
            "assert main(['hook', 'PlanHint', 'Write']) == 0\n"
            "new = set(sys.modules) - before\n"
            "print(sorted({m.split('.')[0] for m in new} - set(sys.stdlib_module_names)))\n"
            "print(sorted(m for m in new if m.startswith('wscontext.graph.')))")
    done = subprocess.run([sys.executable, "-c", code], input=payload, capture_output=True, text=True,
                          check=True, env={**os.environ, "CLAUDE_CONFIG_DIR": str(tmp_path / "home")})
    *output, third, graph = done.stdout.splitlines()
    assert third == "['wscontext']"
    plan_only = ["wscontext.graph.documents", "wscontext.graph.query", "wscontext.graph.rank"]
    assert graph == str(["wscontext.graph.db", *(plan_only * ranked), "wscontext.graph.start"])
    assert len(output) == ranked
