"""Stage-6 acceptance run: docs/hist/wscontext-phase-6.md §13 to §15 against the code of this working tree.

    .venv/bin/python acceptance/stage6.py [--only NAME ...] [--no-claude] [--list] [--keep]

Not part of the offline suite (pytest never collects `acceptance/`). Nothing here spends API usage;
`--no-claude` is accepted for the same shape as the other scripts and changes nothing. The scenarios
are independent and run at the same time. Each is isolated as in `stage5.py`: its own temporary
folder, HOME, CLAUDE_CONFIG_DIR, Git config and plugin data folder, and its own copy of the working
tree. `share_both_ways` has two of each, one for each clone.

The 0.7.0 code is `git archive` of the tag `v0.7.0`. Where it makes decision records, the stand-in
`claude` of `stage4.py` answers the distiller. `meaning_add_remove` copies the search model from
the account's Hugging Face cache and reports SKIP without it; nothing downloads a model.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace

from import_past import new_sid as new_uuid, transcript as past_transcript
from stage1 import Fail, check, init_repo, wait_for
from stage2 import doctor_item, hook, push_session, set_config, shared_repo
from stage3 import write
from stage4 import Skip, decisions, distill_log, distill_now, fake_claude, new_repo, run_session, tag, transcript
from stage4_sync import new_sid, read_json, wait_history, wait_remote
from stage5 import (MODEL_DIR, ROOT, Box, Scenario, copy_tree, export_commit, guard, make_box, next_version,
                    own_processes, plugin_version, real_config_dirs, real_home, run_one, select, set_version,
                    settle, uv_dirs)

OLD_TAG = "v0.7.0"
MAX_INSTALL_MB = 20
HISTORY_REF = "refs/wscontext/history"
CACHED_QUERIES = "We keep the results of the slow database queries in a cache, so repeated lookups are quick."
OTHER_PROMPTS = ("Rename the verbose flag of the command line tool.", "Fix a typo in the README installation section.",
                 "Add a Makefile target that formats the sources.")
PARAPHRASE = "remembering outcomes of sluggish requests for reuse"  # shares no word with CACHED_QUERIES


# --- helpers -----------------------------------------------------------------------------------

def old_code(acc: Box) -> Path:
    found = acc.git(ROOT, "rev-parse", "-q", "--verify", f"refs/tags/{OLD_TAG}^{{commit}}", ok=False)
    check(found, f"this clone has no tag {OLD_TAG}")
    root = export_commit(found, acc.tmp / "old")
    check(plugin_version(root) == OLD_TAG[1:], f"{OLD_TAG} holds version {plugin_version(root)}")
    return root


def use(acc: Box, root: Path) -> None:
    """Make `root` the plugin of this scenario, as an install or an update does."""
    acc.plugin.root = root
    acc.build_env()


def venv_size(acc: Box) -> float:
    """The environment in MB: the bytes of its files, byte code included, links not followed."""
    venv = acc.plugin.data / "venv"
    return sum(os.lstat(os.path.join(folder, name)).st_size
               for folder, _, files in os.walk(venv) for name in files) / 1e6


def has_runtime(acc: Box) -> bool:
    return any((acc.plugin.data / "venv").glob("lib/python*/site-packages/fastembed/__init__.py"))


def store_counts(acc: Box, repo: Path) -> dict[str, set]:
    """The sessions, commit links and decision records a store holds, read from its files."""
    records = acc.store(repo) / "records"
    return {
        "sessions": {p.stem for p in (records / "sessions").glob("*.json")},
        "links": {(p.stem, sid) for p in (records / "checkpoints").glob("*.json")
                  for sid in read_json(p)["session_ids"]},
        "decision records": {(p.relative_to(records).as_posix(), p.read_bytes())
                             for folder in ("decisions", "decision-events")
                             for p in (records / folder).rglob("*.json")},
    }


def shown(counts: dict[str, set]) -> str:
    return ", ".join(f"{len(v)} {k}" for k, v in counts.items())


def history_files(acc: Box, repo: Path) -> set[str]:
    return set(acc.git(repo, "ls-tree", "-r", "--name-only", HISTORY_REF).splitlines())


def output(done: subprocess.CompletedProcess) -> str:
    return done.stdout + done.stderr


def quiet(acc: Box, repo: Path, *args: str) -> str:
    """A command that succeeds and prints no sign of an error."""
    done = acc.ctx(repo, *args)
    check("Traceback" not in output(done) and not done.stderr.strip(),
          f"ctx {' '.join(args)} printed an error: {(done.stderr or done.stdout)[:400]}")
    return done.stdout


def log_errors(acc: Box, repo: Path) -> list[str]:
    """Lines of the store's logs that record a failure or an unusable setting."""
    found = []
    for path in (acc.store(repo) / "logs").glob("*"):
        for line in path.read_text(errors="replace").splitlines():
            if re.search(r'"ok": ?false|Traceback|\bWARNING\b|\bERROR\b|unknown setting', line):
                found.append(f"{path.name}: {line[:200]}")
    return found


