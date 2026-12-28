"""Helpers of the stage-4 acceptance run, which the later scripts use. It has no scenario of its own:
decision records were removed in 0.8.0 and search by meaning in 0.12.0, and their scenarios with them.

The stand-in `claude` stays for `stage5.py`, which lets 0.6.0 code make a record: it reads
`[[decide: ...]]` tags from the distiller's input, answers in its output shape and logs its calls.
The other helpers write a transcript and run a whole session through the real hook entrypoint.
"""

import itertools
import json
import os
import shutil
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from import_past import iso
from stage1 import Acc, check, init_repo, wait_for
from stage2 import hook
from stage3 import commit_all, write
from stage4_sync import new_sid, read_json

CLAUDE_VERSION = "2.1.0"  # a transcript version the adapter supports

# What the stand-in `claude` runs: the distiller's call shape in, the distiller's answer out.
FAKE_CLAUDE = r'''#!__PYTHON__
import json
import os
import re
import sys

here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "mode.json")) as f:
    mode = json.load(f)
text = sys.stdin.read()


def section(title):
    m = re.search(r"^## " + re.escape(title) + r"\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return m.group(1).strip().splitlines() if m else []


rejected = [line[2:] for line in section("Rejected by the operator") if line.startswith("- ")]
offered = [line for line in section("Existing records that may be replaced") if line.startswith("[")]
decisions = []
for m in re.finditer(r"\[\[decide: (.*?)\]\]", text, re.S):
    parts = [p.strip() for p in m.group(1).split(" | ")]
    item = {"decision": parts[0], "why": "", "rejected": [], "files": [], "names": [],
            "exchange": None, "replaces": [], "superseded_in_source": False}
    for part in parts[1:]:
        key, _, value = part.partition(": ")
        if key == "why":
            item["why"] = value
        elif key in ("files", "names", "rejected"):
            item[key] = [v.strip() for v in value.split(",") if v.strip()]
        elif key == "replaces":
            item["replaces"] = [re.match(r"\[([^\]]+)\]", line).group(1) for line in offered if value in line]
    seen = re.findall(r"\[exchange (\d+)\]", text[:m.start()])
    item["exchange"] = int(seen[-1]) if seen else None
    if item["decision"] not in rejected:
        decisions.append(item)
with open(os.path.join(here, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "chars": len(text),
                        "decisions": [d["decision"] for d in decisions], "rejected": rejected,
                        "offered": len(offered)}) + "\n")
if mode.get("forbid"):
    sys.stderr.write("the stand-in claude must not run in this step\n")
    sys.exit(1)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "",
                  "total_cost_usd": mode.get("cost", 0.02),
                  "usage": {"input_tokens": 1000, "output_tokens": 100},
                  "structured_output": {"decisions": decisions}}))
'''

class Skip(Exception):
    """The scenario cannot run here; the reason is reported and no check was made."""


# --- the stand-in claude ----------------------------------------------------------------------

_boxes = itertools.count(1)


@dataclass
class Fake:
    box: Path

    def set(self, **mode) -> None:
        (self.box / "mode.json").write_text(json.dumps(mode))

    def calls(self) -> list[dict]:
        try:
            lines = (self.box / "calls.jsonl").read_text().splitlines()
        except OSError:
            return []
        return [json.loads(x) for x in lines]


@contextmanager
def fake_claude(acc: Acc, **mode):
    """Put a `claude` that answers like the distiller's on PATH for every process `acc` starts."""
    box = acc.tmp / f"fake-claude-{next(_boxes)}"
    box.mkdir()
    script = box / "claude"
    script.write_text(FAKE_CLAUDE.replace("__PYTHON__", sys.executable))
    script.chmod(0o755)
    if os.name == "nt":  # Windows starts no `#!` script, and would go on to the real claude
        (box / "claude.cmd").write_text(f'@"{sys.executable}" "%~dp0claude" %*\n')
    fake = Fake(box)
    fake.set(**mode)
    before = acc.env["PATH"]
    path = f"{box}{os.pathsep}{before}"
    found = shutil.which("claude", path=path)
    check(found and Path(found).parent == box, f"the stand-in is not the first claude on PATH, but {found}: the real one would be paid")
    acc.env["PATH"] = path
    try:
        yield fake
    finally:
        acc.env["PATH"] = before


