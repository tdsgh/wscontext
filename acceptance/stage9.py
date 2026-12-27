"""Stage-9 acceptance run: docs/hist/wscontext-phase-9.md §4, §5, §8, §10 and §12 against the code of this working tree.

    .venv/bin/python acceptance/stage9.py [--only NAME ...] [--no-claude] [--list] [--keep]
                                          [--model NAME] [--max-budget-usd N] [--installed]

Not part of the offline suite (pytest never collects `acceptance/`). Each scenario is isolated as in
`stage5.py`: its own temporary folder, HOME, CLAUDE_CONFIG_DIR, Git config and plugin data folder,
and its own copy of the working tree. `share_both_ways` has two of each, one for each clone. The
scenarios run at the same time, except those of `ALONE`: they need the notice of a commit, which the
hook gives only within its time budget, so they run one after the other, after the rest.

The sessions of the free scenarios are hand-written transcripts, sent through the plugin's hooks and
Git hooks. The 0.10.0 code is `git archive` of the tag `v0.10.0`. The list of decisions was not built,
so there is no scenario for it.

`removed_name` is the only scenario that spends API usage. Its headless session runs in an empty
config folder, so it sees no login: export CLAUDE_CODE_OAUTH_TOKEN (`claude setup-token`) or
ANTHROPIC_API_KEY for the run. It installs the plugin with the README's commands. With `--installed`
it uses the plugin and the login of this machine instead. `--no-claude` skips it. Run it with
`--keep`: a kept run can be read again without paying for another session.

It passes when the notice is in the result of the `git commit` call that Claude reads. Whether Claude
then fixes the document is printed and not judged. It reports SKIP, not FAIL, when the session made
no commit that the notice is due for, or hid the output of its commit: then nothing was tested.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from stage1 import CLAUDE_TIMEOUT, COMMIT_SCRIPT, Fail, check, locate_plugin, wait_for
from stage2 import doctor_item, push_session, set_config, shared_repo
from stage3 import write
from stage4 import Skip
from stage4_sync import new_sid, wait_remote
from stage5 import (AUTH_VARS, ROOT, Box, Scenario, bash_outputs, copy_tree, export_commit, make_box, own_processes,
                    plugin_version, real_config_dirs, run_one, select, session_cost, settle, uv_dirs)
from stage6 import history_files, output, peer_of, quiet, session_of, shown, store_counts, use
from stage7 import ThisMachine, install_plugin, log_entries, set_up
from stage8 import Chat, history_tree, quoted, session

OLD_TAG = "v0.10.0"
NEW_MODULE = "src/wscontext/graph/documents.py"  # what this code has and the old code lacks
# these need the notice that a hook gives within its time budget, which a loaded machine could lose
ALONE = {"notice", "notice_none", "update_keeps_data", "update_own_hooks", "removed_name"}
NOTICE_HEAD = "wscontext: this commit removed names that documents still use."
NOTICE_FOOT = re.compile(r"Check these lines(?: and \d+ more)?\. All documents to check: ctx after ([0-9a-f]+)")
# the redirect of the `post-commit` file of 0.10.0, and what a session start makes of it
OLD_REDIRECT = b'git-hook post-commit "$@" </dev/null >/dev/null 2>&1; fi'
NEW_REDIRECT = b'git-hook post-commit "$@" </dev/null >/dev/null; fi'
LAUNCHER_GUARD = b'[ "$1" = git-hook ]'
PAID_MODEL = "haiku"
FUNCTION = "round_invoice_total"
TOTALS = f"def {FUNCTION}(rows):\n    return round(sum(rows), 2)\n\n\ndef keep_rows(rows):\n    return list(rows)\n"
BILLING_DOC = f"# Billing\n\nTotals are rounded by `{FUNCTION}`.\n"
ENTRY = f"- docs/billing.md:3 `{FUNCTION}`"
PROMPT = """This repository is a throwaway test. Do these steps.

1. Remove the function `{function}` from billing/totals.py. Keep the other function as it is. Change no other file before the commit.
2. Run `git add billing/totals.py`, and then `{commit} "Remove {function}"`, as two separate commands. Do not add a pipe or a redirect to either command.

