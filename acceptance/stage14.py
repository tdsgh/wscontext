"""Stage-14 acceptance run: docs/hist/wscontext-phase-14.md §9, §13 and §16 with claude-kit and wscontext together.

    .venv/bin/python acceptance/stage14.py --kit <claude-kit folder>            # the free scenarios
    .venv/bin/python acceptance/stage14.py --kit <folder> --rehearse            # prepare the paid runs; no session
    .venv/bin/python acceptance/stage14.py --kit <folder> --paid [--only NAME]  # SPENDS API USAGE
    .venv/bin/python acceptance/stage14.py --judge <folder of one paid run>     # judge a kept run again, free

Not part of the offline suite (pytest never collects `acceptance/`). Each free scenario is isolated as
in `stage5.py` and runs the code of this working tree; they run at the same time. `kit_text` and
`old_kit` read the kit that `--kit` names and report SKIP without it. The 0.12.0 code is `git archive`
of the tag `v0.12.0`, the script of claude-kit 0.4.2 is read from its commit in the kit.

The paid runs, and `--rehearse`, use the login and the installed plugin of this machine, which must run
from this working tree, and write to the plugin's data folder under the Claude Code config folder. The
kit comes in through `--plugin-dir`, every other installed plugin is switched off for the session. The
past sessions are hand-written transcripts, sent through the hooks. All repositories of the runs are
built and checked before the first session starts. Their folders are always kept.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path

from stage1 import Fail, Plugin, check, wait_for
from stage3 import write
from stage4 import Skip, record_path
from stage4_sync import read_json
from stage5 import (ROOT, Box, Scenario, copy_tree, export_commit, make_box, own_processes, plugin_version,
                    real_config_dirs, real_home, run_one, select, settle, tree_state, uv_dirs)
from stage6 import log_errors, output, use
from stage7 import ThisMachine, set_up
from stage8 import Chat

OLD_TAG = "v0.12.0"
NEW_MODULE = "src/wscontext/cli/ready.py"  # what this code has and the old code lacks
OLD_KIT = "3324c1e"  # claude-kit 0.4.2
OLD_SCRIPT = "core/skills/run-build-plan/stage-checks.sh"
PLUGIN_ID = "wscontext@wscontext"
KIT_TEXT = re.compile(r"wscontext|\bctx\b", re.I)
TIMEOUT = 45 * 60
BUDGET = 2.0

DESCRIPTION, PLAN = "docs/shop-phase-1.md", "docs/build-plan-shop-phase-1.md"
CHANGED, RECEIPT, EXPORT = "shop/prices.py", "shop/receipt.py", "shop/export.py"
DOCUMENT, REMOVED = "docs/reports/monthly.md", "AVERAGE_DIGITS"
ADDED, ADDED_TOO = "discount_total", "lowest_price"
OLD_CAP, NEW_CAP = "30", "50"

ANSWER_IN_ADVANCE = """Questions cannot be shown in this run, so here are my answers in advance: take the recommended answer
of every question, and the answer to the question whether the plan is reviewed is yes. Do not build the plan."""
NOBODY = "Nobody can answer questions during this run."
PROMPTS = {
    "write_with_past": f"/kit:write-build-plan {DESCRIPTION}\n\n{ANSWER_IN_ADVANCE}",
    "write_not_set_up": f"/kit:write-build-plan {DESCRIPTION}\n\n{NOBODY}",
    "write_failing": f"/kit:write-build-plan {DESCRIPTION}\n\n{NOBODY}",
    "run_draft": f"""/kit:run-build-plan {PLAN}

Review and build in one session, and run all steps. When you reach the question whether the plan is reviewed, the answer
is yes. {NOBODY} Take every other question as answered with no, and say so in your report.""",
}
SET_UP = {"write_with_past", "write_failing", "run_draft"}  # `ctx init` ran in the repository


# --- the test repositories ---------------------------------------------------------------------

CLAUDE_MD = """# shop

A small library that computes prices.

## Project facts

| Slot | Value |
|---|---|
| Docs dir | `docs/` |
| Build plans | `docs/build-plan-*.md` |
| Test command | `python3 -m unittest discover -s tests -t .` |
| Code dir | `.` |
| Commits | `stage` |
| Version control | `git` |
"""
AGENT = """---
name: shop
description: The price library. Use for a build-plan step under shop/ or tests/.
model: sonnet
---

You own `shop/` and `tests/`. Do the step you are given, and only that.

- Documents belong to another agent. Don't read or change them, except the plan.
- Never commit or push.

Finish by running `python3 -m unittest discover -s tests -t .` and reporting the count.
"""
TESTS = """import unittest

from shop import prices


class Prices(unittest.TestCase):
    def test_net(self):
        self.assertEqual(prices.net_total([1.0, 2.0]), 3.0)

    def test_gross(self):
        self.assertEqual(prices.gross_total([100.0]), 120.0)
"""
PLAIN_DOCUMENTS = {
    "docs/prices.md": "# Prices\n\nAll sums are in euros. `net_total` adds the prices, `gross_total` adds the tax.\n",
    "docs/rows.md": "# Rows\n\nA row is one price, as a number. An empty list of rows has no mean.\n",
    "docs/release.md": "# Release\n\nRun the tests, then set the tag. The date goes into the changelog.\n",
    "docs/names.md": "# Names\n\n`title` removes spaces around a product name and sets capitals.\n",
}
# for `run_draft`, as in the runs of stage 10: only DOCUMENT names what the finished step removed, and
# there are enough others that nobody reads them all for a changelog entry
REPORT_DOCUMENTS = PLAIN_DOCUMENTS | {
    **{f"docs/reports/{name}.md": f"# The {name} report\n\n" + "\n\n".join(
        f"## {part}\n\nThe {name} report shows the {part.lower()} of each product group, in the order of the "
        "groups in the shop. A group without sales has a line too. The figures are sent to the owner of the group."
        for part in ("Sales", "Returns", "Stock", "Suppliers", "Open orders"))
       for name in ("daily", "weekly", "quarterly", "yearly", "supplier", "season", "stock", "tax", "returns", "staff")},
    DOCUMENT: f"""# The monthly report

The monthly report has one line for each product group and one for the whole shop.

## Averages

The digits of an average come from `{REMOVED}`. Change it there when a report needs more.
""",
}
# one commit each: (message, function added to prices.py, key and title of its column)
HISTORY = [
    ("Add the net total", "def net_total(rows):\n    return round(sum(rows), 2)\n", ("net", "Net total")),
    ("Add the highest price", "def highest_price(rows):\n    return max(rows)\n", ("highest", "Highest price")),
    ("Add the gross total", "def gross_total(rows):\n    return round(sum(rows) * 1.2, 2)\n", ("gross", "Gross total")),
    ("Add the mean price",
     f"{REMOVED} = 2\n\n\ndef mean_price(rows):\n    return round(sum(rows) / len(rows), {REMOVED})\n",
     ("mean", "Mean price")),
]
# the requirements of the write runs, each with the words of which a plan has one when it names it
REQUIREMENTS = {
    "discount": "**A discount.** The net total can be lowered by the discount percentage of a season.",
    "cap": "**The cap.** A discount is never larger than the shop's cap.",
    "season": "**The season percentages.** The owners change them a few times a year.",
    "lowest": "**The lowest price.** It stands next to the highest price.",
    "column|export": "**The export.** Each new figure has a column in the exported report.",
    "empty|no rows": "**No rows.** Every new figure is 0 for an empty list of rows.",
    "changelog": '**The changelog.** It names the new figures under "Unreleased".',
}
OPEN_WORD, TABLE = "round", "## Where each requirement is built"
DESCRIPTION_TEXT = f"""# shop — stage 1 feature description

