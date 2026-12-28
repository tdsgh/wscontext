"""Stage-13 acceptance run: docs/hist/wscontext-phase-13.md §4 to §8 and §10 against the code of this working tree.

    .venv/bin/python acceptance/stage13.py [--only NAME ...] [--no-claude] [--list] [--keep]

Not part of the offline suite (pytest never collects `acceptance/`). Each scenario is isolated as in
`stage5.py`: its own temporary folder, HOME, CLAUDE_CONFIG_DIR, Git config and plugin data folder,
and its own copy of the working tree. `same_words` and `share_both_ways` have two of each. The
scenarios run at the same time, except `plan_and_notice`: it needs the notice of a commit, which the
hook gives only within its time budget, so it runs after the rest. No scenario spends API usage;
`--no-claude` is accepted as in the other scripts.

The sessions are hand-written transcripts, sent through the plugin's hooks and Git hooks. The 0.11.0
code is `git archive` of the tag `v0.11.0`. Which code a scenario runs is told apart by its files,
not by its version number.

`update_meaning` copies the search model of this machine, when it is there, so that `ctx meaning add`
of 0.11.0 runs whole. Without it, as on Linux, the command still installs the packages and the marker
and reports the failed download; the scenario then puts the vector rows into the index itself. It
reports SKIP when the packages cannot be installed, as without a network.
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from stage1 import Fail, check, wait_for
from stage2 import push_session, set_config, shared_repo
from stage3 import commit_all, write
from stage4 import Skip
from stage4_sync import new_sid, read_json, wait_remote
from stage5 import (MODEL_DIR, ROOT, Box, Scenario, copy_tree, export_commit, make_box, own_processes,
                    plugin_version, real_config_dirs, real_home, run_one, select, settle, uv_dirs)
from stage6 import history_files, log_errors, output, peer_of, quiet, session_of, shown, store_counts, use
from stage7 import set_up, wait_graph
from stage8 import Chat, add_vectors, index_rows, left_of_meaning, session
from stage9 import after_doc, built, changed_entries, commit, gone_entries, noticed, unnoticed

OLD_TAG = "v0.11.0"
OLD_MODULE = "src/wscontext/index/embed.py"  # what the old code has and this code lacks
# these need the notice that a hook gives within its time budget, which a loaded machine could lose
ALONE = {"plan_and_notice"}
# what search by meaning installed, as the folder names in `site-packages`
MEANING_PACKAGES = ("fastembed", "numpy", "onnxruntime")
CORPUS = ROOT / "eval" / "stage2"
FUNCTION = "round_invoice_total"
TOTALS = f"def {FUNCTION}(rows):\n    return round(sum(rows), 2)\n\n\ndef keep_rows(rows):\n    return list(rows)\n"
WITHOUT = "def keep_rows(rows):\n    return list(rows)\n"
PLAN_TEXT = "Change how invoice totals are rounded in billing/totals.py.\n"
HINT_START = "files this plan does not name"


# --- helpers -----------------------------------------------------------------------------------

def old_code(acc: Box) -> Path:
    found = acc.git(ROOT, "rev-parse", "-q", "--verify", f"refs/tags/{OLD_TAG}^{{commit}}", ok=False)
    check(found, f"this clone has no tag {OLD_TAG}")
    root = export_commit(found, acc.tmp / "old")
    check(plugin_version(root) == OLD_TAG[1:], f"{OLD_TAG} holds version {plugin_version(root)}")
    check((root / OLD_MODULE).is_file() and not (ROOT / OLD_MODULE).exists(),
          f"{OLD_MODULE} does not tell {OLD_TAG} and this tree apart")
    return root


def hook_commands(root: Path, event: str, tool: str = "") -> list[str]:
    """The command lines of the plugin's `hooks.json` for `event`; with `tool`, those that run after a
    call of it on a Markdown file."""
    entries = json.loads((root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"][event]
    return [h["command"] for entry in entries
            if entry.get("matcher", "*") == "*" or tool in entry["matcher"].split("|")
            for h in entry["hooks"] if not h.get("if") or h["if"].startswith(f"{tool}(")]


def hooked(acc: Box, repo: Path, command: str, payload: dict) -> str:
    """Run one hook command line as Claude Code does; returns what it printed."""
    done = acc.run(["sh", "-c", command], repo, stdin=json.dumps(payload),
                   env={"CLAUDE_PLUGIN_ROOT": acc.plugin.root.as_posix(),
                        "CLAUDE_PLUGIN_DATA": acc.plugin.data.as_posix()})
    check(done.returncode == 0, f"the {payload['hook_event_name']} hook exited {done.returncode}: {output(done)[:400]}")
    return done.stdout.strip()


def plan_written(acc: Box, repo: Path, sid: str, plan: Path) -> str:
    """What every hook of a `Write` of the plan in plan mode printed, together."""
    payload = {"session_id": sid, "cwd": str(repo), "transcript_path": "", "hook_event_name": "PostToolUse",
               "permission_mode": "plan", "tool_name": "Write", "tool_input": {"file_path": str(plan)},
               "tool_response": {"success": True}}
    commands = hook_commands(acc.plugin.root, "PostToolUse", "Write")
    check(commands, "hooks.json has no hook for a Write")
    return "\n".join(filter(None, (hooked(acc, repo, c, payload) for c in commands)))


def hinted(acc: Box, repo: Path, plan: Path) -> tuple[str, str]:
    """The hint of 0.11.0 for the plan, and the session that got it. The hook has a time budget that
    a loaded machine can miss, so a new session tries again."""
    def once() -> tuple[str, str] | None:
        sid = new_sid("nh")
        said = plan_written(acc, repo, sid, plan)
        return (said, sid) if HINT_START in said else None

    return wait_for(once, f"the plan hint of {OLD_TAG}", 60)


def pair_repo(acc: Box, repo: Path) -> None:
    """`billing/totals.py` and `billing/report.py` changed in the same three commits: a plan that
    names the first one got a hint for the second in 0.11.0."""
    for i in (1, 2, 3):
        for rel, text in (("billing/totals.py", f"def total(rows):\n    return round(sum(rows), {i})\n"),
                          ("billing/report.py", f"def report(rows):\n    return 'total {i}'\n")):
            write(repo, rel, text)
        commit_all(acc, repo, f"round totals {i}")


def write_plan(acc: Box) -> Path:
    plan = acc.config / "plans" / "quiet-river.md"  # a plan by its mode and folder, not by its name
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text(PLAN_TEXT)
    return plan


def meaning_packages(acc: Box) -> list[str]:
    """The packages of search by meaning that the plugin's environment holds."""
    venv = acc.plugin.data / "venv"
    return sorted({p.name for p in venv.glob("lib/python*/site-packages/*") if p.name in MEANING_PACKAGES})


