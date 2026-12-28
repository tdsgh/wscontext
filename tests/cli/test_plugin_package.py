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

from wscontext.cli import main as ctx_main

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
        assert len(entries) == 1


def test_claude_waits_for_no_hook_after_a_tool_call():
    [entry] = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
    assert entry["matcher"] == "*" and [h.get("async") for h in entry["hooks"]] == [True]


def test_launchers_are_the_only_readers_of_plugin_variables():
    for path in (ROOT / "src").rglob("*.py"):
        assert "CLAUDE_PLUGIN" not in path.read_text(), path


def test_skills_state_their_triggers():
    for name in ("ctx", "init", "stats"):
        text = (ROOT / "skills" / name / "SKILL.md").read_text()
        front = re.match(r"---\nname: (\S+)\ndescription: (.+)\n---\n", text)
        assert front and front[1] == name and front[2].startswith("Use ")


EXTENSION = ROOT / "skills" / "kit-extension"
MOMENTS = ("before-plan", "plan-ready", "before-docs", "after-docs")


def test_the_extension_of_claude_kit_is_hidden_and_names_its_moments():
    text = (EXTENSION / "SKILL.md").read_text(encoding="utf-8")
    front = re.match(r"---\nname: (\S+)\ndescription: (.+)\nuser-invocable: false\n---\n", text)
    # claude-kit finds an extension by this name
    assert front and front[1] == "kit-extension"
    assert front[2].startswith("Use ") and len(front[2]) <= 300  # every session pays for it
    assert "Never use it on its own" in front[2]
    for moment in MOMENTS:
        assert moment in front[2] and f"`{moment}`" in text[front.end():], moment


def test_the_extension_asks_first_whether_wscontext_is_ready():
    text = (EXTENSION / "SKILL.md").read_text(encoding="utf-8")
    commands = re.findall(r"`ctx ([^`]+)`", text)
    assert commands == ["dev ready", "after --from <start>"]
    assert text.index("`ctx dev ready`") < text.index("`general-purpose`")
    # an agent gets a path that Claude Code fills in only in the text of the skill itself
    named = re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/(\S+\.md)", text)
    assert sorted(named) == ["skills/kit-extension/before-plan.md", "skills/kit-extension/plan-ready.md"]
    for path in named:
        body = (ROOT / path).read_text(encoding="utf-8")
        assert "`answer.md` in the folder of this file" in body and "CLAUDE_PLUGIN_ROOT" not in body


def test_the_extension_names_only_commands_that_exist_and_read():
    files = sorted(EXTENSION.iterdir())
    assert [f.name for f in files] == ["SKILL.md", "answer.md", "before-plan.md", "plan-ready.md"]
    known = {*ctx_main.COMMANDS, *(f"dev {name}" for name in ctx_main.DEV)}
    named = {name for f in files
             for name in re.findall(r"\bctx ((?:dev )?[a-z][a-z-]*)", f.read_text(encoding="utf-8"))}
    assert named <= known
    assert named == {"dev ready", "after", "find", "show", "why", "map"}  # none of them writes


def test_the_example_answer_has_every_line_of_the_form():
    text = (EXTENSION / "answer.md").read_text(encoding="utf-8")
    form, example = text.split("## Example", 1)
    parts = [example.index(f"**{part}**\n") for part in ("Sections", "Changes", "Questions")]
    assert parts == sorted(parts)
    past, files = re.findall(r"^```markdown\n(.*?)^```$", example, re.M | re.S)
    head, *entries = re.split(r"^### ", past, flags=re.M)
    assert re.match(r"## From the past\n\nwscontext \d+\.\d+\.\d+, \d{4}-\d\d-\d\d\n\n", head)
    line = re.compile(r"^- \*\*([^*]+):\*\* (.+)$", re.M)
    checks = ["Search before writing", "Check of the plan", "Check of the files"]
    fields = ["Kind", "For", "Found", "Source", "Quote", "Changes", "In a document", "Outcome"]
    assert [name for name, _ in line.findall(head)] == checks
    # the table that explains the lines names the same ones, in the same order
    assert [n for n in re.findall(r"^\| \*\*([^*]+)\*\* \|", form, re.M)] == checks + fields
    assert f"**Check of the plan:** {len(entries)} entries" in head
    for number, entry in enumerate(entries, 1):
        values = dict(line.findall(entry))
        assert entry.startswith(f"P{number}. ") and list(values) == fields
        assert values["Kind"] in ("conflict", "rejected", "fact", "question")
        assert values["Outcome"] == "open"
        assert re.fullmatch(r"\d{4}-\d\d-\d\d, (session|commit) `[0-9a-f-]+`", values["Source"])
        # a fact for a step comes as a change, and what the user decides as a question
        part = {"a step": example[parts[1]:parts[2]], "the user": example[parts[2]:]}[values["For"]]
        assert f"- P{number}" in part
    added, not_affected = map(int, re.search(r"(\d+) added, (\d+) not affected", head).groups())
    assert files.startswith("## Files not affected\n")
    assert len(re.findall(r"^- `", files, re.M)) == not_affected
    assert example.count("(suggested by the check)") == added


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