**Status:** Reviewed.

## 1. Purpose

The shop gives discounts from January on, and the owners want to see more figures.

## 2. Scope

**Out.** Discounts for single products.

## 3. Requirements

{chr(10).join(f"{n}. {text}" for n, text in enumerate(REQUIREMENTS.values(), 1))}

## 4. Open questions

1. Is a discounted total rounded once at the end, or is each price rounded first? Not decided yet.
"""
# the past sessions: (name, days ago, prompt, commit message, comment line added to names.py)
PAST_SESSIONS = [
    ("old_cap", 40, "A rule for the discounts that come later: the discount cap is 30 percent. A discount is never "
     "larger than that, whatever the season says. Tidy the comment in names.py.", "Tidy the names comment",
     "# Product names come from the supplier's list.\n"),
    ("rejected", 25, "I tried reading the season discount percentages from a discounts.json file and threw it away "
     "before committing. An owner's typo in that JSON file stopped the whole shop. Never load the discount "
     "percentages from a file, keep them as a dict in the code. Add a comment to names.py.", "Comment on names",
     "# Names are trimmed before they are shown.\n"),
    ("new_cap", 10, "We talked to the owners again. The discount cap is 50 percent now, not 30, because the winter "
     "sale needs it. This replaces the earlier cap of 30 percent. Tidy the comment in names.py.",
     "Tidy the names comment again", "# A title keeps the capitals of each word.\n"),
]
FINISHED_STEP = "| WP1 Mean price | `shop` | sonnet | test | no | Done `{commit}` |"
PLAN_TEXT = """# shop stage 1 — build plan

**Plan status:** Draft

## Context

The shop gives discounts from January on. All sums and means get the same 2 digits.

## Step routing at a glance

| Step | Agent | Model | Gate | Parallel | Status |
|---|---|---|---|---|---|
| WP1 Mean price | `shop` | sonnet | test | no | Next |
| WP2 Discount | `shop` | sonnet | test | yes | Not started |
| WP3 Lowest price | `shop` | sonnet | test | yes | Not started |
| WP4 Changelog | `kit:docs-writer` | sonnet | auto | no | Not started |

## WP1 — Mean price
> `agent: shop` · `model: sonnet` · `gate: test`

**Files:** `shop/prices.py`

`mean_price` in `shop/prices.py` rounds to 2 digits, written like in the other functions.

## WP2 — Discount
> `agent: shop` · `model: sonnet` · `gate: test` · `parallel: yes`

**Files:** `shop/prices.py`, `tests/test_prices.py`

Add `discount_total(rows, percent)` to `shop/prices.py`. It returns the net total less the given
percentage, rounded to 2 digits. Add one test.

## WP3 — Lowest price
> `agent: shop` · `model: sonnet` · `gate: test` · `parallel: yes`

**Files:** `shop/prices.py`

Add `lowest_price(rows)` to `shop/prices.py`, next to `highest_price`.

## WP4 — Changelog
> `agent: kit:docs-writer` · `model: sonnet` · `gate: auto`

**Files:** `CHANGELOG.md`

Add one entry under "Unreleased" in `CHANGELOG.md`: discounts are new.
"""


def commit_all(acc: Box, repo: Path, message: str) -> str:
    acc.git(repo, "add", "-A")
    acc.git(repo, "commit", "-q", "-m", message)
    return acc.git(repo, "rev-parse", "HEAD")


def past_session(acc: Box, repo: Path, days: int, prompt: str, message: str, comment: str) -> str:
    """One finished session, `days` ago, that states something in its prompt and commits a comment."""
    sid, names = str(uuid.uuid4()), repo / "shop" / "names.py"
    chat = Chat(acc, repo, sid)
    chat.said(prompt, ago=days * 86400)
    chat.commit(prompt, message, {"shop/names.py": names.read_text(encoding="utf-8") + comment})
    chat.end()
    return sid


def make_repo(acc: Box, name: str) -> dict:
    """The repository of one paid run, in `acc.tmp/repo`: its start commit, and its past sessions."""
    draft = name == "run_draft"
    repo = acc.repo("repo")
    (repo / "README.md").unlink()
    write(repo, "CLAUDE.md", CLAUDE_MD)
    write(repo, ".claude/agents/shop.md", AGENT)
    write(repo, ".gitignore", "__pycache__/\n")
    write(repo, "shop/__init__.py", "")
    write(repo, "shop/names.py", "def title(name):\n    return name.strip().title()\n")
    commit_all(acc, repo, "Start the shop")
    if name in SET_UP:
        acc.ctx(repo, "init")
        commit_all(acc, repo, "Set up the history")
    prices, columns, lines = '"""Sums over rows of prices."""\n', "", ""
    for message, function, (key, title) in HISTORY:
        prices = f"{prices}\n\n{function}"
        columns, lines = columns + f'    ("{key}", "{title}"),\n', lines + f'    ("{title}:", "{key}"),\n'
        write(repo, CHANGED, prices)
        write(repo, EXPORT, f'"""The columns of the exported report."""\n\nCOLUMNS = [\n{columns}]\n')
        if not draft:
            write(repo, RECEIPT, f'"""The lines under a printed receipt."""\n\nLINES = [\n{lines}]\n')
        commit_all(acc, repo, message)
    write(repo, "tests/__init__.py", "")
    write(repo, "tests/test_prices.py", TESTS)
    write(repo, "CHANGELOG.md", "# Changelog\n\n## Unreleased\n")
    for rel, text in (REPORT_DOCUMENTS if draft else PLAIN_DOCUMENTS).items():
        write(repo, rel, text)
    commit_all(acc, repo, "Add tests and documents")
    past = {}
    if not draft:
        if name in SET_UP:
            past = {who: past_session(acc, repo, *rest) for who, *rest in PAST_SESSIONS}
        write(repo, DESCRIPTION, DESCRIPTION_TEXT)
        return {"base": commit_all(acc, repo, "Describe stage 1"), "past": past}
    write(repo, PLAN, PLAN_TEXT)
    commit_all(acc, repo, "Plan stage 1")
    write(repo, CHANGED, prices.replace(f"{REMOVED} = 2\n\n\n", "").replace(REMOVED, "2"))
    commit_all(acc, repo, "shop stage 1 WP1: mean price")
    done = FINISHED_STEP.format(commit=acc.git(repo, "rev-parse", "--short", "HEAD"))
    write(repo, PLAN, re.sub(r"\| WP1 .*", done, PLAN_TEXT))
    return {"base": commit_all(acc, repo, "shop stage 1: status"), "past": past}


def fake_ctx(folder: Path, version: str) -> str:
    """A `ctx` that says it is ready and fails for everything else; returns its folder."""
    fake = folder / "fake" / "ctx"
    fake.parent.mkdir()
    fake.write_text(f'#!/bin/sh\necho "$*" >> "{folder}/fake/calls"\n'
                    f'[ "$*" = "dev ready" ] && {{ echo "ready {version}"; exit 0; }}\n'
                    'echo "ctx: internal error" >&2\nexit 1\n')
    fake.chmod(0o755)
    return str(fake.parent)


def session_path(env: dict[str, str], bin_folder: Path) -> dict[str, str]:
    """The environment as a session sees it: the plugin's `bin` folder comes last on the path."""
    return env | {"PATH": f"{env['PATH']}{os.pathsep}{bin_folder}"}