def session_of(acc: Box, repo: Path, rel: str) -> set[str]:
    """The sessions `ctx why` names for the first line of a file."""
    block = acc.ctx_json(repo, "why", f"{rel}:1")["results"][0]
    return {s["id"] for s in block.get("sessions", []) if s["available"]}


def peer_of(acc: Box) -> Box:
    """A second machine for one scenario: its own HOME, config folder, data folder and plugin copy."""
    shared = {k: acc.env[k] for k in ("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR")}
    peer = make_box(acc.tmp, "peer", dict(os.environ), shared, acc.budget, acc.model)
    copy_tree(peer.plugin.root)
    return peer


# --- scenarios ---------------------------------------------------------------------------------

def update_keeps_data(acc: Box) -> str:
    new_root, old_root = acc.plugin.root, old_code(acc)
    with fake_claude(acc) as fake:  # no real `claude` for anything this scenario starts
        use(acc, old_root)
        old_size = venv_size(acc)
        bare, repo = shared_repo(acc, "kept")
        set_config(repo, "distill", "enabled", "true")
        acc.git(repo, "commit", "-q", "-a", "-m", "distill on")
        first, second, empty = new_sid("up"), new_sid("up"), new_sid("up")
        run_session(acc, repo, first, "Payment retries. " + tag(
            "Payment retries use exponential backoff capped at five attempts", why="a flat retry overloaded it",
            files=("first.py",)), files={"first.py": "ATTEMPTS = 5\n"})
        sha = run_session(acc, repo, second, "Round invoice totals half to even.",
                          files={"second.py": "ROUNDING = 'half-even'\n"})
        hook(acc, repo, "SessionStart", empty, source="startup")  # no prompt: hidden by 0.8.0, still kept
        hook(acc, repo, "SessionEnd", empty)
        settle(acc, repo)
        distill_now(acc, repo, first)
        made = decisions(acc, repo)
        check(made, f"the {OLD_TAG} code made no decision record")
        wait_history(acc, repo, second, sha)
        push_session(acc, repo, second)
        wait_remote(acc, bare, second, True)
        settle(acc, repo)
        before, history = store_counts(acc, repo), history_files(acc, repo)
        check({first, second, empty} <= before["sessions"] and len(before["links"]) >= 2
              and before["decision records"], f"the {OLD_TAG} store is not what the scenario needs: {shown(before)}")

        fake.set(forbid=True)
        calls, runs = len(fake.calls()), len(distill_log(acc, repo))
        use(acc, new_root)
        new_size = venv_size(acc)
        for args in (("sessions",), ("stats",), ("doctor",), ("find", "payment", "retries"),
                     ("why", "first.py:1"), ("rebuild", "--index"), ("sync",)):
            quiet(acc, repo, *args)
        settle(acc, repo)
        after = store_counts(acc, repo)
        for key in before:
            check(before[key] == after[key], f"after the update the {key} differ: {len(before[key])} before, "
                  f"{len(after[key])} after; gone {str(before[key] - after[key])[:300]}")
        check(history <= history_files(acc, repo), f"gone from the history ref: {history - history_files(acc, repo)}")
        check(session_of(acc, repo, "first.py") == {first}, "ctx why first.py lost its session")

        # a session after the update, without a second `ctx init`, with `[distill] enabled` still true
        third = new_sid("up")
        run_session(acc, repo, third, "A session after the update.", files={"third.py": "AFTER = True\n"})
        push_session(acc, repo, third)
        wait_remote(acc, bare, third, True)
        settle(acc, repo)
        check("enabled = true" in (repo / ".wscontext" / "config.toml").read_text().split("[distill]")[1].split("\n[")[0],
              "[distill] enabled is no longer true, so this proved nothing")
        check(len(fake.calls()) == calls and len(distill_log(acc, repo)) == runs
              and not (acc.store(repo) / "index" / "distill.worker").exists(),
              f"the distiller started after the update: {fake.calls()[calls:]}")
        later = store_counts(acc, repo)
        check(later["sessions"] == before["sessions"] | {third} and len(later["links"]) == len(before["links"]) + 1
              and later["decision records"] == before["decision records"],
              f"after a new session: {shown(later)}, wanted one session and one link more than {shown(before)}")
    return (f"store made by {OLD_TAG} code: {shown(before)}, the same after the update; the history ref lost "
            f"nothing; a new session was linked without a second init and no distiller started; "
            f"install {old_size:.0f} MB before, {new_size:.1f} MB after")