def without_by_meaning(doc: dict) -> dict:
    """A `ctx find --json` answer without the one key that 0.11.0 has and this code does not."""
    return {**doc, "results": [{k: v for k, v in r.items() if k != "by_meaning"} for r in doc["results"]]}


def questions() -> list[str]:
    tables = tomllib.loads((CORPUS / "questions.toml").read_text(encoding="utf-8"))
    return [q["text"] for kind in ("question", "paraphrase") for q in tables[kind]]


def corpus_repo(acc: Box) -> Path:
    """A clone of the search check's commits, with its sessions in the store."""
    repo = acc.tmp / "words"
    acc.git(acc.tmp, "clone", "-q", "--no-checkout", str(CORPUS / "repo.bundle"), str(repo))
    acc.identify(repo)
    for part in ("raw", "records"):
        shutil.copytree(CORPUS / "corpus" / part, acc.store(repo) / part)
    return repo


# --- scenarios ---------------------------------------------------------------------------------

def plan_and_notice(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "plan")
    named = f"Totals are rounded by `{FUNCTION}` in `billing/totals.py`."
    commit(acc, repo, "Add billing", {
        "billing/totals.py": TOTALS, "docs/build-plan-billing.md": f"# Plan\n\n{named}\n",
        "docs/explanation.md": f"# How\n\n{named}\n", "README.md": f"# Billing\n\n{named}\n"})
    done = commit(acc, repo, "Remove the rounding", {"billing/totals.py": WITHOUT})
    short = noticed(acc, repo, done, f"- README.md:3 `{FUNCTION}`", f"- docs/explanation.md:3 `{FUNCTION}`")
    doc = after_doc(acc, repo, short)
    check([d for d, _, _ in gone_entries(doc)] == ["README.md", "docs/explanation.md"],
          f"ctx after, gone: {gone_entries(doc)}")
    check(not any("build-plan" in d for d, _ in changed_entries(doc)),
          f"ctx after lists the plan as naming a changed file: {changed_entries(doc)}")
    check(doc["past_documents"] == 1, f"ctx after leaves out {doc['past_documents']} documents, wanted the plan")
    said = quiet(acc, repo, "after", short)
    check("Left out: 1 document that records the past." in said and "build-plan-billing.md" not in said,
          f"ctx after {short}: {said}")
    settle(acc, repo)
    return "the notice names README.md and explanation.md and no plan; ctx after counts the plan as left out"


