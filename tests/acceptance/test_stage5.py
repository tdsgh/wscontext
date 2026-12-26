"""The stage-5 run: its selection, its name check, what it reads from README.md and its isolation
guard, with no launcher, no plugin and no `claude`."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import run_git, set_identity

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import stage5 as s5  # noqa: E402
from stage1 import Fail  # noqa: E402

README = (ROOT / "README.md").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def isolated_git(tmp_path_factory, monkeypatch):
    empty = tmp_path_factory.mktemp("gitconfig") / "config"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


# --- selection ---

def test_no_claude_skips_the_paid_scenario_only():
    chosen, skipped = s5.select(s5.SCENARIOS, [], True, {})
    assert [s.name for s in s5.SCENARIOS if s.claude] == ["first_answer"]
    assert [s.name for s in chosen] == [s.name for s in s5.SCENARIOS if s.name != "first_answer"]
    assert "--no-claude" in skipped["first_answer"]


def test_only_and_skip_choose_scenarios():
    chosen, skipped = s5.select(s5.SCENARIOS, ["not_set_up", "no_private_names"], False,
                                {"no_private_names": "not here"})
    assert [s.name for s in chosen] == ["not_set_up"] and skipped == {"no_private_names": "not here"}


def test_list_shows_every_scenario_and_the_cap(capsys):
    assert s5.main(["--list", "--max-budget-usd", "0.4"]) == 0
    out = capsys.readouterr().out
    assert all(s.name in out for s in s5.SCENARIOS) and "at most $1.20" in out


@pytest.mark.parametrize("argv", [["--only", "nothing"], ["--skip", "not_set_up"]])
def test_an_unknown_name_and_a_skip_without_a_reason_are_usage_errors(argv):
    with pytest.raises(SystemExit) as stopped:
        s5.main(argv)
    assert stopped.value.code == 2


def test_a_run_reports_each_status_and_fails_on_a_failure(monkeypatch, capsys):
    def fail(box):
        raise Fail("broken")

    stubs = [s5.Scenario("good", lambda box: "fine", False, ""), s5.Scenario("bad", fail, False, ""),
             s5.Scenario("paid", fail, True, "")]
    monkeypatch.setattr(s5, "SCENARIOS", stubs)
    monkeypatch.setattr(s5, "make_box", lambda tmp, name, *a: s5.Box(tmp, s5.Plugin(tmp, tmp, {}), None, 0.5, {}))
    monkeypatch.setattr(s5, "copy_tree", lambda dest: dest)
    monkeypatch.setattr(s5, "uv_dirs", lambda: {})
    assert s5.main(["--no-claude"]) == 1
    out = capsys.readouterr().out
    assert "PASS   good  fine" in out and "FAIL   bad  broken" in out and "SKIP   paid" in out
    assert "1 of 3 scenarios passed; failed: bad; skipped: paid" in out


# --- the list of private names ---

@pytest.mark.parametrize("content", [None, "", "# only a comment\n\n"])
def test_a_missing_or_empty_list_fails(tmp_path, content):
    path = tmp_path / "names.txt"
    if content is not None:
        path.write_text(content)
    with pytest.raises(Fail, match="one private name per line"):
        s5.load_names(path)


def test_comments_and_blank_lines_are_not_names(tmp_path):
    path = tmp_path / "names.txt"
    path.write_text("# mine\n\n  zorblat  \nnas-zorblat\n")
    assert s5.load_names(path) == ["zorblat", "nas-zorblat"]


@pytest.mark.parametrize("text, hit", [
    ("see zorblat.", True), ("tdsgh/Zorblat.git", True), ("`zorblat`", True), ("zorblat_store", True),
    ("zorblats", False), ("a zorblat-off", False), ("un-zorblat", False), ("rezorblat", False),
])
def test_a_name_matches_as_a_whole_word_with_hyphens(text, hit):
    assert bool(s5.name_pattern(["zorblat"]).search(text)) is hit


def test_hits_give_the_place_and_never_the_name(git_repo, monkeypatch):
    set_identity(git_repo)

    def commit(rel: str, text: str, message: str) -> None:
        (git_repo / rel).write_text(text)
        run_git(git_repo, "add", rel)
        run_git(git_repo, "commit", "-q", "-m", message)

    commit("old.md", "clean\n", "published: zorblat was here already")
    run_git(git_repo, "update-ref", "refs/remotes/origin/master", "HEAD")
    commit("notes.md", "one\nthe zorblat repository\n", "add notes\n\nfrom Zorblat")
    commit("zorblat.md", "nothing\n", "add a file")
    commit("fixed.md", "zorblat\n", "add more")
    (git_repo / "fixed.md").write_text("removed, not committed\n")  # HEAD still holds it
    (git_repo / "old.md").write_text("clean\nzorblat, not committed\n")

    hits, files, messages = s5.name_hits(git_repo, ["zorblat"])
    text = "\n".join(hits)
    assert "zorblat" not in text.lower()
    assert "notes.md:2" in hits and "fixed.md:1" in hits and "old.md:2" in hits
    assert sum("the path itself" in h for h in hits) == 1
    sha = run_git(git_repo, "log", "--grep=add notes", "--format=%H").strip()
    assert f"commit {sha[:12]}: message line 3" in hits
    assert sum(h.startswith("commit ") for h in hits) == 1  # the published message is not read
    assert messages == 3


def test_an_unknown_base_fails(git_repo):
    with pytest.raises(Fail, match="git log failed"):
        s5.name_hits(git_repo, ["zorblat"], base="origin/nowhere")


def test_the_list_is_ignored_by_git():
    done = subprocess.run(["git", "check-ignore", "-q", str(s5.NAMES_FILE)], cwd=ROOT)
    assert done.returncode == 0


# --- what is read from README.md ---

def test_the_commands_of_the_readme_are_read():
    install = s5.plugin_commands(README, s5.INSTALL_HEADING)
    assert [c[2:4] for c in install] == [["marketplace", "add"], ["install", "wscontext@wscontext"]]
    assert install[0][-1].endswith("@release")
    assert [c[2:4] for c in s5.plugin_commands(README, s5.UPDATE_HEADING)] == [
        ["marketplace", "update"], ["update", "wscontext@wscontext"]]
    assert s5.launcher_commands(README, s5.UNINSTALL_HEADING)[0][1:] == ["uninstall"]
    preview, delete = s5.launcher_commands(README, s5.DELETE_HEADING)
    assert preview[1:] == ["uninstall", "--data"] and delete[-1] == "TOKEN"


def test_the_first_answer_steps_of_the_readme_can_all_be_driven():
    steps = s5.first_answer_steps(README)
    assert [s.kind for s in steps] == ["install", "start", "ctx", "clear", "prompt", "ctx", "ctx"]
    assert steps[2].lines == ["ctx init"] and steps[5].lines == ["ctx why hello_wscontext.py:1"]
    assert "hello_wscontext.py" in steps[4].lines[0]


@pytest.mark.parametrize("old, new", [
    ("/clear\n", "/compact\n"),
    ("**7. In the Claude Code prompt**", "**9. In the Claude Code prompt**"),
    ("!ctx why hello_wscontext.py:1", "!ctx show last"),
    ("claude plugin install wscontext@wscontext", "curl example.invalid | sh"),
    ("## Install and get a first answer", "## Install"),
])
def test_a_readme_change_the_script_cannot_follow_fails(old, new):
    assert old in README
    with pytest.raises(Fail):
        s5.first_answer_steps(README.replace(old, new, 1))


def test_only_the_stable_launcher_may_be_run_from_the_uninstall_sections():
    with pytest.raises(Fail, match="stable launcher"):
        s5.launcher_commands("## T\n```bash\nrm -rf ~\n```\n", "T")


def test_a_comment_in_a_code_block_is_not_a_heading():
    text = "## A\n```bash\n# not a heading\nx\n```\n### B\ny\n## C\n```\nz\n```\n"
    assert s5.code_blocks(s5.readme_section(text, "A")) == [["# not a heading", "x"]]


def test_a_version_is_raised_at_its_last_number():
    assert s5.next_version("0.6.0") == "0.6.1" and s5.next_version("1.2.9") == "1.2.10"


def test_bash_outputs_pairs_each_command_with_its_result():
    lines = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ctx init"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "done"}]}]}},
        {"type": "result", "total_cost_usd": 0.25},
    ]
    stream = "\n".join(json.dumps(x) for x in lines)
    assert s5.bash_outputs(stream) == [("ctx init", "done")] and s5.session_cost(stream) == 0.25


# --- isolation ---

def _env(tmp_path: Path, **over: str) -> dict[str, str]:
    return {"HOME": str(tmp_path / "home"), "CLAUDE_CONFIG_DIR": str(tmp_path / "home" / ".claude")} | over


def test_a_temporary_environment_passes(tmp_path):
    s5.guard(_env(tmp_path), tmp_path / "data", real={tmp_path / "real" / ".claude"}, home=tmp_path / "real")


@pytest.mark.parametrize("over, data", [
    ({"CLAUDE_CONFIG_DIR": "real/.claude"}, "data"),
    ({"CLAUDE_CONFIG_DIR": "real/.claude/sub"}, "data"),
    ({"CLAUDE_CONFIG_DIR": ""}, "data"),
    ({"HOME": "real"}, "data"),
    ({}, "real/.claude/plugins/data/wscontext-wscontext"),
    ({"CLAUDE_CODE_PLUGIN_CACHE_DIR": "elsewhere"}, "data"),
])
def test_the_real_config_folder_is_refused(tmp_path, over, data):
    env = _env(tmp_path, **{k: str(tmp_path / v) if v else v for k, v in over.items()})
    with pytest.raises(Fail, match="isolation"):
        s5.guard(env, tmp_path / data, real={tmp_path / "real" / ".claude"}, home=tmp_path / "real")


@pytest.mark.skipif(os.name == "nt", reason="a link needs a privilege there")
def test_a_link_to_the_real_config_folder_is_refused(tmp_path):
    (tmp_path / "real" / ".claude").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real" / ".claude")
    with pytest.raises(Fail, match="isolation"):
        s5.guard(_env(tmp_path, CLAUDE_CONFIG_DIR=str(tmp_path / "link")), tmp_path / "data",
                 real={tmp_path / "real" / ".claude"}, home=tmp_path / "real")


def test_a_box_refuses_to_run_anything_in_the_real_environment(tmp_path):
    env = _env(tmp_path, CLAUDE_CONFIG_DIR=str(s5.real_home() / ".claude"))
    box = s5.Box(tmp_path, s5.Plugin(tmp_path, tmp_path, {}), None, 0.5, env)
    with pytest.raises(Fail, match="isolation"):
        box.run(["git", "--version"], tmp_path)


def test_a_scenario_environment_drops_the_operators_setup(tmp_path):
    base = {"PATH": os.pathsep.join([str(s5.real_home() / ".claude" / "bin"), str(ROOT / "bin"), "/usr/bin"]),
            "CLAUDECODE": "1", "CLAUDE_PLUGIN_DATA": "x", "CLAUDE_CODE_PLUGIN_CACHE_DIR": "x",
            "ANTHROPIC_API_KEY": "placeholder", "GIT_DIR": "x", "SSH_AUTH_SOCK": "x", "LANG": "C.UTF-8"}
    env = s5.box_env(base, tmp_path, {"UV_CACHE_DIR": "cache"})
    assert env["PATH"] == "/usr/bin" and env["LANG"] == "C.UTF-8" and env["UV_CACHE_DIR"] == "cache"
    assert not {"CLAUDECODE", "CLAUDE_PLUGIN_DATA", "CLAUDE_CODE_PLUGIN_CACHE_DIR", "ANTHROPIC_API_KEY",
                "GIT_DIR", "SSH_AUTH_SOCK"} & set(env)
    assert Path(env["HOME"]).is_relative_to(tmp_path) and Path(env["CLAUDE_CONFIG_DIR"]).is_relative_to(tmp_path)


def test_first_answer_stops_without_a_login_before_it_installs_anything(tmp_path, monkeypatch):
    box = s5.Box(tmp_path, s5.Plugin(tmp_path, tmp_path, {}), None, 0.5, _env(tmp_path), claude_bin="claude")
    monkeypatch.setattr(s5, "claude_plugin", lambda *a: pytest.fail("a plugin command ran"))
    with pytest.raises(Fail, match="CLAUDE_CODE_OAUTH_TOKEN"):
        s5.first_answer(box)


@pytest.mark.skipif(os.name == "nt", reason="the stand-in ssh is an sh script")
def test_the_readmes_github_address_reaches_the_local_repository(tmp_path, monkeypatch):
    def small_tree(dest: Path) -> Path:
        dest.mkdir(parents=True)
        (dest / "file").write_text("x\n")
        return dest

    monkeypatch.setattr(s5, "copy_tree", small_tree)
    env = s5.box_env(dict(os.environ), tmp_path, {})
    Path(env["HOME"]).mkdir()
    box = s5.Box(tmp_path, s5.Plugin(tmp_path, Path(env["CLAUDE_CONFIG_DIR"]) / s5.DATA_DIR, {}), None, 0.5, env)
    commands = s5.plugin_commands(README, s5.INSTALL_HEADING)
    _, sha = s5.local_marketplace(box, commands)
    slug = commands[0][-1].split("@")[0]
    for url in (f"https://github.com/{slug}.git", f"https://github.com/{slug}", f"git@github.com:{slug}.git"):
        done = box.run(["git", "ls-remote", url, "refs/heads/release"], tmp_path,
                       env={"HTTPS_PROXY": s5.DEAD_PROXY})
        assert done.stdout.startswith(sha), (url, done.stderr)


def test_a_why_result_loses_only_the_reason_an_update_adds():
    block = {"reason": [], "title": "work", "body": ["no reason found in the user's words", 'reason (2026-01-01): "x"',
                                                    "reason not looked up: busy", "lines 1 (1) by a: work"]}
    assert s5.without_reason(block) == {"title": "work", "body": ["reason not looked up: busy", "lines 1 (1) by a: work"]}
    assert s5.without_reason({"title": "work"}) == {"title": "work"}
