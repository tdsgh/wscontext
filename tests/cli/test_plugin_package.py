import json
import os
import re
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest
from conftest import script_command, sh_path
from packaging.markers import Marker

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
        (entry,) = entries
        (hook,) = entry["hooks"]
        assert hook["type"] == "command"
        assert hook["command"] == (
            '"${CLAUDE_PLUGIN_ROOT}/bin/ctx" --plugin-root "${CLAUDE_PLUGIN_ROOT}" '
            f'--plugin-data "${{CLAUDE_PLUGIN_DATA}}" hook {event}')
        assert (event == "PostToolUse") == (hook.get("async") is True)
        assert entry.get("matcher") == ("*" if event == "PostToolUse" else None)


def test_launchers_are_the_only_readers_of_plugin_variables():
    for path in (ROOT / "src").rglob("*.py"):
        assert "CLAUDE_PLUGIN" not in path.read_text(), path


def test_skills_state_their_triggers():
    for name in ("ctx", "init", "stats"):
        text = (ROOT / "skills" / name / "SKILL.md").read_text()
        front = re.match(r"---\nname: (\S+)\ndescription: (.+)\n---\n", text)
        assert front and front[1] == name and front[2].startswith("Use ")


def test_skill_text_covers_search_and_the_new_figures():
    ctx = (ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    description = re.search(r"^description: (.+)$", ctx, re.M)[1]
    assert "before starting on a topic" in description and "done or discussed before" in description
    assert len(description) < 1536
    for command in ("ctx find", "ctx brief", "ctx rebuild", "ctx eval"):
        assert command in ctx
    stats = (ROOT / "skills" / "stats" / "SKILL.md").read_text()
    for figure in ("stored volume", "size warnings", "the search", "retrieval switch"):
        assert figure in stats


def test_plugin_version_is_0_7_0():
    assert json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"] == "0.7.0"
    assert 'version = "0.7.0"' in (ROOT / "pyproject.toml").read_text()


def test_skill_text_covers_the_graph_commands():
    ctx = (ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    description = re.search(r"^description: (.+)$", ctx, re.M)[1]
    assert "where something is defined" in description and "what a change affects" in description
    assert len(description) < 1536
    for text in ("ctx code <name|path>", "ctx impact <target>", "ctx why #<name>", "ctx rebuild [--index | --graph]",
                 "name match", "graph-incomplete", "switched off"):
        assert text in ctx


def test_git_hook_shims_are_in_the_package():
    shims = ROOT / "src" / "wscontext" / "githooks" / "shims"
    assert {p.name for p in shims.iterdir()} == {"hook.sh", "hook-stdin.sh"}
    assert 'packages = ["src/wscontext"]' in (ROOT / "pyproject.toml").read_text()


FAKE_UV = """#!/bin/sh
# a stand-in for `uv sync`: records its arguments and creates the environment's `ctx`
echo "$*" >> "$FAKE_UV_LOG"
ctx="$UV_PROJECT_ENVIRONMENT/${FAKE_UV_CTX:-bin/ctx}"
mkdir -p "${ctx%/*}"
printf '#!/bin/sh\\necho "venv-ctx $*"\\n' > "$ctx"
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


def _locked_for(system: str, machine: str) -> set[str]:
    """The packages `uv sync --no-dev` installs on a platform, by the markers in uv.lock."""
    packages = {p["name"]: p for p in tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]}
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
        locked = _locked_for(system, machine)
        assert not runtime & locked and {"tree-sitter", "numpy"} <= locked, (system, machine)
    for system, machine in (("win32", "AMD64"), ("darwin", "arm64"), ("linux", "x86_64"), ("linux", "aarch64")):
        assert runtime <= _locked_for(system, machine), (system, machine)


def test_missing_uv_is_a_message_for_a_command_and_silence_for_a_hook(launcher, tmp_path):
    _, data, run, _ = launcher
    bare = tmp_path / "bare"  # the system tools the launcher needs, but not uv
    bare.mkdir()
    for tool in ("cksum", "cat", "mkdir", "dirname", "find", "rmdir", "sleep", "printf"):
        if shutil.which(tool) and not WINDOWS:  # Git's `sh` adds its own tools there
            (bare / tool).symlink_to(shutil.which(tool))
    hook = run("--plugin-data", str(data), "hook", "Stop", path=str(bare))
    assert hook.returncode == 0 and hook.stderr == ""
    cmd = run("--plugin-data", str(data), "why", "x", path=str(bare))
    assert cmd.returncode == 1 and "uv is not installed" in cmd.stderr


def test_skill_text_covers_decisions_and_distilling():
    ctx = (ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    description = re.search(r"^description: (.+)$", ctx, re.M)[1]
    assert "decided and why" in description and len(description) < 1536
    for text in ("ctx decisions", "ctx distill", "--kind session|commit|document|decision", "ask the user",
                 "code-changed", "code-gone", "meaning-off", "meaning-partial", "distill-spend"):
        assert text in ctx
    assert "`decisions`" in (ROOT / "skills" / "stats" / "SKILL.md").read_text()
