"""Stage-4 acceptance run: the capabilities of docs/hist/wscontext-phase-4.md §4 to §11 against the installed plugin.

    .venv/bin/python acceptance/stage4.py [--only NAME ...] [--no-claude] [--list] [--keep]

Not part of the offline suite (pytest never collects `acceptance/`). Nothing here spends API usage: the
scenarios drive the real `ctx` commands, real Git and the real hook entrypoint with hand-written hook
inputs and transcripts, as stages 1 to 3 do. Decision records were removed in 0.8.0, and their scenarios
with them. The stand-in `claude` stays for `stage5.py`, which lets 0.6.0 code make a record: it reads
`[[decide: ...]]` tags from the distiller's input, answers in its output shape and logs its calls.

Every repository, bare remote and clone lives under one temporary directory; `ctx init`, `ctx sync`,
`ctx rebuild` and `git push` only ever target paths inside it. `unrelated_meaning_noise` reads this
repository: it clones it into the temporary directory, copies the store's records and raw copies
(not the index) there and builds the index of that copy; the real index is never opened. Search by
meaning uses the local model only: the throwaway repositories switch it off (`[search] semantic =
false`) except in the two scenarios about it, and nothing here downloads the model. When it is not
in the Hugging Face cache, those two report SKIP.

It reuses the plugin lookup, the headless-session driver and the throwaway-repository helpers of
`stage1.py` to `stage4_sync.py`, which sit beside it, and runs `ctx` through the plugin's own
launcher. It does not run those scripts; the stage gate runs them separately, unchanged.
"""

import argparse
import itertools
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from import_past import iso
from record_corpus import isolation
from stage1 import COMMIT_SCRIPT, PLUGIN_ID, Acc, Fail, check, init_repo, locate_plugin, wait_for
from stage2 import hook, set_config
from stage3 import commit_all, write
from stage4_sync import new_sid, read_json

ROOT = Path(__file__).resolve().parents[1]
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

