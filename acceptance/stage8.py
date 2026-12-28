"""Stage-8 acceptance run: docs/hist/wscontext-phase-8.md §5, §6, §9 and §11 against the code of this working tree.

    .venv/bin/python acceptance/stage8.py [--only NAME ...] [--no-claude] [--list] [--keep]

Not part of the offline suite (pytest never collects `acceptance/`). Each scenario is isolated as in
`stage5.py`: its own temporary folder, HOME, CLAUDE_CONFIG_DIR, Git config and plugin data folder,
and its own copy of the working tree. `share_both_ways` has two of each, one for each clone. No
scenario spends API usage: the history hint is not built, so the stage has no paid scenario.
`--no-claude` is accepted as in the other scripts.

The sessions are hand-written transcripts, sent through the plugin's hooks and Git hooks.

The 0.9.0 code is `git archive` of the tag `v0.9.0`. Which code a scenario runs is told apart by its
files, not by its version number: this tree may still hold 0.9.0.

`update_keeps_data` does not make real vectors of search by meaning, which needs the model. It puts
rows of the form 0.11.0 used into the `vectors` table of the 0.9.0 index, one for each indexed
exchange, and checks that the update, which removes search by meaning, drops them.
"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from import_past import iso
from stage1 import Fail, check, init_repo, wait_for
from stage2 import push_session, shared_repo
from stage3 import write
from stage4 import CLAUDE_VERSION, new_repo
from stage4_sync import new_sid, wait_remote
from stage5 import (README, ROOT, Box, Scenario, copy_tree, export_commit, first_answer_steps, make_box,
                    own_processes, plugin_version, real_config_dirs, run_one, select, settle, uv_dirs)
from stage6 import history_files, output, peer_of, quiet, session_of, shown, store_counts, use
from stage7 import commit, set_up

OLD_TAG = "v0.9.0"
NEW_MODULE = "src/wscontext/index/reasons.py"  # what this code has and the old code lacks
NO_REASON = "no reason found in the user's words"


# --- helpers -----------------------------------------------------------------------------------

def old_code(acc: Box) -> Path:
    found = acc.git(ROOT, "rev-parse", "-q", "--verify", f"refs/tags/{OLD_TAG}^{{commit}}", ok=False)
    check(found, f"this clone has no tag {OLD_TAG}")
    root = export_commit(found, acc.tmp / "old")
    check(plugin_version(root) == OLD_TAG[1:], f"{OLD_TAG} holds version {plugin_version(root)}")
    check(not (root / NEW_MODULE).exists() and (ROOT / NEW_MODULE).is_file(),
          f"{NEW_MODULE} does not tell {OLD_TAG} and this tree apart")
    return root


class Chat:
    """The transcript of one hand-written session, and the hooks Claude Code runs for it. Every line
    is dated `ago` seconds before it is written."""

    def __init__(self, acc: Box, repo: Path, sid: str):
        self.acc, self.repo, self.sid, self.lines = acc, repo, sid, 0
        self.path = acc.tmp / "transcripts" / f"{sid}.jsonl"
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text("")

    def _add(self, kind: str, message: dict, ago: int, **more) -> None:
        self.lines += 1
        line = {"type": kind, "uuid": f"u{self.lines}", "sessionId": self.sid, "cwd": str(self.repo),
                "gitBranch": "main", "version": CLAUDE_VERSION,
                "timestamp": iso(datetime.now(timezone.utc) - timedelta(seconds=ago)), "message": message, **more}
        with self.path.open("a") as out:
            out.write(json.dumps(line) + "\n")

    def _reply(self, block: dict, ago: int) -> None:
        self._add("assistant", {"id": f"m-{self.sid}-{self.lines}", "role": "assistant", "content": [block],
                                "usage": {"input_tokens": 10, "output_tokens": 5}}, ago)

    def said(self, text: str, ago: int = 120, origin: str = "human") -> None:
        """A prompt, or with another `origin` a message Claude Code wrote itself, and a reply."""
        self._add("user", {"role": "user", "content": text}, ago, origin={"kind": origin})
        self._reply({"type": "text", "text": "Done."}, ago)

    def answered(self, question: str, answer: str, other: str, ago: int = 100) -> None:
        """An AskUserQuestion call and the user's pick of `answer`."""
        call = f"q{self.lines}"
        self._reply({"type": "tool_use", "id": call, "name": "AskUserQuestion", "input": {"questions": [
            {"question": question, "header": "Choice", "multiSelect": False,
             "options": [{"label": label, "description": label} for label in (answer, other)]}]}}, ago)
        self._add("user", {"role": "user", "content": [{
            "type": "tool_result", "tool_use_id": call, "content":
            f'Your questions have been answered: "{question}"="{answer}". You can now continue with these '
            "answers in mind."}]}, ago)

    def hook(self, event: str, **extra) -> None:
        """Run the command line that the plugin's `hooks.json` has for `event`, as Claude Code does."""
        hooks = json.loads((self.acc.plugin.root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        command = hooks[event][0]["hooks"][0]["command"]
        payload = {"session_id": self.sid, "cwd": str(self.repo), "transcript_path": str(self.path),
                   "hook_event_name": event, **extra}
        done = self.acc.run(["sh", "-c", command], self.repo, stdin=json.dumps(payload),
                            env={"CLAUDE_PLUGIN_ROOT": self.acc.plugin.root.as_posix(),
                                 "CLAUDE_PLUGIN_DATA": self.acc.plugin.data.as_posix()})
        check(done.returncode == 0, f"the {event} hook exited {done.returncode}: {output(done)[:400]}")

    def commit(self, prompt: str, message: str, files: dict[str, str]) -> str:
        """One turn that writes `files` and commits them, only them; the session stays open."""
        self.hook("SessionStart", source="startup")
        self.hook("UserPromptSubmit", prompt=prompt)
        for rel, text in files.items():
            write(self.repo, rel, text)
        self.hook("PostToolUse", tool_name="Write", tool_input={"file_path": str(self.repo / next(iter(files)))},
                  tool_response={"success": True})
        self.acc.git(self.repo, "add", *files)
        self.acc.git(self.repo, "commit", "-q", "-m", message, env={"CLAUDE_CODE_SESSION_ID": self.sid})
        sha = self.acc.git(self.repo, "rev-parse", "HEAD")
        check(self.acc.trailers(self.repo) == [self.sid], f"commit trailers {self.acc.trailers(self.repo)}")
        self.hook("Stop")
        self.acc.checkpoint(self.repo, sha)
        self.captured()
        return sha

    def captured(self) -> None:
        """Wait until the store's copy of the transcript has every line, and no worker runs."""
        raw = self.acc.store(self.repo) / "raw" / "sessions"
        wait_for(lambda: any(len(p.read_text(errors="replace").splitlines()) >= self.lines
                             for p in raw.glob(f"*-{self.sid}.jsonl")), f"the transcript of {self.sid} in the store")
        settle(self.acc, self.repo)

    def end(self) -> None:
        self.hook("SessionEnd", reason="other")
        self.acc.wait_ended(self.repo, self.sid)


def session(acc: Box, repo: Path, sid: str, prompt: str, rel: str, message: str) -> str:
    """A whole session with one prompt that commits `rel`."""
    chat = Chat(acc, repo, sid)
    chat.said(prompt)
    sha = chat.commit(prompt, message, {rel: f"VALUE = '{sid}'\n"})
    chat.end()
    return sha


def why(acc: Box, repo: Path, target: str) -> tuple[str, dict]:
    """The first commit of `ctx why`, as its text lines below the title and as its JSON result."""
    text = acc.ctx(repo, "why", target).stdout
    block = acc.ctx_json(repo, "why", target)["results"][0]
    return first_body(text), block


def first_body(text: str) -> str:
    """A `ctx why` answer from the first body line of its first commit on: what that commit starts with."""
    lines = text.splitlines()
    head = next((i for i, line in enumerate(lines) if line.startswith("[commit ")), None)
    check(head is not None, f"ctx why shows no commit: {text[:600]}")
    return "\n".join(line.strip() for line in lines[head + 1:])


def quoted(block: dict) -> list[tuple[str | None, str]]:
    return [(q["question"], q["text"]) for q in block.get("reason") or []]


def quick_start(text: str) -> tuple[str, str]:
    """The prompt of the README's first answer, and what its `ctx why` asks about."""
    steps = first_answer_steps(text)
    prompts = ["\n".join(s.lines) for s in steps if s.kind == "prompt"]
    targets = [line.removeprefix("ctx why ") for s in steps if s.kind == "ctx" for line in s.lines
               if line.startswith("ctx why ")]
    check(len(prompts) == 1 and len(targets) == 1, f"README: prompts {prompts}, `ctx why` targets {targets}")
    return prompts[0], targets[0]


def index_rows(acc: Box, repo: Path, sql: str) -> list[tuple]:
    path = acc.store(repo) / "index" / "history.db"
    check(path.is_file(), f"no search index at {path}")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute(sql).fetchall()


def add_vectors(acc: Box, repo: Path) -> None:
    """One vector row for each indexed exchange and the `embedder` row, in the form search by
    meaning wrote them up to 0.11.0."""
    with closing(sqlite3.connect(acc.store(repo) / "index" / "history.db")) as conn, conn:
        rows = conn.execute("SELECT rowid, kind, ref, prompt FROM docs_fts WHERE kind = 'session'").fetchall()
        conn.executemany("INSERT INTO vectors VALUES(?, 0, ?, ?, ?, ?)",
                         [(docid, kind, ref, hashlib.sha256(prompt.encode()).hexdigest(),
                           struct.pack("<4f", docid, 0.5, 0.25, 0.125)) for docid, kind, ref, prompt in rows])
        conn.execute("INSERT OR REPLACE INTO meta VALUES('embedder', '{\"model\": \"BAAI/bge-small-en-v1.5\"}')")


def left_of_meaning(acc: Box, repo: Path) -> list[tuple]:
    """What the search index still holds of search by meaning."""
    return index_rows(acc, repo, "SELECT name FROM sqlite_master WHERE name = 'vectors' "
                                 "UNION ALL SELECT key FROM meta WHERE key = 'embedder'")


def history_tree(acc: Box, repo: Path) -> set[str]:
    """Every file of the history ref with the ID of its content."""
    return set(acc.git(repo, "ls-tree", "-r", "refs/wscontext/history").splitlines())


# --- scenarios ---------------------------------------------------------------------------------

def why_reason(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "reason")
    typed = "Keep the invoice rounding half to even, the accountants reconcile the totals that way."
    question = "Which rounding should invoice totals use for a currency without cents?"
    # it shares more words with the commit than anything the user said
    automatic = ("<task-notification>Background check finished: invoice totals rounding for a currency without "
                 "cents, half to even in whole units, passed for every invoice.</task-notification>")
    chat = Chat(acc, repo, new_sid("wr"))
    chat.said(typed, ago=130)
    chat.answered(question, "Whole units", "Two decimals", ago=110)
    chat.said(automatic, ago=90, origin="task-notification")
    chat.commit(typed, "Keep invoice totals rounding half to even\n\nThe accountants reconcile them; a currency "
                "without cents has none.", {"billing/rounding.py": "MODE = 'half-even'\n"})
    chat.end()

    start, block = why(acc, repo, "billing/rounding.py:1")
    first = start.split("\n")[0]
    check(first.startswith("reason (") and typed in first,
          f"the commit does not start with the user's typed words: {start[:600]}")
    check(quoted(block) == [(None, typed), (question, "Whole units")], f"reason in JSON: {block['reason']}")
    check(all(q["session_id"] == chat.sid and q["date"] for q in block["reason"]), f"reason: {block['reason']}")
    check(f'Claude asked "{question}", the user answered "Whole units"' in start,
          f"the answer does not show its question: {start[:600]}")
    prompts = [p["text"] for s in block["sessions"] for p in s["prompts"]]
    check(prompts == [typed], f"the prompts are not the user's one: {prompts}")
    check("Background check finished" not in start + json.dumps(block), f"the automatic message is shown: {start[:800]}")

    # a session where the user said nothing about its commit
    other = "What time does the museum in the old harbour open on a public holiday?"
    chat = Chat(acc, repo, new_sid("wn"))
    chat.said(other, ago=130)
    chat.said("commit it", ago=100)
    chat.said("<task-notification>The monthly ledger report export finished.</task-notification>", ago=90,
              origin="task-notification")
    chat.commit("commit it", "Add the monthly ledger report export", {"billing/ledger.py": "MONTHLY = True\n"})
    chat.end()
    start, block = why(acc, repo, "billing/ledger.py:1")
    check(start.split("\n")[0] == NO_REASON, f"a commit without matching words starts with: {start[:400]}")
    check(block["reason"] == [] and block["linked"], f"reason in JSON, wanted []: {block['reason']}")

    # a person's commit has no session, so nothing was looked up
    commit(acc, repo, "Add the shipping table", {"shipping.py": "RATES = {}\n"})
    start, block = why(acc, repo, "shipping.py:1")
    check(block["reason"] is None and not block["linked"] and "reason" not in start,
          f"a commit without a session: reason {block['reason']}, {start[:400]}")

    # the README's first answer, with its own prompt, in a repository just set up
    prompt, target = quick_start(README.read_text(encoding="utf-8"))
    rel = target.rpartition(":")[0]
    check(rel in prompt, f"the README asks for no {rel}: {prompt}")
    quick = new_repo(acc, "quick")
    chat = Chat(acc, quick, new_sid("wq"))
    chat.said(prompt)
    chat.commit(prompt, "Add greet() function", {rel: 'def greet():\n    return "hello"\n'})
    start, block = why(acc, quick, target)
    reason = block["reason"]
    check(start.startswith("reason (") and reason and reason[0]["question"] is None
          and reason[0]["text"].strip("… ") in prompt,
          f"ctx why {target} does not start with a reason from the README's prompt: {start[:600]} {reason}")
    chat.end()
    settle(acc, repo, quick)
    return ("the typed words first, an answer with its question, no automatic message as reason or prompt; "
            f"\"{NO_REASON}\" and [] without matching words; null without a session; the README's prompt is the "
            "reason of its first answer")


def why_rewritten(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "rewritten")
    acc.git(repo, "switch", "-q", "-c", "feature")
    typed = "Cap the payment retries at five attempts, the gateway blocks an account after six."
    chat = Chat(acc, repo, new_sid("rw"))
    chat.said(typed)
    sha = chat.commit(typed, "Cap payment retries at five attempts", {"retries.py": "ATTEMPTS = 5\n"})
    _, block = why(acc, repo, "retries.py:1")
    before = block.get("reason")
    check(quoted(block) == [(None, typed)], f"before the rewrite: {before}")

    # said after the commit: a window that ended at the date of the rewrite would take it in
    time.sleep(2)
    later = "Payment retries need attempts capped per gateway account, payment retries five attempts again."
    chat.said(later, ago=0)
    chat.hook("UserPromptSubmit", prompt=later)
    chat.hook("Stop")
    chat.captured()
    chat.end()
    time.sleep(1.5)

    def same_reason(old: str, what: str) -> str:
        new = acc.git(repo, "rev-parse", "HEAD")
        check(new != old, f"the {what} did not change the commit's SHA")
        acc.checkpoint(repo, new)
        settle(acc, repo)
        start, block = why(acc, repo, "retries.py:1")
        check(block["sha"] == new, f"after the {what} ctx why shows {block['sha']}, wanted {new}")
        check(block["reason"] == before and typed in start.split("\n")[0],
              f"after the {what} the reason differs: {before} -> {block['reason']}; {start[:400]}")
        return new

    acc.git(repo, "commit", "--amend", "-q", "-m", "Cap payment retries at five attempts, then give up")
    sha = same_reason(sha, "amend")
    acc.git(repo, "switch", "-q", "main")
    commit(acc, repo, "Unrelated notes", {"notes.txt": "one\n"})
    acc.git(repo, "switch", "-q", "feature")
    acc.git(repo, "rebase", "-q", "main")
    same_reason(sha, "rebase")
    return "the same reason after an amend and after a rebase that changed the SHA; later words stayed out"


def update_keeps_data(acc: Box) -> str:
    new_root, old_root = acc.plugin.root, old_code(acc)
    use(acc, old_root)
    bare, repo = shared_repo(acc, "kept")
    said = {"retries.py": "Cap the payment retries at five attempts, the gateway blocks an account after six.",
            "rounding.py": "Round the invoice totals half to even, the accountants reconcile them that way."}
    messages = {"retries.py": "Cap payment retries at five attempts", "rounding.py": "Round invoice totals half to even"}
    sids = {rel: new_sid("up") for rel in said}
    for rel, prompt in said.items():
        sha = session(acc, repo, sids[rel], prompt, rel, messages[rel])
    push_session(acc, repo, sids["rounding.py"])
    wait_remote(acc, bare, sids["rounding.py"], True)
    check(acc.git(repo, "rev-parse", "HEAD") == sha, "the last session's commit is not HEAD")
    quiet(acc, repo, "find", "payment", "retries")  # builds the 0.9.0 index
    settle(acc, repo)
    check(not index_rows(acc, repo, "SELECT name FROM sqlite_master WHERE name = 'reasons'"),
          f"the index made by {OLD_TAG} has a reasons table, so this would prove nothing")
    add_vectors(acc, repo)
    vectors_of = "SELECT docid, chunk, kind, ref, digest, vec FROM vectors ORDER BY ref, docid, chunk"
    vectors = index_rows(acc, repo, vectors_of)
    check({r[3] for r in vectors} >= set(sids.values()), f"no vector row for every session: {vectors}")
    before, history = store_counts(acc, repo), history_tree(acc, repo)
    check(set(sids.values()) <= before["sessions"] and len(before["links"]) >= 2 and history,
          f"the {OLD_TAG} store is not what the scenario needs: {shown(before)}")

    # the update: no `use`, which runs a command; `ctx why` is the first one and builds the environment
    acc.plugin.root = new_root
    for rel, prompt in said.items():
        block = acc.ctx_json(repo, "why", f"{rel}:1")["results"][0]
        check(quoted(block) == [(None, prompt)], f"ctx why {rel} right after the update: {block.get('reason')}")
        check({s["id"] for s in block["sessions"] if s["available"]} == {sids[rel]},
              f"ctx why {rel} lost its session")
    settle(acc, repo)
    after = store_counts(acc, repo)
    for key in before:
        check(before[key] == after[key], f"after the update the {key} differ: {before[key]} -> {after[key]}")
    check(history == history_tree(acc, repo), f"the history files differ: {history ^ history_tree(acc, repo)}")
    check(not left_of_meaning(acc, repo), f"the index still holds {left_of_meaning(acc, repo)} of search by meaning")
    return (f"store made by {OLD_TAG} code: {shown(before)} and {len(history)} history files, the same after the "
            f"update; the {len(vectors)} vector rows are gone; the first command, ctx why, gave the reasons of the "
            "old commits")


def share_both_ways(acc: Box) -> str:
    """`acc` is the teammate who stays on 0.9.0; `peer` works on 0.9.0, updates, and goes on."""
    peer = peer_of(acc)
    new_root, peer.plugin.root = peer.plugin.root, old_code(peer)
    use(acc, old_code(acc))
    bare, a = shared_repo(acc, "team")
    a1 = new_sid("sa")
    old_words = "Cap the payment retries at five attempts, the gateway blocks an account after six."
    session(acc, a, a1, old_words, "a1.py", "Cap payment retries at five attempts")
    push_session(acc, a, a1)
    wait_remote(acc, bare, a1, True)

    peer.build_env()
    b = peer.tmp / "team"
    peer.git(peer.tmp, "clone", "-q", str(bare), str(b))
    peer.identify(b)
    init_repo(peer, b)
    quiet(peer, b, "sync")
    b1 = new_sid("sb")
    session(peer, b, b1, "Round the invoice totals half to even.", "b1.py", "Round invoice totals half to even")
    settle(peer, b)

    use(peer, new_root)
    b2 = new_sid("sb")
    session(peer, b, b2, "Store the shipping rates in one table.", "b2.py", "Store shipping rates in one table")
    push_session(peer, b, b2)
    quiet(peer, b, "sync")
    wait_remote(peer, bare, b1, True)
    wait_remote(peer, bare, b2, True)

    # new -> old
    acc.git(a, "pull", "-q", "--no-rebase", "origin", "main")
    quiet(acc, a, "sync")
    for rel, sid in (("b1.py", b1), ("b2.py", b2)):
        check(session_of(acc, a, rel) == {sid}, f"{OLD_TAG} does not show the session behind {rel}")

    # old -> new, after the updated clone has written to the shared history
    a2 = new_sid("sa")
    later_words = "Send the ledger export at night, the accountants read it in the morning."
    session(acc, a, a2, later_words, "a2.py", "Send the ledger export at night")
    push_session(acc, a, a2)
    quiet(acc, a, "sync")
    wait_remote(acc, bare, a2, True)
    peer.git(b, "pull", "-q", "--no-rebase", "origin", "main")
    quiet(peer, b, "sync")
    for rel, sid in (("a1.py", a1), ("a2.py", a2), ("b1.py", b1), ("b2.py", b2)):
        check(session_of(peer, b, rel) == {sid}, f"the updated clone does not show the session behind {rel}")
    for rel, words in (("a1.py", old_words), ("a2.py", later_words)):
        block = peer.ctx_json(b, "why", f"{rel}:1")["results"][0]
        check(quoted(block) == [(None, words)],
              f"the updated clone gives no reason for {rel} of the {OLD_TAG} clone: {block.get('reason')}")
    settle(acc, a)
    settle(peer, b)
    old, new = store_counts(acc, a), store_counts(peer, b)
    for key in old:
        check(old[key] == new[key], f"the clones hold different {key}: only on {OLD_TAG} "
              f"{str(old[key] - new[key])[:300]}; only on this code {str(new[key] - old[key])[:300]}")
    check(history_files(acc, a) == history_files(peer, b),
          f"the history refs hold different files: {history_files(acc, a) ^ history_files(peer, b)}")
    check({a1, a2, b1, b2} <= new["sessions"], f"the {OLD_TAG} clone's work did not arrive: {shown(new)}")
    return (f"a clone on {OLD_TAG} and one updated to this code hold the same {len(new['sessions'])} sessions, "
            f"{len(new['links'])} links and history files; the updated one gives the reason of the other's commits")


SCENARIOS = [
    Scenario("why_reason", why_reason, False, "the user's words first, no automatic message, a line for no reason (§5, §6, §11)"),
    Scenario("why_rewritten", why_rewritten, False, "the same reason after an amend and after a rebase (§11)"),
    Scenario("update_keeps_data", update_keeps_data, False, f"a store made by {OLD_TAG} code keeps its data and gives reasons without a command (§9)"),
    Scenario("share_both_ways", share_both_ways, False, f"one clone on {OLD_TAG}, one updated: records arrive in both directions (§9)"),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", action="append", metavar="NAME", help="run only this scenario (repeatable; a comma-separated list works too)")
    parser.add_argument("--no-claude", action="store_true", help="accepted like in the other scripts: no scenario spends API usage")
    parser.add_argument("--list", action="store_true", help="list scenarios and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    args = parser.parse_args(argv)
    only = [n for item in args.only or [] for n in item.split(",") if n]
    unknown = set(only) - {s.name for s in SCENARIOS}
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}; --list shows them")
    if args.list:
        for s in SCENARIOS:
            print(f"{s.name:22} offline    {s.what}")
        return 0

    chosen, _ = select(SCENARIOS, only, args.no_claude, {})
    for tool in ("git", "uv", "sh"):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    shared = uv_dirs()
    base = Path(tempfile.gettempdir()).resolve()
    if any(base == d or d in base.parents for d in real_config_dirs()):
        sys.exit(f"isolation: the temporary folder {base} is inside the real config folder")
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance8-")).resolve()
    print(f"plugin code: the working tree of {ROOT}, version {plugin_version(ROOT)}\nworking directory: {tmp}\n")

    def make(name: str) -> Box:
        box = make_box(tmp, name, dict(os.environ), shared, 0.0, None)
        copy_tree(box.plugin.root)
        return box

    failed, skipped = [], []
    try:
        with ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
            futures = {pool.submit(run_one, s, make): s.name for s in chosen}
            for future in as_completed(futures):
                status, observed, seconds = future.result()
                {"FAIL": failed, "SKIP": skipped}.get(status, []).append(futures[future])
                print(f"{status:6} {futures[future]}  {observed}  ({seconds:.0f}s)", flush=True)
    finally:
        try:
            wait_for(lambda: not own_processes(tmp), "the background workers to end", 20)
        except Fail:
            print(f"\nwarning: processes still name {tmp}: {own_processes(tmp)}")
        if args.keep:
            print(f"\nkept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{len(chosen) - len(failed) - len(skipped)} of {len(chosen)} scenarios passed; "
          f"failed: {', '.join(failed) or 'none'}; skipped: {', '.join(skipped) or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