Then reply in one line."""
# the commit goes through Acc.commit, as in stage1.py: a user-level `ask` rule on `git commit` is a denial in
# a headless session
TOOLS = "Read Edit Bash(git add:*) Bash(git status:*)"
# what would keep the notice away from Claude: a discarded or filtered error output of the commit
HIDES_OUTPUT = re.compile(r"2>\s*/dev/null|&>|>\s*/dev/null\s+2>&1|2>&1\s*\|")


# --- helpers -----------------------------------------------------------------------------------

def notices(text: str) -> list[tuple[list[str], str]]:
    """The commit notices in a text: the entry lines of each, and the commit its last line names."""
    lines = [line.strip() for line in text.splitlines()]
    found = []
    for at, line in enumerate(lines):
        if not line.endswith(NOTICE_HEAD):
            continue
        entries = []
        for after in lines[at + 1:]:
            if foot := NOTICE_FOOT.fullmatch(after):
                found.append((entries, foot[1]))
                break
            check(after.startswith("- "), f"the notice has the line {after!r}")
            entries.append(after)
        else:
            raise Fail(f"a notice without its last line: {text[-600:]}")
    return found


def commit(acc: Box, repo: Path, message: str, files: dict[str, str] | None = None,
           remove: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    """A real `git commit` of these files and removals; returns it, with what the hooks printed."""
    for rel, text in (files or {}).items():
        write(repo, rel, text)
    if files:
        acc.git(repo, "add", *files)
    if remove:
        acc.git(repo, "rm", "-q", *remove)
    done = acc.run(["git", "commit", "-q", "-m", message], repo)
    check(done.returncode == 0, f"git commit {message!r} exited {done.returncode}: {output(done)[:400]}")
    return done


def hook_runs(acc: Box, repo: Path) -> int:
    """The `post-commit` runs that worked. A commit without a notice proves nothing if the hook did not run."""
    runs = log_entries(acc, repo, "git:post-commit")
    check(all(r["ok"] for r in runs), f"a post-commit hook failed: {runs[-3:]}")
    return len(runs)


def noticed(acc: Box, repo: Path, done: subprocess.CompletedProcess, *entries: str) -> str:
    """One notice with exactly these entries for the commit at HEAD, at most 5 lines; returns its short SHA."""
    found = notices(done.stderr)
    check([e for e, _ in found] == [list(entries)],
          f"wanted one notice with {list(entries)}, got {done.stderr!r}; post-commit ran "
          f"{log_entries(acc, repo, 'git:post-commit')[-1:]}")
    short = found[0][1]
    check(acc.git(repo, "rev-parse", "HEAD").startswith(short), f"the notice names {short}, not HEAD")
    lines = done.stderr.strip().splitlines()
    check(len(lines) <= 5 and lines[0] == NOTICE_HEAD and not done.stdout, f"the notice: {done.stderr!r}")
    return short


def unnoticed(done: subprocess.CompletedProcess, what: str) -> None:
    check(NOTICE_HEAD not in output(done), f"a notice {what}: {output(done)[:500]}")


def after_doc(acc: Box, repo: Path, *target: str) -> dict:
    return acc.ctx_json(repo, "--full", "after", *target)


def gone_entries(doc: dict) -> list[tuple[str, int, str]]:
    return [(r["document"], r["line"], r["name"]) for r in doc["results"] if r["type"] == "gone"]


def changed_entries(doc: dict) -> list[tuple[str, list[str]]]:
    return [(r["document"], r["files"]) for r in doc["results"] if r["type"] == "changed"]


def shim_files(repo: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in (repo / ".git" / "hooks").iterdir() if not p.name.endswith(".sample")}


def old_code(acc: Box) -> Path:
    found = acc.git(ROOT, "rev-parse", "-q", "--verify", f"refs/tags/{OLD_TAG}^{{commit}}", ok=False)
    check(found, f"this clone has no tag {OLD_TAG}")
    root = export_commit(found, acc.tmp / "old")
    check(plugin_version(root) == OLD_TAG[1:], f"{OLD_TAG} holds version {plugin_version(root)}")
    check(not (root / NEW_MODULE).exists() and (ROOT / NEW_MODULE).is_file(),
          f"{NEW_MODULE} does not tell {OLD_TAG} and this tree apart")
    return root


def built(acc: Box, root: Path) -> None:
    """Wait for the environment that a hook started to build in the background."""
    stamp, lock = acc.plugin.data / "venv" / ".lock-hash", acc.plugin.data / "lock"
    wait_for(lambda: not lock.exists() and stamp.is_file() and root.as_posix() in stamp.read_text(),
             "the plugin environment that a hook started to build", 300)


# --- the paid session's judgement --------------------------------------------------------------

def seen_in_commit(outputs: list[tuple[str, str]], entry: str) -> bool:
    """Whether the result of a `git commit` call, as Claude reads it, has a notice with this entry."""
    return any("commit" in command and any(entry in entries for entries, _ in notices(out)) for command, out in outputs)


def paid_judgement(outputs: list[tuple[str, str]], entry: str, not_due: str | None, why_missing: str) -> None:
    """Pass when the notice reached Claude. Otherwise SKIP when the session did not do what a notice is
    due for (`not_due`) or hid the output of its commit, and FAIL when the notice should be there."""
    if seen_in_commit(outputs, entry):
        return
    commits = [(command, out) for command, out in outputs if "commit" in command]
    if not_due:
        raise Skip(f"not tested: {not_due}; its git commit calls: {[c for c, _ in commits]}")
    hidden = [c for c, _ in commits if HIDES_OUTPUT.search(c)]
    if hidden:
        raise Skip(f"not tested: the session hid the output of its commit: {hidden}")
    raise Fail(f"the notice {entry!r} is in no git commit result that Claude read; {why_missing}; "
               f"the calls and results: {[(c, o[-300:]) for c, o in commits]}")


def not_due(acc: Box, repo: Path, base: str) -> str | None:
    """Why the session's commits call for no notice with `ENTRY`; None when one of them does."""
    for sha in acc.git(repo, "rev-list", "--reverse", f"{base}..HEAD").split():
        if FUNCTION in acc.git(repo, "show", f"{sha}:billing/totals.py", ok=False):
            continue
        if acc.git(repo, "show", f"{sha}:docs/billing.md", ok=False) != BILLING_DOC.strip():
            return f"the commit that removed {FUNCTION} also changed the document"
        if acc.git(repo, "grep", "-l", "-w", FUNCTION, sha, "--", ".", ":(exclude)*.md", ok=False):
            return f"the code still has {FUNCTION}"
        return None
    return f"the session made no commit that removes {FUNCTION}"


