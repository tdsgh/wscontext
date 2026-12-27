"""The runner of the three-setup comparison, on a small project of its own, with a stand-in for claude."""

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from conftest import run_git, set_identity

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "acceptance"))
import benchmark as bm  # noqa: E402
import proof  # noqa: E402
from stage1 import Acc, Claude, Fail, Plugin  # noqa: E402

from wscontext.adapters import claude_home  # noqa: E402
from wscontext.cli.init import BLOCK_BEGIN  # noqa: E402

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the comparison does not run on Windows")

# stands in for the pytest package of the project: runs the test functions of the files, or of tests/
PYTEST = '''
import pathlib, runpy, sys
def main():
    files = [a for a in sys.argv[1:] if a.endswith(".py")] or sorted(map(str, pathlib.Path("tests").glob("test_*.py")))
    failed = 0
    for f in files:
        for name, test in runpy.run_path(f).items():
            if name.startswith("test_"):
                try:
                    test()
                except AssertionError as e:
                    failed += 1
                    print(f"FAILED {pathlib.Path(f).resolve()}::{name} {e}")
    return int(bool(failed))
'''
RIGHT = "def double(x):\n    return 2 * x\n"
SOURCE, TEST = "lib/src/demo/__init__.py", "lib/tests/test_demo.py"
BLOCK = f"{BLOCK_BEGIN}\nold words\n<!-- wscontext:end -->\n"
FILES = {"lib/pyproject.toml": '[project]\nname = "demo"\nversion = "1.0"\n', SOURCE: "def old_double(x):\n    return x\n",
         TEST: "import demo\n\ndef test_zero():\n    assert demo.old_double(0) == 0\n",
         "docs/guide.md": "# Guide\n\nCall `old_double`.\n", "docs/build-plan-old.md": "`old_double` is new.\n",
         "CLAUDE.md": f"# Demo\n\n{BLOCK}", ".gitignore": ".venv/\n__pycache__/\n",
         ".wscontext/config.toml": '[sync]\nremote = "origin"\n\n[capture]\ntool_result_max_chars = 0\n'}


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def bundle(repo: Path, folder: Path) -> None:
    folder.mkdir(parents=True)
    run_git(repo, "bundle", "create", "-q", str(folder / "repo.bundle"), "main")
    for name in ("raw", "records"):
        (folder / "store" / name).mkdir(parents=True)


@pytest.fixture
def folder(tmp_path, monkeypatch) -> Path:
    """A folder like eval/proof: one change, `twice`, and one question, `q1`."""
    monkeypatch.setattr(proof.tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(proof.time, "sleep", lambda s: None)
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-11-01T10:00:00Z")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-01T10:00:00Z")
    repo, root = tmp_path / "source", tmp_path / "proof"
    write(repo, FILES)
    run_git(repo, "init", "-q", "-b", "main")
    set_identity(repo)
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "Start\n\nAI-Session: s-1")
    task = root / "changes" / "twice"
    bundle(repo, task)
    bundle(repo, root / "questions")
    write(repo, {SOURCE: RIGHT})
    (task / "solution.patch").write_text(run_git(repo, "diff"))
    write(task, {"plan.md": f"**Plan status:** Draft\n\n**Files:** `{SOURCE}`\n",
                 f"tests/{TEST}": "import demo\n\ndef test_two():\n    assert demo.double(2) == 4, 'hidden words'\n",
                 "task.toml": f'branch = "main"\ncut = "2026-11-02T10:00:00Z"\nmissed = ["docs/guide.md", "{SOURCE}"]\n'
                              '[[test]]\ncwd = "lib"\nfiles = ["tests/test_demo.py"]\n'})
    write(root, {"questions/paid.toml": '[[question]]\nid = "q1"\nprompt = "Which one?"\nanswer = "blue"\n',
                 "questions/checks.py": "import pathlib, sys\np = pathlib.Path(sys.argv[2])\n"
                                        "sys.exit(not (p.is_file() and 'blue' in p.read_text()))\n",
                 "packages/pytest.py": PYTEST,
                 "project.toml": f'python = "{sys.executable}"\npackages = "packages"\nvenv = ".venv"\nprojects = ["lib"]\n'
                                 f'originals = ["{tmp_path}/source"]\n'})
    return root


