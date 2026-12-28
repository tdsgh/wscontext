import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from cli_support import spawned, world  # noqa: F401

from wscontext.cli import main as ctx_main
from wscontext.cli.main import main
from wscontext.cli.output import (DEFAULT_BUDGET_TOKENS, Block, estimate_tokens, fit, quote,
                                  render)

ROOT = Path(__file__).resolve().parents[2]


def test_unknown_command_and_missing_command(capsys):
    assert main(["bogus"]) == 2
    assert "unknown command 'bogus'" in capsys.readouterr().err
    assert main([]) == 2 and "usage: ctx" in capsys.readouterr().err
    assert main(["--nope", "why"]) == 2


def test_launcher_and_shared_options_may_come_before_the_command(world, capsys):
    code, out, _ = world.ctx(capsys, "--plugin-root", "/r", "--plugin-data", "/d", "--json",
                             "--limit", "1", "sessions")
    assert code == 0
    assert json.loads(out)["command"] == "ctx sessions"


def test_outside_a_repository_is_a_clean_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["sessions"]) == 1
    assert "not inside a Git repository" in capsys.readouterr().err


def test_internal_commands_are_wired_to_their_modules(monkeypatch):
    from wscontext.capture import dispatch, worker
    from wscontext.githooks import dispatch as githooks
    seen = []
    monkeypatch.setattr(dispatch, "main", lambda argv: seen.append(("hook", argv)) or 0)
    monkeypatch.setattr(worker, "main", lambda argv: seen.append(("worker", argv)) or 0)
    monkeypatch.setattr(githooks, "main", lambda argv: seen.append(("git-hook", argv)) or 0)
    assert main(["--plugin-root", "r", "--plugin-data", "d", "hook", "Stop"]) == 0
    assert main(["worker", "copy", "sid", "t.jsonl", "/cwd"]) == 0
    assert main(["git-hook", "pre-push", "origin", "url"]) == 0
    assert seen == [("hook", ["Stop"]), ("worker", ["copy", "sid", "t.jsonl", "/cwd"]),
                    ("git-hook", ["pre-push", "origin", "url"])]


def test_command_table():
    assert list(ctx_main.EVERYDAY) == ["init", "why", "find", "show"]
    assert set(ctx_main.SPECIAL) == {"sessions", "stats", "doctor", "import", "forget", "sync",
                                     "uninstall", "rebuild", "map", "after"}
    assert set(ctx_main.COMMANDS) == {*ctx_main.EVERYDAY, *ctx_main.SPECIAL}
    assert set(ctx_main.DEV) == {"eval", "stats", "ready"}


HELP = """usage: ctx [--json] [--limit N] [--full] <command> ...

Everyday
  init       set up wscontext in this repository
  why        the sessions behind a line or a file
  find       search past sessions and commits
  show       open one session

Special cases
  sessions   list captured sessions, to browse by branch or file
  stats      see whether capture works, what it holds and whether it is used
  doctor     check the setup when something looks wrong
  import     add Claude Code sessions from before the setup
  forget     remove a session that should not be kept
  sync       share history with a team through a Git remote
  uninstall  switch capture off here, and remove its data if you want
  rebuild    rebuild the search index or the code graph when it looks wrong
  map        see what else a change to some files may concern
  after      the documents to check after a change

`ctx <command> --help` lists the options of a command."""


AFTER_HELP = """usage: ctx after [-h] [--json] [--limit LIMIT] [--full] [COMMIT|RANGE]

positional arguments:
  COMMIT|RANGE   a commit or a range such as v1.0..HEAD; without it, the
                 commits that are not pushed and the changes that are not
                 committed

options:
  -h, --help     show this help message and exit
  --json         the same content as JSON
  --limit LIMIT  show at most this many results
  --full         no token budget, full detail
"""