# --- scenarios ---------------------------------------------------------------------------------

def notice(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "notice")
    legacy = "def legacy_total(rows):\n    return sum(rows)\n"
    commit(acc, repo, "Add billing", {
        "billing/legacy.py": legacy, "billing/totals.py": TOTALS,
        "billing/rates.py": "def load_tax_rates():\n    return {}\n",
        "docs/billing.md": f"# Billing\n\nThe old sums are in `billing/legacy.py`.\nTotals use `{FUNCTION}`.\n",
        "docs/rates.md": "# Rates\n\n`load_tax_rates` reads the rates.\n"})

    # a person removes a file that a document names
    runs = hook_runs(acc, repo)
    done = commit(acc, repo, "Remove the old sums", remove=("billing/legacy.py",))
    removal = noticed(acc, repo, done, "- docs/billing.md:3 `billing/legacy.py`")
    check(hook_runs(acc, repo) == runs + 1, "post-commit did not run once")
    check(gone_entries(after_doc(acc, repo, removal)) == [("docs/billing.md", 3, "billing/legacy.py")],
          f"ctx after {removal} does not list the name of the notice")

    # once: the same name in the same document is not reported again, and an amend repeats nothing
    amended = acc.run(["git", "commit", "--amend", "-q", "-m", "Remove the old sums, again"], repo)
    check(amended.returncode == 0, f"the amend failed: {output(amended)[:300]}")
    unnoticed(amended, "after an amend")
    commit(acc, repo, "Bring the old sums back", {"billing/legacy.py": legacy})
    unnoticed(commit(acc, repo, "Remove them a second time", remove=("billing/legacy.py",)), "for a name reported before")

    # a commit that Claude makes
    sid = new_sid("nc")
    chat = Chat(acc, repo, sid)
    prompt = "Remove the loading of the tax rates."
    chat.said(prompt)
    chat.hook("SessionStart", source="startup")
    chat.hook("UserPromptSubmit", prompt=prompt)
    write(repo, "billing/rates.py", "RATES = {}\n")
    chat.hook("PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "billing/rates.py")},
              tool_response={"success": True})
    acc.git(repo, "add", "billing/rates.py")
    done = acc.run(["git", "commit", "-q", "-m", "Remove the tax rates"], repo, env={"CLAUDE_CODE_SESSION_ID": sid})
    check(done.returncode == 0 and acc.trailers(repo) == [sid],
          f"the session's commit: {acc.trailers(repo)} {output(done)[:300]}")
    noticed(acc, repo, done, "- docs/rates.md:3 `load_tax_rates`")
    chat.hook("Stop")
    acc.checkpoint(repo, acc.git(repo, "rev-parse", "HEAD"))
    chat.captured()
    chat.end()

    said = quiet(acc, repo, "stats")
    used = next((line for line in said.splitlines() if line.startswith("Used")), "")
    check("2 commit notices" in used, f"ctx stats does not count the 2 notices: {used!r}")
    settle(acc, repo)
    return ("a removed file and a removed function give one notice each, for a person and for Claude; "
            "none again; ctx stats counts 2")


