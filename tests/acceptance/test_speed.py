"""The speed run: its verdicts, its figures and the sessions it links, with no launcher and no plugin."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from conftest import run_git

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import speed as sp  # noqa: E402

from wscontext.cli.main import main as ctx_main  # noqa: E402
from wscontext.config import Config  # noqa: E402
from wscontext.graph import build  # noqa: E402
from wscontext.store.paths import StorePaths  # noqa: E402


def test_percentiles_take_the_nearest_rank():
    values = [float(n) for n in range(100, 0, -1)]
    assert sp.percentile(values, 0.95) == 95
    assert sp.percentile([3.0, 1.0, 2.0], 0.95) == 3
    assert sp.percentile([7.0], 0.95) == 7
    line = sp.figure_line(sp.Figure("x", walls=[10.0, 20.0, 30.0]))
    assert "n=3" in line and "median      20 ms" in line and "p95      30 ms" in line


def test_every_claude_hook_of_the_plugin_is_measured():
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert set(sp.HOOK_EVENTS) == set(hooks)


def test_the_measured_hint_is_the_waiting_entry_of_the_plugin():
    assert sp.hook_command("PostToolUse", 1).endswith("hook PlanHint Write")


def test_the_measured_plan_names_files_with_a_partner_it_leaves_out(tmp_path):
    for name in ("a.py", "b.py", "c.py", "d.py", "notes.md"):
        (tmp_path / name).write_text("x")
    graph = tmp_path / "graph.db"
    with closing(sqlite3.connect(graph)) as conn, conn:
        conn.execute("CREATE TABLE cochange(a, b, count)")
        conn.execute("CREATE TABLE cochange_commits(path, commits)")
        # a-b and a-c are strong; d shares one commit, gone.py is no file, a document is never suggested
        conn.executemany("INSERT INTO cochange VALUES(?, ?, ?)", [
            ("a.py", "b.py", 3), ("a.py", "c.py", 3), ("a.py", "d.py", 1), ("d.py", "gone.py", 3),
            ("d.py", "notes.md", 3)])
        conn.executemany("INSERT INTO cochange_commits VALUES(?, ?)",
                         [(p, 3) for p in ("a.py", "b.py", "c.py", "d.py", "gone.py", "notes.md")])
    assert sp.pick_planned(graph, tmp_path, 5) == ["a.py"]  # b and c are what the hint is to name


def test_a_started_graph_worker_is_waited_for(tmp_path, monkeypatch):
    work = sp.Work(tmp_path, tmp_path, tmp_path / "clone", tmp_path, tmp_path, {}, "sh")
    claim = work.store / "index" / "graph.worker"
    claim.parent.mkdir(parents=True)
    sp.settle_graph(work)  # no worker: nothing to wait for
    claim.write_text("")
    waited = []
    monkeypatch.setattr(sp.time, "sleep", lambda seconds: (waited.append(seconds), claim.unlink(missing_ok=True)))
    sp.settle_graph(work)
    assert waited and not claim.exists()


def test_a_timeout_in_the_hook_log_fails_although_the_hook_exited_zero():
    entries = [{"ok": True, "ms": 40}, {"ok": False, "ms": 2001, "error": "timeout after 2000 ms"}]
    [failure] = sp.hook_failures("Stop hook", entries, 2, 2000)
    assert "1 of 2 calls passed the 2000 ms time budget" in failure


def test_a_hook_that_logged_nothing_or_an_error_fails():
    assert sp.hook_failures("Stop hook", [{"ok": True, "ms": 5}], 1, 2000) == []
    assert "0 log lines for 2 calls" in sp.hook_failures("Stop hook", [], 2, 2000)[0]
    [failure] = sp.hook_failures("Stop hook", [{"ok": False, "ms": 5, "error": "KeyError: 'x'"}], 1, 2000)
    assert "KeyError" in failure


def test_a_graph_command_over_budget_fails_only_when_it_does_not_say_so():
    assert sp.silent_graph_overrun("ctx map", {"ms": 100, "flags": []}, 5000) is None
    assert sp.silent_graph_overrun("ctx map", {"ms": 6000, "flags": ["graph-incomplete"]}, 5000) is None
    assert "6000 ms" in sp.silent_graph_overrun("ctx map", {"ms": 6000, "flags": ["parse-errors"]}, 5000)


@pytest.mark.parametrize("command, output", [
    ("why", "[commit 1] x\n  session s1: record not available locally"),
    ("why", "no linked session: commit made outside a captured session"),
    ("find", "No results."),
    ("map", "[session s1] 2026-01-01 first prompt:"),
    ("map", "[file a.py] changed together with `b.py`\n\n[session s2] first prompt:"),
])
def test_an_empty_answer_is_not_an_answer(command, output):
    assert not sp.answered(command, output, 1, "s1")


def test_no_results_is_not_an_answer():
    assert not sp.answered("map", "[file a.py] x\n[session s1] y", 0, "s1")


def test_the_kept_folder_is_one_per_source():
    assert sp.folder_name("https://github.com/home-assistant/core.git").startswith("core-")
    assert sp.folder_name("/a/core") != sp.folder_name("/b/core")


def test_the_log_is_read_with_its_rotated_generation(tmp_path):
    (tmp_path / "hooks.jsonl.1").write_text('{"n": 1}\n', encoding="utf-8")
    (tmp_path / "hooks.jsonl").write_text('{"n": 2}\n{"n":', encoding="utf-8")
    assert [e["n"] for e in sp.read_log(tmp_path / "hooks.jsonl")] == [1, 2]


def test_every_process_gets_its_own_home_and_git_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(sp.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "/kept\n", ""))
    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    home = tmp_path / "home"
    env = sp.make_env(home, tmp_path / "data")
    assert "GIT_DIR" not in env and "CLAUDE_CODE_ENTRYPOINT" not in env
    for name in ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR", "GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME"):
        assert Path(env[name]).is_relative_to(home), name
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["CLAUDE_PLUGIN_DATA"] == (tmp_path / "data").as_posix()


def test_the_linked_sessions_give_why_and_map_an_answer(git_repo, tmp_path, monkeypatch, capsys):
    (git_repo / "lib.py").write_text("def total_amount(rows):\n    return sum(rows)\n")
    (git_repo / "app.py").write_text("from lib import total_amount\n\n\n"
                                     "def report(rows):\n    return total_amount(rows)\n")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-q", "-m", "code")
    store = StorePaths.resolve(git_repo)
    build.refresh(store, Config())
    work = sp.Work(tmp_path, tmp_path, git_repo, tmp_path / "home", tmp_path / "data",
                   dict(os.environ), sp.find_sh())
    [target] = sp.load_sessions(work, sp.CORPUS)
    assert (target.path, target.name) == ("lib.py", "total_amount")
    with closing(sqlite3.connect(store.index / "graph.db")) as conn:
        assert conn.execute("SELECT count(*) FROM symbols").fetchone()[0] == 2

    monkeypatch.chdir(git_repo)
    for command, args in (("why", [f"lib.py:{target.line + 1}"]),
                          ("map", ["lib.py"])):
        capsys.readouterr()
        assert ctx_main([command, *args]) == 0
        out = capsys.readouterr().out
        assert sp.answered(command, out, 1, target.session_id), out
    assert (git_repo / "lib.py").read_text().splitlines()[target.line] == "    # speed run 0"
