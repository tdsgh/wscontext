import json
import os
import re
import shutil
import signal
import subprocess
import time
import tomllib
from pathlib import Path

import pytest
from conftest import script_command, sh_path
from packaging.markers import Marker
from packaging.tags import compatible_tags, cpython_tags, mac_platforms
from packaging.utils import parse_wheel_filename

from wscontext.cli.meaning import PACKAGES_MB
from wscontext.index.embed import SUPPORTED

ROOT = Path(__file__).resolve().parent.parent.parent
EVENTS = ["SessionStart", "UserPromptSubmit", "PostToolUse", "PreCompact", "Stop", "SessionEnd"]
WINDOWS = os.name == "nt"


def test_plugin_manifest_shape():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    assert plugin["name"] == "wscontext" and re.fullmatch(r"\d+\.\d+\.\d+", plugin["version"])
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert market["name"] == "wscontext" and market["owner"]["name"]
    assert [(p["name"], p["source"]) for p in market["plugins"]] == [("wscontext", "./")]


def test_hooks_json_shape():
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    assert list(hooks) == EVENTS
    for event, entries in hooks.items():
        entry = entries[0]
        (hook,) = entry["hooks"]
        assert hook["type"] == "command"
        assert hook["command"] == (
            '"${CLAUDE_PLUGIN_ROOT}/bin/ctx" --plugin-root "${CLAUDE_PLUGIN_ROOT}" '
            f'--plugin-data "${{CLAUDE_PLUGIN_DATA}}" hook {event}')
        assert (event == "PostToolUse") == (hook.get("async") is True)
        assert entry.get("matcher") == ("*" if event == "PostToolUse" else None)
        assert len(entries) == (2 if event == "PostToolUse" else 1)


def test_the_plan_hint_waits_only_for_edits_of_markdown_files():
    entry = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"][1]
    assert entry["matcher"] == "Write|Edit"
    # `//**` also matches outside the repository, where Claude Code keeps its plans. The last word
    # is not read: it keeps the two commands apart, since an identical one could run only once.
    assert entry["hooks"] == [
        {"type": "command", "if": f"{tool}(//**/*.md)", "command": (
            '"${CLAUDE_PLUGIN_ROOT}/bin/ctx" --plugin-root "${CLAUDE_PLUGIN_ROOT}" '
            f'--plugin-data "${{CLAUDE_PLUGIN_DATA}}" hook PlanHint {tool}')}
        for tool in ("Write", "Edit")]


def test_launchers_are_the_only_readers_of_plugin_variables():
    for path in (ROOT / "src").rglob("*.py"):
        assert "CLAUDE_PLUGIN" not in path.read_text(), path


def test_skills_state_their_triggers():
    for name in ("ctx", "init", "stats"):
        text = (ROOT / "skills" / name / "SKILL.md").read_text()
        front = re.match(r"---\nname: (\S+)\ndescription: (.+)\n---\n", text)
        assert front and front[1] == name and front[2].startswith("Use ")


