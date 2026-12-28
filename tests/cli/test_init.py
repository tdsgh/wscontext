import io
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from cli_support import isolated_git, spawned  # noqa: F401
from conftest import run_git, script_command, sh_path

from wscontext.cli import init as ctx_init
from wscontext.cli.main import main
from wscontext.cli.sync import set_remote
from wscontext.config import Config, StoreConfig, load_config
from wscontext.githooks.install import HOOKS, OLD_STABLE_LAUNCHER
from wscontext.graph import db, start, worker
from wscontext.history.branch import HISTORY_REF, LEGACY_REF, commit_paths, read_tip
from wscontext.store.paths import StorePaths

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def ctx(capsys, *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out.removesuffix("\n"), out.err.removesuffix("\n")


@pytest.fixture
def plugin(tmp_path: Path) -> dict[str, Path]:
    """A plugin root with a launcher that runs the Git-hook dispatcher, and an empty data dir."""
    root = tmp_path / "cache" / "wscontext" / "0.1.0"
    (root / "bin").mkdir(parents=True)
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text('{"name": "wscontext", "version": "0.1.0"}')
    launcher = root / "bin" / "ctx"
    launcher.write_text('#!/bin/sh\nwhile [ "${1#--plugin}" != "$1" ]; do shift 2; done\n'
                        '[ "$1" = git-hook ] && shift\n'
                        # no graph worker, so none outlives a test
                        f"exec '{sys.executable}' -c 'import sys; from wscontext.graph import start; "
                        "start.start_worker = lambda store: True; from wscontext.githooks import dispatch; "
                        "sys.exit(dispatch.main(sys.argv[1:]))' \"$@\"\n")
    launcher.chmod(0o755)
    data = tmp_path / "data"
    data.mkdir()
    (data / "plugin-root").write_text(root.as_posix())
    (data / "venv").mkdir()
    (data / "venv" / ".lock-hash").write_text(f"{root.as_posix()} 1 2")  # as bin/ctx writes it
    return {"root": root, "data": data}


@pytest.fixture
def opts(plugin) -> list[str]:
    return ["--plugin-root", str(plugin["root"]), "--plugin-data", str(plugin["data"])]


@pytest.fixture
def repo(git_repo: Path, monkeypatch, spawned) -> Path:  # noqa: F811
    monkeypatch.chdir(git_repo)
    return git_repo


def test_default_config_template_is_the_defaults():
    text = ctx_init.default_config_toml()
    parsed = tomllib.loads(text)
    assert parsed == {"redaction": {"extra_patterns": []}, "sync": {}, "retention": {"raw_days": 180},
                      "capture": {"tool_result_max_chars": 0}, "retrieval": {"prompt_brief": True},
                      "graph": {"exclude": [], "commit_notice": True}}
    # each of the seven has its own comment line, `remote` too, which is unset
    lines = text.splitlines()
    assert sum(x.startswith("# ") for x in lines) == 7
    assert "`remote`" in lines[lines.index("[sync]") + 1]
    # the committed file and the template agree with the dataclasses, and so with each other
    assert tomllib.loads((REPO_ROOT / ".wscontext" / "config.toml").read_text()) == parsed


def test_init_doctor_uninstall_roundtrip(repo, opts, plugin, capsys):
    hook = repo / ".git" / "hooks" / "post-commit"
    hook.write_text("#!/bin/sh\necho mine >> .mine\n")
    hook.chmod(0o755)
    (repo / "CLAUDE.md").write_text("# Mine\n\nKeep this.\n")

    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0, out
    assert "created .wscontext/config.toml" in out
    assert "existing hooks kept and chained: post-commit" in out
    assert load_config(repo) == Config()
    for name in HOOKS:
        assert (repo / ".git" / "hooks" / name).exists()
    stable = plugin["data"] / "bin" / "ctx"
    assert stable.as_posix() in (repo / ".git" / "hooks" / "pre-push").read_text()
    claude_md = (repo / "CLAUDE.md").read_text()
    assert claude_md.startswith("# Mine\n\nKeep this.\n") and "`ctx why" in claude_md

    # the chained hook and wscontext both run on a commit
    (repo / "b.txt").write_text("b\n")
    run_git(repo, "add", "b.txt")
    run_git(repo, "commit", "-q", "-m", "second")
    assert (repo / ".mine").exists()

    code, out, _ = ctx(capsys, *opts, "doctor")
    assert "[  OK] git hooks: 7 of 7 installed" in out
    assert "chained hooks: post-commit" in out
    assert "[  OK] git hook launcher" in out
    assert "[FAIL]" not in out

    code, out, _ = ctx(capsys, *opts, "uninstall")
    assert code == 0, out
    assert "post-commit: restored" in out and "CLAUDE.md block removed" in out
    assert hook.read_text() == "#!/bin/sh\necho mine >> .mine\n"
    assert not (repo / ".git" / "hooks" / "pre-push").exists()
    assert (repo / "CLAUDE.md").read_text() == "# Mine\n\nKeep this.\n"
    assert (repo / ".wscontext" / "config.toml").exists()
    assert StorePaths.resolve(repo).local.exists()


def test_init_is_idempotent(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    first = (repo / "CLAUDE.md").read_text(), (repo / ".git" / "hooks" / "commit-msg").read_text()
    config = (repo / ".wscontext" / "config.toml").read_text()
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0
    assert "kept .wscontext/config.toml" in out and "CLAUDE.md block already present" in out
    assert ((repo / "CLAUDE.md").read_text(), (repo / ".git" / "hooks" / "commit-msg").read_text()) == first
    assert (repo / ".wscontext" / "config.toml").read_text() == config
    assert (repo / "CLAUDE.md").read_text().count(ctx_init.BLOCK_BEGIN) == 1
    assert not list((repo / ".git" / "hooks").glob("*.pre-wscontext"))


def _prompt(repo) -> None:
    from wscontext.capture import dispatch
    entry = dispatch.run("UserPromptSubmit", json.dumps(
        {"session_id": "sess-switch", "cwd": str(repo), "prompt": "hello"}))
    assert entry["ok"] and "error" not in entry


def _repository_check(opts, capsys) -> dict:
    code, out, _ = ctx(capsys, *opts, "--json", "doctor")
    return {c["check"]: c for c in json.loads(out)["checks"]}["repository"]


def test_init_uninstall_init_switches_capture_and_doctor_tells_the_states_apart(repo, opts, capsys):
    turn = StorePaths.resolve(repo).state / "turns" / "sess-switch.json"
    fresh = _repository_check(opts, capsys)
    assert fresh["status"] == "fail" and fresh["detail"].startswith("not set up")
    assert fresh["fix"] == "run `ctx init` in this repository"
    _prompt(repo)
    assert not turn.exists()

    assert "capture is on for this clone" in ctx(capsys, *opts, "init")[1]
    assert run_git(repo, "config", "--local", "wscontext.capture") == "on\n"
    on = _repository_check(opts, capsys)
    assert on["status"] == "ok" and on["detail"].startswith("set up")
    _prompt(repo)
    assert len(json.loads(turn.read_text())["turns"]) == 1

    assert "capture is off for this clone" in ctx(capsys, *opts, "uninstall")[1]
    assert run_git(repo, "config", "--local", "wscontext.capture") == "off\n"
    off = _repository_check(opts, capsys)
    assert off["status"] == "fail" and "switched off by `ctx uninstall`" in off["detail"]
    assert "`ctx init`" in off["fix"] and off["fix"] != fresh["fix"]
    _prompt(repo)
    assert len(json.loads(turn.read_text())["turns"]) == 1

    ctx(capsys, *opts, "init")
    _prompt(repo)
    assert len(json.loads(turn.read_text())["turns"]) == 2


def test_doctor_is_set_up_by_the_key_in_a_checkout_without_the_config_file(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    (repo / ".wscontext" / "config.toml").unlink()
    check = _repository_check(opts, capsys)
    assert check["status"] == "ok" and "no .wscontext/config.toml" in check["detail"]


def test_uninstall_deletes_a_claude_md_it_created(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    ctx(capsys, "uninstall")
    assert not (repo / "CLAUDE.md").exists()


def test_block_replacement_keeps_surrounding_text():
    text = f"top\n\n{ctx_init.BLOCK_BEGIN}\nold\n{ctx_init.BLOCK_END}\n\nbottom\n"
    updated = ctx_init.set_block(text)
    assert "old" not in updated and updated.startswith("top\n") and updated.endswith("\nbottom\n")
    assert ctx_init.remove_block(updated) == "top\n\nbottom\n"


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("before", ["# Mine\n\nKeep this.\n", "\n\n# Mine\n\n\n", "# Mine\nno last line end"],
                         ids=["plain", "blank-lines-around", "no-last-line-end"])
def test_init_and_uninstall_keep_every_other_byte_of_claude_md(repo, opts, capsys, eol, before):
    path = repo / "CLAUDE.md"
    before = before.replace("\n", eol)
    path.write_bytes(before.encode())
    ctx(capsys, *opts, "init")
    first = path.read_bytes().decode()
    assert first.startswith(before) and first.count("\n") == first.count(eol)
    assert "CLAUDE.md block already present" in ctx(capsys, *opts, "init")[1]
    assert path.read_bytes().decode() == first
    assert "[  OK] claude.md block" in ctx(capsys, *opts, "doctor")[1]
    ctx(capsys, "uninstall")
    # `init` had to end the last line; whether it was ended before is not recorded
    assert path.read_bytes().decode() == (before if before.endswith("\n") else before + eol)


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_block_update_and_removal_touch_the_block_only(eol):
    old = f"{ctx_init.BLOCK_BEGIN}\nold\n{ctx_init.BLOCK_END}"
    new = ctx_init.claude_block().removesuffix("\n")
    for head, tail, left in [("top\n\n", "\n\n\nbottom", "top\n\n\nbottom"),
                             ("top\n", "\nbottom\n", "top\nbottom\n"), ("top\n\n", "", "top\n")]:
        text = (head + old + tail).replace("\n", eol)
        assert ctx_init.set_block(text) == (head + new + tail).replace("\n", eol)
        assert ctx_init.remove_block(text) == left.replace("\n", eol)


def test_init_without_a_launcher_is_an_error(repo, capsys):
    code, _, err = ctx(capsys, "init")
    assert code == 1 and "plugin launcher" in err
    assert not (repo / ".wscontext").exists()


def test_init_launcher_option_for_development(repo, tmp_path, capsys):
    launcher = tmp_path / "dev-ctx"
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    code, _, _ = ctx(capsys, "init", "--launcher", str(launcher))
    assert code == 0
    assert launcher.as_posix() in (repo / ".git" / "hooks" / "post-commit").read_text()


def test_init_reports_hooks_it_cannot_manage(repo, opts, capsys):
    shared = repo.parent / "shared-hooks"
    shared.mkdir()
    run_git(repo, "config", "core.hooksPath", str(shared))
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0 and "not managed by wscontext" in out and "pre-push:" in out
    assert not any(shared.iterdir())
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[WARN] git hooks" in out


def test_init_reports_a_conflicting_parked_original(repo, opts, capsys):
    hooks = repo / ".git" / "hooks"
    (hooks / "post-commit").write_text("#!/bin/sh\n")
    (hooks / "post-commit.pre-wscontext").write_text("#!/bin/sh\n")
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 1 and "an original is already parked" in out and "post-commit" in out


def test_stable_launcher_forwards_to_the_recorded_plugin_root(tmp_path):
    data = tmp_path / "data"
    root = tmp_path / "root"
    (root / "bin").mkdir(parents=True)
    (data / "bin").mkdir(parents=True)
    (root / "bin" / "ctx").write_text('#!/bin/sh\nprintf "%s|" "$@"\n')
    (root / "bin" / "ctx").chmod(0o755)
    (data / "plugin-root").write_text(root.as_posix())
    stable = ctx_init.write_stable_launcher(data)
    out = subprocess.run([*script_command(stable), "git-hook", "post-commit"], capture_output=True, text=True,
                         cwd=tmp_path)
    assert out.stdout == f"--plugin-data|{sh_path(data)}|git-hook|post-commit|"
    # an update moves the plugin root; the stable launcher follows without being rewritten
    new = tmp_path / "root2"
    (new / "bin").mkdir(parents=True)
    (new / "bin" / "ctx").write_text('#!/bin/sh\necho new\n')
    (new / "bin" / "ctx").chmod(0o755)
    (data / "plugin-root").write_text(new.as_posix())
    assert subprocess.run(script_command(stable), capture_output=True, text=True).stdout == "new\n"


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_stable_launcher_starts_the_sh_launcher_on_every_platform(platform, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", platform)
    text = ctx_init.write_stable_launcher(tmp_path).read_text(encoding="utf-8")
    assert '/bin/ctx" --plugin-data' in text and ".cmd" not in text


def test_doctor_init_and_uninstall_accept_the_launcher_of_0_10_0(repo, opts, plugin, capsys):
    ctx(capsys, *opts, "init")
    stable = plugin["data"] / "bin" / "ctx"
    new = stable.read_bytes()
    stable.write_bytes(OLD_STABLE_LAUNCHER)
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 0, out
    ctx(capsys, *opts, "init")
    assert stable.read_bytes() == new != OLD_STABLE_LAUNCHER and os.access(stable, os.X_OK)
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 0, out
    stable.write_bytes(OLD_STABLE_LAUNCHER)
    assert ctx(capsys, *opts, "uninstall")[0] == 0
    assert not (repo / ".git" / "hooks" / "post-commit").exists()


def test_doctor_flags_a_launcher_inside_the_plugin_cache(repo, plugin, capsys):
    cache = repo.parent / "home" / ".claude" / "plugins" / "cache" / "wscontext" / "wscontext" / "0.1.0"
    (cache / "bin").mkdir(parents=True)
    (cache / "bin" / "ctx").write_text("#!/bin/sh\n")
    (cache / "bin" / "ctx").chmod(0o755)
    ctx(capsys, "init", "--launcher", str(cache / "bin" / "ctx"))
    code, out, _ = ctx(capsys, "doctor")
    assert code == 1 and "[FAIL] git hook launcher" in out and "versioned plugin cache" in out


def test_doctor_detects_a_stale_launcher(repo, opts, plugin, capsys):
    ctx(capsys, *opts, "init")
    hook = repo / ".git" / "hooks" / "pre-push"
    stable = (plugin["data"] / "bin" / "ctx").as_posix()
    cache = "/home/u/.claude/plugins/cache/wscontext/wscontext/0.1.0/bin/ctx"
    assert stable in hook.read_text()
    hook.write_text(hook.read_text().replace(stable, cache))
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 1
    assert "versioned plugin cache" in out or "does not exist" in out
    assert "fix: run `ctx init`" in out
    # init rewrites the shim to the stable launcher
    ctx(capsys, *opts, "init")
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 0, out


def test_doctor_detects_a_launcher_outside_the_stable_path(repo, opts, tmp_path, capsys):
    other = tmp_path / "elsewhere" / "ctx"
    other.parent.mkdir()
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    ctx(capsys, "init", "--launcher", str(other))
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 1 and "is not this plugin's stable launcher" in out


def test_doctor_detects_a_plugin_root_that_is_gone(repo, opts, plugin, capsys):
    ctx(capsys, *opts, "init")
    (plugin["data"] / "plugin-root").write_text(str(plugin["root"].parent / "0.0.9"))
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 1 and "names a plugin root that is gone" in out


def test_doctor_before_init_fails_with_the_fix(repo, opts, capsys):
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 1
    assert "[FAIL] repository" in out and "[FAIL] git hooks: not installed" in out
    assert "fix: run `ctx init` in this repository" in out


def test_doctor_json_and_claude_hook_health(repo, opts, capsys):
    from wscontext.config import Config
    from wscontext.logs import HOOKS_LOG, append_log, now_iso
    ctx(capsys, *opts, "init")
    store = StorePaths.resolve(repo)
    _, out, _ = ctx(capsys, *opts, "--json", "doctor")
    checks = {c["check"]: c for c in json.loads(out)["checks"]}
    assert checks["claude code hooks"]["status"] == "warn"
    assert "fix" in checks["claude code hooks"]
    append_log(store, Config(), HOOKS_LOG, {"ts": now_iso(), "event": "SessionStart", "ok": True})
    _, out, _ = ctx(capsys, *opts, "--json", "doctor")
    checks = {c["check"]: c for c in json.loads(out)["checks"]}
    assert checks["claude code hooks"]["status"] == "ok"


def test_doctor_checks_the_plugin_environment(repo, opts, plugin, capsys):
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "plugin: version 0.1.0" in out and "[  OK] environment" in out
    (plugin["data"] / "venv" / ".lock-hash").write_text("/old/root 1 2")
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[FAIL] environment" in out


def test_set_remote_edits_the_sync_section_only():
    text = ctx_init.default_config_toml()
    for before in (text, text.replace("[sync]\n", '[sync]\nremote = "old"\n')):
        updated = set_remote(before, "origin")
        assert tomllib.loads(updated)["sync"]["remote"] == "origin"
        assert tomllib.loads(updated)["retention"] == tomllib.loads(text)["retention"]
        assert updated.count("remote =") == 1
    assert tomllib.loads(set_remote("", "origin")) == {"sync": {"remote": "origin"}}


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("before, after", [
    ("[sync]  # mine\nfetch_throttle_seconds = 1\n[graph]\n",
     '[sync]  # mine\nremote = "up"\nfetch_throttle_seconds = 1\n[graph]\n'),
    ('  [ sync ]\n  remote = "old"  # why\n\n  [graph]\n', '  [ sync ]\n  remote = "up"  # why\n\n  [graph]\n'),
    ("[graph]\n[sync]", '[graph]\n[sync]\nremote = "up"'),
    ("[graph]\n\n\n", '[graph]\n\n\n\n[sync]\nremote = "up"\n'),
    ("[graph]\n[store]", '[graph]\n[store]\n\n[sync]\nremote = "up"\n'),
], ids=["header-comment", "indented-value-comment", "header-last-line", "no-table", "no-table-no-line-end"])
def test_set_remote_keeps_every_other_byte(eol, before, after):
    assert set_remote(before.replace("\n", eol), "up") == after.replace("\n", eol)


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_sync_setup_edits_a_config_with_a_header_comment(shared_remote, monkeypatch, spawned, capsys, eol):
    _, a, _ = shared_remote
    monkeypatch.chdir(a)
    path = a / ".wscontext" / "config.toml"
    path.parent.mkdir()
    path.write_bytes(f"[sync]  # sharing{eol}[graph]{eol}".encode())
    code, out, _ = ctx(capsys, "sync", "--setup")
    assert code == 0, out
    assert path.read_bytes() == f'[sync]  # sharing{eol}remote = "origin"{eol}[graph]{eol}'.encode()
    assert load_config(a).sync.remote == "origin"


def test_sync_setup_leaves_a_config_it_cannot_edit_unchanged(shared_remote, monkeypatch, spawned, capsys):
    _, a, _ = shared_remote
    monkeypatch.chdir(a)
    path = a / ".wscontext" / "config.toml"
    path.parent.mkdir()
    path.write_text("sync = { fetch_throttle_seconds = 1 }\n")
    code, _, err = ctx(capsys, "sync", "--setup")
    assert code == 1 and "does not parse" in err and "unchanged" in err
    assert path.read_text() == "sync = { fetch_throttle_seconds = 1 }\n"


def test_sync_setup_validates_the_remote_name(repo, capsys):
    code, _, err = ctx(capsys, "sync", "--setup")
    assert code == 1 and "name the remote with --remote" in err
    code, _, err = ctx(capsys, "sync", "--setup", "--remote", "git@host:me/repo.git")
    assert code == 1 and "a remote name, not a URL" in err
    code, _, err = ctx(capsys, "sync", "--setup", "--remote", "nope")
    assert code == 1 and "not a configured Git remote" in err
    assert not (repo / ".wscontext" / "config.toml").exists()


def test_sync_is_off_until_setup(repo, capsys):
    for flags in ([], ["--status"], ["--dry-run"]):
        code, _, err = ctx(capsys, "sync", *flags)
        assert code == 1 and "sharing is off" in err


def test_sync_setup_status_dry_run_and_push(shared_remote, monkeypatch, spawned, capsys):
    bare, a, b = shared_remote
    monkeypatch.chdir(a)
    code, out, _ = ctx(capsys, "sync", "--setup")  # one remote: origin
    assert code == 0 and "sync remote set to origin" in out
    assert load_config(a).sync.remote == "origin"
    assert load_config(a) != Config()

    from cli_support import add_session
    store = StorePaths.resolve(a)
    paths = add_session(store, "sess-one")
    commit_paths(store, paths, "session sess-one")
    code, out, _ = ctx(capsys, "sync", "--dry-run")
    assert code == 0 and "would push: 1 sessions, 0 commit links" in out and "session sess-one" in out
    # nothing pushed, in either layout
    assert run_git(bare, "for-each-ref", "refs/wscontext/history",
                   "refs/heads/wscontext/history").strip() == ""

    code, out, _ = ctx(capsys, "sync")
    assert code == 0 and "pushed history to origin" in out
    assert run_git(bare, "rev-parse", "--verify", "wscontext/history").strip()
    _, out, _ = ctx(capsys, "sync", "--status")
    assert "0 ahead, 0 behind" in out and "sessions a push would send: 0" in out

    # a second machine initializes and recovers the shared history
    monkeypatch.chdir(b)
    (b / ".wscontext").mkdir()
    (b / ".wscontext" / "config.toml").write_text(set_remote(ctx_init.default_config_toml(), "origin"))
    launcher = b.parent / "ctx"
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    code, out, _ = ctx(capsys, "init", "--launcher", str(launcher))
    assert code == 0 and "history fetched from origin and materialized" in out
    assert (StorePaths.resolve(b).records / "sessions" / "sess-one.json").exists()


def test_sync_push_with_no_history_pushes_nothing(repo, capsys, tmp_path):
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    run_git(repo, "remote", "add", "origin", str(bare))
    ctx(capsys, "sync", "--setup")
    code, out, _ = ctx(capsys, "sync")
    assert code == 0 and "nothing to push" in out


def _doctor_line(out: str, name: str) -> str:
    return next(line for line in out.splitlines() if f"] {name}:" in line)


def test_doctor_new_items_on_a_fresh_repository(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[FAIL]" not in out
    assert "[  OK] search engine: SQLite" in _doctor_line(out, "search engine")
    assert "[  OK] search index: not built yet" in _doctor_line(out, "search index")
    assert f"[  OK] history ref: {HISTORY_REF} (no history yet)" in _doctor_line(out, "history ref")
    assert "[  OK] claude.md block: up to date" in _doctor_line(out, "claude.md block")
    assert "[  OK] size limits: no session or store over its limit" in _doctor_line(out, "size limits")
    assert "tracking refs" not in out


def test_doctor_names_the_ignored_settings_the_changed_ones_first(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "] settings:" not in out  # a new file has none
    config = repo / ".wscontext" / "config.toml"
    old = config.read_text().replace("prompt_brief", "enabled = false\nprompt_brief") + (
        "[search]\nsemantic = true\nvector_weight = 1.0\n[mystery]\nx = 1\n")
    config.write_text(old)
    before = ctx(capsys, *opts, "doctor", "--json")
    items = [c for c in json.loads(before[1])["checks"] if c["check"] == "settings"]
    assert before[0] == 0 and {i["status"] for i in items} == {"ok"}
    changed, unknown, default = (i["detail"] for i in items)
    assert "changed from the default" in changed
    assert "retrieval.enabled, search.vector_weight" in changed and "first-prompt brief off" in changed
    assert "not a setting of wscontext" in unknown and unknown.endswith(": mystery")
    assert "at the default" in default and default.endswith(": search.semantic")
    ctx(capsys, *opts, "init")
    assert config.read_text() == old  # an existing file is never rewritten


def test_doctor_index_not_built_yet_while_sessions_have_no_copy(repo, opts, capsys):
    from cli_support import add_session
    ctx(capsys, *opts, "init")
    add_session(StorePaths.resolve(repo), "sess-one", transcript=False)
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[  OK] search index: not built yet" in _doctor_line(out, "search index")


def test_doctor_warns_on_missing_index_after_raw_copies_were_pruned(repo, opts, capsys):
    from cli_support import add_session
    from wscontext.store.records import read_session, write_session
    ctx(capsys, *opts, "init")
    store = StorePaths.resolve(repo)
    add_session(store, "sess-one", transcript=False)
    record = read_session(store, "sess-one")
    record.transcript_bytes = {"stored": 10}
    write_session(store, record, Config())
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[WARN] search index: missing, although sessions are captured" in out
    assert not list((store.raw / "sessions").glob("*"))


def test_doctor_reports_index_lag_and_size_warnings(repo, opts, capsys, fixed_values):
    from cli_support import add_session
    ctx(capsys, *opts, "init")
    store = StorePaths.resolve(repo)
    add_session(store, "sess-one")
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[WARN] search index: missing, although sessions are captured" in out
    ctx(capsys, "rebuild")
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[  OK] search index: 1 sessions" in out and "lag 0 sources" in out
    fixed_values(store=StoreConfig(session_warn_bytes=100))
    _, out, _ = ctx(capsys, *opts, "doctor")
    line = _doctor_line(out, "size limits")
    assert line.startswith("[WARN]") and "session sess-one" in line and "is over the 100 B limit" in line


def test_doctor_stale_tracking_refs_and_the_history_move(shared_remote, opts, monkeypatch, spawned, capsys):
    bare, a, _ = shared_remote
    monkeypatch.chdir(a)
    ctx(capsys, *opts, "init")
    ctx(capsys, "sync", "--setup")
    from cli_support import add_session
    store = StorePaths.resolve(a)
    commit_paths(store, add_session(store, "sess-one"), "session sess-one")
    tip = read_tip(store)

    # tracking refs of a remote that was removed
    run_git(a, "update-ref", "refs/wscontext/remotes/gone/history", tip)
    run_git(a, "update-ref", "refs/wscontext/remotes/gone/legacy-history", tip)
    _, out, _ = ctx(capsys, "doctor")
    line = _doctor_line(out, "tracking refs")
    assert line.startswith("[WARN]") and "remote 'gone', which no longer exists" in line
    assert "fix: git update-ref -d refs/wscontext/remotes/gone/history && " \
           "git update-ref -d refs/wscontext/remotes/gone/legacy-history" in out
    assert "origin" not in line
    for ref in ("history", "legacy-history"):
        run_git(a, "update-ref", "-d", f"refs/wscontext/remotes/gone/{ref}")

    # a local stage-1 branch
    run_git(a, "update-ref", LEGACY_REF, tip)
    _, out, _ = ctx(capsys, "doctor")
    assert f"[WARN] history ref: local stage-1 branch {LEGACY_REF} still exists" in out
    run_git(a, "update-ref", "-d", LEGACY_REF)

    # the remote still has the stage-1 branch: doctor and `ctx sync --status` say so, the push removes it
    # --no-verify: init installed the pre-push hook, which would start a detached worker
    # that pushes history and removes this branch at an arbitrary moment during the test
    run_git(a, "push", "-q", "--no-verify", "origin", f"{tip}:{LEGACY_REF}")
    ctx(capsys, "sync", "--setup")  # fetches
    _, out, _ = ctx(capsys, "doctor")
    assert f"[WARN] history ref: origin still has the stage-1 branch {LEGACY_REF}" in out
    _, out, _ = ctx(capsys, "sync", "--status")
    assert f"origin still has the stage-1 history branch {LEGACY_REF}" in out
    code, out, _ = ctx(capsys, "sync")
    assert code == 0 and "pushed history to origin" in out
    assert f"the stage-1 history branch {LEGACY_REF} was removed from origin" in out
    assert run_git(bare, "for-each-ref", LEGACY_REF).strip() == ""
    _, out, _ = ctx(capsys, "doctor")
    assert f"[  OK] history ref: {HISTORY_REF}" in out


def test_doctor_flags_the_block_of_0_7_0_and_init_replaces_it(repo, opts, capsys):
    claude = repo / "CLAUDE.md"
    claude.write_text(f"{ctx_init.BLOCK_BEGIN}\n## wscontext\n\n"
                      "Before changing code you did not write, run `ctx why <file>:<line>` to see the\n"
                      f"session that produced it.\n{ctx_init.BLOCK_END}\n")
    (repo / ".wscontext").mkdir()
    (repo / ".wscontext" / "config.toml").write_text(ctx_init.default_config_toml())
    _, out, _ = ctx(capsys, *opts, "doctor")
    line = _doctor_line(out, "claude.md block")
    assert line.startswith("[WARN]") and "out of date" in line
    assert "run `ctx init` in this repository, which replaces it" in out
    assert "CLAUDE.md block updated" in ctx(capsys, *opts, "init")[1]
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert _doctor_line(out, "claude.md block").startswith("[  OK]")


def test_the_block_states_and_does_not_order():
    block = " ".join(ctx_init.claude_block().split())
    assert "captured and linked to commits" in block
    assert "the code and the documents win. Say that they disagree." in block
    assert not re.search(r"before (you|changing|starting|searching)|run `ctx", block.lower())


def test_doctor_reports_the_parser_languages_and_graph(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[  OK] code parser: tree-sitter" in _doctor_line(out, "code parser")
    for name in ("python", "typescript", "javascript", "rust"):
        assert _doctor_line(out, f"language {name}").endswith(": on")
    assert _doctor_line(out, "code graph") == "[  OK] code graph: being built in the background"
    start.release(StorePaths.resolve(repo))  # as if that worker had died
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert _doctor_line(out, "code graph") == "[WARN] code graph: not built"
    assert "fix: run `ctx rebuild --graph`" in out and "ctx code" not in out and "ctx impact" not in out
    (repo / "a.py").write_text("def f():\n    pass\n")
    run_git(repo, "add", "a.py")
    ctx(capsys, *opts, "rebuild", "--graph")
    (repo / "a.py").write_text("def f():\n    return 1\n\n\ndef g():\n    pass\n")
    _, out, _ = ctx(capsys, *opts, "doctor")
    line = _doctor_line(out, "code graph")
    assert "1 files" in line and "last refresh 0 min ago" in line and "1 stale file" in line
    assert line.startswith("[WARN]") and "behind" not in line
    run_git(repo, "add", "a.py")
    run_git(repo, "-c", "core.hooksPath=/nowhere", "commit", "-q", "-m", "a")
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert _doctor_line(out, "code graph").endswith("1 stale file, behind the current commit")
    ctx(capsys, *opts, "init")
    _, out, _ = ctx(capsys, *opts, "doctor")
    line = _doctor_line(out, "code graph")
    assert line.startswith("[  OK]") and line.endswith("being refreshed in the background")
    worker.main(["refresh", str(repo)])
    _, out, _ = ctx(capsys, *opts, "doctor")
    # its run is not one of Claude Code's hooks
    assert "no run recorded" in _doctor_line(out, "claude code hooks") and "] graph worker" not in out
    line = _doctor_line(out, "code graph")
    assert line.startswith("[  OK]") and line.endswith("0 stale files")
    conn = db.connect(StorePaths.resolve(repo))
    conn.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
    conn.close()
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[WARN] code graph: in the format of another version" in out


def test_doctor_names_a_failed_graph_worker(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    db.db_path(StorePaths.resolve(repo)).mkdir(parents=True)  # no database can open here
    worker.main(["refresh", str(repo)])
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "[WARN] graph worker: 1 runs, 1 failed" in out and "OperationalError" in _doctor_line(out, "graph worker")


def test_init_starts_the_graph_worker_and_does_not_wait(repo, opts, spawned, capsys, monkeypatch):  # noqa: F811
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0 and "The code graph is built in the background." in out.splitlines()
    assert spawned == [["refresh", str(StorePaths.resolve(repo).root)]]
    assert not (StorePaths.resolve(repo).index / "graph.db").exists()
    start.release(StorePaths.resolve(repo))
    monkeypatch.setattr(start, "start_worker", lambda store: False)
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0 and "could not be started: run `ctx rebuild --graph`" in out


def test_doctor_reports_a_language_whose_grammar_is_unavailable(repo, opts, capsys, monkeypatch):
    from wscontext.cli import doctor
    ctx(capsys, *opts, "init")
    monkeypatch.setattr(doctor, "load_parts", lambda enabled: ([], ["typescript"]))
    _, out, _ = ctx(capsys, *opts, "doctor")
    line = _doctor_line(out, "language typescript")
    assert line.startswith("[WARN]") and "grammar is unavailable" in line


class Keyboard(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def keyboard(monkeypatch):
    """`keyboard(text)` types `text` at a terminal, `terminal=False` pipes it in. Every test with
    earlier sessions sets the input, so none depends on where the suite runs."""
    def type_(text: str, terminal: bool = True):
        monkeypatch.setattr(sys, "stdin", (Keyboard if terminal else io.StringIO)(text))
    return type_


QUESTION = "Add them? [y/N] "


def _past(repo, *sessions):
    """Earlier Claude Code sessions, one per (ID, start date)."""
    from import_support import transcript
    for sid, day in sessions:
        transcript(sid, repo, f"work of {sid}", start=f"{day}T10:00:00+00:00")


def _sessions(repo) -> set[str]:
    return {p.stem for p in (StorePaths.resolve(repo).records / "sessions").glob("*.json")}


def _asked(repo) -> set[str]:
    path = StorePaths.resolve(repo).state / "import.json"
    return set(json.loads(path.read_text()).get("asked_sessions", {})) if path.exists() else set()


def _token(out: str) -> str:
    return out.split("ctx import --offer ")[1].split()[0]


@pytest.mark.parametrize("typed", ["y\n", " YES \n"])
def test_init_adds_the_earlier_sessions_on_yes(repo, opts, capsys, keyboard, typed):
    _past(repo, ("sess-a", "2026-01-01"), ("sess-b", "2026-02-01"))
    keyboard(typed)
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0 and _sessions(repo) == {"sess-a", "sess-b"}
    # the setup is reported before the question
    assert out.index("Run `ctx doctor`") < out.index(
        "Found 2 earlier Claude Code sessions of this repository, from 2026-01-01 to 2026-02-01.\n"
        + QUESTION)
    assert out.splitlines()[-1] == QUESTION + "Imported 2 sessions, linked 0 commits."
    assert _asked(repo) == set()


@pytest.mark.parametrize("typed", ["n\n", "\n", "maybe\n"], ids=["no", "enter", "other"])
def test_init_adds_nothing_and_does_not_ask_again_after_no(repo, opts, capsys, keyboard, typed):
    _past(repo, ("sess-a", "2026-01-01"))
    keyboard(typed)
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0 and not _sessions(repo) and _asked(repo) == {"sess-a"}
    assert "Found 1 earlier Claude Code session of this repository, from 2026-01-01.\n" in out
    assert out.splitlines()[-1] == (QUESTION + "Nothing was added. `ctx init` will not ask about this "
                                    "session again; `ctx import` still offers it.")
    keyboard("y\n")
    _, out, _ = ctx(capsys, *opts, "init")
    assert "Add them?" not in out and "earlier Claude Code" not in out and not _sessions(repo)
    assert "work of sess-a" in ctx(capsys, "import")[1]


@pytest.mark.parametrize("terminal", [True, False], ids=["end-of-input", "no-terminal"])
def test_init_without_an_answer_names_both_commands_and_remembers_nothing(repo, opts, capsys, keyboard,
                                                                          terminal):
    _past(repo, ("sess-a", "2026-01-01"))
    keyboard("" if terminal else "y\n", terminal=terminal)
    code, out, _ = ctx(capsys, *opts, "init")
    token = _token(out)
    assert code == 0 and not _sessions(repo) and _asked(repo) == set()
    assert (QUESTION in out) == terminal
    assert out.splitlines()[-3:] == [
        "Add them? Nothing was added, because no answer could be read here.",
        f"  Yes: `ctx import --offer {token} --all`",
        f"  No:  `ctx import --offer {token} --not-now`"]
    keyboard("", terminal=False)
    assert "Add them?" in ctx(capsys, *opts, "init")[1]  # asked again


def test_the_two_commands_do_what_they_say(repo, opts, capsys, keyboard):
    _past(repo, ("sess-a", "2026-01-01"))
    keyboard("", terminal=False)
    token = _token(ctx(capsys, *opts, "init")[1])
    code, out, _ = ctx(capsys, "import", "--offer", token, "--not-now")
    assert code == 0 and not _sessions(repo) and _asked(repo) == {"sess-a"}
    assert out.startswith("Nothing was added. `ctx init` will not ask about 1 session again")
    assert "Add them?" not in ctx(capsys, *opts, "init")[1]
    code, out, _ = ctx(capsys, "import", "--offer", token, "--all")  # `ctx import` still offers it
    assert code == 0 and _sessions(repo) == {"sess-a"}


def test_init_asks_about_new_sessions_only_and_its_yes_leaves_the_refused_ones(repo, opts, capsys,
                                                                               keyboard):
    _past(repo, ("sess-a", "2026-01-01"))
    keyboard("n\n")
    ctx(capsys, *opts, "init")
    _past(repo, ("sess-b", "2026-02-01"))
    keyboard("", terminal=False)
    _, out, _ = ctx(capsys, *opts, "init")
    assert "Found 1 earlier Claude Code session of this repository, from 2026-02-01." in out
    # not `--all`, which would add the refused session too
    assert f"  Yes: `ctx import --offer {_token(out)} --take 1`" in out.splitlines()
    keyboard("y\n")
    _, out, _ = ctx(capsys, *opts, "init")
    assert "Imported 1 session" in out and _sessions(repo) == {"sess-b"}


def test_not_now_needs_a_fresh_token_and_declines_nothing(repo, opts, capsys, keyboard):
    _past(repo, ("sess-a", "2026-01-01"))
    keyboard("", terminal=False)
    token = _token(ctx(capsys, *opts, "init")[1])
    assert ctx(capsys, "import", "--not-now")[0] == 1
    code, _, err = ctx(capsys, "import", "--offer", "00000000", "--not-now")
    assert code == 1 and "the list changed" in err
    assert ctx(capsys, "import", "--offer", token, "--not-now", "--decline", "1")[0] == 1
    assert _asked(repo) == set()


def test_init_without_past_work_asks_nothing(repo, opts, capsys, keyboard):
    keyboard("y\n")
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0 and "Add them?" not in out and "earlier Claude Code" not in out
    assert out.splitlines()[-1] == "Run `ctx doctor` to check the setup."


def test_init_ignores_a_failing_past_work_search(repo, opts, monkeypatch, capsys, keyboard):
    _past(repo, ("sess-past", "2026-01-01"))
    keyboard("y\n")

    def boom(*_a, **_k):
        raise RuntimeError("unreadable")
    monkeypatch.setattr(ctx_init.importer, "find", boom)
    code, out, _ = ctx(capsys, *opts, "init")
    assert code == 0 and "Add them?" not in out
    assert out.splitlines()[-1].startswith("Run `ctx doctor`")


def test_ctx_skill_covers_import():
    text = (REPO_ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    for part in ("ctx import --offer TOKEN", "--all", "--take", "--decline", "--declined",
                 "Do not import before the user answers"):
        assert part in text


def _sharing_repo(repo: Path) -> StorePaths:
    run_git(repo, "remote", "add", "origin", str(repo.parent / "nowhere.git"))
    (repo / ".wscontext").mkdir(exist_ok=True)
    (repo / ".wscontext" / "config.toml").write_text(set_remote(ctx_init.default_config_toml(), "origin"))
    return StorePaths.resolve(repo)


def test_doctor_counts_git_worker_runs_apart_and_fails_sync_with_the_reason(repo, opts, capsys):
    from wscontext.history.sync import record_sync
    from wscontext.logs import HOOKS_LOG, append_log, now_iso
    ctx(capsys, *opts, "init")
    store = _sharing_repo(repo)
    config = load_config(repo)
    append_log(store, config, HOOKS_LOG, {"ts": now_iso(), "event": "SessionStart", "ok": True})
    append_log(store, config, HOOKS_LOG, {"ts": now_iso(), "event": "worker:git-push", "ok": False})
    record_sync(store, config, "push", False, "fatal: could not read from remote\nsecond line")

    def checks() -> dict:
        _, out, _ = ctx(capsys, *opts, "--json", "doctor")
        return {c["check"]: c for c in json.loads(out)["checks"]}

    found = checks()
    assert found["claude code hooks"]["status"] == "ok"
    assert found["claude code hooks"]["detail"].startswith("1 runs, 0 failed")
    assert found["git workers"]["status"] == "warn"
    assert found["git workers"]["detail"].startswith("1 runs, 1 failed")
    assert found["sync"]["status"] == "fail"
    assert "last push failed" in found["sync"]["detail"]
    assert "fatal: could not read from remote" in found["sync"]["detail"]
    assert "second line" not in found["sync"]["detail"]
    assert "run `ctx sync` in a terminal" in found["sync"]["fix"]

    record_sync(store, config, "push", True)
    assert checks()["sync"]["status"] == "ok"


def test_sync_dry_run_fetches_only_the_tracking_ref_and_status_shows_the_last_runs(
        shared_remote, monkeypatch, spawned, capsys):
    from cli_support import add_session, checkpoint

    from wscontext.history import sync
    bare, a, b = shared_remote
    for clone in (a, b):
        (clone / ".wscontext").mkdir()
        (clone / ".wscontext" / "config.toml").write_text(set_remote(ctx_init.default_config_toml(), "origin"))
    config = load_config(a)
    store_a, store_b = StorePaths.resolve(a), StorePaths.resolve(b)
    sha = run_git(a, "rev-parse", "HEAD").strip()
    commit_paths(store_b, [*add_session(store_b, "sess-in"), checkpoint(store_b, sha, ["sess-in"])], "in")
    assert sync.push(store_b, load_config(b))
    paths = [*add_session(store_a, "sess-out"), checkpoint(store_a, sha[::-1], ["sess-out"])]
    commit_paths(store_a, paths, "out")

    # no index yet, so no titles: a session line has the ID only
    monkeypatch.chdir(a)
    tip, raw = read_tip(store_a), sorted(p.name for p in (store_a.raw / "sessions").iterdir())
    code, out, _ = ctx(capsys, "sync", "--dry-run")
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "would fetch: 1 sessions, 1 commit links"
    assert lines[1] == "  session sess-in" and lines[2] == f"  commit {sha[:12]}"
    assert lines[3] == "would push: 1 sessions, 1 commit links"
    assert lines[4] == "  session sess-out" and lines[5] == f"  commit {sha[::-1][:12]}"
    assert read_tip(store_a) == tip
    assert sorted(p.name for p in (store_a.raw / "sessions").iterdir()) == raw
    assert not (store_a.records / "sessions" / "sess-in.json").exists()
    assert read_tip(store_a, sync.tracking_ref("origin")) is not None  # fetched into the tracking ref
    assert run_git(bare, "rev-parse", "--verify", "wscontext/history").strip() == run_git(
        b, "rev-parse", HISTORY_REF).strip()  # nothing pushed from a

    _, out, _ = ctx(capsys, "sync", "--status")
    assert "last fetch: none recorded" in out and "last push: none recorded" in out
    sync.record_sync(store_a, config, "fetch", True)
    sync.record_sync(store_a, config, "push", False, "fatal: rejected\nmore")
    _, out, _ = ctx(capsys, "sync", "--status")
    assert "last fetch: " in out and " ok" in out
    assert "last push: " in out and "failed (fatal: rejected)" in out


def _checks(capsys, *argv: str) -> dict:
    _, out, _ = ctx(capsys, *argv, "doctor", "--json")
    return {c["check"]: c for c in json.loads(out)["checks"]}


def _silenced(path: Path) -> None:
    """The `post-commit` file as 0.10.0 wrote it, or the line it gave to paste."""
    path.write_text(path.read_text().replace(">/dev/null", ">/dev/null 2>&1"))


def test_doctor_says_that_a_session_start_renews_a_post_commit_file_that_cannot_print(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    assert "commit notice" not in _checks(capsys, *opts)
    hook = repo / ".git" / "hooks" / "post-commit"
    _silenced(hook)
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 0, out
    assert (f"[WARN] commit notice: {hook.resolve()} throws away the notice after a commit\n"
            "       fix: the next Claude Code session start here renews it, or run `ctx init` in this "
            "repository\n") in out
    ctx(capsys, *opts, "init")
    assert "commit notice" not in _checks(capsys, *opts)


@pytest.mark.parametrize("hooks_path, edited", [("hooks", "hooks/post-commit"),
                                                (".husky/_", ".husky/post-commit")])
def test_doctor_shows_the_line_to_paste_into_a_hooks_folder_of_the_user(repo, opts, plugin, capsys,
                                                                        hooks_path, edited):
    run_git(repo, "config", "core.hooksPath", hooks_path)
    _, out, _ = ctx(capsys, *opts, "init")
    line = next(x for x in out.splitlines() if x.startswith("  post-commit: ")).removeprefix("  post-commit: ")
    (repo / hooks_path).mkdir(parents=True)
    hook = repo / edited
    hook.write_text(f"#!/bin/sh\necho mine >/dev/null 2>&1\n{line}\n")
    assert "commit notice" not in _checks(capsys, *opts)  # the new line prints
    _silenced_line = line.replace(">/dev/null", ">/dev/null 2>&1")
    hook.write_text(f"#!/bin/sh\n# {_silenced_line}\n")
    assert "commit notice" not in _checks(capsys, *opts)  # a comment runs nothing
    hook.write_text(f"#!/bin/sh\n{_silenced_line}\n")
    code, out, _ = ctx(capsys, *opts, "doctor")
    assert code == 0, out
    assert (f"[WARN] commit notice: {hook.resolve()} throws away the notice after a commit\n"
            "       fix: run `ctx init` in this repository, then put the post-commit line it prints in "
            f"place of the old one in that file:\n              {line}\n") in out
    assert str(plugin["data"].as_posix()) in line
    assert _checks(capsys, *opts)["commit notice"]["fix"].endswith(line)


def test_doctor_is_silent_about_the_post_commit_file_when_the_notice_is_off(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    _silenced(repo / ".git" / "hooks" / "post-commit")
    config = repo / ".wscontext" / "config.toml"
    config.write_text(config.read_text().replace("commit_notice = true", "commit_notice = false"))
    assert "commit notice" not in _checks(capsys, *opts)


def test_doctor_reads_a_launcher_path_with_a_quote(repo, tmp_path, capsys):
    launcher = tmp_path / "it's" / "ctx"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    ctx(capsys, "init", "--launcher", str(launcher))
    check = _checks(capsys)["git hook launcher"]
    assert check["status"] == "ok" and check["detail"] == launcher.as_posix()


@pytest.mark.parametrize("value, meaning", [
    ("false", "changed from the default, but without effect since 0.12.0"),
    ("true", "at the default, and without effect since 0.12.0")])
def test_doctor_names_the_version_of_each_setting_without_effect(repo, opts, capsys, value, meaning):
    ctx(capsys, *opts, "init")
    (repo / ".wscontext" / "config.toml").write_text(
        f"[retrieval]\nprompt_brief = false\n[graph]\nplan_hint = {value}\ncommit_notice = false\n"
        "[search]\nsemantic = false\n")

    _, out, _ = ctx(capsys, *opts, "doctor")

    assert f"{meaning}: graph.plan_hint" in out
    assert "changed from the default, but without effect since 0.8.0: search.semantic" in out
    loaded = load_config(repo)
    assert not loaded.retrieval.prompt_brief and not loaded.graph.commit_notice


def test_doctor_says_what_an_old_switch_still_keeps_off(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    (repo / ".wscontext" / "config.toml").write_text("[retrieval]\nenabled = false\n")
    _, out, _ = ctx(capsys, *opts, "doctor")
    assert "now only keeps the commit notice and the first-prompt brief off" in out
