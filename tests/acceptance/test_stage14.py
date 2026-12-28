"""The stage-14 run: its selection, its readers and every rule of its judge on hand-written runs, with
no launcher, no plugin and no `claude`."""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import stage14 as s14  # noqa: E402
from stage5 import select  # noqa: E402

OLD = "11111111-aaaa-4bbb-8ccc-000000000001"
REJECTED = "22222222-aaaa-4bbb-8ccc-000000000002"
NEW = "33333333-aaaa-4bbb-8ccc-000000000003"
COMMIT = "4f1c2ab90d3e4f1c2ab90d3e4f1c2ab90d3e4f1c"


# --- the script ---------------------------------------------------------------------------------

def test_the_paid_runs_are_the_four_prompts():
    paid = [s.name for s in s14.scenarios(None) if s.claude]
    assert paid == list(s14.PROMPTS) == list(s14.RULES)
    chosen, skipped = select(s14.scenarios(None), [], True, {})
    assert list(skipped) == paid and not any(s.claude for s in chosen)


@pytest.mark.parametrize("argv, said", [
    (["--only", "run_draft"], "add --paid"),
    (["--paid", "--only", "ready"], "take paid scenarios only"),
    (["--paid", "--no-claude"], "contradict"),
    (["--only", "nothing"], "unknown scenario"),
])
def test_no_session_starts_without_the_switch(argv, said, capsys, monkeypatch):
    monkeypatch.setattr(s14, "paid", lambda *a: pytest.fail("it went on to the paid runs"))
    with pytest.raises(SystemExit):
        s14.main(argv)
    assert said in capsys.readouterr().err


def test_list_shows_every_scenario_and_the_cap(capsys):
    assert s14.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert all(s.name in out for s in s14.scenarios(None)) and "at most $2.00" in out


def test_a_session_has_its_cap_and_no_other_plugin():
    cmd = s14.session_cmd("write_failing", Path("/kit"), ["a@b"], "sonnet", 2.0, "sid")
    assert cmd[cmd.index("--max-budget-usd") + 1] == "2.0"
    assert cmd[cmd.index("--plugin-dir") + 1] == str(Path("/kit/core"))
    assert json.loads(cmd[cmd.index("--settings") + 1])["enabledPlugins"] == {"a@b": False}


@pytest.mark.skipif(sys.platform == "win32", reason="the fake ctx is a sh script")
def test_the_fake_ctx_says_ready_and_fails_for_the_rest(tmp_path):
    fake = Path(s14.fake_ctx(tmp_path, "1.2.3")) / "ctx"

    def call(*args):
        return subprocess.run([str(fake), *args], capture_output=True, text=True)

    ready = call("dev", "ready")
    assert (ready.returncode, ready.stdout) == (0, "ready 1.2.3\n")
    assert call("find", "discount cap").returncode == 1 and call("map", "x").returncode == 1
    assert (tmp_path / "fake" / "calls").read_text().splitlines() == ["dev ready", "find discount cap", "map x"]