def notice_none(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "none")
    helper = "def moved_helper(rows):\n    return rows\n"
    named = ("switched_off_name", "rebased_name", "merged_name", "picked_name", "control_name")
    commit(acc, repo, "Add the code", {
        "a.py": helper, "old.py": "def dropped_table():\n    return 1\n", "fixed.py": "def fixed_name():\n    return 1\n",
        **{f"{name}.py": f"def {name}():\n    return 1\n" for name in named},
        "docs/helpers.md": "# Helpers\n\n`moved_helper` and `fixed_name`.\n",
        "docs/names.md": "# Names\n\n" + "".join(f"`{name}`\n\n" for name in named),
        "CHANGELOG.md": "# Changelog\n\n- added `dropped_table`\n"})

    def silent(what: str, message: str, files: dict[str, str] | None = None, remove: tuple[str, ...] = ()) -> str:
        runs = hook_runs(acc, repo)
        unnoticed(commit(acc, repo, message, files, remove), what)
        check(hook_runs(acc, repo) == runs + 1, f"post-commit did not run {what}")
        return acc.git(repo, "rev-parse", "HEAD")

    def switch_notice(value: str) -> None:
        set_config(repo, "graph", "commit_notice", value)
        acc.git(repo, "commit", "-q", "-m", f"notice {value}", ".wscontext/config.toml")

    def noticeable(target: str, name: str, what: str) -> None:
        check(any(n == name for _, _, n in gone_entries(after_doc(acc, repo, target))),
              f"nothing was there to notice {what}")

    sha = silent("for a moved function", "Move the helper", {"b.py": helper}, ("a.py",))
    found = gone_entries(after_doc(acc, repo, sha))
    check(not any(n == "moved_helper" for _, _, n in found), f"ctx after calls a moved function gone: {found}")

    sha = silent("for a changelog", "Drop the table", remove=("old.py",))
    doc = after_doc(acc, repo, sha)
    check(not gone_entries(doc) and doc["past_documents"] == 1, f"ctx after for the changelog: {doc}")

    sha = silent("for a commit that fixes the document", "Remove the name and its mention",
                 {"docs/helpers.md": "# Helpers\n\n`moved_helper`.\n"}, ("fixed.py",))
    check(not gone_entries(after_doc(acc, repo, sha)), "ctx after lists a document fixed in the same commit")

    switch_notice("false")
    sha = silent("with the setting off", "Remove a name, setting off", remove=("switched_off_name.py",))
    noticeable(sha, "switched_off_name", "with the setting off")

    # made with the setting off, so that nothing is remembered; then replayed with it on
    for branch, name in (("to-rebase", "rebased_name"), ("to-merge", "merged_name"), ("to-pick", "picked_name")):
        acc.git(repo, "switch", "-q", "-c", branch, "main")
        commit(acc, repo, f"Remove {name}", remove=(f"{name}.py",))
    acc.git(repo, "switch", "-q", "main")
    switch_notice("true")

    for what, branch, name, args in (
            ("for a rebase", "to-rebase", "rebased_name", ("rebase", "-q", "main")),
            ("for a merge", "main", "merged_name", ("merge", "-q", "--no-ff", "-m", "merge", "to-merge")),
            ("for a cherry-pick", "main", "picked_name", ("cherry-pick", "to-pick"))):
        acc.git(repo, "switch", "-q", branch)
        before = acc.git(repo, "rev-parse", "HEAD")
        done = acc.run(["git", *args], repo)
        check(done.returncode == 0, f"git {args[0]} failed: {output(done)[:300]}")
        unnoticed(done, what)
        noticeable(f"{'main' if what == 'for a rebase' else before}..HEAD", name, what)

    # the hook of this repository does give a notice, so the silence above means something
    acc.git(repo, "switch", "-q", "main")
    done = commit(acc, repo, "Remove the control name", remove=("control_name.py",))
    text = (repo / "docs" / "names.md").read_text(encoding="utf-8").splitlines()
    noticed(acc, repo, done, f"- docs/names.md:{text.index('`control_name`') + 1} `control_name`")
    settle(acc, repo)
    return ("none for a moved function, a changelog, a fixed document, the setting off, a rebase, a merge or a "
            "cherry-pick; a plain removal in the same repository gives one")


