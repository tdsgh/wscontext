"""Stage-4 acceptance run: the capabilities of docs/hist/wscontext-phase-4.md §4 to §11 against the installed plugin.

    .venv/bin/python acceptance/stage4.py [--only NAME ...] [--no-claude] [--list] [--keep]

Not part of the offline suite (pytest never collects `acceptance/`). Two scenarios spend API usage:
`distill_real` (the real distiller, `claude -p` from a `SessionEnd` worker) and
`prompt_brief_decision` (a headless session whose first prompt matches a record); `--no-claude`
runs everything else. The others drive the real `ctx` commands, real Git, the real hook entrypoint
and the real distill worker with hand-written hook inputs and transcripts, as stages 1 to 3 do.
The one difference: the distiller's `claude` is a stand-in script put first on `PATH` that reads
`[[decide: ...]]` tags from the input and answers in the distiller's output shape; its calls are
logged, so a scenario can tell that the distiller ran, or did not.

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
import tomllib
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from import_past import iso, snapshot
from record_corpus import isolation
from stage1 import (COMMIT_SCRIPT, DEFAULT_DATA, PLUGIN_ID, Acc, Fail, check, init_repo, locate_plugin,
                    wait_for)
from stage2 import HISTORY_REF, hook, set_config
from stage3 import commit_all, write
from stage4_sync import finish, new_sid, notices_pending, read_json, say, start

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "eval" / "stage2" / "corpus"
CLAUDE_VERSION = "2.1.0"  # a transcript version the adapter supports
BACKLOG = 30  # `[distill] backlog_sessions` by default
SESSIONS = 35
DAILY_NOTICE_USD = 1.0  # `[distill] daily_notice_usd` by default (D15)
PAID_SESSION = "0ad7623d-bd08-434b-9b35-af3b1849d85f"  # a corpus session whose decision is recorded
PAID_DISTILL_USD = 0.5  # cap of the one real distiller call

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


def new_repo(acc: Acc, name: str, *, distill: bool = False, semantic: bool = False) -> Path:
    repo = acc.repo(name)
    init_repo(acc, repo)
    set_config(repo, "search", "semantic", "true" if semantic else "false")
    if distill:
        set_config(repo, "distill", "enabled", "true")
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
                files: dict[str, str] | None = None, source: Path | None = None,
                light: bool = False) -> str | None:
    """A whole session through the real hook entrypoint, with a transcript. `files` are written and
    committed in it (the commit is linked); `source` is a transcript of its own. Returns the commit SHA."""
    path = source or transcript(acc, repo, sid, prompt, reply)
    extra = {"transcript_path": str(path)}
    hook(acc, repo, "SessionStart", sid, source="startup", **extra)
    if not light:
        hook(acc, repo, "UserPromptSubmit", sid, prompt=prompt, **extra)
    sha = None
    if files:
        for rel, text in files.items():
            write(repo, rel, text)
        sha = commit_all(acc, repo, f"work {sid[:8]}", sid)
        check(acc.trailers(repo) == [sid], f"commit trailers {acc.trailers(repo)}, wanted {[sid]}")
        acc.checkpoint(repo, sha)
    if not light:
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


def record(found: list[dict], text: str) -> dict:
    """The one record whose text contains `text`."""
    match = [r for r in found if text in r["text"]]
    check(len(match) == 1, f"{len(match)} records contain {text!r}: {[r['text'] for r in found]}")
    return match[0]


def find_doc(acc: Acc, repo: Path, words: str, *flags: str, env: dict[str, str] | None = None) -> dict:
    done = acc.run([*acc.plugin.ctx, "--json", "--full", "find", *flags, *words.split()], repo, timeout=300, env=env)
    check(done.returncode == 0, f"ctx find {words!r} exited {done.returncode}: {(done.stdout + done.stderr)[:300]}")
    return json.loads(done.stdout)


def store_state(acc: Acc, repo: Path) -> dict[str, str]:
    """What the distiller and the records hold: nothing else changes with a preview."""
    return {k: v for k, v in snapshot(acc.store(repo)).items()
            if k.startswith(("records/", "raw/", "state/distill")) or k == "logs/distill.jsonl"}


def hook_log(acc: Acc, repo: Path) -> list[dict]:
    try:
        lines = (acc.store(repo) / "logs" / "hooks.jsonl").read_text().splitlines()
    except OSError:
        return []
    return [json.loads(x) for x in lines]


# --- scenarios ---------------------------------------------------------------------------------

def off_by_default(acc: Acc) -> str:
    with fake_claude(acc, forbid=True) as fake:
        repo = acc.repo("off")
        last = acc.ctx(repo, "init").stdout.strip().splitlines()[-1]
        check(last.startswith("Distillation is off:") and "0 sessions" in last and "0 document sections" in last
              and "`ctx distill`" in last and "`[distill] enabled = true`" in last, f"init's last line: {last!r}")
        config = tomllib.loads((repo / ".wscontext" / "config.toml").read_text())
        check(config["distill"]["enabled"] is False, f"[distill] enabled is {config['distill']['enabled']}")
        set_config(repo, "search", "semantic", "false")
        for n in (1, 2):
            run_session(acc, repo, new_sid("off"), f"off by default number {n} {tag('Nothing is distilled here')}")
        time.sleep(3)  # a distiller started by the session ends would be running by now
        check(not fake.calls(), f"claude ran with distillation off: {fake.calls()}")
        check(not distill_log(acc, repo), "logs/distill.jsonl has lines with distillation off")
        started = [e for e in hook_log(acc, repo) if e.get("event") == "worker:distill"]
        check(not started, f"a distill worker ran: {started}")
        check(not (acc.store(repo) / "index" / "distill.worker").exists(), "a distill worker claim exists")
        check(not (acc.store(repo) / "records" / "decisions").exists(), "a decision record exists")
        again = acc.ctx(repo, "init").stdout.strip().splitlines()[-1]
        check("Distillation is off: 2 sessions (2 in the last 30)" in again, f"init's last line with two sessions: {again!r}")
    return f"init's last line: {last!r}; two session ends started no distiller; a second init counts the sessions"


def preview_spends_nothing(acc: Acc) -> str:
    with fake_claude(acc, forbid=True) as fake:
        repo = new_repo(acc, "preview")
        sids = [new_sid("pv") for _ in range(3)]
        for n, sid in enumerate(sids):
            run_session(acc, repo, sid, f"preview item {n} {tag(f'Preview decision number {n}')}")
        before = store_state(acc, repo)
        doc = acc.ctx_json(repo, "distill")
        items = doc["results"]
        check([r["number"] for r in items] == [1, 2, 3] and {r["source_id"] for r in items} == set(sids),
              f"the preview's numbered items: {[(r['number'], r['source_id']) for r in items]}")
        check(doc["enabled"] is False and doc["token"] and "no estimate yet" in doc["note"], f"the first preview: {doc['note']}")
        text = acc.ctx(repo, "distill").stdout
        check("Waiting: 3" in text and "ctx distill --offer" in text and "[distill] enabled = true" in text, f"preview text: {text[:500]}")
        check(not fake.calls() and store_state(acc, repo) == before, "the preview called claude or changed the store")
        # one real-shaped run gives the estimate its rate; the preview after it still spends nothing
        fake.set(cost=0.04)
        distill_now(acc, repo, sids[0])
        check(len(fake.calls()) == 1, f"{len(fake.calls())} claude calls for one source")
        fake.set(forbid=True)
        after, calls = store_state(acc, repo), len(fake.calls())
        doc = acc.ctx_json(repo, "distill")
        check(len(doc["results"]) == 2 and doc["estimate_usd"] and all(r["estimate_usd"] for r in doc["results"]),
              f"the second preview lacks the estimate: {doc['estimate_usd']}, {[r['estimate_usd'] for r in doc['results']]}")
        check(store_state(acc, repo) == after and len(fake.calls()) == calls, "the second preview called claude or changed the store")
        # the choice itself needs the token of a preview: no token, no run
        refused = acc.ctx(repo, "distill", "--all", code=1)
        check("--offer" in refused.stdout + refused.stderr and len(fake.calls()) == calls, "--all without a token ran or did not say why")
    return f"two previews listed numbered items and an estimate (${doc['estimate_usd']:.2f}), called claude 0 times and changed no record, raw copy or log"


def automatic_window(acc: Acc) -> str:
    with fake_claude(acc) as fake:
        repo = new_repo(acc, "window")
        guide = "".join(f"## {name}\n\n{tag(f'{name} is decided in the guide', why='the guide says so')}\n\n"
                        for name in ("Storage", "Retries", "Naming"))
        write(repo, "docs/guide.md", f"# Guide\n\nintro\n\n{guide}")
        commit_all(acc, repo, "add the guide")
        set_config(repo, "documents", "paths", '["docs/guide.md"]')
        sids = [new_sid("win") for _ in range(SESSIONS)]
        for n, sid in enumerate(sids[:-1]):
            run_session(acc, repo, sid, f"window work {n} {tag(f'Window decision number {n}')}", light=True)
        # the sessions ended in one second: spread them out, so "newest" is a fact and not a tie
        now = datetime.now(timezone.utc)
        for n, sid in enumerate(sids[:-1]):
            path = record_path(acc, repo, sid)
            data = read_json(path)
            data["ended_at"] = (now - timedelta(hours=SESSIONS - n)).isoformat(timespec="seconds")
            path.write_text(json.dumps(data))
        pending = acc.ctx_json(repo, "distill")["results"]
        sections = [r for r in pending if r["type"] == "document"]
        check(len(sections) >= 3 and len(pending) - len(sections) == SESSIONS - 1,
              f"{len(pending)} items before distillation: {len(sections)} sections")
        check(not fake.calls(), "claude ran before distillation was on")
        set_config(repo, "distill", "enabled", "true")
        run_session(acc, repo, sids[-1], f"window work last {tag('The last window decision')}", light=True)
        log = wait_distilled(acc, repo, BACKLOG + len(sections), timeout=240)
        time.sleep(3)  # a worker that went on past the automatic set would have logged more by now
        log = distill_log(acc, repo)
        newest = set(sorted(sids, key=lambda s: read_json(record_path(acc, repo, s))["ended_at"], reverse=True)[:BACKLOG])
        done = {e["source"] for e in log if e["kind"] == "session" and e["ok"]}
        check(done == newest, f"distilled sessions differ from the newest {BACKLOG}: missing {sorted(newest - done)}, extra {sorted(done - newest)}")
        docs = {e["source"] for e in log if e["kind"] == "document" and e["ok"]}
        check(docs == {r["source_id"] for r in sections}, f"distilled sections {len(docs)}, wanted {len(sections)}")
        check(len(log) == BACKLOG + len(sections) and all(e["ok"] for e in log), f"{len(log)} runs, not {BACKLOG + len(sections)}, or one failed")
        for sid in set(sids) - newest:
            check(not (acc.store(repo) / "records" / "decisions" / sid).exists(), f"older session {sid} was distilled")
        stats = acc.ctx_json(repo, "stats", "decisions")["results"][0]
        check(stats["outside_backlog"] == SESSIONS - BACKLOG and stats["sessions_distilled"] == BACKLOG,
              f"ctx stats decisions: outside {stats['outside_backlog']}, distilled {stats['sessions_distilled']}")
        for call in fake.calls():
            check("--no-session-persistence" in call["argv"] and "--tools" in call["argv"] and call["cwd"] != str(repo),
                  f"the distiller's call: {call['argv'][:12]} in {call['cwd']}")
        text = acc.ctx(repo, "stats", "decisions").stdout
        check(f"older than the backlog limit): {SESSIONS - BACKLOG}" in text, f"ctx stats decisions text: {text[:600]}")
    return f"{SESSIONS} sessions and {len(sections)} sections: the newest {BACKLOG} sessions and every section distilled, {SESSIONS - BACKLOG} left outside, no call kept a session or ran in the repository"


def review_cycle(acc: Acc) -> str:
    with fake_claude(acc) as fake:
        repo = new_repo(acc, "review")
        a, b, c = new_sid("ra"), new_sid("rb"), new_sid("rc")
        old = "Ledger entries are stored as JSON lines"
        run_session(acc, repo, a, f"Ledger storage format. {tag(old, why='appends are cheap', files=('ledger.py',), names=('save_entry',))}")
        run_session(acc, repo, b, "Ledger storage format change. "
                    + tag("Ledger entries are stored in SQLite", files=("ledger.py",), names=("save_entry",), replaces="JSON lines"))
        run_session(acc, repo, c, "Payment retry policy. " + tag("Payments retry three times with backoff", why="the gateway is flaky")
                    + tag("Payment retries stop after one minute", files=("pay.py",)) + tag("Refunds are never retried"))
        distill_now(acc, repo, a, b, c)
        found = decisions(acc, repo)
        d_old, d_new = record(found, old), record(found, "stored in SQLite")
        check(d_old["status"] == "superseded" and d_old["superseded_by"] == d_new["id"] and d_old["superseded_origin"] == "machine-written"
              and d_new["replaces"] == [d_old["id"]], f"the machine supersession: {d_old['status']} by {d_old['superseded_by']}, new replaces {d_new['replaces']}")
        keep, drop, swap = (record(found, t) for t in ("retry three times", "stop after one minute", "never retried"))
        check(all(r["origin"] == "machine-written" for r in found), "a record is reviewed before any review")
        # accept: a reviewed file in the repository
        out = acc.ctx(repo, "decisions", "accept", keep["id"]).stdout
        file = repo / ".wscontext" / "decisions" / f"{keep['id']}.md"
        check(file.is_file() and "Payments retry three times" in file.read_text() and "the gateway is flaky" in file.read_text(),
              f"accept wrote no reviewed file: {out[:200]}")
        found = decisions(acc, repo)
        check(record(found, "retry three times")["origin"] == "reviewed", "the accepted record is not reviewed")
        check({r["id"] for r in decisions(acc, repo, "--origin", "reviewed")} == {keep["id"]}, "--origin reviewed lists more than the accepted record")
        check(keep["id"] not in {r["id"] for r in decisions(acc, repo, "--unreviewed")}, "--unreviewed lists the accepted record")
        # reject: the record is hidden everywhere, and a reviewed one cannot be rejected
        acc.ctx(repo, "decisions", "reject", drop["id"])
        check(drop["id"] not in {r["id"] for r in decisions(acc, repo)}, "a rejected record is still listed")
        check(drop["id"] not in {r["id"] for r in acc.ctx_json(repo, "--full", "find", "--kind", "decision", "payment", "retries", "minute")["results"]},
              "a rejected record is in ctx find")
        refused = acc.ctx(repo, "decisions", "reject", keep["id"], code=1)
        check("delete its file" in refused.stdout + refused.stderr and file.is_file(), "rejecting a reviewed record did not refuse")
        # supersede by hand, then restore; undo the machine's replacement too
        acc.ctx(repo, "decisions", "supersede", swap["id"], "--by", d_new["id"])
        moved = record(decisions(acc, repo), "never retried")
        check(moved["status"] == "superseded" and moved["superseded_by"] == d_new["id"] and moved["superseded_origin"] == "reviewed",
              f"after a hand supersession: {moved['status']}, {moved['superseded_by']}, {moved['superseded_origin']}")
        acc.ctx(repo, "decisions", "restore", swap["id"])
        acc.ctx(repo, "decisions", "restore", d_old["id"])
        found = decisions(acc, repo)
        check(record(found, "never retried")["status"] == "active" and record(found, old)["status"] == "active",
              "restore did not make the records active again")
        # distilling the source again does not bring back the rejected record
        distill_now(acc, repo, c)
        check(drop["text"] in fake.calls()[-1]["rejected"], f"the rejected text was not sent to the distiller: {fake.calls()[-1]['rejected']}")
        check(not [r for r in decisions(acc, repo) if drop["text"] in r["text"]], "a rejected decision was made again from the same source")
    return "accept wrote .wscontext/decisions/<id>.md and marked the record reviewed; reject hid one and refused a reviewed one, and it was not made again; a hand supersession and a restore, and an undone machine replacement"


def superseded_never_first(acc: Acc) -> str:
    with fake_claude(acc):
        repo = new_repo(acc, "never-first")
        a, b = new_sid("nf"), new_sid("nf")
        # the older record has the most matches for the query, so by words alone it would come first
        old = "Ledger storage keeps ledger storage rows as JSON lines, one ledger storage file"
        run_session(acc, repo, a, f"Ledger storage decision. {tag(old)}")
        run_session(acc, repo, b, "Ledger storage decision changed. " + tag("The ledger moves to SQLite for storage", replaces="JSON lines"))
        distill_now(acc, repo, a, b)
        found = decisions(acc, repo)
        older, newer = record(found, "JSON lines"), record(found, "moves to SQLite")
        check(older["status"] == "superseded" and older["superseded_by"] == newer["id"], "the machine did not supersede the older record")
        listed = acc.ctx_json(repo, "--full", "find", "--kind", "decision", "ledger", "storage")["results"]
        ids = [r["id"] for r in listed]
        check(older["id"] in ids and newer["id"] in ids, f"find --kind decision lists {ids}")
        check(ids.index(newer["id"]) < ids.index(older["id"]), f"the superseded record is listed above its replacement: {ids}")
        check(next(r for r in listed if r["id"] == older["id"])["status"] == "superseded", "the older record is not marked superseded in the JSON")
        text = acc.ctx(repo, "find", "--kind", "decision", "ledger", "storage").stdout
        check(f"superseded by {newer['id']}" in text, f"the text does not label the older record: {text[:600]}")
    return "find --kind decision lists the newer record first and the older one labelled 'superseded by <newer>', though the older matches the words better"


def decision_block(acc: Acc) -> str:
    with fake_claude(acc):
        repo = new_repo(acc, "block")
        s0, s1, s2, fill = new_sid("db"), new_sid("db"), new_sid("db"), new_sid("db")
        run_session(acc, repo, s0, "Payment retries. " + tag("Payment gateway has no backoff: retries happen once per second"))
        run_session(acc, repo, s1, "Payment gateway retries backoff. " + tag("Payment gateway retries use exponential backoff", replaces="once per second"))
        run_session(acc, repo, s2, "Payment gateway limits. " + tag("Payment gateway backoff is capped at five attempts")
                    + tag("Payment gateway backoff starts at ten seconds"))
        # the floor for a decision to show in the block is statistical: it needs a corpus of records, and fillers make one
        run_session(acc, repo, fill, "Module settings. " + "".join(tag(f"The {n} setting of module {n * 7} is fixed for every release build") for n in range(45)))
        distill_now(acc, repo, s0, s1, s2, fill)
        found = decisions(acc, repo)
        active = {r["id"] for r in found if r["status"] == "active"}
        check(len(found) == 49 and len(active) == 48, f"{len(active)} active of {len(found)} records")
        doc = find_doc(acc, repo, "gateway backoff")
        blocks = [r for r in doc["results"] if r.get("block")]
        main = [r for r in doc["results"] if not r.get("block")]
        check(len(blocks) == 2 and [r["id"] for r in blocks] == doc["decisions"], f"the decision block holds {len(blocks)}: {doc['decisions']}")
        check(all(r["type"] == "decision" and r["status"] == "active" for r in blocks), "the block holds a record that is not active")
        check(doc["results"][:2] == blocks, "the block is not above the list")
        check(main and all(r["type"] != "decision" for r in main), f"the main list holds a decision row: {[r['type'] for r in main]}")
        check("session" in {r["type"] for r in main}, f"the main list holds no session: {[r['type'] for r in main]}")
        only = acc.ctx_json(repo, "--full", "find", "--kind", "decision", "gateway", "backoff")
        check(len(only["results"]) >= 4 and only["decisions"] == [] and all(r["type"] == "decision" for r in only["results"]),
              f"--kind decision: {[(r['type'], r['status']) for r in only['results']]}")
        check(any(r["status"] == "superseded" for r in only["results"]) and sum(r["status"] == "active" for r in only["results"]) >= 3,
              "--kind decision does not list the active records and the superseded one")
        for flags in (("--kind", "session"), ("--branch", "main"), ("--file", "none.py")):
            other = find_doc(acc, repo, "gateway backoff", *flags)
            check(other["decisions"] == [] and not [r for r in other["results"] if r["type"] == "decision"], f"a decision block with {flags}")
    return f"3 active records match the query and 1 superseded one does: find showed 2 active ones in a block above {len(main)} list entries with no decision row; --kind decision listed {len(only['results'])} with the superseded one labelled; no block with --kind session, --branch or --file"


def why_lists_decisions(acc: Acc) -> str:
    with fake_claude(acc):
        repo = new_repo(acc, "why")
        a, b = new_sid("wy"), new_sid("wy")
        old = "Ledger totals are summed in a loop"
        run_session(acc, repo, a, f"Ledger totals loop. {tag(old, files=('pkg/ledger.py',))}", files={"pkg/ledger.py": "def total(rows):\n    return sum(rows)\n"})
        run_session(acc, repo, b, "Ledger totals loop changed. " + tag("Ledger totals come from a running sum", files=("pkg/ledger.py",), replaces="summed in a loop"),
                    files={"pkg/ledger.py": "def total(rows):\n    return sum(rows)\n\n\ndef count(rows):\n    return len(rows)\n"})
        distill_now(acc, repo, a, b)
        found = decisions(acc, repo)
        newer = record(found, "running sum")
        check(record(found, old)["status"] == "superseded", "the older record is not superseded")
        doc = acc.ctx_json(repo, "--full", "why", "pkg/ledger.py:1")
        types = [r["type"] for r in doc["results"]]
        block = next((r for r in doc["results"] if r["type"] == "decisions"), None)
        check(block is not None, f"ctx why shows no decisions block: {types}")
        check([d["id"] for d in block["decisions"]] == [newer["id"]], f"the records listed for the file: {[d['id'] for d in block['decisions']]}")
        check(types.index("decisions") == len(types) - 1 and "commit" in types, f"the block is not after the sessions behind the line: {types}")
        check(f"ctx show {newer['id']}" in block["links"], f"the block does not link the record: {block['links']}")
        text = acc.ctx(repo, "why", "pkg/ledger.py:1").stdout
        check("decisions recorded for this file" in text and newer["id"] in text and record(found, old)["id"] not in text, f"ctx why text: {text[:800]}")
        other = acc.ctx_json(repo, "--full", "why", "README.md:1")["results"]
        check(not [r for r in other if r["type"] == "decisions"], "a file no record lists got a decisions block")
    return "ctx why pkg/ledger.py:1 listed the one active record of the file after the commits behind it, not the superseded one; a file without records had no block"


def freshness(acc: Acc) -> str:
    with fake_claude(acc):
        repo = new_repo(acc, "fresh")
        sid = new_sid("fr")
        run_session(acc, repo, sid, "Settings files. " + tag("The gone settings live in gone.py", files=("gone.py",))
                    + tag("The changed settings live in changed.py", files=("changed.py",))
                    + tag("The stable settings live in stable.py", files=("stable.py",)),
                    files={"gone.py": "gone = 1\n", "changed.py": "changed = 1\n", "stable.py": "stable = 1\n"})
        distill_now(acc, repo, sid)
        found = decisions(acc, repo)
        gone, changed, stable = (record(found, t) for t in ("gone settings", "changed settings", "stable settings"))

        def flags(rec: dict) -> list[str]:
            return acc.ctx_json(repo, "--full", "show", rec["id"])["results"][0]["flags"]

        check([flags(r) for r in (gone, changed, stable)] == [[], [], []], "a record is flagged before its files changed")
        time.sleep(2)  # a later commit time than the record's source date, which has one-second resolution
        acc.git(repo, "rm", "-q", "gone.py")
        commit_all(acc, repo, "remove gone.py")
        write(repo, "changed.py", "changed = 2\n")
        commit_all(acc, repo, "change changed.py")
        # a deleted file is also a change to it after the source, so the record carries both flags
        check("code-gone" in flags(gone), f"a record whose file is deleted: {flags(gone)}")
        check(flags(changed) == ["code-changed"], f"a record whose file changed after its source: {flags(changed)}")
        check(flags(stable) == [], f"a record whose file is untouched: {flags(stable)}")
        doc = find_doc(acc, repo, "settings live", "--kind", "decision")
        check({"code-gone", "code-changed"} <= set(doc["flags"]), f"find's flags: {doc['flags']}")
        shown = {r["id"]: r["flags"] for r in doc["results"]}
        check("code-gone" in shown[gone["id"]] and shown[changed["id"]] == ["code-changed"] and shown[stable["id"]] == [], f"find's per-record flags: {shown}")
        text = acc.ctx(repo, "show", gone["id"]).stdout
        check("flags: " in text and "code-gone" in text, f"ctx show does not print the flag: {text[:500]}")
    return f"a deleted file gave {flags(gone)}, a file changed after the source ['code-changed'], an untouched one no flag; ctx show and ctx find agree"


def spend_notice(acc: Acc) -> str:
    with fake_claude(acc, cost=5.0):
        repo = new_repo(acc, "spend", distill=True)
        run_session(acc, repo, new_sid("sp"), f"Expensive distillation. {tag('An expensive decision')}")
        wait_distilled(acc, repo, 1)
        wait_for(lambda: "distill-spend" in notices_pending(acc, repo), "the spending notice")
        sid = new_sid("sp2")
        out = say(start(acc, repo, sid))
        message = out.get("systemMessage", "")
        check("distillation spent $5.00" in message and f"${DAILY_NOTICE_USD:.2f} set in `[distill] daily_notice_usd`" in message and "`ctx stats`" in message,
              f"the SessionStart's systemMessage: {message!r}")
        context = out["hookSpecificOutput"]["additionalContext"]
        check("repeating this notice" in context and "ctx sync" not in context, f"the agent's line for the notice: {context!r}")
        finish(acc, repo, sid)
        again = say(start(acc, repo, new_sid("sp3")))
        check("systemMessage" not in again, f"the notice came a second time: {again.get('systemMessage')!r}")
        days = acc.ctx_json(repo, "stats", "decisions")["results"][1]["per_day"]
        check(len(days) == 1 and days[0]["unusual"] and days[0]["usd"] == 5.0, f"ctx stats decisions per day: {days}")
        text = acc.ctx(repo, "stats", "decisions").stdout
        check(f"above ${DAILY_NOTICE_USD:.2f}" in text, f"ctx stats decisions does not mark the day: {text[-400:]}")
    return f"a $5.00 run past the ${DAILY_NOTICE_USD:.2f} limit gave one systemMessage at the next SessionStart (none after it) with the agent asked to repeat it, and the day marked above the limit in ctx stats"


def history_paths(acc: Acc, where: Path) -> list[str]:
    return acc.git(where, "ls-tree", "-r", "--name-only", HISTORY_REF, ok=False).splitlines()


def sync_records(acc: Acc) -> str:
    from stage2 import shared_repo
    bare, a = shared_repo(acc, "sync-a")
    set_config(a, "search", "semantic", "false")
    set_config(a, "distill", "enabled", "true")
    sid_a, sid_b = new_sid("sya"), new_sid("syb")
    with fake_claude(acc) as fake_a:
        run_session(acc, a, sid_a, f"Shared decision. {tag('The shared decision is made in clone A', why='A distilled it')}", files={"a.txt": "a\n"})
        wait_distilled(acc, a, 1)
        prefix = f"records/decisions/{sid_a}/"
        wait_for(lambda: any(p.startswith(prefix) for p in history_paths(acc, a)), "the run on A's local history ref")
        check(len(fake_a.calls()) == 1, f"{len(fake_a.calls())} distiller calls in A")
        made = decisions(acc, a)
        check(len(made) == 1, f"A holds {len(made)} records")
        acc.git(a, "push", "-q", "origin", "main")
        wait_for(lambda: any(p.startswith(prefix) for p in history_paths(acc, bare)), "the run on the remote's history ref")
    b = acc.tmp / "sync-b"
    acc.git(acc.tmp, "clone", "-q", str(bare), str(b))
    acc.identify(b)
    init_repo(acc, b)
    set_config(b, "search", "semantic", "false")
    acc.ctx(b, "sync")
    seen = wait_for(lambda: (r := decisions(acc, b)) and r, "clone B to hold the record", 30)
    check([r["id"] for r in seen] == [made[0]["id"]] and seen[0]["text"] == made[0]["text"] and seen[0]["source"] == sid_a,
          f"B's records: {[(r['id'], r['text']) for r in seen]}, A's: {made[0]['id']}")
    check(seen[0]["origin"] == "machine-written", f"B's record origin: {seen[0]['origin']}")
    set_config(b, "distill", "enabled", "true")
    with fake_claude(acc) as fake_b:
        run_session(acc, b, sid_b, f"Own decision. {tag('The own decision is made in clone B')}")
        wait_for(lambda: any(e.get("event") == "worker:distill" for e in hook_log(acc, b)), "B's distill worker to finish")
        wait_distilled(acc, b, 1)
        calls = fake_b.calls()
        check(len(calls) == 1 and calls[0]["decisions"] == ["The own decision is made in clone B"],
              f"B's distiller calls: {[c['decisions'] for c in calls]}; it must distill only its own session")
    texts = {r["text"] for r in decisions(acc, b)}
    check(texts == {made[0]["text"], "The own decision is made in clone B"}, f"B's records: {texts}")
    return "A distilled its session and pushed; B fetched the same record (same ID, text, source, machine-written) and distilled only its own session: 1 call, not 2"


def retrieval_off(acc: Acc) -> str:
    meaning = model_present()
    with fake_claude(acc):
        repo = new_repo(acc, "off-retrieval", semantic=meaning)
        sid = new_sid("ro")
        run_session(acc, repo, sid, "Retrieval switch. " + tag("The switch hides every record", files=("sw.py",)), files={"sw.py": "sw = 1\n"})
        distill_now(acc, repo, sid)
        db = acc.store(repo) / "index" / "history.db"

        def counts() -> tuple[int, int, int]:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                rows = conn.execute("SELECT count(*) FROM decisions_fts").fetchone()[0]
                vectors = conn.execute("SELECT count(*) FROM vectors").fetchone()[0]
                embedder = conn.execute("SELECT count(*) FROM meta WHERE key='embedder'").fetchone()[0]
                return rows, vectors, embedder
            finally:
                conn.close()

        acc.ctx(repo, "rebuild", "--index")
        rows, vectors, _ = counts()
        found = acc.ctx_json(repo, "--full", "find", "--kind", "decision", "switch", "hides", "record")["results"]
        check(rows == 1 and len(found) == 1 and (vectors > 0 or not meaning), f"retrieval on: {rows} decision rows, {vectors} vectors, {len(found)} found")
        check([d["id"] for d in next(r for r in acc.ctx_json(repo, "--full", "why", "sw.py:1")["results"] if r["type"] == "decisions")["decisions"]] == [found[0]["id"]],
              "ctx why does not show the record with retrieval on")
        set_config(repo, "retrieval", "enabled", "false")
        off = acc.ctx_json(repo, "find", "switch", "hides", "record")
        check(off.get("enabled") is False and "results" not in off, f"ctx find with retrieval off: {off}")
        check(acc.ctx_json(repo, "decisions").get("enabled") is False, "ctx decisions lists records with retrieval off")
        check(not [r for r in acc.ctx_json(repo, "--full", "why", "sw.py:1")["results"] if r["type"] == "decisions"], "ctx why shows records with retrieval off")
        acc.ctx(repo, "rebuild", "--index")
        rows, vectors, embedder = counts()
        check(rows == 0 and vectors == 0 and embedder == 0, f"after a rebuild with retrieval off: {rows} decision rows, {vectors} vectors, embedder meta {embedder}")
        set_config(repo, "retrieval", "enabled", "true")
        acc.ctx(repo, "rebuild", "--index")
        rows, vectors, _ = counts()
        check(rows == 1 and (vectors > 0 or not meaning), f"retrieval back on: {rows} decision rows, {vectors} vectors")
    return (f"with retrieval off find, decisions and why showed no record and a rebuild left no decision row and no vector; back on: the record returned"
            + ("" if meaning else " (no local model: vectors not checked)"))


def meaning_offline(acc: Acc) -> str:
    if not model_present():
        raise Skip("the embedding model is not in ~/.cache/huggingface/hub (or no runtime on this machine); nothing was downloaded")
    with fake_claude(acc, forbid=True):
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


def distill_real(acc: Acc) -> str:
    source = CORPUS / "raw" / "sessions" / f"2026-11-06-{PAID_SESSION}.jsonl"
    check(source.is_file(), f"the corpus session {PAID_SESSION} is missing")
    repo = new_repo(acc, "real", distill=True)
    set_config(repo, "distill", "max_item_usd", str(min(PAID_DISTILL_USD, acc.budget)))
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"

    def distiller_transcripts() -> set[Path]:
        return {p for p in home.glob("*wscontext-distill*/*.jsonl")} if home.is_dir() else set()

    before = distiller_transcripts()
    run_session(acc, repo, PAID_SESSION, "", source=source, light=True)
    log = wait_distilled(acc, repo, 1, timeout=360)
    entry = log[-1]
    check(entry["ok"] and entry["source"] == PAID_SESSION and entry["kind"] == "session", f"the distiller's run: {entry}")
    check(entry.get("cost_usd", 0) > 0 and entry["records"] >= 1, f"the run cost {entry.get('cost_usd')} and made {entry['records']} records; the session states a decision")
    check(distiller_transcripts() == before, f"the distiller left a Claude Code transcript: {sorted(distiller_transcripts() - before)}")
    runs = list((acc.store(repo) / "records" / "decisions" / PAID_SESSION).glob("*.json"))
    check(len(runs) == 1, f"{len(runs)} run files")
    found = decisions(acc, repo)
    check(found and all(r["source"] == PAID_SESSION and r["origin"] == "machine-written" for r in found), f"the records: {found}")
    first = found[0]
    check(isinstance(first["exchange"], int), f"the record names no exchange: {first['exchange']!r}")
    shown = acc.ctx_json(repo, "--full", "show", first["id"])["results"][0]
    check(f"ctx show {PAID_SESSION}" in shown["links"], f"the record's links: {shown['links']}")
    opened = acc.ctx_json(repo, "--full", "show", PAID_SESSION)["results"]
    check(any(r.get("turn") == first["exchange"] for r in opened), f"ctx show {PAID_SESSION[:8]} has no exchange {first['exchange']}: {sorted({r.get('turn') for r in opened}, key=str)}")
    return f"the real distiller made {entry['records']} record(s) from corpus session {PAID_SESSION[:8]} for ${entry['cost_usd']:.4f}; no transcript of its own; the record links the session and its exchange {first['exchange']} opens"


def plugin_data_current() -> str | None:
    """Why the plugin environment Claude Code's hooks use is older than this code, or None. The
    launcher rebuilds it only when uv.lock or plugin.json change."""
    site = DEFAULT_DATA / "venv" / "lib"
    installed = next(iter(site.glob("python*/site-packages/wscontext")), None)
    if installed is None:
        return f"{DEFAULT_DATA}/venv has no wscontext"
    differs = [p.relative_to(ROOT / "src" / "wscontext").as_posix() for p in (ROOT / "src" / "wscontext").rglob("*.py")
               if not (installed / p.relative_to(ROOT / "src" / "wscontext")).is_file()
               or (installed / p.relative_to(ROOT / "src" / "wscontext")).read_bytes() != p.read_bytes()]
    return f"{len(differs)} source files differ from the installed copy (first: {differs[0]})" if differs else None


REFRESH = ("UV_PROJECT_ENVIRONMENT=~/.claude/plugins/data/wscontext-wscontext/venv uv sync --frozen --no-dev --no-editable "
           "--reinstall-package wscontext --python 3.13 --project <plugin root>")


def brief_record(acc: Acc) -> tuple[Path, dict, str]:
    """A repository with one record made by the stand-in distiller, its index built, and a prompt that
    matches the record. Checks, free of charge, that the hook's own output for that prompt names it."""
    with fake_claude(acc):
        repo = new_repo(acc, "brief-decision")
        sid = new_sid("pb")
        run_session(acc, repo, sid, "Payment gateway retries. "
                    + tag("Payment gateway retries use exponential backoff capped at five attempts", why="a flat retry hammered the gateway"))
        run_session(acc, repo, new_sid("pb"), "Module settings. " + "".join(tag(f"The {n} setting of module {n * 7} is fixed for every release build") for n in range(30)))
        distill_now(acc, repo, sid, *[p.stem for p in sorted((acc.store(repo) / "records" / "sessions").glob("*.json")) if p.stem != sid])
    rec = record(decisions(acc, repo), "exponential backoff")
    acc.ctx(repo, "rebuild", "--index")
    prompt = "How should the payment gateway retries and backoff work in this project? Answer in one sentence, then give the ID of the recorded decision your context shows."
    out = say(hook(acc, repo, "UserPromptSubmit", new_sid("pb"), prompt=prompt))
    free = out.get("hookSpecificOutput", {}).get("additionalContext", "")
    check(rec["id"] in free and "exponential backoff" in free, f"the hook's prompt brief does not name the record: {free[:500]!r}")
    return repo, rec, prompt


