from support import capture_on, hook, transcript  # noqa: F401  (fixtures)
import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import run_git

from wscontext.capture import dispatch, handlers
from wscontext.capture.kinds import ctx_call_key, ctx_invocations, tool_kind
from wscontext.capture.worker import detach_kwargs
from wscontext.cli.main import main as ctx_main
from wscontext.config import HookConfig


def test_raising_handler_exits_zero_and_logs(hook, monkeypatch, capsys):
    def boom(store, config, payload):
        raise RuntimeError("boom")

    monkeypatch.setitem(handlers.HANDLERS, "stop", boom)
    assert hook("Stop", "stop")["ok"] is False
    line = json.loads((hook.store.logs / "hooks.jsonl").read_text().splitlines()[0])
    assert line["ok"] is False and "RuntimeError: boom" in line["error"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    assert dispatch.main(["Stop"]) == 0


def test_bad_input_exits_zero(monkeypatch):
    for argv, stdin in [(["Stop"], "not json"), (["Nope"], "{}"), ([], ""), (["Stop"], "[]")]:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        assert dispatch.main(argv) == 0


def test_unknown_event_logged(hook):
    entry = hook("Nope", "stop")
    assert entry["ok"] is False and "unknown hook event" in entry["error"]


def test_slow_handler_stops_at_time_budget(hook, fixed_values, monkeypatch):
    fixed_values(hooks=HookConfig(time_budget_ms=100))
    monkeypatch.setitem(handlers.HANDLERS, "stop", lambda s, c, p: time.sleep(3))
    started = time.monotonic()
    entry = hook("Stop", "stop")
    assert time.monotonic() - started < 2
    assert entry["ok"] is False and "timeout" in entry["error"]
    assert "timeout" in (hook.store.logs / "hooks.jsonl").read_text()


def test_event_name_forms(hook):
    assert hook("session-start", "session_start")["ok"]
    assert hook("user_prompt_submit", "user_prompt_submit")["ok"]


def test_ctx_detection():
    assert ctx_invocations("ctx why a.py:3") == [("why", ["why", "a.py:3"])]
    assert ctx_invocations("cd x && /usr/local/bin/ctx stats --json | head")[0][0] == "stats"
    assert ctx_invocations("echo ctx why") == []
    assert ctx_invocations("grep -r ctx src") == []
    assert tool_kind("Bash", "ctx show abc") == "ctx"
    assert tool_kind("Bash", "ls") == "shell"
    assert tool_kind("Grep") == "search" and tool_kind("Read") == "read"
    assert tool_kind("mcp__x__y") == "mcp" and tool_kind("Whatever") == "other"


def test_detach_kwargs_per_platform():
    assert detach_kwargs("linux") == {"start_new_session": True}
    assert detach_kwargs("darwin") == {"start_new_session": True}
    assert detach_kwargs("win32") == {"creationflags": 0x00000008 | 0x00000200}


def test_hook_path_imports_only_stdlib(tmp_path):
    code = ("import sys\nbefore = set(sys.modules)\n"
            "import wscontext.capture.dispatch, wscontext.capture.worker, "
            "wscontext.history.sync, wscontext.redact.redactor, wscontext.logs, "
            "wscontext.cli.main, wscontext.githooks.dispatch\n"
            "new = {m.split('.')[0] for m in set(sys.modules) - before}\n"
            "print(sorted(new - set(sys.stdlib_module_names) - {'wscontext'}))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]", out.stdout
    # `ctx hook` and `ctx git-hook` through the entry point, from a directory that is no repository.
    for argv in (["hook", "Stop"], ["git-hook", "post-checkout"], ["worker", "copy"],
                 ["git-hook", "post-merge"], ["hook", "SessionStart"]):
        run = ("import io, sys\nsys.stdin = io.StringIO('')\n"
               "before = set(sys.modules)\n"
               "from wscontext.cli.main import main\n"
               f"assert main({argv!r}) == 0\n"
               "new = set(sys.modules) - before\n"
               "# of the graph, only what starts its worker and tells whether it is there\n"
               "graph = {m for m in sys.modules if m.split('.')[:2] == ['wscontext', 'graph']}\n"
               "assert graph <= {'wscontext.graph', 'wscontext.graph.start', 'wscontext.graph.db'}, graph\n"
               "assert not [m for m in sys.modules if m.split('.')[0] == 'tree_sitter']\n"
               "assert not [m for m in sys.modules if m.split('.')[0] in ('fastembed', 'onnxruntime', 'numpy')]\n"
               "third = {m.split('.')[0] for m in new} - set(sys.stdlib_module_names) - {'wscontext'}\n"
               "# cli.output is the one cli module the hook path reuses (the brief's frame)\n"
               "cli = sorted(m for m in new if m.startswith('wscontext.cli.') and m not in {'wscontext.cli.main', 'wscontext.cli.output'})\n"
               "print(sorted(third), cli)")
        done = subprocess.run([sys.executable, "-c", run], capture_output=True, text=True,
                              cwd=tmp_path, check=True)
        assert done.stdout.strip() == "[] []", (argv, done.stdout, done.stderr)


def test_real_subprocess_hook_spawns_detached_worker(git_repo, capture_on, transcript, tmp_path):
    stdin = json.dumps({"session_id": "sess-cap1", "transcript_path": str(transcript),
                        "cwd": str(git_repo)})
    done = subprocess.run([sys.executable, "-m", "wscontext.capture.dispatch", "Stop"],
                          input=stdin, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0
    from wscontext.store.paths import StorePaths
    store = StorePaths.resolve(git_repo)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        copies = list((store.raw / "sessions").glob("*-sess-cap1.jsonl"))
        if copies and b"ghp_" not in copies[0].read_bytes():
            log = (store.logs / "hooks.jsonl").read_text() if (store.logs / "hooks.jsonl").exists() else ""
            if "worker:copy" in log:
                break
        time.sleep(0.1)
    else:
        raise AssertionError("worker did not finish")


def test_why_on_a_name_counts_under_its_own_key():
    def key(command):
        return [ctx_call_key(sub, argv) for sub, argv in ctx_invocations(command)]

    assert key("ctx why #name") == ["why#name"]
    assert key("ctx why src/a.py#name") == ["why#name"]
    assert key("ctx why src/a.py#Class.method") == ["why#name"]
    assert key("ctx why src/a.py:10") == ["why"]
    assert key("ctx why src/a.py:3-9") == ["why"]
    assert key("ctx why --limit 1 #name") == ["why#name"]
    assert key("ctx why --limit 1 src/a.py:10") == ["why"]
    assert key("ctx why --full --json src/a.py#m") == ["why#name"]
    assert key("ctx why #name --limit 1") == ["why#name"]
    assert key("ctx why") == ["why"]
    assert key("ctx find #tag") == ["find"]
    assert key("ctx why #a && ctx why b.py:1") == ["why#name", "why"]


@pytest.mark.parametrize("linked", [False, True])
def test_a_shell_left_inside_the_git_folder_loses_no_call(hook, linked, tmp_path, monkeypatch):
    """Claude Code gives the shell's current folder, and a `cd` into the Git folder keeps it there."""
    repo = main_tree = hook.store.root
    if linked:
        repo = tmp_path / "tree"
        run_git(main_tree, "worktree", "add", "-q", str(repo))
    git_dir = Path(run_git(repo, "rev-parse", "--absolute-git-dir").strip())
    deeper = git_dir / "info" if not linked else git_dir
    deeper.mkdir(exist_ok=True)
    payload = {"session_id": "sess-cd", "cwd": str(deeper), "tool_name": "Bash",
               "tool_input": {"command": "ls"}}
    entry = dispatch.run("PostToolUse", json.dumps(payload))
    assert entry["ok"], entry
    state = json.loads((hook.store.state / "turns" / "sess-cd.json").read_text())
    assert state["tool_calls"] == {"shell": 1}


def test_a_plan_hint_call_of_an_old_session_does_nothing(git_repo, capture_on, monkeypatch, capsys):
    """A session that was open during the update still runs the hook command of 0.11.0."""
    plan = git_repo / "plan.md"
    plan.write_text("Change `a.py`.\n")
    payload = json.dumps({"session_id": "s1", "cwd": str(git_repo), "permission_mode": "plan",
                          "tool_name": "Write", "tool_input": {"file_path": str(plan)}})
    before = set((git_repo / ".git").rglob("*"))
    for tool in ("Write", "Edit"):
        monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
        assert ctx_main(["hook", "PlanHint", tool]) == 0
    assert capsys.readouterr() == ("", "")
    # no log line and no state
    assert set((git_repo / ".git").rglob("*")) == before