def no_plan_hint(acc: Box) -> str:
    new_root, old_root = acc.plugin.root, old_code(acc)
    use(acc, old_root)
    repo = set_up(acc, "hint")
    pair_repo(acc, repo)
    settle(acc, repo)
    wait_graph(acc, repo)
    plan = write_plan(acc)
    said, _ = hinted(acc, repo, plan)
    check("billing/report.py" in said, f"the hint of {OLD_TAG} does not name the other file: {said}")
    settle(acc, repo)

    use(acc, new_root)
    listed = acc.ctx_json(repo, "map", "billing/totals.py")["results"]
    check(any(r["id"] == "billing/report.py" for r in listed), f"the map lost the file of the hint: {listed}")
    settle(acc, repo)
    said = plan_written(acc, repo, new_sid("nh"), plan)
    check(not said, f"this code added to the conversation after a plan was written: {said[:400]}")
    settle(acc, repo)
    errors = log_errors(acc, repo)
    check(not errors, f"errors in the logs: {errors[:5]}")
    return (f"{OLD_TAG} hooks gave a hint for the plan; this code's hooks printed nothing for the same plan and "
            "history, and ctx map still lists the file")


def same_words(acc: Box) -> str:
    peer = peer_of(acc)
    peer.plugin.root = old_code(peer)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(Box.build_env, (acc, peer)))
    check(not meaning_packages(peer), f"{OLD_TAG} installed search by meaning: {meaning_packages(peer)}")
    new, old = corpus_repo(acc), corpus_repo(peer)
    asked = questions()
    answered = 0
    for text in asked:
        before, after = peer.ctx_json(old, "find", text), acc.ctx_json(new, "find", text)
        check(all(r.get("by_meaning") is False for r in before["results"]), f"a hit by meaning: {before['results']}")
        check(all("by_meaning" not in r for r in after["results"]), f"by_meaning is still there: {after['results']}")
        check(without_by_meaning(before) == after,
              f"{text!r} is answered differently: {OLD_TAG} {[r['id'] for r in before['results']]}, "
              f"this code {[r['id'] for r in after['results']]}; "
              f"{json.dumps(without_by_meaning(before))[:300]} against {json.dumps(after)[:300]}")
        answered += bool(after["results"])
    check(len(asked) == 35 and answered >= 20, f"{len(asked)} questions, {answered} with results: this proves little")
    settle(acc, new)
    settle(peer, old)
    return f"all {len(asked)} questions ({answered} with results) answered the same, in the same order, as {OLD_TAG}"