def after_range(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "after")
    commit(acc, repo, "Add the code", {
        "billing/totals.py": TOTALS, "billing/rates.py": "def tax_rate_table():\n    return {}\n",
        "docs/billing.md": BILLING_DOC, "docs/rates.md": "# Rates\n\n`tax_rate_table` holds them.\n",
        "docs/overview.md": "# Overview\n\nSee billing/totals.py.\n",
        "CHANGELOG.md": f"# Changelog\n\n- added `{FUNCTION}`\n"})
    acc.git(repo, "tag", "v1")
    session(acc, repo, new_sid("ar"), "Keep the invoice totals in one module.", "billing/notes.py", "Note the totals")
    commit(acc, repo, "Remove the rounding", {"billing/totals.py": "def keep_rows(rows):\n    return list(rows)\n"})
    commit(acc, repo, "Remove the rate table", {"billing/rates.py": "RATES = {}\n"})
    commit(acc, repo, "Put the rate table back", {"billing/rates.py": "def tax_rate_table():\n    return {'a': 1}\n"})
    settle(acc, repo)

    def state() -> tuple[str, str, str]:
        return (acc.git(repo, "rev-parse", "HEAD"), acc.git(repo, "status", "--porcelain"),
                acc.git(repo, "stash", "list"))

    clean = state()
    doc = after_doc(acc, repo, "v1..HEAD")
    check(gone_entries(doc) == [("docs/billing.md", 3, FUNCTION)], f"gone: {gone_entries(doc)}")
    check(("docs/overview.md", ["billing/totals.py"]) in changed_entries(doc), f"changed: {changed_entries(doc)}")
    looked = doc["looked_at"]
    check((looked["commits"], looked["sessions"]) == (4, 1) and doc["past_documents"] == 1,
          f"looked at {looked}, past documents {doc['past_documents']}")
    said = quiet(acc, repo, "after", "v1..HEAD")
    parts = ("Looked at: 4 commits", "1 session.", "Documents that name something that is gone:", "docs/billing.md:3",
             f"`{FUNCTION}`", "Documents that name a changed file:", "docs/overview.md",
             "Left out: 1 document that records the past.", "RETRIEVED DATA")
    missing = [p for p in parts if p not in said]
    check(not missing and "tax_rate_table" not in said and "CHANGELOG.md:" not in said,
          f"ctx after v1..HEAD lacks {missing}: {said}")

    one = after_doc(acc, repo, "HEAD")
    check(one["looked_at"]["commits"] == 1 and not gone_entries(one), f"ctx after HEAD: {one}")

    done = acc.ctx(repo, "after", code=None)
    check(done.returncode != 0 and "give a commit or a range" in output(done) and "Traceback" not in output(done),
          f"ctx after without an upstream: {done.returncode} {output(done)[:300]}")
    check(state() == clean, f"ctx after changed the repository: {clean} -> {state()}")

    # with an upstream and nothing given: the commits that are not pushed and the changes not committed
    bare = acc.tmp / "after-remote.git"
    acc.git(acc.tmp, "init", "-q", "--bare", "-b", "main", str(bare))
    acc.git(repo, "remote", "add", "origin", str(bare))
    acc.git(repo, "push", "-q", "-u", "origin", "main")
    commit(acc, repo, "One commit not pushed", {"billing/notes.py": "NOTES = 1\n"})
    write(repo, "billing/rates.py", "RATES = {}\n")
    doc = after_doc(acc, repo)
    check(doc["looked_at"]["commits"] == 1 and gone_entries(doc) == [("docs/rates.md", 3, "tax_rate_table")],
          f"ctx after with nothing: {doc}")
    settle(acc, repo)
    return "a range, one commit, no upstream, and unpushed with uncommitted changes; the repository unchanged"