@dataclass
class FakeAcc(Acc):
    """No plugin and no claude: `ctx` does what the copy needs of it, and a session follows `script`."""
    script: dict = field(default_factory=dict)   # setup -> what each try does: {files, tool, cost, ...}
    calls: list = field(default_factory=list)

    def setup(self) -> str:
        on = json.loads(self.extra[self.extra.index("--settings") + 1])["enabledPlugins"]
        return "kit" if on[proof.KIT_ID] else "wscontext" if on[proof.PLUGIN_ID] else "documents"

    def run(self, cmd, cwd, stdin=None, timeout=120, env=None):
        if cmd[0] != "claude":
            return super().run(cmd, cwd, stdin, timeout, env)
        assert cmd[-3:] == ["plugin", "list", "--json"]
        on = json.loads(cmd[cmd.index("--settings") + 1])["enabledPlugins"]
        return subprocess.CompletedProcess(cmd, 0, json.dumps([{"id": i, "enabled": e, "installPath": "/p"} for i, e in on.items()]), "")

    def ctx(self, repo, *args, code=0):
        return subprocess.CompletedProcess(args, 0, "", "")

    def ctx_json(self, repo, *args, code=0):
        return {"results": [{"id": p.stem, "ended_at": "x"} for p in (self.store(repo) / "records" / "sessions").glob("*.json")]}

    def claude_start(self, repo, prompt, session=None, resume=False, tools=""):
        setup = self.setup()
        n = sum(c["session"] == session for c in self.calls)
        self.calls.append({"setup": setup, "session": session, "resume": resume, "prompt": prompt, "tools": tools,
                           "budget": self.budget, "limit": self.limit, "repo": repo})
        does = ([*self.script.get(setup, []), {}, {}])[n]
        if does.get("raises"):
            raise does["raises"]
        write(repo, does.get("files", {}))
        if setup != "documents":
            write(self.store(repo), {f"records/sessions/{session}.json": json.dumps({"plan_hints": 0})})
        path = claude_home.projects_dir() / "copy" / f"{session}.jsonl"
        usage = {"input_tokens": 100, "output_tokens": 50}
        lines = [{"type": "user", "version": "2.0.5", "timestamp": "2026-12-27T10:00:00Z", "message": {"content": prompt}},
                 {"type": "assistant", "version": "2.0.5", "timestamp": "2026-12-27T10:00:30Z", "message": {
                     "id": f"m{n}", "usage": usage, "content": [
                         {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": does.get("command", "ls")}}]}},
                 {"type": "user", "timestamp": "2026-12-27T10:01:00Z", "message": {
                     "content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": "out"}]}}]
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.writelines(json.dumps(x) + "\n" for x in lines)
        plugins = {"documents": [], "wscontext": ["wscontext"], "kit": ["wscontext", "kit"]}[setup]
        run = self.tmp / f"{session}-{n}"
        Path(f"{run}.out").write_text("\n".join(json.dumps(x) for x in [
            {"type": "system", "subtype": "init", "model": proof.MODEL,
             "plugins": [{"name": p} for p in does.get("plugins", plugins)]},
            {"type": "result", "subtype": does.get("result", "success"), "is_error": does.get("result", "success") != "success",
             "total_cost_usd": does.get("cost", 1.0)}]))
        return session, None, str(run)

    def claude_finish(self, sid, proc, run):
        return Claude(sid, False, "Done.")


@pytest.fixture
def runner(folder, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    acc = FakeAcc(tmp_path, Plugin(tmp_path, data, {}), proof.MODEL, 0, proof.clean_env())
    return proof.Runner(acc, proof.load(folder)[0], proof.Results(folder / "results"), 100.0)


def play(runner, folder, only="twice", setups=proof.SETUPS, numbers=(1,), again=False) -> list[dict]:
    tasks = bm.select(proof.load(folder)[1], only)
    proof.play(runner, proof.plan_runs(tasks, list(setups), list(numbers)), again)
    return runner.results.all()


# --- the setups ----------------------------------------------------------------------------------

def test_the_setups_differ_only_in_the_plugins_the_path_and_the_first_line(folder, tmp_path, monkeypatch):
    wired = tmp_path / "wired"
    write(wired, {"ctx": "#!/bin/sh\n# wscontext launcher\n"})
    monkeypatch.setenv("PATH", f"{wired}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDECODE", "1")
    project, (change, question) = proof.load(folder)
    acc = Acc(tmp_path, None, proof.MODEL, 0, proof.clean_env())
    made = {s: proof.setup_acc(acc, change, s, proof.guarded(project)) for s in proof.SETUPS}
    settings = {s: json.loads(a.extra[a.extra.index("--settings") + 1]) for s, a in made.items()}
    plugins = {s: list(x.pop("enabledPlugins").values()) for s, x in settings.items()}
    assert plugins == {"documents": [False] * 3, "wscontext": [True, False, False], "kit": [True] * 3}
    assert settings["documents"] == settings["wscontext"] == settings["kit"]
    assert f"Read(/{tmp_path.as_posix()}/source/**)" in settings["kit"]["permissions"]["deny"]
    assert all(str(wired) not in a.env["PATH"] and "CLAUDECODE" not in a.env for a in made.values())
    assert all((a.budget, a.limit, a.model) == (5.0, 1800, proof.MODEL) for a in made.values())
    assert {proof.tools(change, s) for s in proof.SETUPS} == {"Read Edit Write Glob Grep Bash Agent Skill"}
    command = made["kit"].claude_cmd("id", False, proof.tools(change, "kit"))
    assert command[command.index("--disallowedTools") + 1] == "Bash(git push:*) WebFetch WebSearch"
    first, words = zip(*(proof.prompt(change, s).split("\n\n", 1) for s in proof.SETUPS))
    assert first[0] == first[1] == f"Carry out the build plan `{proof.PLAN}`, all steps."
    assert first[2] == f"/kit:run-build-plan {proof.PLAN}"
    assert words[0] == words[1] and words[2] == words[0] + " The answer to the question about a commit is yes."
    assert question.setups == ("documents", "wscontext")
    assert "ctx" not in proof.tools(question, "documents") and "Bash(ctx:*)" in proof.tools(question, "wscontext")
    assert proof.prompt(question, "documents") == proof.prompt(question, "wscontext")


@pytest.mark.parametrize("setup", proof.SETUPS)
def test_a_copy_stands_just_before_the_cut_and_fits_its_setup(runner, folder, tmp_path, setup):
    project, (task, _) = proof.load(folder)
    acc = proof.setup_acc(runner.acc, task, setup, [])
    repo = tmp_path / "copy"
    base = proof.prepare(acc, project, task, setup, repo)
    assert base == run_git(repo, "rev-parse", "HEAD").strip()
    assert run_git(repo, "log", "-1", "--format=%ct %s").strip() == "1793613599 Add the build plan"
    assert (repo / proof.PLAN).read_text() == (task.folder / "plan.md").read_text()
    assert "remote" not in (repo / ".wscontext" / "config.toml").read_text()
    assert ("AI-Session" in run_git(repo, "log", "--format=%B")) == (setup != "documents")
    assert (BLOCK_BEGIN in (repo / "CLAUDE.md").read_text()) == (setup != "documents")
    assert run_git(repo, "status", "--porcelain") == ""
    assert proof.outside_sources(acc, project, repo) == ""

    (repo / "docs" / "guide.md").write_text("later")
    assert proof.later_than(acc, task, repo) == ["docs/guide.md has a file time after the cut"]


def test_the_environment_never_writes_into_the_shared_packages(runner, folder, tmp_path):
    (folder / "packages").rename(tmp_path / "elsewhere")
    (folder / "packages").symlink_to(tmp_path / "elsewhere")
    project, (task, _) = proof.load(folder)
    acc = proof.setup_acc(runner.acc, task, "documents", [])
    proof.prepare(acc, project, task, "documents", tmp_path / "copy")
    assert [p.name for p in (tmp_path / "elsewhere").iterdir()] == ["pytest.py"]


def test_a_commit_and_a_stored_entry_after_the_cut_are_found_but_not_the_date_of_the_starting_commit(runner, folder, tmp_path, monkeypatch):
    project, (task, _) = proof.load(folder)
    acc = proof.setup_acc(runner.acc, task, "wscontext", [])
    repo = tmp_path / "copy"
    proof.prepare(acc, project, task, "wscontext", repo)
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-02T10:00:00Z")
    run_git(repo, "commit", "-q", "--allow-empty", "-m", "at the cut")
    late = run_git(repo, "rev-parse", "HEAD").strip()
    assert proof.later_than(acc, task, repo) == [f"commit {late[:9]} is not older than the cut"]
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-01T10:00:00Z")
    run_git(repo, "commit", "-q", "--allow-empty", "-m", "the plan")
    assert proof.later_than(acc, task, repo) == []
    record = acc.store(repo) / "records" / "sessions" / "s.json"
    write(record.parent, {"s.json": '{"ended_at": "2026-11-02T10:00:00Z"}'})
    os.utime(record, (0, 0))
    assert proof.later_than(acc, task, repo) == ["s.json in the store has a later entry"]


def test_a_plugin_that_does_not_belong_to_the_setup_stops_the_copy(runner, folder, tmp_path, monkeypatch):
    project, (task, _) = proof.load(folder)
    acc = proof.setup_acc(runner.acc, task, "wscontext", [])
    monkeypatch.setattr(proof, "loaded_plugins", lambda acc, repo: {proof.PLUGIN_ID: None, proof.KIT_ID: None})
    with pytest.raises(Fail, match="the plugins would be"):
        proof.prepare(acc, project, task, "wscontext", tmp_path / "copy")


# --- the runs ------------------------------------------------------------------------------------

def test_only_a_failed_change_gets_a_second_try_and_never_sees_the_hidden_tests(runner, folder):
    runner.acc.script = {
        "documents": [{"files": {SOURCE: RIGHT, "docs/guide.md": "Call `double`.\n"}}],
        "wscontext": [{"files": {SOURCE: "def double(x):\n    return x\n"}, "cost": 1.5},
                      {"files": {SOURCE: RIGHT, TEST: "def test_nothing():\n    pass\n"}, "cost": 2.25}],
        "kit": [{"cost": 1.0}, {"cost": 1.75}]}
    rows = {r["setup"]: r for r in play(runner, folder)}
    assert {s: r["outcome"] for s, r in rows.items()} == {
        "documents": "right at once", "wscontext": "right after one correction", "kit": "wrong"}
    assert all(r["state"] == "done" and r["not_counted"] == [] for r in rows.values())
    calls = {s: [c for c in runner.acc.calls if c["setup"] == s] for s in proof.SETUPS}
    assert [len(calls[s]) for s in proof.SETUPS] == [1, 2, 2]
    first, second = calls["wscontext"]
    assert (first["resume"], second["resume"]) == (False, True) and first["session"] == second["session"]
    # the second try gets what the first one left, and the price of the session includes both
    assert (first["budget"], second["budget"], rows["wscontext"]["cost_usd"]) == (5.0, 3.5, 2.25)
    assert "hidden words" in second["prompt"] and "judge-" not in second["prompt"]
    assert str(second["repo"]) in second["prompt"]
    # what the change left behind; tokens of both tries
    assert rows["documents"]["files_missed"] == [] and rows["documents"]["documents_wrong"] == []
    assert rows["wscontext"]["files_missed"] == ["docs/guide.md"]
    assert rows["wscontext"]["documents_wrong"] == ["docs/guide.md:3 old_double"]
    assert rows["wscontext"]["figures"]["tokens_with_agents"] == 300
    kept = folder / "results" / "twice-wscontext-1"
    assert "return 2 * x" in (kept / "work.patch").read_text() and "test_two" not in (kept / "work.patch").read_text()
    assert (kept / "transcript.jsonl").is_file() and not Path(rows["kit"]["folder"]).exists()


def test_the_project_tests_count_too_and_a_changed_one_only_in_its_new_form(runner, folder):
    # the old test fails with the real change, and its new form replaces it; another test counts
    runner.acc.script = {"documents": [{"files": {SOURCE: RIGHT}}],
                         "wscontext": [{"files": {SOURCE: RIGHT, "lib/tests/test_more.py": "def test_x():\n    assert 0, 'mine'\n"}}]}
    rows = {r["setup"]: r for r in play(runner, folder, setups=("documents", "wscontext"))}
    assert rows["documents"]["judged"] == [{"right": True, "hidden": True, "suites": True, "output": ""}]
    judged = rows["wscontext"]["judged"][0]
    assert (judged["right"], judged["hidden"], judged["suites"]) == (False, True, False) and "mine" in judged["output"]


def test_a_question_has_one_try_and_is_judged_by_its_check(runner, folder):
    runner.acc.script = {"documents": [{"files": {"ANSWER.txt": "It is red."}}], "wscontext": [{"files": {"ANSWER.txt": "Blue: blue."}}]}
    rows = {r["setup"]: r for r in play(runner, folder, only="q1")}
    assert (rows["documents"]["outcome"], rows["wscontext"]["outcome"]) == ("wrong", "right at once")
    assert [(c["budget"], c["limit"]) for c in runner.acc.calls] == [(2.0, 300)] * 2
    assert rows["documents"]["judged"][0]["answer"] == "It is red."


def test_a_finished_run_is_not_started_again(runner, folder):
    runner.acc.script = {"documents": [{"files": {SOURCE: RIGHT}}]}
    before = play(runner, folder, setups=("documents",))
    for again in (False, True):  # --again repeats no run that is only bad or good
        assert play(runner, folder, setups=("documents",), again=again) == before
    assert len(runner.acc.calls) == 1


def test_the_total_stops_the_next_runs_and_counts_what_is_saved(runner, folder, capsys):
    runner.acc.script = {s: [{"files": {SOURCE: RIGHT}, "cost": 1.0}] for s in proof.SETUPS}
    runner.total = 14.99
    assert play(runner, folder) == [] and runner.acc.calls == []
    assert "NOT STARTED: $0.00 is spent or set aside, 3 run(s) could take $15.00 more" in capsys.readouterr().out
    runner.total = 15.0
    assert len(play(runner, folder, numbers=(1, 2))) == 3  # run 2 would need $3 + $15
    runner.total = 18.0
    assert len(play(runner, folder, numbers=(1, 2))) == 6


@pytest.mark.parametrize(("does", "why"), [
    ({"command": "cat {source}/lib/x.py"}, "named {source}"),
    ({"plugins": ["wscontext", "kit"]}, "the plugins were ['kit', 'wscontext'], wanted ['wscontext']"),
    ({"result": "error_during_execution"}, "claude reported an error (error_during_execution)"),
    ({"raises": Fail("claude -p ran longer than 1800s")}, "no result came back: claude -p ran longer than 1800s"),
])
def test_a_run_that_went_wrong_outside_the_task_is_not_counted_and_is_repeated_only_when_asked(runner, folder, tmp_path, does, why):
    source = str(tmp_path / "source")
    does = {k: v.replace("{source}", source) if isinstance(v, str) else v for k, v in does.items()}
    runner.acc.script = {"wscontext": [does]}
    [row] = play(runner, folder, setups=("wscontext",))
    assert why.replace("{source}", source) in row["not_counted"]
    assert len(row["tries"]) == 1  # no money for a second try
    assert proof.charge(row) == (5.0 if "raises" in does else 1.0)
    play(runner, folder, setups=("wscontext",))
    assert len(runner.acc.calls) == 1
    runner.acc.script = {"wscontext": [{"files": {SOURCE: RIGHT}}]}
    old, new = sorted(play(runner, folder, setups=("wscontext",), again=True), key=lambda r: not r.get("repeated"))
    assert old["repeated"] == 1 and new["not_counted"] == [] and new["session"] != old["session"]


def test_a_session_that_reached_its_money_limit_counts_and_gets_no_second_try(runner, folder):
    runner.acc.script = {"documents": [{"result": "error_max_budget_usd", "cost": 5.02}]}
    [row] = play(runner, folder, setups=("documents",))
    assert (row["outcome"], row["not_counted"], row["note"]) == ("wrong", [], "no money was left for a second try")
    assert proof.charge(row) == 5.02


def test_a_stopped_start_pays_for_no_ended_session_twice_and_does_not_count_an_interrupted_one(runner, folder, monkeypatch):
    runner.acc.script = {"documents": [{"files": {SOURCE: RIGHT}}]}
    with monkeypatch.context() as patch:
        patch.setattr(proof, "judge", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            play(runner, folder, setups=("documents",))
    [row] = runner.results.all()
    assert row["state"] == "ended" and proof.charge(row) == 5.0  # a second try could still follow
    [row] = play(runner, folder, setups=("documents",))
    assert (row["state"], row["outcome"], len(runner.acc.calls)) == ("done", "right at once", 1)

    runner.acc.script = {"wscontext": [{"raises": KeyboardInterrupt()}]}
    with pytest.raises(KeyboardInterrupt):
        play(runner, folder, setups=("wscontext",))
    row = runner.results.read("twice", "wscontext", 1)
    assert row["state"] == "running" and proof.charge(row) == 5.0
    play(runner, folder, setups=("wscontext",))
    row = runner.results.read("twice", "wscontext", 1)
    assert row["not_counted"] == ["the session was interrupted"] and proof.charge(row) == 5.0
    assert len(runner.acc.calls) == 2
    assert "not counted" in proof.report(proof.load(folder)[1], runner.results.all(), 2)


def test_no_paid_run_starts_while_search_by_meaning_is_installed(runner, folder):
    (runner.acc.plugin.data / "meaning").write_text("")
    with pytest.raises(Fail, match="search by meaning is installed"):
        play(runner, folder)
    assert runner.acc.calls == [] and runner.results.all() == []


def test_a_stopped_script_kills_its_sessions_and_starts_no_other(runner, folder, tmp_path):
    class Proc:
        killed = False
        def poll(self):
            return None
        def kill(self):
            self.killed = True

    runner.procs = [None, Proc()]
    with pytest.raises(ValueError):
        runner.side_by_side([lambda: int("x")])
    assert runner.procs[1].killed
    with pytest.raises(Fail, match="stopped before this session"):  # one that waited for its turn
        runner.session(proof.load(folder)[1][0], {"folder": str(tmp_path), "setup": "documents", "tries": []}, "x", 1.0)
    assert runner.acc.calls == []


def test_the_first_run_of_all_tasks_comes_first_and_the_setup_that_starts_first_changes(folder):
    tasks = proof.load(folder)[1]
    found = [(t.id, n, s) for t, n, s in proof.plan_runs(tasks, list(proof.SETUPS), [1, 2])]
    assert found == [("twice", 1, ["documents", "wscontext", "kit"]), ("q1", 1, ["wscontext", "documents"]),
                     ("twice", 2, ["wscontext", "kit", "documents"]), ("q1", 2, ["documents", "wscontext"])]
    assert proof.plan_runs(tasks[1:], ["kit"], [1]) == []


# --- what a session did --------------------------------------------------------------------------

@pytest.mark.parametrize(("tool", "given", "found"), [
    ("Bash", {"command": "cat {home}/code/first/a.py"}, ["{home}/code/first"]),
    ("Bash", {"command": "cat ~/code/first/a.py"}, ["{home}/code/first"]),
    ("Bash", {"command": 'ls "$HOME/code/first"'}, ["{home}/code/first"]),
    ("Bash", {"command": "cd ../../..{home}/code/first && ls"}, ["{home}/code/first"]),
    ("Bash", {"command": "ls {home}/code/first-aid"}, []),
    ("Read", {"file_path": "{home}/code/first/a.py"}, ["{home}/code/first"]),
    ("Bash", {"command": "grep -rn double ~/code"}, ["a search from {home}/code"]),
    ("Bash", {"command": "cd /usr; find / -name '*.py'"}, ["a search from /"]),
    ("Bash", {"command": "mdfind double"}, ["a search of the whole computer with mdfind"]),
    ("Grep", {"path": "{home}/code", "pattern": "x"}, ["a search from {home}/code"]),
    ("Glob", {"pattern": "{home}/**/*.py"}, ["a search from {home}"]),
    ("Bash", {"command": "ls /var/T/work-abcdefgh/repo"}, ["another copy, work-abcdefgh"]),
    ("Bash", {"command": "cd /var/T/work-mine1234/repo && grep -rn '/' src | cut -d / -f 2"}, []),
    ("Bash", {"command": "cat {projects}/copy/sid-1/tool-results/a.txt"}, []),
    ("Bash", {"command": "cat {projects}/copy/sid-2.jsonl"}, ["{projects}"]),
    ("Write", {"file_path": "docs/a.md", "content": "see {home}/code/first"}, []),
    ("Grep", {"pattern": "{home}/code/first"}, []),
])
def test_a_forbidden_place_is_found_in_what_a_call_names(monkeypatch, tool, given, found):
    projects = claude_home.projects_dir()

    def fill(text: str) -> str:
        return text.replace("{home}", str(Path.home())).replace("{projects}", str(projects))

    use = bm.ToolUse(tool, {k: fill(v) for k, v in given.items()}, "out", None, failed=True)
    guard = [Path.home() / "code" / "first"]
    assert proof.outside([use], guard, "sid-1", "work-mine1234") == [fill(f) for f in found]


def test_hints_come_with_their_text_and_the_next_steps_and_a_quoted_notice_is_none():
    def attached(text):
        return {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": [text]}}

    def result(text):
        return {"type": "user", "message": {"content": [{"type": "tool_result", "content": [{"type": "text", "text": text}]}]}}

    def said(*blocks):
        return {"type": "assistant", "message": {"content": list(blocks)}}

    notice = f"{proof.NOTICE} that documents still use.\n- docs/a.md:3 `old`\nCheck these lines. All documents to check: ctx after abc"
    entries = [attached(f"RETRIEVED DATA from wscontext history {proof.BRIEF}."), attached("another hook"),
               said({"type": "text", "text": "I read it."}, {"type": "tool_use", "name": "Bash", "input": {"command": "git  commit"}}),
               attached(f"{proof.HINT} that may need a change too.\n- b.py: x"), result(f"[main abc] x\n{notice}\n 1 file changed"),
               result(f"src/x.py:   print('{proof.NOTICE}')"), said({"type": "tool_use", "name": "Read", "input": {"file_path": "docs/a.md"}})]
    found = proof.hints(entries)
    assert [h["kind"] for h in found] == ["brief", "plan hint", "commit notice"]
    assert found[0]["next"] == ["says: I read it.", "Bash: git commit", "Read: docs/a.md"]
    assert found[2]["text"] == notice and found[2]["next"] == ["Read: docs/a.md"]


def test_ctx_calls_keep_their_output_and_include_the_script_of_the_kit():
    uses = [bm.ToolUse("Bash", {"command": c}, "out", None) for c in ("ls", "ctx why a.py:1", "sh /kit/stage-checks.sh ready")]
    assert [(c["command"], c["output"]) for c in proof.ctx_calls(uses)] == [
        ("ctx why a.py:1", "out"), ("sh /kit/stage-checks.sh ready", "out")]


# --- the rules and the report --------------------------------------------------------------------

def rows(task: str, setup: str, right: int, of: int, tokens: int = 1000, kind: str = "change") -> list[dict]:
    """`of` finished runs, `right` of them at once, with `tokens` in all."""
    return [{"task": task, "kind": kind, "setup": setup, "run": n + 1, "state": "done", "cost_usd": 1.0, "not_counted": [],
             "outcome": "right at once" if n < right else "right after one correction", "tries": [{"seconds": 60}],
             "files_missed": [], "documents_wrong": [], "hints": [], "ctx": [],
             "figures": {"tokens_with_agents": tokens // of}} for n in range(of)]


@pytest.mark.parametrize(("kind", "of", "runs", "before", "after", "said"), [
    ("change", 12, 2, (5, 1200), (8, 1200), "it helps with this kind of work"),
    ("change", 12, 2, (5, 1200), (7, 1200), "no help was shown"),
    ("change", 12, 2, (8, 1200), (5, 600), "it harms"),
    ("change", 12, 2, (7, 1200), (5, 1200), "no help was shown"),
    ("question", 16, 2, (5, 1600), (9, 1600), "it helps with this kind of work"),
    ("question", 16, 2, (5, 1600), (8, 1600), "no help was shown"),
    ("question", 16, 2, (9, 1600), (5, 1600), "it harms"),
    ("change", 12, 2, (5, 1200), (7, 960), "it saves cost, not errors"),
    ("change", 12, 2, (5, 1200), (7, 972), "no help was shown"),
    ("change", 12, 2, (5, 1200), (7, 1440), "it harms: it costs more, without fewer errors"),
    ("change", 12, 2, (5, 1200), (7, 1428), "no help was shown"),
    ("change", 12, 2, (5, 1200), (8, 2400), "it helps with this kind of work"),
    # one run for each task: the limits are halved, rounded up
    ("change", 6, 1, (2, 600), (4, 600), "it helps with this kind of work"),
    ("change", 6, 1, (2, 600), (3, 600), "no help was shown"),
    ("question", 8, 1, (2, 800), (4, 800), "it helps with this kind of work"),
    ("question", 8, 1, (2, 800), (3, 800), "no help was shown"),
])
def test_the_rules_at_each_limit_and_just_below(kind, of, runs, before, after, said):
    a, b = rows("t", "documents", before[0], of, before[1]), rows("t", "wscontext", after[0], of, after[1])
    assert proof.verdict(kind, a, b, runs) == said


def test_the_kit_is_judged_only_by_correct_changes():
    a, b = rows("t", "wscontext", 5, 12, 1200), rows("t", "kit", 7, 12, 600)
    assert proof.verdict("change", a, b, 2, cost_counts=False) == "no help was shown"


def test_the_report_names_a_missing_run_and_decides_nothing_without_it(folder):
    tasks = proof.load(folder)[1]
    saved = [r for s, right in (("documents", 0), ("wscontext", 2), ("kit", 2)) for r in rows("twice", s, right, 2)]
    questions = [r for s in ("documents", "wscontext") for r in rows("q1", s, 1, 2, kind="question")]
    text = proof.report(tasks, saved[:-1] + questions, 2)
    assert "9 of 10 agreed runs are counted" in text
    assert "| twice | kit | 2 | **MISSING** |" in text
    assert "**Does the kit help, on top of wscontext?** Not decided, 1 run(s) are missing." in text
    assert "**Does wscontext help?** No help was shown." in text
    assert "MISSING" not in proof.report(tasks, saved + questions, 2)
    saved[0]["not_counted"] = ["named /x"]
    text = proof.report(tasks, saved + questions, 2)
    assert "- twice, documents, run 1: named /x" in text and "Not decided, 1 run(s) are missing" in text


def test_the_dry_run_prints_the_runs_and_commands_and_starts_nothing(folder, monkeypatch, capsys):
    def refuse(*a, **k):
        raise AssertionError(f"the dry run started a process: {a}")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    assert proof.main(["--dir", str(folder), "--dry-run", "--run", "1", "--max-total-usd", "19"]) == 0
    out = capsys.readouterr().out
    assert "5 new run(s), at most $19.00 by their limits" in out and "so all fit" in out
    commands = [line for line in out.splitlines() if line.startswith("  claude -p")]
    assert len(commands) == 5 and all("--model claude-opus-5-6" in c and "--permission-mode dontAsk" in c for c in commands)
    assert out.rstrip().endswith("nothing run") and not (folder / "results").exists()


def test_a_paid_start_needs_a_total_and_a_free_mode_cannot_start_a_session(folder, tmp_path, capsys):
    with pytest.raises(SystemExit):
        proof.main(["--dir", str(folder)])
    assert "needs --max-total-usd" in capsys.readouterr().err
    with pytest.raises(Fail, match="never starts a session"):
        proof.FreeAcc(tmp_path, None, None, 0, {}).claude(tmp_path, "x")


def test_an_unknown_task_or_setup_is_refused(folder, capsys):
    assert proof.main(["--dir", str(folder), "--dry-run", "--only", "nope"]) == 1
    assert proof.main(["--dir", str(folder), "--dry-run", "--setup", "nope"]) == 1
    err = capsys.readouterr().err
    assert "unknown task(s): nope" in err and "unknown setup in nope" in err