def _update(acc: Box, meaning: bool) -> str:
    new_root, old_root = acc.plugin.root, old_code(acc)
    model = real_home() / MODEL_DIR
    have_model = meaning and (model / "snapshots").is_dir()
    if have_model:  # the files the links point to, and the file list `add` reads when offline
        for part in ("snapshots", "trees"):
            if (model / part).is_dir():
                shutil.copytree(model / part, acc.home / MODEL_DIR / part)
    use(acc, old_root)
    repo = set_up(acc, "update")
    said = {"retries.py": "Cap the payment retries at five attempts, the gateway blocks an account after six.",
            "rounding.py": "Round the invoice totals half to even, the accountants reconcile them that way."}
    sids = {rel: new_sid("up") for rel in said}
    for rel, prompt in said.items():
        session(acc, repo, sids[rel], prompt, rel, f"Change {rel}")
    settle(acc, repo)
    vectors = 0
    if meaning:
        done = acc.ctx(repo, "meaning", "add", code=None)
        said_add = output(done)
        if "does not work on this system" in said_add or "the build failed" in said_add:
            raise Skip(f"search by meaning cannot be installed here: {said_add[-300:]}")
        check(meaning_packages(acc) == list(MEANING_PACKAGES) and (acc.plugin.data / "meaning").exists(),
              f"ctx meaning add installed {meaning_packages(acc)}: {said_add[-400:]}")
        if have_model:
            check(done.returncode == 0, f"ctx meaning add with the model: {said_add[-400:]}")
            wait_for(lambda: "meaning-partial" not in acc.ctx_json(repo, "find", "payment", "retries")["flags"],
                     "search by meaning to cover every entry", 120)
        else:
            check(done.returncode != 0 and "model could not be downloaded" in said_add,
                  f"ctx meaning add without a model: {said_add[-400:]}")
    else:
        check(not meaning_packages(acc), f"a plain install holds {meaning_packages(acc)}")
    quiet(acc, repo, "find", "payment", "retries")  # builds the index of 0.11.0
    settle(acc, repo)
    if meaning:
        if not have_model:
            add_vectors(acc, repo)
        vectors = len(index_rows(acc, repo, "SELECT docid FROM vectors"))
        check(vectors, "the index of 0.11.0 holds no vector rows, so their removal would prove nothing")
    before = store_counts(acc, repo)
    check(set(sids.values()) <= before["sessions"] and len(before["links"]) >= 2,
          f"the {OLD_TAG} store is not what the scenario needs: {shown(before)}")

    # the update: no command is run. The first session start answers from the old environment while the
    # new one is built, as after `claude plugin update`.
    acc.plugin.root = new_root
    third = new_sid("up")
    chat = Chat(acc, repo, third)
    chat.hook("SessionStart", source="startup")
    built(acc, new_root)
    prompt = "Keep the shipping rates in one table."
    chat.said(prompt)
    chat.commit(prompt, "Store the shipping rates", {"shipping.py": "RATES = {}\n"})
    chat.end()
    settle(acc, repo)

    check(not meaning_packages(acc), f"after the update the environment holds {meaning_packages(acc)}")
    for words, sid in (("payment retries gateway", sids["retries.py"]), ("shipping rates table", third)):
        found = [r["id"] for r in acc.ctx_json(repo, "find", *words.split())["results"]]
        check(sid in found, f"ctx find {words} does not show session {sid}: {found}")
    for rel, sid in sids.items():
        check(session_of(acc, repo, rel) == {sid}, f"ctx why {rel} lost its session")
    settle(acc, repo)
    after = store_counts(acc, repo)
    check(before["sessions"] | {third} == after["sessions"] and before["links"] <= after["links"]
          and len(after["links"]) == len(before["links"]) + 1,
          f"after the update: {shown(after)}, before {shown(before)}")
    check(not left_of_meaning(acc, repo), f"the index still holds {left_of_meaning(acc, repo)}")
    check((acc.plugin.data / "meaning").exists() == meaning, f"the marker file: wanted present {meaning}")
    check((acc.home / MODEL_DIR / "snapshots").is_dir() == have_model, "the update downloaded or deleted a model")
    how = "with the model" if have_model else "without a model, the vector rows put in by the scenario"
    return (f"an install of {OLD_TAG}{f' after ctx meaning add ({how}, {vectors} vector rows)' if meaning else ''}: "
            f"the first session after the update is captured, ctx find answers, {shown(before)} still there, "
            "no package of search by meaning"
            + (", the marker stays and the vectors are gone" if meaning else ""))


def update_plain(acc: Box) -> str:
    return _update(acc, False)


def update_meaning(acc: Box) -> str:
    return _update(acc, True)