PROXY = "http://127.0.0.1:9"  # nothing listens there: a connection is refused at once
REFUSING = {k: PROXY for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")}

# Topics this repository never touched (operator, 2026-11-30): none may bring up a hit found only by meaning.
UNRELATED_QUERIES = [
    "how long to roast a chicken",
    "best hiking trails near Lisbon",
    "symptoms of seasonal allergies",
    "tuning a classical guitar",
    "tax deductions for freelance photographers",
    "how do volcanoes erupt",
    "knitting a wool scarf for beginners",
    "visa requirements for travelling to Japan",
    "watering schedule for tomato plants",
    "marathon training plan for beginners",
]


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


def model_present() -> bool:
    """The embedding model is in the local cache and the runtime is installed (nothing is fetched)."""
    sys.path.insert(0, str(ROOT / "src"))
    from wscontext.index import embed
    spec = embed.spec_for("BAAI/bge-small-en-v1.5")
    return bool(spec and embed.snapshot(spec) and embed.runtime_installed())


def new_repo(acc: Acc, name: str, *, semantic: bool = False) -> Path:
    repo = acc.repo(name)
    init_repo(acc, repo)
    set_config(repo, "search", "semantic", "true" if semantic else "false")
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


def find_doc(acc: Acc, repo: Path, words: str, *flags: str, env: dict[str, str] | None = None) -> dict:
    done = acc.run([*acc.plugin.ctx, "--json", "--full", "find", *flags, *words.split()], repo, timeout=300, env=env)
    check(done.returncode == 0, f"ctx find {words!r} exited {done.returncode}: {(done.stdout + done.stderr)[:300]}")
    return json.loads(done.stdout)


def hook_log(acc: Acc, repo: Path) -> list[dict]:
    try:
        lines = (acc.store(repo) / "logs" / "hooks.jsonl").read_text().splitlines()
    except OSError:
        return []
    return [json.loads(x) for x in lines]


# --- scenarios ---------------------------------------------------------------------------------

def retrieval_off(acc: Acc) -> str:
    meaning = model_present()
    repo = new_repo(acc, "off-retrieval", semantic=meaning)
    sid = new_sid("ro")
    run_session(acc, repo, sid, "The retrieval switch hides every session.")
    db = acc.store(repo) / "index" / "history.db"

    def counts() -> tuple[int, int]:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return (conn.execute("SELECT count(*) FROM vectors").fetchone()[0],
                    conn.execute("SELECT count(*) FROM meta WHERE key='embedder'").fetchone()[0])
        finally:
            conn.close()

    def found() -> list[str]:
        return [r["id"] for r in find_doc(acc, repo, "switch hides session")["results"]]

    acc.ctx(repo, "rebuild", "--index")
    vectors, _ = counts()
    check(found() == [sid] and (vectors > 0 or not meaning), f"retrieval on: {vectors} vectors, found {found()}")
    set_config(repo, "retrieval", "enabled", "false")
    off = acc.ctx_json(repo, "find", "switch", "hides", "session")
    check(off.get("enabled") is False and "results" not in off, f"ctx find with retrieval off: {off}")
    acc.ctx(repo, "rebuild", "--index")
    vectors, embedder = counts()
    check(vectors == 0 and embedder == 0, f"after a rebuild with retrieval off: {vectors} vectors, embedder meta {embedder}")
    set_config(repo, "retrieval", "enabled", "true")
    acc.ctx(repo, "rebuild", "--index")
    vectors, _ = counts()
    check(found() == [sid] and (vectors > 0 or not meaning), f"retrieval back on: {vectors} vectors, found {found()}")
    return ("with retrieval off find answered nothing and a rebuild left no vector; back on: the session was found"
            + ("" if meaning else " (no local model: vectors not checked)"))


def meaning_offline(acc: Acc) -> str:
    if not model_present():
        raise Skip("the embedding model is not in ~/.cache/huggingface/hub (or no runtime on this machine); nothing was downloaded")
    repo = new_repo(acc, "offline", semantic=True)
    target = new_sid("of")
    run_session(acc, repo, target, "We keep the results of the slow database queries in a cache, so repeated lookups are quick.", "Cached the query results.")
    for n, text in enumerate(("Rename the verbose flag of the command line tool.", "Fix a typo in the README installation section.",
                              "Add a Makefile target that formats the sources.")):
        run_session(acc, repo, new_sid("of"), text)
    built = acc.run([*acc.plugin.ctx, "rebuild", "--index"], repo, timeout=300, env=REFUSING)
    check(built.returncode == 0 and "Search by meaning:" in built.stdout, f"ctx rebuild with the network refused: {(built.stdout + built.stderr)[:400]}")
    doc = find_doc(acc, repo, "remembering outcomes of sluggish requests for reuse", env=REFUSING)
    check("meaning-off" not in doc["flags"], f"search by meaning is off with the network refused: {doc['flags']}, {doc['note']}")
    top = [r for r in doc["results"] if not r.get("block")][:3]
    check(any(r["type"] == "session" and r["id"] == target and r["by_meaning"] for r in top),
          f"the paraphrase did not find the cached-queries session by meaning: {[(r['type'], r['id'][:8], r['by_meaning']) for r in top]}")
    check(not (acc.store(repo) / "index" / "embed.worker").exists()
          and not [e for e in hook_log(acc, repo) if e.get("event") == "worker:embed-download"], "a model download was started")
    return "with every proxy refusing, ctx rebuild and ctx find used the local model: a paraphrase with no shared word found its session by meaning, no download was started"


def unrelated_meaning_noise(acc: Acc) -> str:
    if not model_present():
        raise Skip("the embedding model is not in ~/.cache/huggingface/hub (or no runtime on this machine); nothing was downloaded")
    store = ROOT / ".git" / "wscontext"
    if not (store / "records").is_dir():
        raise Skip(f"no store at {store}")
    clone = acc.tmp / "real-copy"
    acc.git(acc.tmp, "clone", "-q", "--no-hardlinks", str(ROOT), str(clone))
    acc.identify(clone)
    copy = acc.store(clone)
    for part in ("records", "raw"):  # not the index: it is built here, in the copy
        shutil.copytree(store / part, copy / part)
    built = acc.ctx(clone, "rebuild", "--index").stdout
    check("Search by meaning:" in built, f"the copy's index has no vectors: {built[:300]}")
    noisy = {}
    tops = {}
    for query in UNRELATED_QUERIES:
        doc = find_doc(acc, clone, query)
        check("meaning-off" not in doc["flags"], f"search by meaning was off for {query!r}: {doc['flags']}")
        top = [r for r in doc["results"] if not r.get("block")][:3]
        tops[query] = [(r["type"], str(r["id"])[:12], r["by_meaning"], (r.get("title") or r.get("snippet") or "")[:50]) for r in top]
        if any(r["by_meaning"] for r in top):
            noisy[query] = tops[query]
    check(len(UNRELATED_QUERIES) >= 8, "fewer than 8 queries")
    if len(noisy) > 1:
        lines = [f"{len(noisy)} of {len(UNRELATED_QUERIES)} queries brought a hit found only by meaning into the top 3 (vector_weight 2.0, at most 1 allowed):"]
        for query, top in tops.items():
            lines.append(f"  {'NOISE' if query in noisy else 'clean'} {query!r}: " + "; ".join(f"{t} {i} {'by meaning' if m else 'words'} {s!r}" for t, i, m, s in top))
        raise Fail("\n".join(lines))
    return (f"{len(UNRELATED_QUERIES)} unrelated queries on a copy of this repository's index ({built.splitlines()[0]}): at most 1 has a hit found only by meaning in its top 3"
            + "".join(f" (noisy: {q!r}: {top})" for q, top in noisy.items()))


@dataclass
class Scenario:
    name: str
    run: Callable[[Acc], str]
    claude: bool
    what: str


SCENARIOS = [
    Scenario("unrelated_meaning_noise", unrelated_meaning_noise, False, "at vector_weight 2.0, at most 1 of 10 unrelated queries on a copy of this repository's index gets a meaning-only hit in the top 3 (§8)"),
    Scenario("retrieval_off", retrieval_off, False, "[retrieval] enabled = false: find answers nothing, a rebuild leaves no vector (§11)"),
    Scenario("meaning_offline", meaning_offline, False, "with the network refused, ctx find uses the local model; nothing is downloaded (§8)"),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", action="append", metavar="NAME", help="run only this scenario (repeatable; a comma-separated list works too)")
    parser.add_argument("--no-claude", action="store_true", help="skip the scenarios that spend API usage")
    parser.add_argument("--list", action="store_true", help="list scenarios and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    parser.add_argument("--model", help="model for headless sessions (default: Claude Code's default)")
    parser.add_argument("--max-budget-usd", type=float, default=1.0, help="API spend cap per claude -p call")
    parser.add_argument("--plugin-root", help="plugin root to run ctx from (default: detected)")
    parser.add_argument("--plugin-data", help="plugin data directory (default: ~/.claude/plugins/data/wscontext-wscontext)")
    args = parser.parse_args(argv)
    only = [n for item in args.only or [] for n in item.split(",") if n]
    names = {s.name for s in SCENARIOS}
    unknown = set(only) - names
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}; --list shows them")
    chosen = [s for s in SCENARIOS if (not only or s.name in only) and not (args.no_claude and s.claude)]
    if args.list:
        for s in SCENARIOS:
            print(f"{s.name:24} {'claude -p' if s.claude else 'offline  '}  {s.what}")
        return 0

    plugin = locate_plugin(args.plugin_root, args.plugin_data)
    print(f"plugin root: {plugin.root}\nplugin version: {plugin.version}\nplugin data: {plugin.data}")
    for tool in ("git", "uv") + (("claude",) if any(s.claude for s in chosen) else ()):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"}
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance4-")).resolve()
    print(f"working directory: {tmp}\n")
    acc = Acc(tmp, plugin, args.model, args.max_budget_usd, env, extra=isolation(PLUGIN_ID))
    Path(acc.commit).write_text(COMMIT_SCRIPT)
    Path(acc.commit).chmod(0o755)
    outcomes: list[tuple[str, str]] = []
    try:
        for s in chosen:
            started = time.monotonic()
            try:
                status, observed = "PASS", s.run(acc)
            except Skip as e:
                status, observed = "SKIP", str(e)
            except Fail as e:
                status, observed = "FAIL", str(e)
            except Exception as e:  # a broken scenario is a failure, not a crash
                status, observed = "FAIL", f"{type(e).__name__}: {e}"
            outcomes.append((s.name, status))
            print(f"{status:6} {s.name}  {observed}  ({time.monotonic() - started:.0f}s)", flush=True)
        acc.plugin.reconcile()
        print(f"\nran against plugin root {acc.plugin.root}, version {acc.plugin.version}, data {acc.plugin.data}")
    finally:
        if args.keep:
            print(f"\nkept {tmp}")
        else:
            time.sleep(1)  # let detached workers finish writing
            shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, st in outcomes if st == "FAIL"]
    skipped = [n for n, st in outcomes if st == "SKIP"]
    print(f"\n{len(outcomes) - len(failed) - len(skipped)} of {len(outcomes)} scenarios passed; "
          f"failed: {', '.join(failed) or 'none'}; skipped: {', '.join(skipped) or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