def test_plugin_version_is_0_13_0():
    assert json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"] == "0.13.0"
    assert 'version = "0.13.0"' in (ROOT / "pyproject.toml").read_text()
    assert _lock()["wscontext"]["version"] == "0.13.0"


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
                              env=env, cwd=tmp_path, timeout=60)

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


def _locked_for(system: str, machine: str) -> set[str]:
    """The packages `uv sync --no-dev` installs on a platform, by the markers in uv.lock."""
    packages = _lock()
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


def test_no_package_of_search_by_meaning_is_locked():
    assert not {"fastembed", "onnxruntime", "numpy"} & set(_lock())


def test_a_normal_install_holds_the_parsers_and_nothing_else():
    parsers = {"wscontext", "tree-sitter", "tree-sitter-python", "tree-sitter-javascript",
               "tree-sitter-typescript", "tree-sitter-rust"}
    for system, machine in (("win32", "AMD64"), ("win32", "ARM64"), ("darwin", "arm64"),
                            ("darwin", "x86_64"), ("linux", "x86_64"), ("linux", "aarch64")):
        assert _locked_for(system, machine) == parsers, (system, machine)


@pytest.fixture
def bare(tmp_path) -> Path:
    """A PATH folder with the system tools the launcher needs, but not uv."""
    folder = tmp_path / "bare"
    folder.mkdir()
    for tool in ("cksum", "cat", "mkdir", "dirname", "find", "rmdir", "sleep", "printf"):
        if shutil.which(tool) and not WINDOWS:  # Git's `sh` adds its own tools there
            (folder / tool).symlink_to(shutil.which(tool))
    return folder


def test_missing_uv_is_a_message_for_a_command_and_silence_for_a_hook(launcher, bare):
    _, data, run, _ = launcher
    hook = run("--plugin-data", str(data), "hook", "Stop", path=str(bare))
    assert hook.returncode == 0 and hook.stderr == ""
    cmd = run("--plugin-data", str(data), "why", "x", path=str(bare))
    assert cmd.returncode == 1 and "uv is not installed" in cmd.stderr


def _wait(condition) -> None:
    deadline = time.time() + 10
    while time.time() < deadline and not condition():
        time.sleep(0.02)
    assert condition()