def update_settings(acc: Box) -> str:
    new_root, old_root = acc.plugin.root, old_code(acc)
    use(acc, old_root)
    repo = set_up(acc, "settings")
    config = repo / ".wscontext" / "config.toml"
    check("plan_hint = " in config.read_text(), f"{OLD_TAG} wrote no plan_hint line")
    set_config(repo, "graph", "plan_hint", "false")
    set_config(repo, "graph", "commit_notice", "false")
    set_config(repo, "retrieval", "prompt_brief", "false")
    write(repo, "billing/totals.py", TOTALS)
    write(repo, "docs/billing.md", f"# Billing\n\n`{FUNCTION}` rounds.\n")
    commit_all(acc, repo, "Add billing")
    for i, prompt in enumerate((
            "Retry a payment with backoff, the gateway blocks an account after six attempts.",
            "Rename the verbose flag of the command line tool.", "Fix a typo in the installation section.",
            "Add a Makefile target that formats the sources.", "Store the shipping rates in one table.")):
        session(acc, repo, new_sid("se"), prompt, f"work{i}.py", f"Change work{i}")
    settle(acc, repo)
    quiet(acc, repo, "find", "payment")
    settle(acc, repo)
    kept = config.read_bytes()
    baseline = log_errors(acc, repo)

    use(acc, new_root)
    related = "Why does the payment gateway block an account after six retry attempts with backoff?"

    def brief() -> str:
        """What a new session's first prompt got. No transcript, so the prompt is not captured and
        does not make its own words common."""
        sid = new_sid("se")
        chat = Chat(acc, repo, sid)
        chat.hook("SessionStart", source="startup")
        command, = hook_commands(acc.plugin.root, "UserPromptSubmit")
        return hooked(acc, repo, command, {"session_id": sid, "cwd": str(repo), "transcript_path": "",
                                           "hook_event_name": "UserPromptSubmit", "prompt": related})

    said = brief()
    check(not said, f"a brief with prompt_brief = false: {said[:400]}")
    done = commit(acc, repo, "Remove the rounding", {"billing/totals.py": WITHOUT})
    unnoticed(done, "with commit_notice = false")
    check(not done.stderr.strip(), f"the commit printed an error: {done.stderr[:400]}")
    check((FUNCTION, "docs/billing.md") in {(n, d) for d, _, n in gone_entries(after_doc(acc, repo, "HEAD"))},
          "nothing was there to notice, so the silence proves nothing")
    settle(acc, repo)
    for args in (("stats",), ("find", "payment"), ("why", "work0.py:1")):
        quiet(acc, repo, *args)
    checks = acc.ctx_json(repo, "doctor")["checks"]
    bad = [c for c in checks if c["status"] != "ok"]
    check(not bad, f"ctx doctor has a warning or failure: {bad}")
    line = [c["detail"] for c in checks if c["check"] == "settings" and "graph.plan_hint" in c["detail"]]
    check(len(line) == 1 and "0.12.0" in line[0], f"ctx doctor does not name the line with 0.12.0: {line}")
    errors = [e for e in log_errors(acc, repo) if e not in baseline]
    check(not errors, f"new errors or warnings in the logs: {errors[:5]}")
    check(config.read_bytes() == kept, "the update changed the settings file")

    # switched on, the brief does work here, so the silence above was the setting
    set_config(repo, "retrieval", "prompt_brief", "true")
    wait_for(brief, "a brief with prompt_brief = true", 60)
    settle(acc, repo)
    return ("no brief and no notice with both off, no warning or error, the file unchanged, ctx doctor names "
            "graph.plan_hint with 0.12.0; with the brief switched on, the same prompt gets one")