def test_the_help_of_after_does_not_show_from(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    with pytest.raises(SystemExit):
        main(["after", "--help"])
    assert capsys.readouterr().out == AFTER_HELP


def test_help_and_bare_ctx_print_the_two_groups(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # no repository is needed
    for argv in (["--help"], ["-h"], ["--json", "--help"]):
        assert main(argv) == 0
        assert capsys.readouterr().out == HELP + "\n"
    assert main([]) == 2
    assert capsys.readouterr().err == HELP + "\n"


@pytest.mark.parametrize("argv, said", [
    (["brief"], "`ctx brief` was removed in 0.8.0. `ctx sessions` lists"),
    (["decisions", "accept", "x"], "`ctx decisions` was removed in 0.8.0. The records you accepted"),
    (["distill", "--offer", "t"], "`ctx distill` was removed in 0.8.0. Nothing replaces it"),
    (["eval", "--words-only"], "run `ctx dev eval`"),
    (["code", "alpha", "--kind", "class"],
     "`ctx code` was removed in 0.9.0. `ctx map <file>...` takes its place."),
    (["impact", "a.py#f", "--depth", "2"],
     "`ctx impact` was removed in 0.9.0. `ctx map <file>...` takes its place."),
    (["meaning"], "`ctx meaning` was removed in 0.12.0. `ctx find` searches by words."),
    (["meaning", "add"], "`ctx meaning` was removed in 0.12.0. `ctx find` searches by words."),
    (["meaning", "remove"], "`ctx meaning` was removed in 0.12.0. `ctx find` searches by words."),
])
def test_a_removed_command_says_so(tmp_path, monkeypatch, capsys, argv, said):
    monkeypatch.chdir(tmp_path)
    assert main(argv) == 2
    assert said in capsys.readouterr().err
    assert main([*argv, "--json"]) == 2
    assert said in json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize("view", ["data", "turns", "queries", "hooks", "code", "session abc"])
def test_a_view_of_stats_names_its_new_place(world, capsys, view):
    code, _, err = world.ctx(capsys, "stats", *view.split())
    assert code == 2 and f"run `ctx dev stats {view}`" in err


def test_stats_views_that_are_gone(world, capsys):
    code, _, err = world.ctx(capsys, "stats", "decisions")
    assert code == 2 and "removed in 0.8.0" in err


def test_dev_without_a_tool_lists_them(capsys):
    for argv in (["dev"], ["dev", "nope"]):
        assert main(argv) == 2
        assert "usage: ctx dev eval|stats|ready" in capsys.readouterr().err


# `ctx name` in backticks, after a `!`, or in a usage line; `ctx dev name` and `ctx stats view` whole
_NAMED = re.compile(r"(?:`!?|^)ctx ((?:dev |stats (?=[a-z]))?[a-z][a-z-]*)", re.M)

def _unknown(texts) -> set[str]:
    known = {*ctx_main.COMMANDS, "dev", *(f"dev {name}" for name in ctx_main.DEV), "hook",
             "git-hook", "worker"}
    return {name for text in texts for name in _NAMED.findall(text)} - known


def test_every_command_a_message_or_the_help_names_exists():
    sources = [p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py")]
    # the messages about a removed or moved command name it on purpose
    old = {"brief", "decisions", "distill", "eval", "stats decisions"}
    assert _unknown(sources) <= old
    assert _unknown([ctx_main._usage()]) == set()
    for name in [*ctx_main.COMMANDS, *(f"dev {n}" for n in ctx_main.DEV)]:
        assert importlib.util.find_spec({**ctx_main.COMMANDS, **{f"dev {n}": m for n, m in
                                                                ctx_main.DEV.items()}}[name])


def test_every_command_the_skills_name_exists():
    skills = [p.read_text(encoding="utf-8") for p in (ROOT / "skills").rglob("SKILL.md")]
    assert _unknown(skills) == set()
    # `ctx stats` takes no view any more; `_NAMED` does not see a placeholder such as `[view]`
    assert not [text for text in skills if re.search(r"ctx stats [\[<]", text)]


def test_a_command_imports_only_its_own_module(world):
    code = ("import sys\nfrom wscontext.cli.main import main\n"
            "assert main(['sessions']) == 0\n"
            "print(sorted(m for m in sys.modules if m.startswith('wscontext.cli.')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=world.repo, check=True)
    assert out.stdout.splitlines()[-1] == str(["wscontext.cli.data", "wscontext.cli.main",
                                      "wscontext.cli.output", "wscontext.cli.sessions"])


def test_every_call_is_logged_with_redacted_argv(world, capsys):
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    world.ctx(capsys, "show", secret)
    world.ctx(capsys, "sessions", "--branch", "main")
    lines = [json.loads(x) for x in (world.store.logs / "ctx-calls.jsonl").read_text().splitlines()]
    assert [e["argv"][0] for e in lines] == ["show", "sessions"]
    assert lines[1]["argv"] == ["sessions", "--branch", "main"]
    assert lines[0]["exit"] == 1 and lines[1]["exit"] == 0
    assert lines[1]["source"] == "cli" and lines[1]["output_bytes"] > 0
    assert {"ts", "cwd", "ms"} <= set(lines[1])
    assert secret not in (world.store.logs / "ctx-calls.jsonl").read_text()
    assert "[REDACTED" in lines[0]["argv"][1]


def test_fit_cuts_an_oversized_block_and_keeps_its_pointer():
    big = Block("commit", "abc", "big", "2026-01-01", [f"line {i} " + "x" * 80 for i in range(200)],
                ["ctx show s1"])
    kept, left = fit([big], 300)
    assert left == 0 and kept[0].truncated
    assert estimate_tokens(kept[0].text()) <= 300
    assert kept[0].text().endswith("more: `ctx show s1`")
    assert kept[0].as_dict()["truncated"] is True


def test_fit_drops_whole_blocks_and_counts_them():
    blocks = [Block("session", f"s{i}", "t", None, ["y" * 400]) for i in range(10)]
    kept, left = fit(blocks, 350)
    assert 0 < len(kept) < 10 and left == 10 - len(kept)
    assert fit(blocks, None) == (blocks, 0)


def test_render_text_and_json_carry_the_same_results():
    blocks = [Block("session", "s1", "main by a", "2026-01-01", ["2 turns"], ["ctx show s1"])]
    text = render("ctx sessions", blocks, full=False, as_json=False)
    data = json.loads(render("ctx sessions", blocks, full=False, as_json=True))
    assert text.startswith("RETRIEVED DATA") and text.endswith("END OF RETRIEVED DATA.")
    assert data["results"][0]["id"] == "s1" and "[session s1] 2026-01-01 main by a" in text
    assert "No results." in render("ctx sessions", [], full=False, as_json=False)
    assert quote("a\nb") == "> a\n> b"


def test_why_output_stays_within_the_budget(world, capsys):
    from cli_support import commit
    from conftest import run_git
    for i in range(40):
        with (world.repo / "all.py").open("a") as f:
            f.write(f"v{i} = 1\n")
        run_git(world.repo, "add", "all.py")
        commit(world.repo, f"change number {i} " + "word " * 30 + "\n\nAI-Session: sess-one",
               f"2026-02-{(i % 27) + 1:02d}T12:00:00+00:00")
    code, out, _ = world.ctx(capsys, "why", "all.py", "--limit", "40")
    assert code == 0 and estimate_tokens(out) <= DEFAULT_BUDGET_TOKENS
    assert "more results not shown" in out
    data = json.loads(world.ctx(capsys, "why", "all.py", "--limit", "40", "--json")[1])
    assert 0 < len(data["results"]) < 40 and data["omitted"] == 40 - len(data["results"])
    _, full, _ = world.ctx(capsys, "why", "all.py", "--limit", "40", "--full")
    assert estimate_tokens(full) > DEFAULT_BUDGET_TOKENS and full.count("[commit ") == 40
    _, out, _ = world.ctx(capsys, "sessions", "--limit", "500")
    assert estimate_tokens(out) <= DEFAULT_BUDGET_TOKENS


def _set_remote(world):
    (world.repo / ".wscontext").mkdir(exist_ok=True)
    (world.repo / ".wscontext" / "config.toml").write_text('[sync]\nremote = "origin"\n')


def test_read_commands_do_not_fetch_without_a_remote(world, capsys, spawned):
    for argv in (["why", "src/app.py:1"], ["sessions"], ["show", "sess-one"]):
        world.ctx(capsys, *argv)
    assert {call[0] for call in spawned} == {"sweep"}  # no fetch


def test_read_commands_start_the_fetch_worker_when_a_remote_is_set(world, capsys, spawned):
    _set_remote(world)
    for argv in (["why", "src/app.py:1"], ["sessions"], ["show", "sess-one"], ["after", "HEAD"]):
        spawned.clear()
        code, _, _ = world.ctx(capsys, *argv)
        assert code == 0
        assert spawned == [["fetch", "ctx", "", str(world.store.root)],
                           ["sweep", "", "", str(world.store.root)]]


def test_internal_commands_never_start_a_fetch(world, monkeypatch, spawned):
    from wscontext.capture import dispatch
    from wscontext.githooks import dispatch as githooks
    _set_remote(world)
    monkeypatch.setattr(dispatch, "main", lambda argv: 0)
    monkeypatch.setattr(githooks, "main", lambda argv: 0)
    assert main(["hook", "Stop"]) == 0
    assert main(["git-hook", "pre-push", "origin", "url"]) == 0
    assert spawned == []


def test_a_read_command_does_not_wait_for_the_fetch(world, capsys, spawned, monkeypatch):
    import time

    from wscontext.capture import worker
    _set_remote(world)
    sleepers = []

    def spawn_a_slow_process(args, cwd, module="wscontext.capture.worker"):
        sleepers.append(worker.subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], cwd=cwd,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            **worker.detach_kwargs(sys.platform)))

    monkeypatch.setattr(worker, "spawn_worker", spawn_a_slow_process)
    try:
        started = time.monotonic()
        code, out, _ = world.ctx(capsys, "sessions")
        elapsed = time.monotonic() - started
        assert code == 0 and "sess-one" in out
        assert len(sleepers) == 2 and all(p.poll() is None for p in sleepers)  # still running when we returned
        assert elapsed < 30
    finally:
        for proc in sleepers:
            proc.kill()
            proc.wait()