def old_files(acc: Box) -> str:
    new_root = acc.plugin.root
    use(acc, old_code(acc))
    repo = new_repo(acc, "old-files")
    config = repo / ".wscontext" / "config.toml"
    set_config(repo, "retrieval", "brief", "false")  # a fixed value that differs from the default
    check("[distill]" in config.read_text(), f"{OLD_TAG} wrote no [distill] section")
    old_block = (repo / "CLAUDE.md").read_text()
    first = new_sid("of")
    run_session(acc, repo, first, "Payment retries with backoff.", files={"first.py": "ATTEMPTS = 5\n"})
    settle(acc, repo)
    settings = config.read_bytes()

    use(acc, new_root)
    for args in (("sessions",), ("find", "payment"), ("why", "first.py:1"), ("show", first), ("stats",)):
        quiet(acc, repo, *args)
    second = new_sid("of")
    run_session(acc, repo, second, "A session with the old files.", files={"second.py": "B = 1\n"})
    settle(acc, repo)
    checks = json.loads(quiet(acc, repo, "--json", "doctor"))["checks"]
    notes = [c["detail"] for c in checks if c["check"] == "settings"]
    changed = next((d for d in notes if d.startswith("changed from the default")), "")
    check("retrieval.brief" in changed, f"doctor does not name the changed setting: {notes}")
    check(any("distill.enabled" in d for d in notes), f"doctor does not name the old settings: {notes}")
    block = next(c for c in checks if c["check"] == "claude.md block")
    check(block["status"] == "warn" and "out of date" in block["detail"] and "ctx init" in block.get("fix", ""),
          f"doctor on the {OLD_TAG} block: {block}")
    check(not [c for c in checks if c["status"] == "fail"], f"doctor fails: {checks}")
    check(config.read_bytes() == settings and (repo / "CLAUDE.md").read_text() == old_block,
          "a command changed the old settings file or CLAUDE.md")
    check(not log_errors(acc, repo), f"the logs record an error: {log_errors(acc, repo)[:3]}")

    quiet(acc, repo, "init")
    check(config.read_bytes() == settings, "init changed the old settings file")
    check(doctor_item(acc, repo, "claude.md block")["status"] == "ok" and (repo / "CLAUDE.md").read_text() != old_block,
          "init did not replace the block")
    settle(acc, repo)
    return (f"with the {OLD_TAG} settings file and block: commands and a linked session without an error or log "
            "entry; doctor named the settings without effect (the changed one first) and the old block; "
            "init replaced the block and left the file")