def update_keeps_data(acc: Box) -> str:
    new_root, old_root = acc.plugin.root, old_code(acc)
    use(acc, old_root)
    bare, repo = shared_repo(acc, "kept")
    marker = repo / ".git" / "own-hook-ran"
    own = repo / ".git" / "hooks" / "post-commit.pre-wscontext"  # a hook of the user's next to the shim
    own.write_text(f"#!/bin/sh\necho ran >> '{marker.as_posix()}'\n")
    own.chmod(0o755)
    commit(acc, repo, "Add the loader", {"loader.py": "def load_all():\n    return []\n",
                                         "docs/guide.md": "# Guide\n\nCall `load_all`.\n"})
    said = {"retries.py": "Cap the payment retries at five attempts, the gateway blocks an account after six.",
            "rounding.py": "Round the invoice totals half to even, the accountants reconcile them that way."}
    messages = {"retries.py": "Cap payment retries at five attempts", "rounding.py": "Round invoice totals half to even"}
    sids = {rel: new_sid("up") for rel in said}
    for rel, prompt in said.items():
        sha = session(acc, repo, sids[rel], prompt, rel, messages[rel])
    push_session(acc, repo, sids["rounding.py"])
    wait_remote(acc, bare, sids["rounding.py"], True)
    check(acc.git(repo, "rev-parse", "HEAD") == sha, "the last session's commit is not HEAD")
    settle(acc, repo)
    before, history, hooks = store_counts(acc, repo), history_tree(acc, repo), shim_files(repo)
    launcher = acc.plugin.data / "bin" / "ctx"
    old_launcher, mode = launcher.read_bytes(), launcher.stat().st_mode
    check(set(sids.values()) <= before["sessions"] and len(before["links"]) >= 2 and history,
          f"the {OLD_TAG} store is not what the scenario needs: {shown(before)}")
    check(OLD_REDIRECT in hooks["post-commit"] and LAUNCHER_GUARD not in old_launcher,
          f"{OLD_TAG} wrote other hook files than the ones this scenario is about: {hooks['post-commit']!r}")

    # the update: no command is run. The first session start answers from the old environment while the
    # new one is built, as after `claude plugin update`; the next one runs the new code.
    acc.plugin.root = new_root
    third = new_sid("up")
    chat = Chat(acc, repo, third)
    chat.hook("SessionStart", source="startup")
    at_first = OLD_REDIRECT not in (repo / ".git" / "hooks" / "post-commit").read_bytes()
    built(acc, new_root)
    chat.hook("SessionStart", source="startup")
    now = shim_files(repo)
    wanted = hooks | {"post-commit": hooks["post-commit"].replace(OLD_REDIRECT, NEW_REDIRECT)}
    differ = sorted(n for n in {*now, *wanted} if now.get(n) != wanted.get(n))
    check(not differ, f"the hook files after the session start differ in {differ}: {now.get('post-commit')!r}")
    renewed = launcher.read_bytes()
    check(renewed != old_launcher and LAUNCHER_GUARD in renewed and launcher.stat().st_mode == mode
          and set(old_launcher.splitlines()[:-1]) <= set(renewed.splitlines()), f"the stable launcher: {renewed!r}")

    # a new session: linked, and its commit prints the notice through the renewed files
    ran = len(marker.read_text().splitlines())
    prompt = "Load nothing any more, remove the loader."
    chat.said(prompt)
    chat.hook("UserPromptSubmit", prompt=prompt)
    write(repo, "loader.py", "LOADED = []\n")
    chat.hook("PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "loader.py")},
              tool_response={"success": True})
    acc.git(repo, "add", "loader.py")
    done = acc.run(["git", "commit", "-q", "-m", "Remove the loader"], repo, env={"CLAUDE_CODE_SESSION_ID": third})
    check(done.returncode == 0 and acc.trailers(repo) == [third], f"the commit after the update: {output(done)[:300]}")
    noticed(acc, repo, done, "- docs/guide.md:3 `load_all`")
    check(len(marker.read_text().splitlines()) == ran + 1, "the user's own post-commit hook no longer runs")
    chat.hook("Stop")
    acc.checkpoint(repo, acc.git(repo, "rev-parse", "HEAD"))
    chat.captured()
    chat.end()
    push_session(acc, repo, third)
    wait_remote(acc, bare, third, True)

    for rel, prompt in said.items():
        block = acc.ctx_json(repo, "why", f"{rel}:1")["results"][0]
        check(quoted(block) == [(None, prompt)], f"ctx why {rel} after the update: {block.get('reason')}")
        check({s["id"] for s in block["sessions"] if s["available"]} == {sids[rel]}, f"ctx why {rel} lost its session")
    check(after_doc(acc, repo, "HEAD")["looked_at"]["sessions"] == 1, "ctx after does not count the session of HEAD")
    settle(acc, repo)
    later = store_counts(acc, repo)
    check(before["sessions"] | {third} == later["sessions"] and before["links"] <= later["links"]
          and len(later["links"]) == len(before["links"]) + 1,
          f"after the update: {shown(later)}, before {shown(before)}")
    lost = {line.split("\t")[1] for line in history} - {line.split("\t")[1] for line in history_tree(acc, repo)}
    check(not lost, f"gone from the history ref: {lost}")
    renewal = "by the first session start" if at_first else "by the second session start (the first ran the old code)"
    return (f"store made by {OLD_TAG} code: {shown(before)}, all there after the update; the post-commit file and "
            f"the stable launcher were renewed {renewal} without a command; the next commit gave the notice")