def share_both_ways(acc: Box) -> str:
    """`acc` is the teammate who stays on 0.11.0; `peer` works on 0.11.0, updates, and goes on."""
    peer = peer_of(acc)
    new_root, peer.plugin.root = peer.plugin.root, old_code(peer)
    use(acc, old_code(acc))
    bare, a = shared_repo(acc, "team")
    pair_repo(acc, a)
    acc.git(a, "push", "-q", "origin", "main")
    settle(acc, a)
    wait_graph(acc, a)

    # a session on 0.11.0 that gets the plan hint, so its record counts one
    _, a1 = hinted(acc, a, write_plan(acc))
    old_words = "Cap the payment retries at five attempts, the gateway blocks an account after six."
    chat = Chat(acc, a, a1)
    chat.said(old_words)
    chat.commit(old_words, "Cap payment retries at five attempts", {"a1.py": "A = 1\n"})
    chat.end()

    def hints(box: Box, repo: Path) -> int | None:
        return read_json(box.store(repo) / "records" / "sessions" / f"{a1}.json").get("plan_hints")

    check(hints(acc, a) == 1, f"the record of {OLD_TAG} counts {hints(acc, a)} plan hints")
    push_session(acc, a, a1)
    wait_remote(acc, bare, a1, True)

    peer.build_env()
    b = peer.tmp / "team"
    peer.git(peer.tmp, "clone", "-q", str(bare), str(b))
    peer.identify(b)
    peer.ctx(b, "init")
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
    session(acc, a, a2, "Send the ledger export at night, the accountants read it in the morning.", "a2.py",
            "Send the ledger export at night")
    push_session(acc, a, a2)
    quiet(acc, a, "sync")
    wait_remote(acc, bare, a2, True)
    peer.git(b, "pull", "-q", "--no-rebase", "origin", "main")
    quiet(peer, b, "sync")
    for rel, sid in (("a1.py", a1), ("a2.py", a2), ("b1.py", b1), ("b2.py", b2)):
        check(session_of(peer, b, rel) == {sid}, f"the updated clone does not show the session behind {rel}")
    check(hints(peer, b) == 1, f"the updated clone's copy of the record counts {hints(peer, b)} plan hints")
    said = quiet(peer, b, "show", a1)
    check(old_words in said, f"ctx show of the record with plan_hints: {said[:400]}")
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
            f"{len(new['links'])} links and history files, one record with plan_hints among them")


SCENARIOS = [
    Scenario("plan_and_notice", plan_and_notice, False, "a plan is in no notice and is left out of ctx after (§6, §10)"),
    Scenario("no_plan_hint", no_plan_hint, False, f"a plan that got a hint in {OLD_TAG} gets nothing (§4, §10)"),
    Scenario("same_words", same_words, False, f"35 questions: ctx find answers as {OLD_TAG} by words (§5, §10)"),
    Scenario("update_plain", update_plain, False, f"an install of {OLD_TAG} without search by meaning is updated (§8)"),
    Scenario("update_meaning", update_meaning, False, f"an install of {OLD_TAG} after ctx meaning add is updated (§5, §8)"),
    Scenario("update_settings", update_settings, False, "old settings: no warning, notice and brief stay off (§8)"),
    Scenario("share_both_ways", share_both_ways, False, f"one clone on {OLD_TAG}, one updated: records arrive in both directions (§8)"),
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
            print(f"{s.name:18} offline    {s.what}")
        return 0

    chosen, _ = select(SCENARIOS, only, args.no_claude, {})
    for tool in ("git", "uv", "sh"):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    shared = uv_dirs()
    base = Path(tempfile.gettempdir()).resolve()
    if any(base == d or d in base.parents for d in real_config_dirs()):
        sys.exit(f"isolation: the temporary folder {base} is inside the real config folder")
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance13-")).resolve()
    print(f"plugin code: the working tree of {ROOT}, version {plugin_version(ROOT)}\nworking directory: {tmp}\n")

    def make(name: str) -> Box:
        box = make_box(tmp, name, dict(os.environ), shared, 0.0, None)
        copy_tree(box.plugin.root)
        return box

    failed, skipped = [], []

    def report(name: str, status: str, observed: str, seconds: float) -> None:
        {"FAIL": failed, "SKIP": skipped}.get(status, []).append(name)
        print(f"{status:6} {name}  {observed}  ({seconds:.0f}s)", flush=True)

    def workers_ended() -> None:
        try:
            wait_for(lambda: not own_processes(tmp), "the background workers to end", 20)
        except Fail:
            print(f"\nwarning: processes still name {tmp}: {own_processes(tmp)}")

    try:
        together = [s for s in chosen if s.name not in ALONE]
        with ThreadPoolExecutor(max_workers=max(1, len(together))) as pool:
            futures = {pool.submit(run_one, s, make): s.name for s in together}
            for future in as_completed(futures):
                report(futures[future], *future.result())
        for s in chosen:
            if s.name in ALONE:
                workers_ended()
                report(s.name, *run_one(s, make))
    finally:
        workers_ended()
        if args.keep:
            print(f"\nkept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{len(chosen) - len(failed) - len(skipped)} of {len(chosen)} scenarios passed; "
          f"failed: {', '.join(failed) or 'none'}; skipped: {', '.join(skipped) or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