def prompt_brief_decision(acc: Acc) -> str:
    stale = plugin_data_current()
    check(stale is None, f"the plugin environment the hooks of `claude -p` use is older than the code ({stale}); refresh it first with: {REFRESH}")
    repo, rec, prompt = brief_record(acc)  # fails here, before any spend, when the hook does not name the record
    done = acc.claude(repo, prompt, tools="Read")
    check(not done.is_error, f"claude reported an error: {done.text[:300]}")
    acc.wait_ended(repo, done.session_id)
    raw = next((acc.store(repo) / "raw" / "sessions").glob(f"*-{done.session_id}.jsonl"), None)
    named = rec["id"] in done.text or (raw is not None and rec["id"] in raw.read_text())
    check(named, f"neither the reply nor the session's stored copy names {rec['id']}: {done.text[:300]!r}")
    return f"the first prompt's brief named {rec['id']} (the hook's output was checked first, free); the headless session's {'reply' if rec['id'] in done.text else 'stored copy'} shows it"


@dataclass
class Scenario:
    name: str
    run: Callable[[Acc], str]
    claude: bool
    what: str


SCENARIOS = [
    Scenario("off_by_default", off_by_default, False, "a fresh init says distillation is off with counts and the setting; a session end starts no distiller (§5)"),
    Scenario("preview_spends_nothing", preview_spends_nothing, False, "ctx distill with a claude that fails if run: numbered items, estimate, no store change (§5)"),
    Scenario("automatic_window", automatic_window, False, "35 sessions, distillation on: the newest 30 and all sections distilled; stats shows 5 outside (§5, §10)"),
    Scenario("review_cycle", review_cycle, False, "accept writes a file; reject hides a record; supersede then restore (§6)"),
    Scenario("superseded_never_first", superseded_never_first, False, "find --kind decision lists the newer record first and the older labelled (§7)"),
    Scenario("decision_block", decision_block, False, "find shows at most 2 active decisions in their own block; the main list holds none (§7)"),
    Scenario("unrelated_meaning_noise", unrelated_meaning_noise, False, "at vector_weight 2.0, at most 1 of 10 unrelated queries on a copy of this repository's index gets a meaning-only hit in the top 3 (§8)"),
    Scenario("why_lists_decisions", why_lists_decisions, False, "ctx why file:line shows the active record on that file (§7)"),
    Scenario("freshness", freshness, False, "a deleted file gives code-gone; a change after the source gives code-changed (§4)"),
    Scenario("spend_notice", spend_notice, False, "a high cost: the next SessionStart has a systemMessage about spending (§5)"),
    Scenario("sync_records", sync_records, False, "clone A distills and pushes; clone B fetches the same records and does not distill that session again (§11)"),
    Scenario("retrieval_off", retrieval_off, False, "[retrieval] enabled = false: no decision in find, no meaning search (§11)"),
    Scenario("meaning_offline", meaning_offline, False, "with the network refused, ctx find uses the local model; nothing is downloaded (§8)"),
    Scenario("distill_real", distill_real, True, "PAID: the real claude distills one corpus session through the hook entrypoint; no transcript of its own; the source link opens the exchange (§5)"),
    Scenario("prompt_brief_decision", prompt_brief_decision, True, "PAID: claude -p with a first prompt that matches a record: the brief names it (§7)"),
]

MANUAL = [
    "Turn distillation on in this repository's local checkout (not committed), let it work through its backlog, then read `ctx decisions`: do the records state real decisions, and is any supersession wrong (§4, §6)?",
    "In VS Code, a spending notice shows at session start, or the agent repeats it (§5).",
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
        print("\nmanual checklist:", *MANUAL, sep="\n  - ")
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
    manual = list(MANUAL)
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
        print("\nmanual checklist (not driven by this script):", *manual, sep="\n  - ")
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