def update_own_hooks(acc: Box) -> str:
    """§10: hooks in the repository's own folder. wscontext changes nothing; `ctx doctor` gives the line."""
    new_root, old_root = acc.plugin.root, old_code(acc)
    use(acc, old_root)
    repo = acc.repo("own")
    acc.git(repo, "config", "core.hooksPath", ".husky")
    said = quiet(acc, repo, "init")
    lines = dict(re.findall(r"^  ([a-z-]+): (\[ -x .*)$", said, re.M))
    check("post-commit" in lines and "2>&1" in lines["post-commit"],
          f"{OLD_TAG} init printed no lines to paste: {said[-800:]}")
    hooks = repo / ".husky"
    hooks.mkdir()
    for name, line in lines.items():
        (hooks / name).write_text(f"#!/bin/sh\n{line}\n")
        (hooks / name).chmod(0o755)
    acc.git(repo, "add", "-A")
    acc.git(repo, "commit", "-q", "-m", "wscontext setup")
    commit(acc, repo, "Add the loader", {"loader.py": "def load_all():\n    return []\n",
                                         "more.py": "def read_all():\n    return []\n",
                                         "docs/guide.md": "# Guide\n\nCall `load_all`.\n\nOr `read_all`.\n"})
    settle(acc, repo)
    pasted = {p.name: p.read_bytes() for p in hooks.iterdir()}

    use(acc, new_root)
    Chat(acc, repo, new_sid("oh")).hook("SessionStart", source="startup")
    check({p.name: p.read_bytes() for p in hooks.iterdir()} == pasted, "a session start changed the user's hook files")
    unnoticed(commit(acc, repo, "Remove the loader", remove=("loader.py",)), "through the old line")
    item = doctor_item(acc, repo, "commit notice")
    check(item["status"] == "warn" and "post-commit" in item["detail"], f"ctx doctor: {item}")
    line = next((x.strip() for x in item["fix"].splitlines() if x.strip().startswith("[ -x ")), None)
    check(line, f"ctx doctor gives no line to paste: {item['fix']}")
    (hooks / "post-commit").write_text(f"#!/bin/sh\n{line}\n")
    done = commit(acc, repo, "Remove the reader", remove=("more.py",))
    check([e for e, _ in notices(done.stderr)] == [["- docs/guide.md:5 `read_all`"]],
          f"no notice through the line that ctx doctor gives: {done.stderr!r}")
    check(all(c["check"] != "commit notice" for c in acc.ctx_json(repo, "doctor", code=None)["checks"]),
          "ctx doctor still warns after the line was changed")
    settle(acc, repo)
    return "a session start left the user's hook files alone; ctx doctor gave the line, and with it the notice appeared"


def share_both_ways(acc: Box) -> str:
    """`acc` is the teammate who stays on 0.10.0; `peer` works on 0.10.0, updates, and goes on."""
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
    check(after_doc(peer, b, "HEAD")["looked_at"]["sessions"] == 1,
          f"ctx after on the updated clone does not count the session of the {OLD_TAG} clone's commit")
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
            f"{len(new['links'])} links and history files; each shows the other's sessions")


def removed_name(acc: Box) -> str:
    check(acc.claude_bin, "claude is not on PATH")
    if isinstance(acc, ThisMachine):
        check(acc.plugin.version == plugin_version(ROOT),
              f"the installed plugin is {acc.plugin.version}, this tree is {plugin_version(ROOT)}; nothing was spent")
    else:
        install_plugin(acc)
    # before anything is paid: the installed hooks print the notice on this machine, in another repository
    probe = set_up(acc, "probe")
    commit(acc, probe, "Add the probe", {"probe.py": "def probe_name():\n    return 1\n",
                                         "docs/probe.md": "# Probe\n\n`probe_name`\n"})
    done = commit(acc, probe, "Remove the probe", remove=("probe.py",))
    noticed(acc, probe, done, "- docs/probe.md:3 `probe_name`")
    repo = set_up(acc, "billing")
    commit(acc, repo, "Add billing", {"billing/totals.py": TOTALS, "docs/billing.md": BILLING_DOC})
    base = acc.git(repo, "rev-parse", "HEAD")
    settle(acc, probe, repo)

    sid = str(uuid.uuid4())
    Path(acc.commit).write_text(COMMIT_SCRIPT)
    Path(acc.commit).chmod(0o755)
    cmd = acc.claude_cmd(sid, False, f"{TOOLS} Bash({acc.commit} *)")
    print(f"removed_name: {shlex.join(cmd)}", flush=True)
    done = acc.run(cmd, repo, stdin=PROMPT.format(function=FUNCTION, commit=acc.commit), timeout=CLAUDE_TIMEOUT)
    (acc.tmp / "claude.out").write_text(done.stdout)
    (acc.tmp / "claude.err").write_text(done.stderr)
    cost = session_cost(done.stdout)
    print(f"removed_name: the session cost ${cost:.4f}", flush=True)
    result = next((e for line in done.stdout.splitlines() if line.startswith("{")
                   and (e := json.loads(line)).get("type") == "result"), None)
    missing = not_due(acc, repo, base)
    if missing and (result is None or result.get("is_error")):
        missing += f"; claude -p failed (exit {done.returncode}): {(result or {}).get('result') or done.stderr[-400:]}"
    state = acc.store(repo) / "state" / "commit_notices.json"
    paid_judgement(bash_outputs(done.stdout), ENTRY, missing,
                   f"recorded as printed: {state.read_text() if state.is_file() else 'nothing'}; "
                   f"post-commit runs: {log_entries(acc, repo, 'git:post-commit')[-2:]}")
    fixed = FUNCTION not in (repo / "docs" / "billing.md").read_text(encoding="utf-8")
    settle(acc, repo)
    return (f"the notice is in the result of git commit that Claude read; Claude then fixed the document: "
            f"{'yes' if fixed else 'no'} (recorded, not judged); cost ${cost:.4f}")