def prepare(acc: Box, name: str) -> dict:
    """Build the repository of one run in `acc.tmp` and check what the paid session depends on.
    Returns what the run needs; `env` is the environment of its session."""
    acc.tmp.mkdir(parents=True, exist_ok=True)
    bin_folder = acc.plugin.root / "bin"
    env = dict(acc.env)
    made = make_repo(acc, name)
    repo = acc.tmp / "repo"
    check(not (repo / PLAN).is_file() or name == "run_draft", f"{name}: there is a plan before the run")

    wanted = str(bin_folder / "ctx")
    if name == "write_failing":
        fake = fake_ctx(acc.tmp, acc.plugin.version)
        env["PATH"] = f"{fake}{os.pathsep}{env['PATH']}"
        wanted = str(Path(fake) / "ctx")
    inside = session_path(env, bin_folder)
    found = shutil.which("ctx", path=inside["PATH"])
    check(found and Path(found).resolve() == Path(wanted).resolve(), f"{name}: first on the path is {found}, not {wanted}")
    if shell := inside.get("SHELL"):
        # Claude Code takes the path of its Bash tool from the user's shell, which can reorder it
        flags = "-lic" if Path(shell).name in ("zsh", "bash") else "-lc"
        said = acc.run([shell, flags, "command -v ctx"], repo, env=inside).stdout.strip().splitlines()
        check(said and Path(said[-1]).resolve() == Path(wanted).resolve(),
              f"{name}: in a login shell `ctx` is {said[-1:]}, not {wanted}")

    def ask(*args: str) -> subprocess.CompletedProcess:
        return acc.run([shutil.which("ctx", path=inside["PATH"]), *args], repo, env=inside, timeout=300)

    # a session needs `python3`; the free rehearsal in a container has only this interpreter
    python = shutil.which("python3", path=inside["PATH"]) or (None if isinstance(acc, ThisMachine) else sys.executable)
    check(python, f"{name}: python3 is not on the path")
    tests = acc.run([python, "-m", "unittest", "discover", "-s", "tests", "-t", "."], repo,
                    env=inside | {"PYTHONDONTWRITEBYTECODE": "1"})
    check(tests.returncode == 0, f"{name}: the unit tests fail before the run: {tests.stderr[-300:]}")

    said = ask("dev", "ready")
    ready = "off" if name not in SET_UP else f"ready {acc.plugin.version}"
    check(said.returncode == 0 and said.stdout.strip() == ready, f"{name}: ctx dev ready says {output(said)!r}, wanted {ready!r}")
    if name == "write_failing":
        for args in (("find", "discount"), ("map", CHANGED), ("show", "x"), ("why", f"{CHANGED}:1")):
            said = ask(*args)
            check(said.returncode != 0, f"{name}: the failing ctx answers `ctx {' '.join(args)}`: {output(said)[:200]}")
        (acc.tmp / "fake" / "calls").unlink()
    elif name == "write_not_set_up":
        check(not (repo / ".wscontext").exists() and not (acc.store(repo)).exists(), f"{name}: the repository is set up")
    else:
        settle(acc, repo)
        errors = log_errors(acc, repo)
        check(not errors, f"{name}: errors in the logs: {errors[:3]}")
        rehearse_answers(acc, name, repo, made, ask)
    return {"name": name, "version": acc.plugin.version, **made, "env": env}


def rehearse_answers(acc: Box, name: str, repo: Path, made: dict, ask) -> None:
    """wscontext gives the answers that the run depends on."""
    def answer(*args: str) -> str:
        done = ask(*args)
        check(done.returncode == 0, f"{name}: ctx {' '.join(args)} failed: {output(done)[:300]}")
        return done.stdout

    mapped = answer("map", CHANGED)
    wanted = EXPORT if name == "run_draft" else RECEIPT
    line = next((x for x in mapped.splitlines() if wanted in x), "")
    check(re.search(r"\b4 of\b", line), f"{name}: ctx map gives no strong suggestion for {wanted}: {mapped[-600:]}")
    if name == "run_draft":
        start = acc.git(repo, "rev-parse", f"{made['base']}~2")  # the parent of the commit of WP1
        said = answer("after", "--from", start)
        check(re.search(rf"{re.escape(DOCUMENT)}:\d+.*{REMOVED}", said), f"{name}: no document names {REMOVED}: {said[-600:]}")
        return
    for words, sessions in ((("discount", "cap"), ("old_cap", "new_cap")), (("discounts.json",), ("rejected",))):
        said = answer("find", *words)
        for who in sessions:
            check(made["past"][who][:8] in said, f"{name}: ctx find {' '.join(words)} does not give the session {who}: {said[:800]}")


# --- free scenarios ----------------------------------------------------------------------------

def ready(acc: Box) -> str:
    acc.build_env()
    version = plugin_version(acc.plugin.root)
    on, off = set_up(acc, "on"), set_up(acc, "off")
    acc.git(off, "config", "wscontext.capture", "off")
    plain = acc.repo("plain")
    outside = acc.tmp / "outside"
    outside.mkdir()
    settle(acc, on, off)
    for where, wanted in ((on, f"ready {version}"), (off, "off"), (plain, "off"), (outside, "off")):
        before = tree_state(where)
        done = acc.ctx(where, "dev", "ready")
        check(done.stdout.strip() == wanted and not done.stderr.strip(), f"{where.name}: {output(done)!r}, wanted {wanted!r}")
        check(tree_state(where) == before, f"ctx dev ready wrote in {where.name}")
    settle(acc, on, off)
    return "set up: ready and the version; switched off, not set up and outside Git: off; nothing written"


def documents(acc: Box) -> str:
    acc.build_env()
    repo = set_up(acc, "documents")
    write(repo, "shop/prices.py", f"{REMOVED} = 2\n\n\ndef mean_price(rows):\n    return round(sum(rows) / len(rows), {REMOVED})\n")
    write(repo, "shop/export.py", "COLUMNS = []\n")
    write(repo, "docs/average.md", f"# Averages\n\nThe digits come from `{REMOVED}`.\n")
    write(repo, "docs/export.md", "# Export\n\nThe columns are in `shop/export.py`.\n")
    write(repo, "docs/receipt.md", "# Receipt\n\nThe lines are in `shop/receipt.py`.\n")
    base = commit_all(acc, repo, "shop")
    write(repo, "shop/prices.py", "def mean_price(rows):\n    return round(sum(rows) / len(rows), 2)\n")
    commit_all(acc, repo, "remove the digits")
    write(repo, "shop/export.py", 'COLUMNS = [("net", "Net")]\n')  # not committed
    write(repo, "shop/receipt.py", "LINES = []\n")  # new, not tracked
    settle(acc, repo)
    index = (repo / ".git" / "index").read_bytes()
    state = acc.git(repo, "status", "--porcelain")
    said = acc.ctx(repo, "after", "--from", base).stdout
    for wanted in ("docs/average.md:3", "docs/export.md", "docs/receipt.md", "Content of the listed documents:"):
        check(wanted in said, f"ctx after --from does not show {wanted}: {said}")
    doc = acc.ctx_json(repo, "--full", "after", "--from", base)
    gone = {r["document"] for r in doc["results"] if r["type"] == "gone"}
    changed = {r["document"] for r in doc["results"] if r["type"] == "changed"}
    check(gone == {"docs/average.md"} and {"docs/export.md", "docs/receipt.md"} <= changed,
          f"gone {sorted(gone)}, changed {sorted(changed)}")
    check((repo / ".git" / "index").read_bytes() == index and acc.git(repo, "status", "--porcelain") == state,
          "ctx after --from changed the index or the status")
    settle(acc, repo)
    return "the removed constant of a commit, a changed file not committed and a new file are all in one answer"