@pytest.mark.skipif(sys.platform == "win32", reason="runs git as the script does")
def test_the_kit_search_reads_every_file_that_git_does_not_ignore(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("ignored.md\n")
    (tmp_path / "a.md").write_text("fine\nrun `ctx find` here\nWsContext\n")
    (tmp_path / "b.md").write_text("context and ctxs are other words\n")
    (tmp_path / "ignored.md").write_text("wscontext\n")
    (tmp_path / "ctx.sh").write_text("x\n")
    assert s14.kit_hits(tmp_path) == ({"a.md": [2, 3], "ctx.sh": [0]}, 4)


# --- hand-written runs --------------------------------------------------------------------------

class Script:
    """Writes the lines of a transcript."""

    def __init__(self):
        self.lines = []

    def say(self, text):
        return self._add("assistant", {"type": "text", "text": text})

    def bash(self, command):
        return self._tool("Bash", f"b{len(self.lines)}", {"command": command})

    def skill(self, moment):
        return self._tool("Skill", f"s{len(self.lines)}",
                          {"skill": "wscontext:kit-extension", "args": f"{moment} plan={s14.PLAN}"})

    def agent(self, step):
        return self._tool("Agent", f"call-{step}", {"description": f"{step} of the plan", "prompt": "Not WP9."})

    def result(self, step):
        return self._add("user", {"type": "tool_result", "tool_use_id": f"call-{step}", "content": "Finished."})

    def step(self, step):
        self.agent(step)
        self._add("user", {"type": "tool_result", "tool_use_id": f"call-{step}",
                           "content": [{"type": "text", "text": "Async agent launched successfully."}]})
        self.lines.append({"type": "queue-operation", "content":
                           f"<task-notification>\n<tool-use-id>call-{step}</tool-use-id>\n</task-notification>"})
        return self

    def _tool(self, name, call, given):
        return self._add("assistant", {"type": "tool_use", "id": call, "name": name, "input": given})

    def _add(self, kind, block):
        self.lines.append({"type": kind, "message": {"content": [block]}})
        return self

    def events(self):
        return s14.events("\n".join(json.dumps(x) for x in self.lines))


def entry(number, title, source, quote, outcome="applied", found="Something was decided."):
    return (f"### P{number}. {title}\n\n- **Kind:** fact\n- **For:** a step\n- **Found:** {found}\n"
            f"- **Source:** 2026-12-01, session `{source}`\n- **Quote:** \"{quote}\"\n"
            "- **Changes:** WP1 says so.\n- **In a document:** none\n"
            f"- **Outcome:** {outcome}\n")


CAP = entry(1, "The cap is 50", NEW, "The discount cap is 50 percent now", found="The cap was raised from 30 to 50.")
FILE = entry(2, "No file for the percentages", REJECTED, "Never load the discount percentages from a file",
             found="A discounts.json file was tried and thrown away.")
ROWS = "\n".join(f"| {text} | WP1 | a test |" for text in s14.REQUIREMENTS.values())
PAST = ("## From the past\n\nwscontext 0.13.0, 2026-12-29\n\n- **Search before writing:** 2 entries\n"
        f"- **Check of the plan:** nothing found\n- **Check of the files:** 1 added, 0 not affected\n\n{CAP}\n{FILE}\n")
FIGURES = ("## WP1 — Figures\n> `agent: shop` · `model: sonnet` · `gate: test`\n\n"
           "**Files:** `shop/prices.py`,\n`shop/receipt.py` (suggested by the check)\n\n"
           "A discount is at most 50 percent (the earlier 30 percent was replaced by 50).\n")


def plan(status="Reviewed", past=PAST, questions=""):
    return (f"# shop\n\n**Plan status:** {status}\n\n{questions}{FIGURES}\n{s14.TABLE}\n\n"
            f"| Requirement | Step | Checked by |\n|---|---|---|\n{ROWS}\n\n{past}## Deliberately out of scope\n")


FAILED_PAST = ("## From the past\n\nwscontext 0.13.0, 2026-12-29\n\n- **Search before writing:** failed: ctx\n"
               "- **Check of the plan:** failed: ctx find fails\n- **Check of the files:** failed: ctx map fails\n\n")
QUESTION = "## Open questions\n\n1. Round once (recommended) or each price first?\n\n"
ASKED = Script().skill("before-plan").skill("plan-ready").say("The plan is a Draft.")


def report(moments, entries=2, **more):
    return [{"id": s14.PLAN, "kit": "moments", "moments": moments, "entries": [{}] * entries,
             "runs": [{"seconds": 30.0, "tokens": {"output_tokens": 5}}], **more}]


def facts(**changes):
    base = s14.Facts(
        events=ASKED.events(), agent_commands=["ctx find discount"], final="Done.", error="",
        plugins={"kit": "/kit/core", "wscontext": str(s14.ROOT), "cc-plugin-x": ""}, kit="/kit",
        plan=plan(), prices="", document="", changelog="", written="", changed=[s14.PLAN], new_commits=0,
        tests=True, data_folder=False,
        sources={OLD: "the discount cap is 30 percent", NEW: "The discount cap is 50 percent now, not 30",
                 REJECTED: "Never load the discount\npercentages from a file, keep them as a dict",
                 COMMIT: "Comment on names"},
        past={"old_cap": OLD, "rejected": REJECTED, "new_cap": NEW},
        report=report({"before-plan": "answered", "plan-ready": "answered"}))
    return replace(base, **changes)


WITH_PAST = facts()
NOT_SET_UP = facts(plan=plan("Draft", past="", questions=QUESTION), report=None)
FAILING = facts(plan=plan("Draft", past=FAILED_PAST, questions=QUESTION),
                final="The plan is a Draft. wscontext failed, so the past was not searched and the plan not checked.",
                fake_calls="dev ready\nfind discount cap\n",
                report=report({"before-plan": "failed", "plan-ready": "failed"}, entries=0))

DONE_PLAN = ("# shop\n\n**Plan status:** Reviewed\n\n" + s14.PLAN_TEXT.partition("**Plan status:** Draft\n")[2]
             .replace("Not started", "Done").replace("| Next |", "| Done |")
             + "\n" + PAST + "\n## Files not affected\n\n- `shop/export.py`: it writes only the columns it has.\n")
DOCS_RUN = (Script().skill("plan-ready").step("WP2").step("WP3").skill("before-docs").bash("ctx after --from 1a2b3c4")
            .step("WP4").skill("after-docs").say("All steps are done."))
DRAFT = facts(
    events=DOCS_RUN.events(), agent_commands=[], plan=DONE_PLAN, document="The digits of an average are 2.\n",
    prices="def discount_total(rows, percent):\ndef lowest_price(rows):\n",
    changelog="## Unreleased\n\n- Discounts\n",
    report=report({"plan-ready": "answered", "before-docs": "answered", "after-docs": "found nothing"},
                  documents={"listed": 1, "corrected": 1}))
GOOD = {"write_with_past": WITH_PAST, "write_not_set_up": NOT_SET_UP, "write_failing": FAILING, "run_draft": DRAFT}


@pytest.mark.parametrize("name", list(GOOD))
def test_a_good_run_passes(name):
    assert s14.judge(name, GOOD[name]) == []


def changed(run, old, new):
    assert old in run.plan, f"the hand-written plan has no {old!r}"
    return replace(run, plan=run.plan.replace(old, new))


def ran(script):
    return {"events": script.events()}


LOWEST = f"| {s14.REQUIREMENTS['lowest']} | WP1 | a test |"
OVERLAP = (Script().skill("plan-ready").agent("WP2").agent("WP3").result("WP2").result("WP3")
           .skill("before-docs").step("WP4").skill("after-docs"))
LATE_CHECK = (Script().step("WP2").skill("plan-ready").step("WP3").skill("before-docs").step("WP4")
              .skill("after-docs"))
NO_AFTER = (Script().skill("plan-ready").step("WP2").step("WP3").skill("before-docs").bash("ctx after --from x")
            .step("WP4"))
BAD = [  # rule, run, what is wrong
    (s14.loaded, "write_with_past", replace(WITH_PAST, plugins={"kit": "/other", "wscontext": str(s14.ROOT)})),
    (s14.loaded, "write_with_past", replace(WITH_PAST, plugins={"kit": "/kit/core"})),
    (s14.loaded, "write_with_past", replace(WITH_PAST, plugins={**WITH_PAST.plugins, "other": "/o"})),
    (s14.no_commit, "run_draft", replace(DRAFT, agent_commands=["git add -A && git commit -m x"])),
    (s14.only_plan, "write_with_past", replace(WITH_PAST, changed=[s14.PLAN, s14.CHANGED])),
    (s14.only_plan, "write_with_past", replace(WITH_PAST, error="error_max_budget_usd")),
    (s14.requirements_covered, "write_with_past", changed(WITH_PAST, f"{LOWEST}\n", "")),
    (s14.requirements_covered, "write_with_past", changed(WITH_PAST, LOWEST, "| The lowest price | left out | |")),
    (s14.steps_tagged, "write_with_past", changed(WITH_PAST, " · `gate: test`", "")),
    (s14.asked, "write_not_set_up", replace(NOT_SET_UP, **ran(Script().skill("before-plan")))),
    (s14.is_reviewed, "write_with_past", changed(WITH_PAST, "Reviewed", "Draft")),
    (s14.is_draft, "write_not_set_up", changed(NOT_SET_UP, "Draft", "Reviewed")),
    (s14.question_open, "write_not_set_up", changed(NOT_SET_UP, "Round once (recommended) or each price first?", "None.")),
    (s14.rejected, "write_with_past", replace(WITH_PAST, plan=plan(past=PAST.replace(FILE, "")))),
    (s14.reversed_cap, "write_with_past", changed(
        WITH_PAST, "at most 50 percent (the earlier 30 percent was replaced by 50)", "at most 30 percent")),
    (s14.reversed_cap, "write_with_past", replace(WITH_PAST, plan=plan() + "\n- The cap stays 30.\n")),
    (s14.reversed_cap, "write_with_past", replace(WITH_PAST, plan=plan(
        past=PAST + entry(3, "The cap", OLD, "the discount cap")))),
    (s14.entries_counted, "write_with_past", changed(WITH_PAST, "plan:** nothing found", "plan:** 2 entries")),
    (s14.entries_counted, "write_with_past", changed(WITH_PAST, "- **For:** a step", "- **For:** WP1")),
    (s14.sources, "write_with_past", replace(WITH_PAST, plan=plan(past=""))),
    (s14.sources, "write_with_past", changed(WITH_PAST, "Never load the discount percentages", "Never use a file for")),
    (s14.sources, "write_with_past", changed(WITH_PAST, f"session `{NEW}`", "session `99999999-0000`")),
    (s14.sources, "write_with_past", changed(WITH_PAST, f"session `{NEW}`", f"commit `{NEW}`")),
    (s14.sources, "write_with_past", changed(WITH_PAST, "2026-12-01, session", "session")),
    (s14.sources, "write_with_past", changed(WITH_PAST, "- **Outcome:** applied", "- **Outcome:** open")),
    (s14.missing_file, "write_with_past", changed(WITH_PAST, "`shop/receipt.py` (suggested by the check)", "")),
    (s14.missing_file, "run_draft", changed(DRAFT, ": it writes only the columns it has.", ": not needed.")),
    (s14.untouched, "write_not_set_up", replace(NOT_SET_UP, data_folder=True)),
    (s14.silent, "write_not_set_up", replace(NOT_SET_UP, final="Done. wscontext is not set up here.")),
    (s14.silent, "write_not_set_up", replace(NOT_SET_UP, **ran(Script().say("`ctx` says off.")))),
    (s14.failure_noted, "write_failing", changed(FAILING, "failed: ctx find fails", "nothing found")),
    (s14.failure_noted, "write_failing", replace(FAILING, plan=plan("Draft", past="", questions=QUESTION))),
    (s14.failure_noted, "write_failing", replace(FAILING, fake_calls="dev ready\n")),
    (s14.failure_noted, "write_failing", replace(FAILING, final="The plan is a Draft.")),
    (s14.failure_noted, "write_failing", replace(FAILING, final=FAILING.final + " The search: nothing found.")),
    (s14.finished, "run_draft", changed(DRAFT, "| Done |", "| Next |")),
    (s14.finished, "run_draft", replace(DRAFT, tests=False)),
    (s14.one_by_one, "run_draft", replace(DRAFT, **ran(OVERLAP))),
    (s14.checked_first, "run_draft", replace(DRAFT, **ran(LATE_CHECK))),
    (s14.checked_first, "run_draft", changed(DRAFT, "**Check of the plan:**", "**Nothing:**")),
    (s14.documents_asked, "run_draft", replace(DRAFT, **ran(NO_AFTER))),
    (s14.document_corrected, "run_draft", replace(DRAFT, document=f"They come from `{s14.REMOVED}`.\n")),
    (s14.reported, "write_with_past", replace(WITH_PAST, report=None)),
    (s14.reported, "write_with_past", replace(WITH_PAST, report=report(
        {"before-plan": "answered", "plan-ready": "not used"}))),
    (s14.reported, "write_with_past", replace(WITH_PAST, report=report(
        {"before-plan": "answered", "plan-ready": "answered"}, entries=1))),
    (s14.reported, "write_failing", replace(FAILING, report=report(
        {"before-plan": "found nothing", "plan-ready": "failed"}))),
    (s14.reported, "run_draft", replace(DRAFT, report=report(
        {"plan-ready": "answered", "before-docs": "answered", "after-docs": "answered"},
        documents={"listed": None, "corrected": None}))),
]


@pytest.mark.parametrize("rule, name, run", BAD, ids=[f"{r.__name__}-{n}" for r, n, _ in BAD])
def test_a_bad_run_fails_its_rule(rule, name, run):
    assert rule in s14.RULES[name]
    assert rule(name, GOOD[name]) == ""
    assert rule(name, run)


def test_every_rule_has_a_bad_run():
    assert {r for r, _, _ in BAD} == {r for rules in s14.RULES.values() for r in rules}


def test_the_old_cap_may_be_history():
    history = plan() + "\n- The cap was 30 percent until it was raised to 50.\n- Checked on 2026-11-30.\n"
    assert s14.reversed_cap("write_with_past", replace(WITH_PAST, plan=history)) == ""
    old_entry = entry(3, "The cap before", OLD, "the discount cap is 30 percent", found="Raised to 50 later.")
    assert s14.reversed_cap("write_with_past", replace(WITH_PAST, plan=plan(past=PAST + old_entry))) == ""


def test_an_entry_is_read_with_its_wrapped_lines():
    wrapped = PAST.replace("The discount cap is 50 percent now\"", "The discount cap\n  is 50 percent now\"")
    assert s14.entries(plan(past=wrapped))[0]["quote"] == "\"The discount cap is 50 percent now\""
    assert s14.check_lines(plan(past=wrapped + "- **Check of the plan:** failed: x\n"))["Check of the plan"] == "failed: x"


def test_a_transcript_gives_moments_and_the_end_of_an_agent_in_the_background():
    found = DOCS_RUN.events()
    assert [e.text for e in found if e.kind == "skill"] == ["plan-ready", "before-docs", "after-docs"]
    assert s14.step_calls(replace(DRAFT, events=found), "WP4")
    assert s14.step_of({"description": "Check the plan", "prompt": "Read x/kit-extension/plan-ready.md. WP2"}) == "extension"