def test_skill_text_covers_search_and_the_one_screen():
    ctx = (ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    description = re.search(r"^description: (.+)$", ctx, re.M)[1]
    assert "done or discussed before" in description and len(description) < 1536
    for command in ("ctx find", "ctx show", "ctx rebuild", "--kind session|commit]"):
        assert command in ctx
    stats = (ROOT / "skills" / "stats" / "SKILL.md").read_text()
    for part in ("`Working`", "`Captured`", "`Used`", "`Problem`", "unknown transcript entries"):
        assert part in stats


def test_skill_text_covers_the_check_after_a_change():
    ctx = " ".join((ROOT / "skills" / "ctx" / "SKILL.md").read_text().split())
    for text in ("ctx after [<commit>|<range>]", "when a change is finished", "Fix the documents it names",
                 "It lists documents only, no decisions", "what to write down from the open session"):
        assert text in ctx
    stats = " ".join((ROOT / "skills" / "stats" / "SKILL.md").read_text().split())
    assert "`map`, `after`)" in stats and "commit notices" in stats


def test_skills_state_how_far_to_trust_results_and_order_no_ctx_call():
    ctx = (ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    assert "captured and linked to commits" in ctx
    assert "the code and the documents win. Say that they disagree." in ctx
    for name in ("ctx", "init", "stats"):
        text = " ".join((ROOT / "skills" / name / "SKILL.md").read_text().lower().split())
        assert not re.search(r"\buse (it )?before\b|\bbefore [^.]*\brun `ctx", text), name
    assert "Never answer for the user" in (ROOT / "skills" / "init" / "SKILL.md").read_text()


def test_plugin_version_is_0_10_0():
    assert json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"] == "0.10.0"
    assert 'version = "0.10.0"' in (ROOT / "pyproject.toml").read_text()


def test_skill_text_covers_the_graph_commands():
    ctx = (ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    description = re.search(r"^description: (.+)$", ctx, re.M)[1]
    assert "where something is defined" in description and "what a change affects" in description
    assert len(description) < 1536
    for text in ("ctx map <file>...", "when a change will touch several files, before writing the plan",
                 "ctx why #<name>", "ctx rebuild [--index | --graph]", "graph-incomplete"):
        assert text in " ".join(ctx.split())
    for gone in ("ctx code", "ctx impact", "name match"):
        assert gone not in ctx


def test_git_hook_shims_are_in_the_package():
    shims = ROOT / "src" / "wscontext" / "githooks" / "shims"
    assert {p.name for p in shims.iterdir()} == {"hook.sh", "hook-stdin.sh"}
    assert 'packages = ["src/wscontext"]' in (ROOT / "pyproject.toml").read_text()


FAKE_UV = """#!/bin/sh
# a stand-in for `uv sync`: records its arguments and creates the environment's `ctx`.
# A file `uv.fail` makes it fail like a download without a network, before it changes anything.
# While a file `uv.hold` exists it does not end, and the environment's `ctx` is broken meanwhile.
echo "$*" >> "$FAKE_UV_LOG"
[ -e "${FAKE_UV_LOG%.log}.fail" ] && { echo "no network" >&2; exit 2; }
ctx="$UV_PROJECT_ENVIRONMENT/${FAKE_UV_CTX:-bin/ctx}"
mkdir -p "${ctx%/*}"
if [ -e "${FAKE_UV_LOG%.log}.hold" ]; then
  printf '#!/bin/sh\\necho "No module named wscontext" >&2; exit 1\\n' > "$ctx"; chmod +x "$ctx"
  while [ -e "${FAKE_UV_LOG%.log}.hold" ]; do sleep 0.05; done
fi
printf '#!/bin/sh\\necho "venv-ctx $*"\\ncase "$*" in *check) exit ${FAKE_CHECK:-0};; esac\\n' > "$ctx"
chmod +x "$ctx"
"""


@pytest.fixture
def launcher(tmp_path: Path, monkeypatch):
    root = tmp_path / "plugin"
    (root / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "bin" / "ctx", root / "bin" / "ctx")
    shutil.copy(ROOT / "uv.lock", root / "uv.lock")
    (root / ".claude-plugin").mkdir()
    shutil.copy(ROOT / ".claude-plugin" / "plugin.json", root / ".claude-plugin" / "plugin.json")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "uv").write_text(FAKE_UV)
    (fake / "uv").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_UV_LOG", str(tmp_path / "uv.log"))
    if WINDOWS:
        monkeypatch.setenv("FAKE_UV_CTX", "Scripts/ctx.exe")

    def run(*args: str, path: str | None = None):
        env = {**os.environ, **({"PATH": path} if path else {})}
        return subprocess.run([*script_command(root / "bin" / "ctx"), *args], capture_output=True, text=True,
                              env=env, cwd=tmp_path)

    return root, tmp_path / "data", run, tmp_path / "uv.log"


def test_launcher_builds_once_and_passes_plugin_paths(launcher):
    root, data, run, log = launcher
    out = run("--plugin-root", "ignored", "--plugin-data", str(data), "why", "a.py")
    assert out.returncode == 0, out.stderr
    assert out.stdout == f"venv-ctx --plugin-root {root.as_posix()} --plugin-data {data.as_posix()} why a.py\n"
    sync = log.read_text()
    assert "sync --frozen --no-dev --no-editable" in sync and "--reinstall-package wscontext" in sync and f"--project {root.as_posix()}" in sync
    assert (data / "plugin-root").read_text() == root.as_posix()
    run("--plugin-data", str(data), "why", "a.py")
    assert len(log.read_text().splitlines()) == 1  # same lock file: no second sync
    (root / "uv.lock").write_text((root / "uv.lock").read_text() + "\n# changed\n")
    run("--plugin-data", str(data), "why", "a.py")
    assert len(log.read_text().splitlines()) == 2
    manifest = root / ".claude-plugin" / "plugin.json"
    spec = json.loads(manifest.read_text())
    spec["version"] += ".1"  # a version bump, same folder
    manifest.write_text(json.dumps(spec))
    run("--plugin-data", str(data), "why", "a.py")
    assert len(log.read_text().splitlines()) == 3


def test_launcher_selects_python_313_explicitly(launcher):
    _, data, run, log = launcher
    run("--plugin-data", str(data), "why")
    match = re.search(r"--python (\S+)", log.read_text())
    assert match and (match[1] == "3.13" or match[1].endswith("python3.13"))


def test_hook_call_without_an_environment_exits_0_without_waiting(launcher):
    _, data, run, _ = launcher
    out = run("--plugin-data", str(data), "hook", "Stop")
    assert out.returncode == 0 and out.stdout == ""
    deadline = time.time() + 10  # the build runs detached
    while time.time() < deadline and not (data / "venv" / ".lock-hash").exists():
        time.sleep(0.05)
    assert (data / "venv" / ".lock-hash").exists()
    assert run("--plugin-data", str(data), "hook", "Stop").stdout.startswith("venv-ctx")


@pytest.fixture
def git_bash(launcher, tmp_path, monkeypatch):
    """The `launcher` world as Git Bash on Windows shows it, and the `C:/...` form of a path in it.
    On Windows that is Git's own `sh`. Elsewhere `uname` and `cygpath` are fakes, and `C:` is a
    link to `/`, so the converted paths open here. `python3.13` must not be asked for."""
    fake = tmp_path / "fakebin"
    (fake / "python3.13").write_text("#!/bin/sh\nexit 1\n")
    (fake / "python3.13").chmod(0o755)
    if WINDOWS:
        return *launcher, Path.as_posix
    for name, body in {"uname": "echo MINGW64_NT-10.0-26100",
                       "cygpath": 'printf "C:%s\\n" "$(printf %s "${2#C:}" | tr "\\\\" /)"'}.items():
        (fake / name).write_text(f"#!/bin/sh\n{body}\n")
        (fake / name).chmod(0o755)
    (tmp_path / "C:").symlink_to("/")
    monkeypatch.setenv("FAKE_UV_CTX", "Scripts/ctx.exe")
    return *launcher, lambda path: f"C:{path}"


def test_launcher_under_git_bash_uses_scripts_and_windows_paths(git_bash):
    root, data, run, log, win = git_bash
    expected = f"venv-ctx --plugin-root {win(root)} --plugin-data {win(data)} why a.py\n"
    # Claude Code may pass either form of the data directory
    for given in (sh_path(data), win(data).replace("/", "\\")):
        out = run("--plugin-data", given, "why", "a.py")
        assert (out.returncode, out.stdout) == (0, expected), out.stderr
    assert (data / "plugin-root").read_text() == win(root)
    assert (data / "venv" / ".lock-hash").read_text().startswith(f"{win(root)} ")
    assert (data / "venv" / "Scripts" / "ctx.exe").exists() and not (data / "venv" / "bin").exists()
    (sync,) = log.read_text().splitlines()  # both forms are one environment
    assert "--python 3.13 " in sync and f"--project {win(root)}" in sync


def test_hook_under_git_bash_runs_the_old_environment_while_a_new_one_builds(git_bash):
    root, data, run, log, _ = git_bash
    run("--plugin-data", str(data), "why")
    (root / "uv.lock").write_text("changed\n")
    assert run("--plugin-data", str(data), "hook", "Stop").stdout.startswith("venv-ctx")
    deadline = time.time() + 10  # the build runs detached; let it end before the folder goes
    while time.time() < deadline and (len(log.read_text().splitlines()) < 2 or (data / "lock").exists()):
        time.sleep(0.05)
    assert len(log.read_text().splitlines()) == 2


def test_cmd_launcher_only_finds_sh_and_hands_over():
    raw = (ROOT / "bin" / "ctx.cmd").read_bytes()
    assert raw.count(b"\n") == raw.count(b"\r\n")  # cmd can miss a label in a file with bare LF
    text = raw.decode("ascii")
    assert "git --exec-path" in text and r"\usr\bin\sh.exe" in text and "%*" in text
    assert "uv sync" not in text and "Scripts" not in text
    assert 'if "%~1"=="hook" exit /b 0' in text and 'if "%~1"=="git-hook" exit /b 0' in text


def test_git_checks_the_launchers_out_with_the_line_ends_they_need():
    lines = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert {"/bin/ctx text eol=lf", "*.sh text eol=lf", "*.cmd text eol=crlf"} <= set(lines)


def _lock() -> dict[str, dict]:
    return {p["name"]: p for p in tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]}


def _locked_for(system: str, machine: str, meaning: bool = False) -> set[str]:
    """The packages `uv sync --no-dev` installs on a platform, by the markers in uv.lock;
    with `meaning`, what `--extra meaning` installs too."""
    packages = _lock()
    if meaning:
        packages["wscontext"]["dependencies"] += packages["wscontext"]["optional-dependencies"]["meaning"]
    env = {"sys_platform": system, "platform_machine": machine, "python_full_version": "3.13.7",
           "python_version": "3.13"}
    found, queue = set(), ["wscontext"]
    while queue:
        name = queue.pop()
        if name not in found:
            found.add(name)
            queue += [d["name"] for d in packages[name].get("dependencies", [])
                      if "marker" not in d or Marker(d["marker"]).evaluate(env)]
    return found


def test_search_by_meaning_is_locked_where_every_wheel_exists():
    runtime = {"fastembed", "onnxruntime", "py-rust-stemmers"}
    for system, machine in (("win32", "ARM64"), ("darwin", "x86_64")):
        locked = _locked_for(system, machine, meaning=True)
        assert not runtime & locked and {"tree-sitter", "numpy"} <= locked, (system, machine)
        assert (system, machine) not in SUPPORTED
    assert SUPPORTED == {("win32", "AMD64"), ("darwin", "arm64"), ("linux", "x86_64"), ("linux", "aarch64")}
    for system, machine in SUPPORTED:
        assert runtime <= _locked_for(system, machine, meaning=True), (system, machine)


def test_a_normal_install_holds_the_parsers_and_nothing_else():
    parsers = {"wscontext", "tree-sitter", "tree-sitter-python", "tree-sitter-javascript",
               "tree-sitter-typescript", "tree-sitter-rust"}
    for system, machine in (*SUPPORTED, ("win32", "ARM64"), ("darwin", "x86_64")):
        assert _locked_for(system, machine) == parsers, (system, machine)


def test_the_developer_environment_holds_search_by_meaning():
    dev = _lock()["wscontext"]["dev-dependencies"]["dev"]
    assert {"name": "wscontext", "extra": ["meaning"]} in dev


def test_the_download_size_that_add_prints_covers_every_system():
    platforms = {("darwin", "arm64"): list(mac_platforms((15, 0), "arm64")), ("win32", "AMD64"): ["win_amd64"]}
    for machine in ("x86_64", "aarch64"):
        platforms["linux", machine] = [f"manylinux_2_{n}_{machine}" for n in range(40, 4, -1)] + [f"manylinux2014_{machine}"]
    packages = _lock()
    for system in SUPPORTED:
        tags = [*cpython_tags((3, 13), ["cp313"], platforms[system]),
                *compatible_tags((3, 13), "cp313", platforms[system])]
        total = 0
        for name in _locked_for(*system, meaning=True) - _locked_for(*system):
            fits = []
            for wheel in packages[name].get("wheels", []):
                found = parse_wheel_filename(wheel["url"].rsplit("/", 1)[1])[3]
                fits += [(tags.index(t), wheel["size"]) for t in found if t in tags]
            assert fits, f"no wheel of {name} for {system}"
            total += min(fits)[1]
        assert PACKAGES_MB / 2 < total / 1e6 <= PACKAGES_MB, (system, total)


@pytest.fixture
def bare(tmp_path) -> Path:
    """A PATH folder with the system tools the launcher needs, but not uv."""
    folder = tmp_path / "bare"
    folder.mkdir()
    for tool in ("cksum", "cat", "mkdir", "dirname", "find", "rm", "rmdir", "sleep", "printf"):
        if shutil.which(tool) and not WINDOWS:  # Git's `sh` adds its own tools there
            (folder / tool).symlink_to(shutil.which(tool))
    return folder


def test_missing_uv_is_a_message_for_a_command_and_silence_for_a_hook(launcher, bare):
    _, data, run, _ = launcher
    hook = run("--plugin-data", str(data), "hook", "Stop", path=str(bare))
    assert hook.returncode == 0 and hook.stderr == ""
    cmd = run("--plugin-data", str(data), "why", "x", path=str(bare))
    assert cmd.returncode == 1 and "uv is not installed" in cmd.stderr


# search by meaning


@pytest.fixture
def meaning(launcher):
    """The `launcher` world with a built environment, and a `state()` of what `ctx meaning` changes."""
    _, data, run, log = launcher
    assert run("--plugin-data", str(data), "why").returncode == 0

    def ctx(*args, **kw):
        return run("--plugin-data", str(data), *args, **kw)

    def state() -> tuple[bool, bool, bool]:
        """(marker, the environment was built with the packages, a lock is left)."""
        return ((data / "meaning").exists(), (data / "venv" / ".lock-hash").read_text().endswith(" meaning"),
                (data / "lock").exists())

    return ctx, state, lambda: log.read_text().splitlines(), log


def _steps(out) -> list[str]:
    return [line[line.index(" meaning ") + 1:] for line in out.stdout.splitlines()]


def _wait(condition) -> None:
    deadline = time.time() + 10
    while time.time() < deadline and not condition():
        time.sleep(0.02)
    assert condition()


def test_the_build_leaves_search_by_meaning_out_by_default(meaning):
    _, state, builds, _ = meaning
    assert state() == (False, False, False) and "--extra" not in builds()[0]


def test_meaning_add_and_remove_build_between_the_steps(meaning):
    ctx, state, builds, _ = meaning
    out = ctx("meaning", "add")
    assert out.returncode == 0 and _steps(out) == ["meaning add --step check", "meaning add --step done"]
    assert state() == (True, True, False)
    assert len(builds()) == 2 and " --extra meaning " in builds()[1]
    assert ctx("why").returncode == 0 and len(builds()) == 2  # nothing left to build
    # a second add builds nothing; its last step fetches the model if that failed before
    assert _steps(ctx("meaning", "add")) == _steps(out) and len(builds()) == 2
    out = ctx("meaning", "remove")
    assert out.returncode == 0 and _steps(out) == ["meaning remove --step done"]
    assert state() == (False, False, False) and len(builds()) == 3 and "--extra" not in builds()[2]
    assert ctx("meaning", "remove").returncode == 0 and len(builds()) == 3


def test_an_update_keeps_search_by_meaning(meaning, launcher):
    ctx, state, builds, _ = meaning
    ctx("meaning", "add")
    manifest = launcher[0] / ".claude-plugin" / "plugin.json"
    manifest.write_text(manifest.read_text().replace('"version": "', '"version": "9.'))
    assert ctx("hook", "Stop").returncode == 0
    _wait(lambda: len(builds()) == 3 and not state()[2])
    assert " --extra meaning " in builds()[2] and state() == (True, True, False)


def test_a_failed_build_changes_nothing(meaning, launcher):
    ctx, state, builds, log = meaning
    fail = log.with_suffix(".fail")
    fail.touch()
    out = ctx("meaning", "add")
    assert out.returncode == 1 and "no network" in out.stderr and "nothing was changed" in out.stderr
    assert _steps(out) == ["meaning add --step check"] and state() == (False, False, False)
    assert ctx("why").stdout.startswith("venv-ctx") and len(builds()) == 2  # the old environment is current
    fail.unlink()
    ctx("meaning", "add")
    fail.touch()
    out = ctx("meaning", "remove")
    assert out.returncode == 1 and "nothing was changed" in out.stderr and state() == (True, True, False)
    assert ctx("why").returncode == 0 and len(builds()) == 4


def test_add_on_an_unsupported_system_writes_nothing(meaning, monkeypatch):
    ctx, state, builds, _ = meaning
    monkeypatch.setenv("FAKE_CHECK", "1")
    out = ctx("meaning", "add")
    assert out.returncode == 1 and _steps(out) == ["meaning add --step check"]
    assert state() == (False, False, False) and len(builds()) == 1


def test_add_and_remove_without_uv_change_nothing(meaning, bare):
    ctx, state, _, _ = meaning
    for action in ("add", "remove"):
        out = ctx("meaning", action, path=str(bare))
        assert out.returncode == 1 and "uv is not installed" in out.stderr and out.stdout == ""
        assert state() == (False, False, False)


def test_remove_works_where_the_packages_can_no_longer_be_built(meaning, launcher):
    """The environment is out of date and search by meaning would fail: `remove` never tries it."""
    ctx, state, builds, _ = meaning
    ctx("meaning", "add")
    (launcher[0] / "uv.lock").write_text("changed\n")
    assert ctx("meaning", "remove").returncode == 0
    assert len(builds()) == 3 and "--extra" not in builds()[2] and state() == (False, False, False)


def test_other_forms_of_the_command_go_to_python_and_build_nothing(meaning):
    ctx, state, builds, _ = meaning
    for args in (["meaning"], ["meaning", "add", "--help"], ["meaning", "add", "--json"], ["--json", "meaning", "add"]):
        assert ctx(*args).stdout.endswith(" ".join(args) + "\n")
    assert state() == (False, False, False) and len(builds()) == 1


@pytest.fixture
def adding(meaning, launcher):
    """`ctx meaning add` while its build runs: the environment's `ctx` is broken until `finish()`."""
    root, data, _, log = launcher
    hold = log.with_suffix(".hold")
    hold.touch()
    process = subprocess.Popen([*script_command(root / "bin" / "ctx"), "--plugin-data", str(data), "meaning", "add"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    ctx = data / "venv" / (os.environ.get("FAKE_UV_CTX") or "bin/ctx")
    _wait(lambda: len(meaning[2]()) == 2 and "No module" in ctx.read_text())

    def finish():
        hold.unlink(missing_ok=True)
        out, err = process.communicate(timeout=30)
        return process.returncode, out, err

    yield process, finish
    finish()


def test_a_hook_during_add_exits_0_and_does_not_wait(meaning, adding):
    ctx, state, builds, _ = meaning
    for hook in ("hook", "git-hook"):
        out = ctx(hook, "Stop")  # the held build would block this call for ever
        assert (out.returncode, out.stdout, out.stderr) == (0, "", "")
    assert adding[1]()[0] == 0
    assert state() == (True, True, False) and len(builds()) == 2


@pytest.mark.parametrize("action", ["add", "remove"])
def test_a_second_call_waits_for_the_running_build(meaning, adding, launcher, action):
    root, data, _, _ = launcher
    second = subprocess.Popen([*script_command(root / "bin" / "ctx"), "--plugin-data", str(data), "meaning", action],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    with pytest.raises(subprocess.TimeoutExpired):
        second.wait(0.5)
    assert meaning[1]()[0]  # the first call's marker is untouched
    assert adding[1]()[0] == 0
    out, err = second.communicate(timeout=30)
    assert second.returncode == 0 and f"meaning {action} --step done" in out, err
    assert ("waiting for another build" in err) == (action == "remove")
    assert meaning[1]() == ((True, True, False) if action == "add" else (False, False, False))
    assert len(meaning[2]()) == (2 if action == "add" else 3)


def test_a_command_during_a_failing_add_uses_the_old_environment(meaning, launcher):
    """It waits for the build, then finds the marker gone and the environment current again."""
    ctx, state, builds, log = meaning
    data = launcher[1]
    (data / "meaning").touch()
    (data / "lock").mkdir()
    root = launcher[0]
    waiting = subprocess.Popen([*script_command(root / "bin" / "ctx"), "--plugin-data", str(data), "why"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    with pytest.raises(subprocess.TimeoutExpired):
        waiting.wait(0.5)
    (data / "meaning").unlink()
    (data / "lock").rmdir()
    out, err = waiting.communicate(timeout=30)
    assert waiting.returncode == 0 and out.startswith("venv-ctx"), err
    assert len(builds()) == 1 and state() == (False, False, False)


@pytest.mark.skipif(WINDOWS, reason="sends a POSIX signal to a process group")
def test_an_interrupted_add_changes_nothing(meaning, adding):
    process, _ = adding
    # not SIGINT: a suite started in the background ignores it, and so do its child processes
    os.killpg(process.pid, signal.SIGTERM)
    process.wait(30)
    assert process.returncode == 130 and meaning[1]() == (False, False, False)


def test_skill_text_covers_why_and_the_search_flags():
    ctx = (ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    description = re.search(r"^description: (.+)$", ctx, re.M)[1]
    assert "decided and why" in description and len(description) < 1536
    for text in ("meaning-off", "meaning-partial", "ctx meaning add"):
        assert text in ctx
    for gone in ("decision record", "ctx distill", "ctx decisions", "distill-spend", "code-changed"):
        assert gone not in ctx