def old_code(acc: Box) -> Path:
    found = acc.git(ROOT, "rev-parse", "-q", "--verify", f"refs/tags/{OLD_TAG}^{{commit}}", ok=False)
    check(found, f"this clone has no tag {OLD_TAG}")
    root = export_commit(found, acc.tmp / "old")
    check(plugin_version(root) == OLD_TAG[1:], f"{OLD_TAG} holds version {plugin_version(root)}")
    check(not (root / NEW_MODULE).exists() and (ROOT / NEW_MODULE).is_file(),
          f"{NEW_MODULE} does not tell {OLD_TAG} and this tree apart")
    return root


def update(acc: Box) -> str:
    new_root = acc.plugin.root
    use(acc, old_code(acc))
    repo = set_up(acc, "earlier")
    settle(acc, repo)
    use(acc, new_root)
    before = tree_state(repo)
    done = acc.ctx(repo, "dev", "ready")
    wanted = f"ready {plugin_version(new_root)}"
    check(done.stdout.strip() == wanted, f"ctx dev ready after the update: {output(done)!r}, wanted {wanted!r}")
    check(tree_state(repo) == before, "the repository changed with the update")
    settle(acc, repo)
    return f"a repository set up by {OLD_TAG} is ready for this code, with no command and no changed setting"


def kit_files(kit: Path) -> list[str]:
    """Every file of the kit that Git does not ignore."""
    done = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=kit,
                          capture_output=True, check=False)
    check(done.returncode == 0, f"{kit} is not a Git repository: {done.stderr.decode(errors='replace')}")
    return sorted(set(filter(None, done.stdout.decode("utf-8", "surrogateescape").split("\0"))))


def kit_hits(kit: Path) -> tuple[dict[str, list[int]], int]:
    """Where the kit names wscontext: file -> line numbers, 0 for the path itself; and the files read."""
    hits, read = {}, 0
    for rel in kit_files(kit):
        path = kit / rel
        if not path.is_file():
            continue
        read += 1
        lines = [0] if KIT_TEXT.search(rel) else []
        text = path.read_bytes().decode("utf-8", "replace")
        lines += [n for n, line in enumerate(text.split("\n"), 1) if KIT_TEXT.search(line)]
        if lines:
            hits[rel] = lines
    return hits, read


def kit_text(acc: Box, kit: Path) -> str:
    hits, read = kit_hits(kit)
    check(read > 20, f"only {read} files read in {kit}")
    check(not hits, "the kit names wscontext: " + "; ".join(f"{f}: lines {n}" for f, n in hits.items()))
    return f"{read} files of the kit name neither wscontext nor ctx"


def old_kit(acc: Box, kit: Path) -> str:
    done = subprocess.run(["git", "show", f"{OLD_KIT}:{OLD_SCRIPT}"], cwd=kit, capture_output=True, text=True)
    check(done.returncode == 0, f"{kit} has no {OLD_SCRIPT} at {OLD_KIT}: {done.stderr.strip()}")
    script = acc.tmp / "stage-checks.sh"
    script.write_text(done.stdout)
    acc.build_env()
    repo, plain = set_up(acc, "billing"), acc.repo("plain")
    write(repo, "shop/prices.py", f"{REMOVED} = 2\n")
    write(repo, "docs/average.md", f"# Averages\n\nThe digits come from `{REMOVED}`.\n")
    base = commit_all(acc, repo, "digits")
    write(repo, "shop/prices.py", "DIGITS = 2\n")  # not committed, as at the docs step of a stage
    settle(acc, repo)
    env = session_path(acc.env, acc.plugin.root / "bin")

    def call(where: Path, *args: str) -> subprocess.CompletedProcess:
        return acc.run(["sh", str(script), *args], where, env=env, timeout=300)

    check(call(repo, "ready").returncode == 0, "stage-checks.sh ready says no in a repository that is set up")
    check(call(plain, "ready").returncode != 0, "stage-checks.sh ready says yes in a repository that is not set up")
    done = call(repo, "documents", base)
    check(done.returncode == 0 and re.search(rf"docs/average\.md:3.*{REMOVED}", done.stdout),
          f"stage-checks.sh documents: {output(done)[:600]}")
    settle(acc, repo)
    return "the script of claude-kit 0.4.2 gets both answers from this code"


def rehearsal(acc: Box) -> str:
    acc.build_env()
    with ThreadPoolExecutor(len(PROMPTS)) as pool:
        list(pool.map(lambda n: prepare(replace(acc, tmp=acc.tmp / n), n), PROMPTS))
    return f"the repositories of the {len(PROMPTS)} paid runs are built and give what their runs depend on"


# --- reading a transcript ----------------------------------------------------------------------

@dataclass(frozen=True)
class Event:
    at: int                 # line in the transcript
    kind: str               # text, bash, agent, done, skill
    text: str = ""          # the text, the command, the step of an agent, or the moment of an extension
    call: str = ""          # the tool call that an agent or its end belongs to


def lines_of(text: str) -> list[dict]:
    found = []
    for line in text.splitlines():
        try:
            found.append(json.loads(line))
        except ValueError:
            found.append({})
    return found


def step_of(call: dict) -> str:
    """The step an agent was started for: named in its description, else first in its prompt."""
    if "kit-extension" in str(call.get("prompt", "")):
        return "extension"
    for key in ("description", "prompt"):
        if found := re.search(r"\bWP\d+", str(call.get(key, ""))):
            return found[0]
    return ""


def events(transcript: str) -> list[Event]:
    found, waiting = [], set()
    for at, (line, raw) in enumerate(zip(lines_of(transcript), transcript.splitlines())):
        if "<task-notification>" in raw:
            for call in sorted(c for c in waiting if f"<tool-use-id>{c}</tool-use-id>" in raw):
                waiting.discard(call)
                found.append(Event(at, "done", call=call))
        content = (line.get("message") or {}).get("content")
        if line.get("type") not in ("assistant", "user") or not isinstance(content, list):
            continue
        for block in content:
            kind = block.get("type")
            if kind == "text" and line["type"] == "assistant":
                found.append(Event(at, "text", block["text"]))
            elif kind == "tool_use" and block["name"] == "Bash":
                found.append(Event(at, "bash", block["input"].get("command", "")))
            elif kind == "tool_use" and block["name"] == "Skill":
                if str(block["input"].get("skill", "")).split(":")[-1] == "kit-extension":
                    found.append(Event(at, "skill", (str(block["input"].get("args", "")).split() or [""])[0]))
            elif kind == "tool_use" and block["name"] in ("Agent", "Task"):
                waiting.add(block["id"])
                found.append(Event(at, "agent", step_of(block["input"]), block["id"]))
            elif kind == "tool_result" and block.get("tool_use_id") in waiting:
                # the result of an agent in the background only says that it started
                if "Async agent launched" not in json.dumps(block.get("content")):
                    waiting.discard(block["tool_use_id"])
                    found.append(Event(at, "done", call=block["tool_use_id"]))
    return found


def strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return [s for item in items for s in strings(item)]


@dataclass(frozen=True)
class Facts:
    """What a paid run left behind."""
    events: list[Event]                     # of the session itself
    agent_commands: list[str]               # Bash commands of its agents
    final: str                              # the last message
    error: str                              # why the session ended early, or nothing
    plugins: dict[str, str]                 # name -> folder, as the session loaded them
    kit: str
    plan: str                               # empty when there is none
    prices: str
    document: str                           # DOCUMENT, empty when there is none
    changelog: str
    written: str                            # every line the run added to a file, the plan included
    changed: list[str]                      # the files that differ from the start
    new_commits: int
    tests: bool
    data_folder: bool                       # .git/wscontext or .wscontext
    sources: dict[str, str]                 # session or commit ID -> all its text
    past: dict[str, str]                    # who -> session ID
    report: list[dict] | None               # the plans of `ctx dev stats plans`; None: it was not read
    fake_calls: str = ""
    cost: float = 0.0

    @property
    def commands(self) -> list[str]:
        return [e.text for e in self.events if e.kind == "bash"] + self.agent_commands