def share_both_ways(acc: Box) -> str:
    """`acc` is the teammate who stays on 0.7.0; `peer` works on 0.7.0, updates, and goes on."""
    peer = peer_of(acc)
    new_root, peer.plugin.root = peer.plugin.root, old_code(peer)
    with fake_claude(acc), fake_claude(peer) as moves:
        use(acc, old_code(acc))
        bare, a = shared_repo(acc, "team")
        a1 = new_sid("sa")
        run_session(acc, a, a1, "Payment retries. " + tag("Retries are capped at five", files=("a1.py",)),
                    files={"a1.py": "A = 1\n"})
        set_config(a, "distill", "enabled", "true")
        distill_now(acc, a, a1)
        set_config(a, "distill", "enabled", "false")
        push_session(acc, a, a1)
        wait_remote(acc, bare, a1, True)

        peer.build_env()
        b = peer.tmp / "team"
        peer.git(peer.tmp, "clone", "-q", str(bare), str(b))
        peer.identify(b)
        init_repo(peer, b)
        quiet(peer, b, "sync")
        b1 = new_sid("sb")
        run_session(peer, b, b1, "Invoice totals. " + tag("Totals are rounded half to even", files=("b1.py",)),
                    files={"b1.py": "B = 1\n"})
        set_config(b, "distill", "enabled", "true")
        distill_now(peer, b, b1)
        peer.git(b, "checkout", "-q", "--", ".wscontext/config.toml")
        settle(peer, b)
        own = {d["id"] for d in decisions(peer, b, "--session", b1)}
        check(own, "clone B made no decision record before its update")

        moves.set(forbid=True)
        use(peer, new_root)
        b2 = new_sid("sb")
        run_session(peer, b, b2, "A session on the new version.", files={"b2.py": "B = 2\n"})
        push_session(peer, b, b2)
        quiet(peer, b, "sync")
        wait_remote(peer, bare, b1, True)
        wait_remote(peer, bare, b2, True)

        # new -> old
        acc.git(a, "pull", "-q", "--no-rebase", "origin", "main")
        quiet(acc, a, "sync")
        for rel, sid in (("b1.py", b1), ("b2.py", b2)):
            check(session_of(acc, a, rel) == {sid}, f"{OLD_TAG} does not show the session behind {rel}")
        got = {d["id"] for d in decisions(acc, a)}
        check(own <= got, f"the decision record from clone B did not arrive on {OLD_TAG}: {sorted(got)}")

        # old -> new, after the 0.8.0 clone has written to the shared history
        a2 = new_sid("sa")
        run_session(acc, a, a2, "Another session on the old version.", files={"a2.py": "A = 2\n"})
        push_session(acc, a, a2)
        quiet(acc, a, "sync")
        wait_remote(acc, bare, a2, True)
        peer.git(b, "pull", "-q", "--no-rebase", "origin", "main")
        quiet(peer, b, "sync")
        for rel, sid in (("a1.py", a1), ("a2.py", a2), ("b1.py", b1), ("b2.py", b2)):
            check(session_of(peer, b, rel) == {sid}, f"0.8.0 does not show the session behind {rel}")
        settle(acc, a)
        settle(peer, b)
        old, new = store_counts(acc, a), store_counts(peer, b)
        for key in old:
            check(old[key] == new[key], f"the clones hold different {key}: only on {OLD_TAG} "
                  f"{str(old[key] - new[key])[:300]}; only on 0.8.0 {str(new[key] - old[key])[:300]}")
        check({a1, a2, b1, b2} <= new["sessions"] and any(a1 in name for name, _ in new["decision records"]),
              f"the {OLD_TAG} clone's work did not arrive: {shown(new)}")
    return (f"a clone on {OLD_TAG} and one updated to this code hold the same {shown(new)}; links and decision "
            "records arrived in both directions")