# --- helpers -----------------------------------------------------------------------------------

def tag(text: str, why: str = "", files: tuple[str, ...] = (), names: tuple[str, ...] = (),
        replaces: str = "") -> str:
    """One decision for the stand-in distiller to find in a prompt or a document section."""
    parts = [text]
    if why:
        parts.append(f"why: {why}")
    if files:
        parts.append("files: " + ",".join(files))
    if names:
        parts.append("names: " + ",".join(names))
    if replaces:
        parts.append(f"replaces: {replaces}")
    return "[[decide: " + " | ".join(parts) + "]]"


def new_repo(acc: Acc, name: str) -> Path:
    repo = acc.repo(name)
    init_repo(acc, repo)
    return repo


def transcript(acc: Acc, cwd: Path, sid: str, prompt: str, reply: str = "Done.") -> Path:
    """A hand-written Claude Code transcript of one exchange, for a session that ran in `cwd`."""
    at = datetime.now(timezone.utc) - timedelta(minutes=2)
    lines = []
    for kind, message in (("user", {"role": "user", "content": prompt}),
                          ("assistant", {"id": f"m-{sid[:8]}", "role": "assistant",
                                         "content": [{"type": "text", "text": reply}],
                                         "usage": {"input_tokens": 10, "output_tokens": 5}})):
        lines.append({"type": kind, "uuid": f"u{len(lines)}", "sessionId": sid, "cwd": str(cwd),
                      "gitBranch": "main", "version": CLAUDE_VERSION, "timestamp": iso(at), "message": message})
        at += timedelta(minutes=1)
    path = acc.tmp / "transcripts" / f"{sid}.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return path


def record_path(acc: Acc, repo: Path, sid: str) -> Path:
    return acc.store(repo) / "records" / "sessions" / f"{sid}.json"


def run_session(acc: Acc, repo: Path, sid: str, prompt: str, reply: str = "Done.", *,
                files: dict[str, str] | None = None) -> str | None:
    """A whole session through the real hook entrypoint, with a transcript. `files` are written and
    committed in it (the commit is linked). Returns the commit SHA."""
    path = transcript(acc, repo, sid, prompt, reply)
    extra = {"transcript_path": str(path)}
    hook(acc, repo, "SessionStart", sid, source="startup", **extra)
    hook(acc, repo, "UserPromptSubmit", sid, prompt=prompt, **extra)
    sha = None
    if files:
        for rel, text in files.items():
            write(repo, rel, text)
        sha = commit_all(acc, repo, f"work {sid[:8]}", sid)
        check(acc.trailers(repo) == [sid], f"commit trailers {acc.trailers(repo)}, wanted {[sid]}")
        acc.checkpoint(repo, sha)
    hook(acc, repo, "Stop", sid, **extra)
    hook(acc, repo, "SessionEnd", sid, **extra)
    wait_for(lambda: read_json(record_path(acc, repo, sid)).get("ended_at"), f"session {sid} to end in the store")
    return sha


def distill_log(acc: Acc, repo: Path) -> list[dict]:
    try:
        lines = (acc.store(repo) / "logs" / "distill.jsonl").read_text().splitlines()
    except OSError:
        return []
    return [json.loads(x) for x in lines]


def wait_distilled(acc: Acc, repo: Path, runs: int, timeout: float = 120) -> list[dict]:
    """Wait until the log holds `runs` lines and the distill worker has let go of its claim."""
    claim = acc.store(repo) / "index" / "distill.worker"
    return wait_for(lambda: len(log := distill_log(acc, repo)) >= runs and not claim.exists() and log,
                    f"the distill worker to log {runs} run(s)", timeout)


def distill_now(acc: Acc, repo: Path, *sids: str) -> None:
    """Distill these sources one after the other, in this order, as `ctx distill --again` does."""
    for sid in sids:
        before = len(distill_log(acc, repo))
        acc.ctx(repo, "distill", "--again", sid)
        wait_distilled(acc, repo, before + 1)
        check(distill_log(acc, repo)[-1].get("ok"), f"the run for {sid} failed: {distill_log(acc, repo)[-1]}")


def decisions(acc: Acc, repo: Path, *flags: str) -> list[dict]:
    return acc.ctx_json(repo, "--full", "decisions", *flags)["results"]