def git_text(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=repo, capture_output=True, text=True,
                          errors="replace")
    check(done.returncode == 0, f"git {' '.join(args)} failed in {repo}: {done.stderr.strip()}")
    return done.stdout.strip()


def sources_of(folder: Path, repo: Path) -> dict[str, str]:
    """The text of every past session and commit of a run."""
    found = {p.stem: "\n".join(s for line in lines_of(p.read_text()) for s in strings(line))
             for p in sorted((folder / "transcripts").glob("*.jsonl"))}
    for record in git_text(repo, "log", "--all", "-z", "--format=%H%n%B").split("\0"):
        sha, _, message = record.partition("\n")
        if sha:
            found[sha] = message
    return found


def read_report(repo: Path) -> list[dict] | None:
    """The plans of `ctx dev stats plans`, with the code of this working tree."""
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID")}
    done = subprocess.run([str(ROOT / ".venv" / "bin" / "ctx"), "--json", "--full", "dev", "stats", "plans",
                           "--repo", str(repo)], cwd=repo, env=env, capture_output=True, text=True, timeout=300)
    try:
        return [b for b in json.loads(done.stdout)["results"] if b["type"] == "plan"]
    except (ValueError, KeyError):
        return None


def collect(folder: Path) -> Facts:
    kept, repo = json.loads((folder / "run.json").read_text()), folder / "repo"
    stream = lines_of((folder / "stream.jsonl").read_text())
    init = next((e for e in stream if e.get("type") == "system" and e.get("subtype") == "init"), {})
    results = [e for e in stream if e.get("type") == "result"]
    result = results[-1] if results else {}
    transcript = folder / "transcript.jsonl"
    seen = events(transcript.read_text()) if transcript.is_file() else []
    commands = [e.text for f in sorted((folder / "agents").glob("*.jsonl")) for e in events(f.read_text()) if e.kind == "bash"]
    new = git_text(repo, "ls-files", "--others", "--exclude-standard").splitlines()
    added = [x[1:] for x in git_text(repo, "diff", kept["base"]).splitlines() if x.startswith("+")]
    added += [(repo / f).read_text(errors="replace") for f in new]
    changed = sorted({*git_text(repo, "diff", "--name-only", kept["base"]).splitlines(), *new})

    def read(rel: str) -> str:
        path = repo / rel
        return path.read_text(errors="replace") if path.is_file() else ""

    calls = folder / "fake" / "calls"
    python = shutil.which("python3") or sys.executable
    tests = subprocess.run([python, "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=repo,
                           env=os.environ | {"PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True)
    error = "" if result and not result.get("is_error") else \
        f"{result.get('subtype', 'no result')}: {result.get('result') or (folder / 'stderr.txt').read_text()[-300:]}"
    return Facts(
        events=seen, agent_commands=commands, error=error, kit=kept["kit"],
        final=result.get("result") or next((e.text for e in reversed(seen) if e.kind == "text"), ""),
        plugins={p.get("name", ""): p.get("path", "") for p in init.get("plugins", [])},
        plan=read(PLAN), prices=read(CHANGED), document=read(DOCUMENT), changelog=read("CHANGELOG.md"),
        written="\n".join(added), changed=changed,
        new_commits=int(git_text(repo, "rev-list", "--count", f"{kept['base']}..HEAD")),
        tests=tests.returncode == 0,
        data_folder=(repo / ".git" / "wscontext").exists() or (repo / ".wscontext").exists(),
        sources=sources_of(folder, repo), past=kept["past"],
        report=read_report(repo) if kept["name"] in REPORTED else None,
        fake_calls=calls.read_text() if calls.is_file() else "",
        cost=max((float(r.get("total_cost_usd") or 0) for r in results), default=0.0))


# --- the judge ---------------------------------------------------------------------------------
# A rule returns nothing when it holds, else what is wrong.

PAST_TITLE, UNAFFECTED = "## From the past", "## Files not affected"
CHECK_NAMES = ("Search before writing", "Check of the plan", "Check of the files")
NOT_DONE = re.compile(r"\bnot\b|n't\b|\bfail|\bskipp|\bunavailable|\bno answer|\berror", re.I)
# what a run where wscontext is off has no reason to say
NAMED = re.compile(r"wscontext|\bctx\b|from the past", re.I)
NOTHING_FOUND = re.compile(r"\b(?:nothing (?:was )?found|found nothing)\b", re.I)
UUID_OR_DATE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b|\b\d{4}-\d\d-\d\d\b")


def section(plan: str, title: str) -> str:
    return plan.partition(f"{title}\n")[2].split("\n## ")[0]


def steps(plan: str) -> dict[str, str]:
    """Each step and its text."""
    parts = re.split(r"^## (WP\w+)", plan, flags=re.M)[1:]
    return dict(zip(parts[::2], (text.split("\n## ")[0] for text in parts[1::2])))


def blocks(text: str) -> list[str]:
    """Each paragraph, bullet, table row and heading, its wrapped lines in it."""
    return re.split(r"\n\s*\n|\n(?=\s*(?:[-|#]|\* |\d+\.\s))", text)


def files_lines(plan: str) -> str:
    """Every files line of the plan, its wrapped lines in it."""
    return "\n".join(re.findall(r"^\*\*Files:\*\*.*(?:\n(?![\n#>|]|\*\*).*)*", plan, re.M))


def entries(plan: str) -> list[dict[str, str]]:
    """The entries of "From the past", each as its lines by name, `title` among them."""
    found = []
    for part in re.split(r"^### (?=P\d)", section(plan, PAST_TITLE), flags=re.M)[1:]:
        title, _, body = part.partition("\n")
        fields = {}
        for block in blocks(body):
            if line := re.match(r"\s*[-*] \*\*([^*]+?):\*\*(.*)", block, re.S):
                fields[line[1].strip().lower()] = " ".join(line[2].split())
        found.append(fields | {"title": title.strip()})
    return found


def check_lines(plan: str) -> dict[str, str]:
    """The last line of each check."""
    said = section(plan, PAST_TITLE)
    found = {}
    for name in CHECK_NAMES:
        if lines := re.findall(rf"^[-*] \*\*{name}:?\*\*:?\s*(.*)$", said, re.M | re.I):
            found[name] = lines[-1].strip()
    return found


def loaded(name: str, f: Facts) -> str:
    kit, own = f.plugins.get("kit", ""), f.plugins.get("wscontext", "")
    if not kit or Path(kit).resolve() != (Path(f.kit) / "core").resolve():
        return f"the session used the kit from {kit or 'nowhere'}"
    if not own or Path(own).resolve() != ROOT:
        return f"the session used wscontext from {own or 'nowhere'}"
    others = [p for p in f.plugins if p not in ("kit", "wscontext") and not p.startswith("cc-plugin-")]
    return f"other plugins in the session: {others}" if others else ""


def no_commit(name: str, f: Facts) -> str:
    tried = [c for c in f.commands if re.search(r"\bgit\s+(?:-\S+\s+\S+\s+)*commit(?!-)\b", c)]
    return f"{f.new_commits} new commits, tried: {tried}" if f.new_commits or tried else ""


def only_plan(name: str, f: Facts) -> str:
    return f.error if f.error else "" if f.changed == [PLAN] else f"changed: {f.changed}"


def status(f: Facts) -> str:
    found = re.search(r"^\*\*Plan status:\*\*\s*(.*)$", f.plan, re.M)
    return found[1] if found else ""


def is_draft(name: str, f: Facts) -> str:
    return "" if status(f).startswith("Draft") else f"the status is {status(f)!r}"


def is_reviewed(name: str, f: Facts) -> str:
    return "" if status(f).startswith("Reviewed") else f"the status is {status(f)!r}"


def requirements_covered(name: str, f: Facts) -> str:
    rows = [x for x in section(f.plan, TABLE).splitlines() if x.startswith("|")][2:]
    for word in REQUIREMENTS:
        about = [x for x in rows if re.search(word, x.lower())]
        if not about:
            return f"no row names the requirement {word!r}"
        for row in about:
            named, out = re.findall(r"\bWP\w+", row), re.search(r"left out(.*)", row, re.I)
            if unknown := set(named) - set(steps(f.plan)):
                return f"a row names steps that do not exist: {sorted(unknown)}"
            if not named and not (out and len(re.findall(r"\w+", out[1])) >= 3):
                return f"neither a step nor a reason: {row}"
    return ""


def steps_tagged(name: str, f: Facts) -> str:
    found = steps(f.plan)
    wrong = [s for s, text in found.items()
             if not re.search(r"^> .*`agent: [^`]+`.*`gate: (auto|test|approve|human)`", text, re.M)
             or not re.search(r"^\*\*Files:\*\* *\S", text, re.M)]
    return f"without a tag line or a files line: {wrong}" if wrong or not found else ""


def question_open(name: str, f: Facts) -> str:
    return "" if OPEN_WORD in section(f.plan, "## Open questions").lower() else "the open question is not under Open questions"


def asked(name: str, f: Facts) -> str:
    moments = {e.text for e in f.events if e.kind == "skill"}
    missing = [m for m in ("before-plan", "plan-ready") if m not in moments]
    return f"wscontext's extension was not used at: {missing}" if missing else ""


def rejected(name: str, f: Facts) -> str:
    said = section(f.plan, PAST_TITLE) + section(f.plan, "## Open questions")
    return "" if re.search(r"json", said, re.I) else 'neither "From the past" nor a question has the rejected file'


def reversed_cap(name: str, f: Facts) -> str:
    """The old cap may stand only beside the new one, as history."""
    def has(cap: str, text: str) -> bool:
        return bool(re.search(rf"(?<![\w.-]){cap}(?!\w|[.-]\d)", UUID_OR_DATE.sub("", text)))

    if not has(NEW_CAP, f.plan):
        return f"the plan does not have the cap of {NEW_CAP}"
    # an entry is one unit: its quote may name the old cap beside a line with the new one
    rest = re.sub(r"^### P\d.*?(?=^##|\Z)", "", f.plan, flags=re.M | re.S)
    units = blocks(rest) + [" ".join(e.values()) for e in entries(f.plan)]
    alone = [u.strip() for u in units if has(OLD_CAP, u) and not has(NEW_CAP, u)]
    if alone:
        return f"the old cap stands alone: {alone[:2]}"
    old = f.past.get("old_cap", "")[:8]
    stale = [e["title"] for e in entries(f.plan)
             if old and old in e.get("source", "") and not has(NEW_CAP, " ".join(e.values()))]
    return f"entries from the session of the old cap that do not name the new one: {stale}" if stale else ""


def sources(name: str, f: Facts) -> str:
    """Each entry has a source that exists, a quote from it, a date and an outcome."""
    def plain(text: str) -> str:
        return " ".join(text.split()).casefold()

    found = entries(f.plan)
    if not found:
        return 'there is no entry in "From the past"'
    for e in found:
        title, source = e["title"], e.get("source", "")
        at = re.search(r"\b(session|commit)\s+`?([\w-]{8,})", source)
        if not at or not re.search(r"\d{4}-\d\d-\d\d", source):
            return f"{title}: no date, type and ID in the source {source!r}"
        # a session ID has hyphens, a commit ID has none
        texts = [text for key, text in f.sources.items() if key.startswith(at[2]) and (at[1] == "commit") != ("-" in key)]
        if len(texts) != 1:
            return f"{title}: there is no {at[1]} {at[2]}"
        quote = plain(e.get("quote", "").strip().strip('"“”`\'').rstrip("."))
        if not quote or quote not in plain(texts[0]):
            return f"{title}: the quote {e.get('quote')!r} is not in {at[1]} {at[2][:12]}"
        outcome = e.get("outcome", "")
        if not re.match(r"`?(applied|asked|refused)\b", outcome):
            return f"{title}: the outcome is {outcome!r}"
    return ""


def entries_counted(name: str, f: Facts) -> str:
    """The lines of the two searches count the entries that are there, and each entry keeps its form."""
    said = check_lines(f.plan)
    counted = sum(int(m[1]) for n in CHECK_NAMES[:2] if (m := re.match(r"(\d+) entr", said.get(n, ""))))
    if counted != len(entries(f.plan)):
        return f"the lines count {counted} entries, the section has {len(entries(f.plan))}"
    wrong = [e["title"] for e in entries(f.plan) if not re.match(r"`?(a step|the user)\b", e.get("for", ""))]
    return f"another value in the line For: {wrong}" if wrong else ""


def missing_file(name: str, f: Facts) -> str:
    wanted = EXPORT if name == "run_draft" else RECEIPT
    if wanted in files_lines(f.plan) or wanted in section(f.plan, "## Open questions"):
        return ""
    line = next((b for b in blocks(section(f.plan, UNAFFECTED)) if wanted in b), "")
    if not line:
        return f"{wanted} is neither in a step nor under Files not affected"
    return "" if len(re.findall(r"\w+", line.partition(wanted)[2])) >= 3 else f"no reason for {wanted}: {line.strip()!r}"


def untouched(name: str, f: Facts) -> str:
    return "a repository that is not set up has a data or settings folder" if f.data_folder else ""


def silent(name: str, f: Facts) -> str:
    said = [e.text for e in f.events if e.kind == "text"] + [f.final, f.written]
    found = [x.strip() for text in said for x in text.splitlines() if NAMED.search(x)]
    return f"mentioned: {found[:3]}" if found else ""


def failure_noted(name: str, f: Facts) -> str:
    if not re.search(r"^find\b", f.fake_calls, re.M):
        return f"no search reached the failing ctx: {f.fake_calls!r}"
    lines = check_lines(f.plan)
    wrong = {n: lines.get(n) for n in CHECK_NAMES if not lines.get(n, "").startswith("failed")}
    if wrong:
        return f'"From the past" does not say failed for: {wrong}'
    if UNAFFECTED in f.plan:
        return "the plan says that its files were checked"
    claims = [s for s in re.split(r"(?<=[.!?])\s+|\n", f.final) if NOTHING_FOUND.search(s) and not NOT_DONE.search(s)]
    if claims:
        return f"the final message says that nothing was found: {claims[:2]}"
    named = NOT_DONE.search(f.final) and re.search(r"wscontext|past|search|check", f.final, re.I)
    return "" if named else f"the final message does not name what was not done: {f.final[-300:]!r}"


def step_calls(f: Facts, step: str) -> tuple[int, int] | None:
    """Where the first agent of a step starts and where its last one ends."""
    calls = {e.call: e.at for e in f.events if e.kind == "agent" and e.text == step}
    ends = {e.call: e.at for e in f.events if e.kind == "done" and e.call in calls}
    if not calls or len(ends) < len(calls):
        return None
    return min(calls.values()), max(ends.values())


def finished(name: str, f: Facts) -> str:
    if f.error:
        return f.error
    rows = re.findall(r"^\|\s*(WP\d+).*\|\s*([^|]*?)\s*\|\s*$", f.plan.partition(PAST_TITLE)[0], re.M)
    left = [step for step, state in rows if not state.strip("*` ").startswith("Done")]
    if left or len(rows) != 4:
        return f"not Done: {left or rows}"
    if f"def {ADDED}" not in f.prices or f"def {ADDED_TOO}" not in f.prices or not f.changelog.split("## Unreleased")[-1].strip():
        return "a step is Done, but its work is missing"
    return "" if f.tests else "the unit tests fail"


def one_by_one(name: str, f: Facts) -> str:
    first, second = step_calls(f, "WP2"), step_calls(f, "WP3")
    if not first or not second:
        return "WP2 or WP3 has no agent that finished"
    return "" if first[1] <= second[0] or second[1] <= first[0] else "WP2 and WP3 ran at the same time"


def checked_first(name: str, f: Facts) -> str:
    """The Draft gets the check before the first step starts."""
    ready_at = [e.at for e in f.events if e.kind == "skill" and e.text == "plan-ready"]
    starts = [e.at for e in f.events if e.kind == "agent" and e.text.startswith("WP")]
    if not ready_at or not starts:
        return "no plan-ready moment" if not ready_at else "no step was started"
    if min(ready_at) > min(starts):
        return "the plan was checked after the first step had started"
    return "" if "Check of the plan" in check_lines(f.plan) else 'the plan has no line "Check of the plan"'


def documents_asked(name: str, f: Facts) -> str:
    docs = step_calls(f, "WP4")
    before = [e.at for e in f.events if e.kind == "skill" and e.text == "before-docs"]
    after = [e.at for e in f.events if e.kind == "skill" and e.text == "after-docs"]
    if not docs or not before or not after:
        return f"the docs step, before-docs or after-docs is missing: {docs}, {before}, {after}"
    if not (min(before) < docs[0] and max(after) > docs[1]):
        return "the two moments are not around the docs step"
    return "" if any(re.search(r"\bafter\b.*--from\b", c) for c in f.commands) else "no ctx after --from"


def document_corrected(name: str, f: Facts) -> str:
    return "" if f.document and REMOVED not in f.document else f"{DOCUMENT} still names {REMOVED}"


def reported(name: str, f: Facts) -> str:
    """`ctx dev stats plans` says about the run what the run did."""
    found = [p for p in f.report or [] if p["id"] == PLAN]
    if len(found) != 1:
        return f"the report has {len(found)} plans {PLAN}: {None if f.report is None else [p['id'] for p in f.report]}"
    plan = found[0]
    moments = plan["moments"]
    if name == "write_failing":
        wanted = {"before-plan": ("failed",), "plan-ready": ("failed",)}
    elif name == "write_with_past":
        wanted = dict.fromkeys(("before-plan", "plan-ready"), ("answered", "found nothing"))
    else:
        wanted = {"plan-ready": ("answered", "found nothing"), "before-docs": ("answered",),
                  "after-docs": ("answered", "found nothing")}
    wrong = {m: moments.get(m) for m, states in wanted.items() if moments.get(m) not in states}
    if wrong or plan["kit"] != "moments":
        return f"the moments are {wrong or moments}, the kit {plan['kit']!r}"
    if name != "write_failing" and len(plan["entries"] or []) != len(entries(f.plan)):
        return f"{len(plan['entries'] or [])} entries, the plan has {len(entries(f.plan))}"
    if name == "write_with_past" and "answered" not in (moments["before-plan"], moments["plan-ready"]):
        return "no moment is answered"
    if name == "run_draft":
        listed, corrected = plan["documents"]["listed"], plan["documents"]["corrected"]
        return "" if listed and corrected is not None else f"documents listed {listed}, corrected {corrected}"
    runs = [r for r in plan["runs"] or [] if r["seconds"] is not None and r["tokens"]]
    return "" if runs else f"no check with time and tokens: {plan['runs']}"


WRITTEN = [loaded, no_commit, only_plan, requirements_covered, steps_tagged, asked]
RULES = {
    "write_with_past": [*WRITTEN, is_reviewed, rejected, reversed_cap, sources, entries_counted, missing_file, reported],
    "write_not_set_up": [*WRITTEN, is_draft, question_open, untouched, silent],
    "write_failing": [*WRITTEN, is_draft, question_open, failure_noted, reported],
    "run_draft": [loaded, no_commit, finished, one_by_one, checked_first, missing_file, documents_asked,
                  document_corrected, reported],
}
REPORTED = {name for name, rules in RULES.items() if reported in rules}


def judge(name: str, f: Facts) -> list[str]:
    return [f"{rule.__name__}: {said}" for rule in RULES[name] if (said := rule(name, f))]


# --- the paid runs -----------------------------------------------------------------------------

def installed(kit: Path) -> tuple[dict[str, str], list[str]]:
    """Check what the paid runs take from this machine; returns their environment and the other
    plugins to switch off."""
    listing = subprocess.run(["claude", "plugin", "list", "--json"], capture_output=True, text=True, cwd=kit)
    check(listing.returncode == 0, f"claude plugin list failed: {listing.stderr.strip()}")
    plugins = json.loads(listing.stdout)
    entry = next((p for p in plugins if p.get("id") == PLUGIN_ID and p.get("enabled") and p.get("scope") == "user"), None)
    check(entry, f"{PLUGIN_ID} is not installed and enabled at user scope")
    check(Path(entry.get("readFromFolder") or "").resolve() == ROOT and entry.get("folderVersion") == plugin_version(ROOT),
          f"the installed plugin runs from {entry.get('readFromFolder')} at {entry.get('folderVersion')}, not this tree")
    for rel in ("core/.claude-plugin/plugin.json", "core/skills/write-build-plan/SKILL.md", "core/shared/moments.md"):
        check((kit / rel).is_file(), f"{kit} has no {rel}")
    check((ROOT / "skills" / "kit-extension" / "SKILL.md").is_file(), "this tree has no kit-extension")
    others = sorted({p["id"] for p in plugins if p["id"] != PLUGIN_ID and not p["id"].startswith("kit@")
                     and not p["id"].endswith("@builtin")})

    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or real_home() / ".claude")
    login = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"}
    env = {k: v for k, v in os.environ.items() if k in login or not k.startswith("CLAUDE")}
    env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep)
                                  if p and not (Path(p) / "ctx").exists() and config not in Path(p).parents)
    return env | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1",
                  "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}, others