def two_sessions_one_commit(acc: Box) -> str:
    acc.build_env()
    repo = new_repo(acc, "two")
    a, b = new_sid("ta"), new_sid("tb")
    for sid in (a, b):
        hook(acc, repo, "SessionStart", sid, source="startup")
        hook(acc, repo, "UserPromptSubmit", sid, prompt="work in the same folder")

    def edit(sid: str, rel: str) -> None:
        write(repo, rel, f"{rel[0].upper()} = 1\n")
        hook(acc, repo, "PostToolUse", sid, tool_name="Write", tool_input={"file_path": str(repo / rel)},
             tool_response={"success": True})

    def commit(rel: str, wanted: list[str], by: str | None = None) -> None:
        acc.git(repo, "add", rel)
        acc.git(repo, "commit", "-q", "-m", f"add {rel}", env={"CLAUDE_CODE_SESSION_ID": by} if by else None)
        got = acc.trailers(repo)
        check(got == wanted, f"commit of {rel} by {by or 'a person'} is linked to {got}, wanted {wanted}")
        if wanted:
            path = acc.checkpoint(repo, acc.git(repo, "rev-parse", "HEAD"))
            check(read_json(path)["session_ids"] == wanted, f"the link record of {rel}: {read_json(path)}")

    check("CLAUDE_CODE_SESSION_ID" not in acc.env, "a person's commit must have no session in its environment")
    edit(a, "made.py")
    edit(a, "kept.py")
    edit(b, "other.py")  # B was active last
    commit("made.py", [a], by=a)
    commit("kept.py", [a])
    commit("other.py", [b])
    write(repo, "hand.py", "H = 1\n")
    commit("hand.py", [])
    return ("two open sessions: a commit by A linked A only; a person's commits linked the session that edited "
            "the file, and nothing for a file written by hand")


def plain_find(acc: Box) -> str:
    acc.build_env()
    check(not (acc.plugin.data / "meaning").exists() and not has_runtime(acc), "not a normal install")
    size = venv_size(acc)
    check(size < MAX_INSTALL_MB, f"a normal install is {size:.1f} MB, wanted under {MAX_INSTALL_MB}")
    repo = new_repo(acc, "plain")
    sid = new_sid("pf")
    run_session(acc, repo, sid, CACHED_QUERIES, "Cached the query results.")
    settle(acc, repo)
    for query, hit in (("slow database queries", True), ("zqnothing", False)):
        text = output(acc.ctx(repo, "find", *query.split()))
        check((sid[:8] in text) == hit, f"ctx find {query}: {text[:400]}")
        doc = acc.ctx_json(repo, "find", *query.split())
        said = text + json.dumps({k: v for k, v in doc.items() if k not in ("results", "query")})
        check("meaning" not in said.lower(), f"ctx find {query} mentions search by meaning: {said[:500]}")
        check(not any(r.get("by_meaning") for r in doc["results"]), f"a hit by meaning: {doc['results']}")
    return f"a normal install of {size:.1f} MB answered ctx find by words, with no word about meaning"


def meaning_add_remove(acc: Box) -> str:
    sys.path.insert(0, str(ROOT / "src"))
    from wscontext.index import embed

    if not embed.runtime_supported():
        raise Skip("search by meaning does not work on this system")
    model = real_home() / MODEL_DIR / "snapshots"
    if not model.is_dir():
        raise Skip(f"the search model is not in {model.parent}; nothing was downloaded")
    shutil.copytree(model, acc.home / MODEL_DIR / "snapshots")  # the files the links point to
    if (model.parent / "trees").is_dir():  # the file list `add` reads when it may not ask the network
        shutil.copytree(model.parent / "trees", acc.home / MODEL_DIR / "trees")
    acc.build_env()
    repo = new_repo(acc, "meaning")
    target = new_sid("ma")
    run_session(acc, repo, target, CACHED_QUERIES, "Cached the query results.")
    for text in OTHER_PROMPTS:
        run_session(acc, repo, new_sid("ma"), text)
    settle(acc, repo)

    def by_meaning() -> bool:
        def prepared() -> dict | None:  # one search embeds only what its time budget allows, then says so
            doc = acc.ctx_json(repo, "find", *PARAPHRASE.split())
            return None if "meaning-partial" in doc["flags"] else doc

        doc = wait_for(prepared, "search by meaning to cover every entry", 120)
        check("meaning-off" not in doc["flags"], f"search by meaning is off: {doc['note']}")
        return any(r["type"] == "session" and r["id"] == target and r.get("by_meaning")
                   for r in doc["results"][:3])

    def plain(when: str) -> None:
        check(not has_runtime(acc) and not (acc.plugin.data / "meaning").exists(), f"{when}: the packages are there")
        doc = acc.ctx_json(repo, "find", *PARAPHRASE.split())
        check(not any(r.get("id") == target for r in doc["results"] if r["type"] == "session")
              and not any(f.startswith("meaning") for f in doc["flags"]),
              f"{when}: the paraphrase is answered as with meaning: {json.dumps(doc)[:400]}")

    plain("before add")
    said = output(acc.ctx(repo, "meaning", "add"))
    check("is installed" in said and has_runtime(acc), f"ctx meaning add: {said[-400:]}")
    added = venv_size(acc)
    check(by_meaning(), "after add, the paraphrase does not find the session")

    # an update: another version of the plugin, the same data folder
    stamp = acc.plugin.data / "venv" / ".lock-hash"
    before = stamp.read_text()
    set_version(acc.plugin.root, next_version(plugin_version(acc.plugin.root)))
    acc.ctx(repo, "sessions")  # builds the environment, and uv says so
    check(stamp.read_text() != before, "the update did not build the environment again, so this proved nothing")
    check(has_runtime(acc) and by_meaning(), "the update removed search by meaning")

    said = output(acc.ctx(repo, "meaning", "remove"))
    check("not installed" in said, f"ctx meaning remove: {said[-400:]}")
    plain("after remove")
    removed = venv_size(acc)
    check(removed < MAX_INSTALL_MB, f"after remove the install is {removed:.1f} MB")
    check((acc.home / MODEL_DIR / "snapshots").is_dir(), "remove deleted the model")
    return (f"add, an update that kept it, a paraphrase found by meaning, remove: {added:.0f} MB with it, "
            f"{removed:.1f} MB after")