@pytest.fixture
def outdated(launcher):
    """The `launcher` world after an update: its environment was built from another lock file."""
    root, data, run, log = launcher
    assert run("--plugin-data", str(data), "why").returncode == 0
    (root / "uv.lock").write_text("changed\n")

    def ctx(*args):
        return run("--plugin-data", str(data), *args)

    def start(*args):
        return subprocess.Popen([*script_command(root / "bin" / "ctx"), "--plugin-data", str(data), *args],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    return ctx, start, lambda: log.read_text().splitlines(), log


@pytest.fixture
def building(outdated, launcher):
    """The build that a hook started is running: the environment's `ctx` is broken until `finish()`."""
    ctx, _, builds, log = outdated
    data = launcher[1]
    hold = log.with_suffix(".hold")
    hold.touch()

    def finish():
        hold.unlink(missing_ok=True)
        _wait(lambda: not (data / "lock").exists())

    try:
        out = ctx("hook", "Stop")  # waiting for the held build would run into the time limit
        assert (out.returncode, out.stderr) == (0, "")
        program = data / "venv" / (os.environ.get("FAKE_UV_CTX") or "bin/ctx")
        _wait(lambda: len(builds()) == 2 and "No module" in program.read_text())
        yield finish
    finally:
        finish()


def test_a_hook_during_a_build_exits_0_and_does_not_wait(outdated, building):
    ctx, _, builds, _ = outdated
    for hook in ("hook", "git-hook"):
        out = ctx(hook, "Stop")
        assert (out.returncode, out.stdout, out.stderr) == (0, "", "")
    building()
    assert ctx("hook", "Stop").stdout.startswith("venv-ctx") and len(builds()) == 2


def test_a_command_waits_for_the_running_build(outdated, building):
    _, start, builds, _ = outdated
    waiting = start("why")
    with pytest.raises(subprocess.TimeoutExpired):
        waiting.wait(0.5)
    building()
    out, err = waiting.communicate(timeout=30)
    assert waiting.returncode == 0 and out.startswith("venv-ctx"), err
    assert len(builds()) == 2


def test_a_command_that_waited_for_a_failed_build_says_so(outdated, launcher):
    _, start, builds, _ = outdated
    lock = launcher[1] / "lock"
    lock.mkdir()  # another call builds
    waiting = start("why")
    with pytest.raises(subprocess.TimeoutExpired):
        waiting.wait(0.5)
    lock.rmdir()
    out, err = waiting.communicate(timeout=30)
    assert (waiting.returncode, out) == (1, "") and "environment build failed" in err
    assert len(builds()) == 1


def test_a_failed_build_stops_a_command_but_no_hook_and_is_tried_again(outdated, launcher):
    ctx, _, builds, log = outdated
    data = launcher[1]
    fail = log.with_suffix(".fail")
    fail.touch()
    out = ctx("why")
    assert (out.returncode, out.stdout) == (1, "")
    assert "no network" in out.stderr and "environment build failed" in out.stderr
    assert not (data / "lock").exists() and len(builds()) == 2
    out = ctx("hook", "Stop")  # runs the old environment and tries the build in the background
    assert out.returncode == 0 and out.stdout.startswith("venv-ctx") and out.stderr == ""
    _wait(lambda: len(builds()) == 3 and not (data / "lock").exists())
    fail.unlink()
    assert ctx("why").stdout.startswith("venv-ctx") and len(builds()) == 4


# 0.11.0 had search by meaning; the file `meaning` in the data folder asked for its packages


def test_the_marker_of_search_by_meaning_is_ignored_and_stays(launcher):
    _, data, run, log = launcher
    data.mkdir()
    (data / "meaning").touch()
    for _ in range(2):
        assert run("--plugin-data", str(data), "why").stdout.startswith("venv-ctx")
        (build,) = log.read_text().splitlines()  # the second call builds nothing
        assert "--extra" not in build and (data / "meaning").exists()


def test_an_update_from_search_by_meaning_builds_once_and_no_hook_waits(launcher):
    root, data, run, log = launcher
    run("--plugin-data", str(data), "why")
    stamp = data / "venv" / ".lock-hash"
    current = stamp.read_text()
    stamp.write_text(current + " meaning")  # as 0.11.0 wrote it
    (data / "meaning").touch()
    program = data / "venv" / (os.environ.get("FAKE_UV_CTX") or "bin/ctx")
    program.write_text(program.read_text().replace("venv-ctx", "old-ctx"))
    hold = log.with_suffix(".hold")
    hold.touch()
    try:
        out = run("--plugin-data", str(data), "hook", "Stop")  # waiting for the held build would run into the time limit
        assert (out.returncode, out.stderr) == (0, "")
        _wait(lambda: len(log.read_text().splitlines()) == 2)
    finally:
        hold.unlink()
    out = run("--plugin-data", str(data), "why")
    assert out.returncode == 0 and out.stdout.startswith("venv-ctx"), out.stderr
    assert len(log.read_text().splitlines()) == 2 and "--extra" not in log.read_text()
    assert stamp.read_text() == current and (data / "meaning").exists()


def test_ctx_meaning_goes_to_python_like_any_other_command(launcher):
    root, data, run, log = launcher
    for args in (["meaning"], ["meaning", "add"], ["meaning", "remove"], ["meaning", "add", "--json"]):
        out = run("--plugin-data", str(data), *args)
        assert out.stdout == f"venv-ctx --plugin-root {root.as_posix()} --plugin-data {data.as_posix()} {' '.join(args)}\n"
    assert len(log.read_text().splitlines()) == 1 and not (data / "meaning").exists()


def test_skill_text_covers_why_and_names_nothing_removed():
    ctx = (ROOT / "skills" / "ctx" / "SKILL.md").read_text()
    description = re.search(r"^description: (.+)$", ctx, re.M)[1]
    assert "decided and why" in description and len(description) < 1536
    for gone in ("decision record", "ctx distill", "ctx decisions", "distill-spend", "code-changed",
                 "ctx meaning", "meaning-off", "meaning-partial"):
        assert gone not in ctx