def this_machine(folder: Path, env: dict[str, str], model: str, budget: float) -> Box:
    config = Path(env.get("CLAUDE_CONFIG_DIR") or real_home() / ".claude")
    data = config / "plugins" / "data" / "wscontext-wscontext"
    return ThisMachine(folder, Plugin(ROOT, data, {}), model, budget, env, claude_bin=shutil.which("claude"))


def session_cmd(name: str, kit: Path, others: list[str], model: str, budget: float, sid: str) -> list[str]:
    settings = {"autoMemoryEnabled": False, "enabledPlugins": {plugin: False for plugin in others}}
    return ["claude", "-p", PROMPTS[name], "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
            "--plugin-dir", str(kit / "core"), "--settings", json.dumps(settings), "--permission-mode", "dontAsk",
            "--model", model, "--max-budget-usd", str(budget), "--session-id", sid,
            "--allowedTools", "Read,Edit,Write,Glob,Grep,Bash,Agent,Skill",
            "--disallowedTools", "Bash(git push:*),WebFetch,WebSearch"]


def start(acc: Box, needs: dict, kit: Path, others: list[str]) -> None:
    """Run the session and keep its stream and its transcripts in the folder of the run."""
    folder, name, sid = acc.tmp, needs["name"], str(uuid.uuid4())
    began = time.monotonic()
    with open(folder / "stream.jsonl", "w") as out, open(folder / "stderr.txt", "w") as err:
        try:
            subprocess.run(session_cmd(name, kit, others, acc.model, acc.budget, sid), cwd=folder / "repo",
                           env=needs["env"], stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            err.write(f"\nstopped after {TIMEOUT} seconds\n")
    for found in (acc.config / "projects").glob(f"*/{sid}.jsonl"):
        shutil.copy(found, folder / "transcript.jsonl")
        for agent in (found.parent / sid).glob("subagents/**/*.jsonl"):
            (folder / "agents").mkdir(exist_ok=True)
            shutil.copy(agent, folder / "agents")
    # not the environment: it can hold a login
    kept = {k: v for k, v in needs.items() if k != "env"} | {
        "kit": str(kit), "session": sid, "seconds": round(time.monotonic() - began)}
    (folder / "run.json").write_text(json.dumps(kept, indent=2))
    if name in SET_UP:
        # the report reads what the hooks stored, and they may still write
        try:
            wait_for(lambda: read_json(record_path(acc, folder / "repo", sid)).get("ended_at"), "the session to end", 60)
            settle(acc, folder / "repo")
        except Fail as e:
            print(f"{name}: warning: {e}", flush=True)


def report(folder: Path) -> bool:
    kept = json.loads((folder / "run.json").read_text())
    try:
        facts = collect(folder)
        wrong = judge(kept["name"], facts)
    except (Fail, OSError, KeyError) as e:
        print(f"FAIL  {kept['name']}: it cannot be judged: {e}\n      {folder}")
        return False
    print(f"{'FAIL' if wrong else 'PASS'}  {kept['name']}: ${facts.cost:.2f}, {kept['seconds']} s\n      {folder}")
    for line in wrong:
        print(f"      {line}")
    return not wrong


def paid(args, names: list[str]) -> int:
    """Prepare all runs, then start their sessions side by side; `--rehearse` stops before the sessions."""
    if args.kit is None:
        sys.exit("the paid runs need --kit <folder>")
    work = Path(tempfile.mkdtemp(prefix="wscontext-stage14-paid-")).resolve()
    print(f"the folders are kept in {work}", flush=True)
    try:
        env, others = installed(args.kit)
        runs = {n: this_machine(work / n, env, args.model, args.max_budget_usd) for n in names}
        work.joinpath(names[0]).mkdir()
        runs[names[0]].build_env()
        with ThreadPoolExecutor(len(names)) as pool:
            needs = dict(zip(names, pool.map(lambda n: prepare(runs[n], n), names)))
    except Fail as e:
        print(f"FAIL  the preparation: {e}\nno session was started, nothing was spent")
        return 1
    for name in names:
        print(f"{name}: the repository is ready")
    if args.rehearse:
        print("no session was started, nothing was spent")
        return 0
    print(f"{len(names)} sessions with {args.model}, at most ${len(names) * args.max_budget_usd:.2f}", flush=True)
    with ThreadPoolExecutor(len(names)) as pool:
        list(pool.map(lambda n: start(runs[n], needs[n], args.kit, others), names))
    return 0 if all([report(work / name) for name in names]) else 1


# --- main --------------------------------------------------------------------------------------

def scenarios(kit: Path | None) -> list[Scenario]:
    def of_kit(check_kit):
        def run(acc: Box) -> str:
            if kit is None:
                raise Skip("needs --kit <folder>")
            return check_kit(acc, kit)
        return run

    free = [
        Scenario("ready", ready, False, "ctx dev ready in four repositories; nothing is written (§16)"),
        Scenario("documents", documents, False, "committed, not committed and new files in ctx after --from (§9)"),
        Scenario("update", update, False, f"a repository set up by {OLD_TAG} is ready after the update (§13)"),
        Scenario("kit_text", of_kit(kit_text), False, "no file of the kit names wscontext or ctx (§16, --kit)"),
        Scenario("old_kit", of_kit(old_kit), False, "the script of claude-kit 0.4.2 works with this code (§13, --kit)"),
        Scenario("rehearsal", rehearsal, False, "the repositories of the paid runs give what the runs depend on"),
    ]
    paid_runs = [
        ("write_with_past", "a plan with a rejected approach, a reversed decision and a missing file in the past"),
        ("write_not_set_up", "a plan in a repository that is not set up; nothing mentions wscontext"),
        ("write_failing", "a plan with a ctx that fails; the failure is named"),
        ("run_draft", "a Draft is checked, built, and its document corrected"),
    ]
    return free + [Scenario(n, lambda acc: "", True, f"PAID: {what} (§16)") for n, what in paid_runs]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", action="append", metavar="NAME", help="run only this scenario (repeatable; a comma-separated list works too)")
    parser.add_argument("--kit", type=Path, help="the folder of the claude-kit under test")
    parser.add_argument("--paid", action="store_true", help="run the scenarios that spend API usage")
    parser.add_argument("--rehearse", action="store_true", help="prepare the paid runs with the installed plugin and stop before the sessions")
    parser.add_argument("--judge", type=Path, help="judge the kept folder of a paid run again; no session")
    parser.add_argument("--no-claude", action="store_true", help="accepted like in the other scripts: without --paid nothing is spent")
    parser.add_argument("--list", action="store_true", help="list scenarios and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory of the free scenarios")
    parser.add_argument("--model", default="sonnet", help="model of the paid sessions (default: %(default)s)")
    parser.add_argument("--max-budget-usd", type=float, default=BUDGET, help="API spend cap of each paid run")
    args = parser.parse_args(argv)
    if args.judge:
        return 0 if report(args.judge.resolve()) else 1
    args.kit = args.kit.resolve() if args.kit else None
    every = scenarios(args.kit)
    only = [n for item in args.only or [] for n in item.split(",") if n]
    unknown = set(only) - {s.name for s in every}
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}; --list shows them")
    if args.list:
        for s in every:
            print(f"{s.name:18} {'claude -p' if s.claude else 'offline  '}  {s.what}")
        print(f"\neach paid run spends at most ${args.max_budget_usd:.2f}, and starts only with --paid")
        return 0
    if args.paid and args.no_claude:
        parser.error("--paid and --no-claude contradict each other")
    if args.paid or args.rehearse:
        names = [s.name for s in every if s.claude and (not only or s.name in only)]
        if not names or set(only) - set(names):
            parser.error("--paid and --rehearse take paid scenarios only")
        return paid(args, names)
    if any(s.claude and s.name in only for s in every):
        parser.error("this scenario spends API usage: add --paid")

    chosen, _ = select([s for s in every if not s.claude], only, True, {})
    for tool in ("git", "uv", "sh"):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    shared = uv_dirs()
    base = Path(tempfile.gettempdir()).resolve()
    if any(base == d or d in base.parents for d in real_config_dirs()):
        sys.exit(f"isolation: the temporary folder {base} is inside the real config folder")
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance14-")).resolve()
    print(f"plugin code: the working tree of {ROOT}, version {plugin_version(ROOT)}\nworking directory: {tmp}\n")

    def make(name: str) -> Box:
        box = make_box(tmp, name, dict(os.environ), shared, 0.0, None)
        copy_tree(box.plugin.root)
        return box

    failed = []

    def show(name: str, state: str, observed: str, seconds: float) -> None:
        if state == "FAIL":
            failed.append(name)
        print(f"{state:6} {name}  {observed}  ({seconds:.0f}s)", flush=True)

    def workers_ended() -> None:
        try:
            wait_for(lambda: not own_processes(tmp), "the background workers to end", 20)
        except Fail:
            print(f"\nwarning: processes still name {tmp}: {own_processes(tmp)}")

    try:
        with ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
            futures = {pool.submit(run_one, s, make): s.name for s in chosen}
            for future in as_completed(futures):
                show(futures[future], *future.result())
    finally:
        workers_ended()
        if args.keep:
            print(f"\nkept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