def on_terminal(acc: Box, repo: Path, keys: bytes) -> str:
    """`ctx init` with a terminal as standard input, on which `keys` are typed."""
    import pty

    guard(acc.env, acc.plugin.data)
    keyboard, terminal = pty.openpty()
    try:
        proc = subprocess.Popen([*acc.plugin.ctx, "init"], cwd=repo, env=acc.env, stdin=terminal,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        os.write(keyboard, keys)
        try:
            said = proc.communicate(timeout=120)[0].decode()
        except subprocess.TimeoutExpired:
            proc.kill()
            raise Fail(f"ctx init waited for more than {keys!r}: {proc.communicate()[0].decode()[-400:]}")
    finally:
        os.close(keyboard)
        os.close(terminal)
    check(proc.returncode == 0, f"ctx init on a terminal exited {proc.returncode}: {said[-400:]}")
    return said


def init_question(acc: Box) -> str:
    if os.name == "nt":
        raise Skip("no pseudo-terminal on Windows")
    acc.build_env()

    def past(name: str) -> tuple[Path, str]:
        repo, sid = acc.repo(name), new_uuid()
        past_transcript(SimpleNamespace(home=acc.config), repo, sid, "work before ctx was set up")
        return repo, sid

    def added(repo: Path) -> set[str]:
        return {p.stem for p in (acc.store(repo) / "records" / "sessions").glob("*.json")}

    def commands(said: str) -> dict[str, list[str]]:
        found = dict(re.findall(r"^ *(Yes|No): +`ctx (.+)`$", said, re.M))
        check(set(found) == {"Yes", "No"}, f"init does not end with a yes and a no command: {said[-400:]}")
        return {k: v.split() for k, v in found.items()}

    # without a terminal: nothing is added, and the printed commands work
    for answer in ("Yes", "No"):
        repo, sid = past(f"no-terminal-{answer.lower()}")
        said = acc.ctx(repo, "init").stdout
        check("Found 1 earlier Claude Code session" in said and not added(repo), f"init added or found wrong: {said[-400:]}")
        acc.ctx(repo, *commands(said)[answer])
        check(added(repo) == ({sid} if answer == "Yes" else set()), f"after the {answer} command: {added(repo)}")
        check("Add them?" not in acc.ctx(repo, "init").stdout, f"init asked again after the {answer} command")

    # with a terminal
    repo, sid = past("enter")
    said = on_terminal(acc, repo, b"\n")
    check("Add them? [y/N]" in said and "Nothing was added" in said and not added(repo), f"Enter: {said[-400:]}")
    check("Add them?" not in on_terminal(acc, repo, b"\n"), "init asked again after a no")
    check(sid in json.dumps(acc.ctx_json(repo, "import")), "ctx import no longer offers the session after a no")

    repo, sid = past("yes")
    said = on_terminal(acc, repo, b"y\n")
    check("Add them? [y/N]" in said and added(repo) == {sid}, f"y: added {added(repo)}; {said[-400:]}")

    repo, sid = past("closed")
    said = on_terminal(acc, repo, b"\x04")
    check("Add them? [y/N]" in said and not added(repo), f"end of input: {said[-400:]}")
    commands(said)
    check("Add them? [y/N]" in on_terminal(acc, repo, b"\x04"), "the end of input was remembered as a no")
    return ("without a terminal nothing was added and the yes and no commands worked; on a terminal Enter added "
            "nothing and was remembered, y added the session, the end of input was not remembered")


def unknown_kind(acc: Box) -> str:
    acc.build_env()
    repo = new_repo(acc, "unknown")
    run_session(acc, repo, new_sid("uk"), "A session of entries wscontext knows.")
    settle(acc, repo)
    item = doctor_item(acc, repo, "transcript entries")
    check(item["status"] == "ok", f"a warning before the invented entry: {item}")
    check("Problem" not in quiet(acc, repo, "stats"), "stats shows a problem before the invented entry")

    sid = new_sid("uk")
    path = transcript(acc, repo, sid, "A session with invented entries.")
    base = json.loads(path.read_text().splitlines()[0])
    invented = [{**base, "uuid": "z1", "type": "zz-invented-line"},
                {**base, "uuid": "z2", "type": "attachment", "attachment": {"type": "zz_invented_attachment"}}]
    with path.open("a") as f:
        f.writelines(json.dumps(x) + "\n" for x in invented)
    extra = {"transcript_path": str(path)}
    hook(acc, repo, "SessionStart", sid, source="startup", **extra)
    hook(acc, repo, "UserPromptSubmit", sid, prompt="A session with invented entries.", **extra)
    hook(acc, repo, "Stop", sid, **extra)
    hook(acc, repo, "SessionEnd", sid, **extra)
    acc.wait_ended(repo, sid)
    item = wait_for(lambda: (i := doctor_item(acc, repo, "transcript entries"))["status"] == "warn" and i,
                    "doctor to warn about the invented entries", 30)
    for part in ("zz-invented-line (1)", "attachment:zz_invented_attachment (1)", base["version"]):
        check(part in item["detail"], f"the warning does not name {part}: {item}")
    check("update wscontext" in item.get("fix", ""), f"the warning says no way out: {item}")
    stats = quiet(acc, repo, "stats")
    check(any(line.startswith("Problem") and "zz-invented-line" in line for line in stats.splitlines()),
          f"stats shows no problem line for the invented entries: {stats}")
    settle(acc, repo)
    return "no warning for known entries; an invented line type and attachment type: doctor and stats name both"


SCENARIOS = [
    Scenario("update_keeps_data", update_keeps_data, False, f"a store made by {OLD_TAG} code keeps its sessions, links and decision records; no distiller (§13)"),
    Scenario("old_files", old_files, False, f"the {OLD_TAG} settings file and block give no error; doctor names both (§13)"),
    Scenario("share_both_ways", share_both_ways, False, f"one clone on {OLD_TAG}, one updated: records arrive in both directions (§13)"),
    Scenario("two_sessions_one_commit", two_sessions_one_commit, False, "only the session that commits, or edited the file, is linked (§15)"),
    Scenario("plain_find", plain_find, False, f"a normal install is under {MAX_INSTALL_MB} MB and answers without a word about meaning (§15)"),
    Scenario("meaning_add_remove", meaning_add_remove, False, "add, update, search, remove (§5)"),
    Scenario("init_question", init_question, False, "the question about past sessions, with and without a terminal (§7)"),
    Scenario("unknown_kind", unknown_kind, False, "an invented transcript entry warns (§11, §15)"),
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
            print(f"{s.name:24} offline    {s.what}")
        return 0

    chosen, _ = select(SCENARIOS, only, args.no_claude, {})
    for tool in ("git", "uv"):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    shared = uv_dirs()
    base = Path(tempfile.gettempdir()).resolve()
    if any(base == d or d in base.parents for d in real_config_dirs()):
        sys.exit(f"isolation: the temporary folder {base} is inside the real config folder")
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance6-")).resolve()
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