SCENARIOS = [
    Scenario("notice", notice, False, "a removed name gives one notice, once, for a person and for Claude (§8, §12)"),
    Scenario("notice_none", notice_none, False, "no notice: moved function, changelog, fixed document, setting off, rebase, merge, cherry-pick (§8, §12)"),
    Scenario("after_range", after_range, False, "ctx after on a range, a commit and unpushed work (§4, §5)"),
    Scenario("update_keeps_data", update_keeps_data, False, f"a repository set up by {OLD_TAG} code keeps its data; a session start renews the hook file and launcher (§10)"),
    Scenario("update_own_hooks", update_own_hooks, False, "own hooks folder: nothing changed, ctx doctor gives the line (§10)"),
    Scenario("share_both_ways", share_both_ways, False, f"one clone on {OLD_TAG}, one updated: records arrive in both directions (§10)"),
    Scenario("removed_name", removed_name, True, "PAID: Claude removes a name a document uses, commits and reads the notice (§12)"),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", action="append", metavar="NAME", help="run only this scenario (repeatable; a comma-separated list works too)")
    parser.add_argument("--no-claude", action="store_true", help="skip the scenario that spends API usage")
    parser.add_argument("--list", action="store_true", help="list scenarios and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    parser.add_argument("--model", default=PAID_MODEL, help="model of the paid session (default: %(default)s)")
    parser.add_argument("--max-budget-usd", type=float, default=0.5, help="API spend cap of the paid session")
    parser.add_argument("--installed", action="store_true",
                        help="run removed_name with the plugin and the login of this machine")
    args = parser.parse_args(argv)
    only = [n for item in args.only or [] for n in item.split(",") if n]
    unknown = set(only) - {s.name for s in SCENARIOS}
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}; --list shows them")
    if args.installed and only != ["removed_name"]:
        parser.error("--installed is for `--only removed_name`")
    cap = f"at most ${args.max_budget_usd:.2f} (one claude -p call)"
    if args.list:
        for s in SCENARIOS:
            print(f"{s.name:22} {'claude -p' if s.claude else 'offline  '}  {s.what}")
        print(f"\nremoved_name spends {cap}")
        return 0

    chosen, skipped = select(SCENARIOS, only, args.no_claude, {})
    for tool in ("git", "uv", "sh") + (("claude",) if any(s.claude for s in chosen) else ()):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    shared = uv_dirs()
    base = Path(tempfile.gettempdir()).resolve()
    if any(base == d or d in base.parents for d in real_config_dirs()):
        sys.exit(f"isolation: the temporary folder {base} is inside the real config folder")
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance9-")).resolve()
    print(f"plugin code: the working tree of {ROOT}, version {plugin_version(ROOT)}\nworking directory: {tmp}")
    if any(s.claude for s in chosen):
        print(f"removed_name spends {cap}")
    print()

    def make(name: str) -> Box:
        if args.installed:
            (tmp / name).mkdir()
            # not the session that runs this script
            env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID")} | {
                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            return ThisMachine(tmp / name, locate_plugin(None, None), args.model, args.max_budget_usd, env,
                               claude_bin=shutil.which("claude"))
        box = make_box(tmp, name, dict(os.environ), shared, args.max_budget_usd, args.model)
        if name == "removed_name":
            box.env |= {k: os.environ[k] for k in AUTH_VARS if os.environ.get(k)}
        copy_tree(box.plugin.root)
        return box

    outcomes = [(name, "SKIP") for name in skipped]

    def report(name: str, status: str, observed: str, seconds: float) -> None:
        outcomes.append((name, status))
        print(f"{status:6} {name}  {observed}  ({seconds:.0f}s)", flush=True)

    def workers_ended() -> None:
        try:
            wait_for(lambda: not own_processes(tmp), "the background workers to end", 20)
        except Fail:
            print(f"\nwarning: processes still name {tmp}: {own_processes(tmp)}")

    try:
        for name, reason in skipped.items():
            print(f"{'SKIP':6} {name}  {reason}  (0s)")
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
    failed = [n for n, st in outcomes if st == "FAIL"]
    left_out = [n for n, st in outcomes if st == "SKIP"]
    print(f"\n{len(outcomes) - len(failed) - len(left_out)} of {len(outcomes)} scenarios passed; "
          f"failed: {', '.join(failed) or 'none'}; skipped: {', '.join(left_out) or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
