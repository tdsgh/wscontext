# Roadmap from 0.7.0 to 0.11.0

**Status:** finished on 2026-12-28. What was decided and not built yet is in
[the current roadmap](../roadmap.md#stage-13--clean-up).

The stages after release 0.7.0. Stage 6 is released as
0.8.0, stage 7 as 0.9.0, stage 8 as 0.10.0, stage 9 as 0.11.0. Stage 10 is built
in claude-kit 0.4.0, with no new wscontext release. Stage 11 is measured, with no
release: [its result](#stage-11--proof).
Stages 1 to 5 are finished and kept as history in
[roadmap-0.7.0.md](roadmap-0.7.0.md). What exists now:
[architecture.md](../architecture.md).

## Goal

> Install it, run `ctx init` once, and forget it. Every commit remembers why it
> was made. Claude and you can see that reason with one command.

Claude is the main user. The developer is the second user: search, `ctx why`
and a short status report stay useful to a person.

wscontext holds evidence of how and why the code came to be. It is not the
source of what is true now. The code, the project's decision documents and
`CLAUDE.md` come first when they disagree with it.

## Rules for every feature

A feature is built, or kept, only when all three answers are yes:

1. **Does it help when nobody remembers it exists?** A feature that needs a
   habit or a set of rules fails.
2. **Does it work without claude-kit?** See the next section.
3. **Does it do something Claude does not already do well?**

Two more rules hold for everything shown to Claude automatically:

- It is short, and it says nothing when there is nothing useful to say.
- It does not change how Claude Code itself behaves for the user.

## wscontext and claude-kit

Each one works fully without the other. Together they are more useful.

- **wscontext does not know that claude-kit exists.** Its code, commands, skills,
  messages and README never mention the kit. No feature expects the kit's way of
  working, such as stages, work packages or a certain file for decisions.
- **claude-kit knows about wscontext.** It uses wscontext when it is installed.
  When it is not, every kit step still works, and the kit does not ask the user
  to install it.
- All integration work is done in claude-kit.

## What happens to each part

| Part | Now | Next |
|---|---|---|
| Capture and redaction | Works without attention | Keep |
| Link between a commit and its session | Works without attention; can add a session that had no part in the commit | Keep; link only the sessions that took part |
| `ctx why` | Works; Claude rarely calls it | Keep; start with a short reason, then the evidence |
| `ctx find` by words, `ctx show` | Work; Claude rarely calls them | Keep; show the text that answers, skip empty sessions |
| First-prompt brief | Appears only on a match; benefit not proven | Keep, on (stage 11, by the user's decision) |
| Import of past sessions | Works; useful on the first day | Keep; becomes one question in `ctx init` |
| Sharing through Git | Works between checkouts; not tried by a team | Not decided by stage 11; stays off by default |
| Code graph | Rarely used while coding; can report wrong callers | Keep; its job becomes planning (stage 7) |
| Change map (`ctx map`) | Passes its limit in two other repositories | Keep |
| Plan hint | On by default; under its limit | Off by default in the next release |
| Commit notice | On by default; under its limit | Fixed in the next release |
| Search by meaning | A separate install; under its limit | Removed in the next release |
| Session-start brief | Repeats what Claude's memory holds | Remove |
| Search in Markdown documents | Does what grep does | Remove |
| Decision records | Not reviewed in practice; compete with decision documents and go out of date | Remove. Stage 9 checked a list of decisions and did not build it |
| Detailed statistics, `ctx eval` | Useful for developing wscontext only | Move to developer tools |

## Overview

| # | Stage | Result for the user | Status |
|---|---|---|---|
| 6 | Slim down | A small plugin with few commands and settings | Released as 0.8.0 |
| 7 | Change map | Claude sees what a planned change touches | Released as 0.9.0 |
| 8 | History without asking | `ctx why` starts with the reason behind a commit. No automatic hint | Released as 0.10.0 |
| 9 | After the change | Which documents to check after a change. No list of decisions | Released as 0.11.0 |
| 10 | claude-kit integration | The kit uses wscontext at the right step when it is installed | Built, in claude-kit 0.4.0 |
| 11 | Proof | A measured answer to "does it help?" | Measured: no extra help shown beside kit documents. No release |

Each stage can be used on its own. Later stages may change or be dropped when
an earlier one shows that they are not needed.

## The loop for every stage

1. **Requirements.** Copy `templates/feature-phase.md` to
   `wscontext-phase-N.md` and fill it from the stage summary below. Review it
   until the requirements are right.
2. **Build plan.** Copy `templates/build-plan.md` to
   `build-plan-wscontext-phase-N.md`. Route every work package to a layer agent
   in `.claude/agents/`; add an agent only when the stage opens a new layer.
3. **Build.** `/kit:run-build-plan docs/build-plan-wscontext-phase-N.md`.
4. **Gate.** Run the stage's acceptance scenarios and any eval set, as
   [CLAUDE.md](../../CLAUDE.md) § Test gates says. The gate checks the stage's
   requirements, not real use. Record the result here and in the build plan.
5. **Record.** Update `architecture.md` (mark the stage built in § Stages)
   and append ADR entries for decisions taken during the build.
6. **Archive.** When stage N+1 starts, `git mv` stage N's requirements into
   `hist/`, move its build plan there too, and fix links (see [CLAUDE.md](../CLAUDE.md) § Archiving).

## Stage 6 — Slim down

Remove what duplicates Claude and make the rest easy to understand.

- Remove the session-start brief, search in Markdown documents and decision
  records.
- Make search by meaning a separate install. Without it, `ctx find` searches by
  words and gives no warning about it.
- Move `ctx eval` and the detailed statistics to developer tools. `ctx stats`
  becomes one screen: is it working, what was captured, was it used.
- `ctx init` offers the import of past sessions as one question.
- A new user needs four commands: `init`, `why`, `find`, `show`. The other
  commands are for special cases and are described apart.
- Keep only the settings a user has a reason to change.
- The block in `CLAUDE.md` says that `ctx` results are history, and that the
  code and the project's documents win. It no longer tells Claude to run `ctx`
  before other tools.
- Leave out sessions with no prompts everywhere.
- Link a commit only to the sessions that took part in it. Another session that
  is still open in the same folder gets no link.
- `ctx doctor` warns when Claude Code writes transcript entries that wscontext
  does not know.
- Rewrite the README for the smaller product.

**Stays safe:** an update deletes no captured session or commit link. Decision
records already stored stay in the history and are no longer read.

**Gate:** the test suite and the acceptance scenarios of the parts that remain
pass. An update from 0.7.0 keeps all sessions and links. The install is much
smaller, with the size before and after recorded.

**Status:** released as 0.8.0 on 2026-12-26.

**Gate result, 2026-12-26:**

| Check | Result |
|---|---|
| Test suite | 1300 passed on the Mac; green on Linux (arm64, Debian container) |
| Free acceptance scripts | All green on the Mac and on Linux |
| Normal install, disk used on a Mac | 164 MB before, 7 MB after |
| 133 linked commits replayed with the new link rule | 121 the same, 10 with fewer sessions, 1 new, 1 with none left (known and right) |
| Search by words | 20 of 20 questions, 3 of 15 paraphrases |
| Search with meaning | 19 of 20 questions, 11 of 15 paraphrases. The 0.7.0 record is the same |
| Speed on a large repository, 0.7.0 → 0.8.0 | Medians: session start 174 → 135 ms, prompt 130 → 117, after an edit 124 → 128, before compaction 123 → 112, end of a turn 128 → 113, session end 127 → 116, commit 504 → 439. The one rise, 3%, is inside the allowed 10% |
| Paid scenarios | 13 of 13 passed on the installed 0.8.0, with real Claude Code sessions |
| Check by hand | The README followed in a new repository: capture, `ctx why` and `ctx find` work, and a commit typed with `!` is linked to its session |

## Later: the changed copy wins a merge

When only one side changed a session's copy, keep the changed one, whatever its
size. Today the longer copy wins (→ ADR-088 in [adr.md](../adr.md)). No stage is
assigned yet.

## Stage 7 — Change map

Before a change is made, show what else it touches. This is the new job of the
code graph.

For a list of files that are expected to change, the map gives:

- files that usually change together with them;
- code that depends on them, strongest link first;
- tests that cover them;
- past sessions about them.

What is built:

- **More accurate links.** A call such as `re.search()` no longer counts as a
  call to the project's own `search()`.
- **Better order.** Files that change together come first, then dependencies.
  The list is short.
- **One command** that takes a list of files. It replaces `ctx code` and
  `ctx impact`.
- **An automatic hint.** When Claude writes a plan that names code files, it
  gets the strong suggestions that the plan does not mention. The hint appears
  at most once for each plan in a session. A session that goes on after it was
  finalized can get it again.

**What was known before the build:** a first check on finished plans of this
repository found that the two signals together point to about half of the
changed files that the plans did not name. "Changes together" is right much more
often than "depends on". This is one repository, so it is a sign and not a proof.

**Limits:** the map needs file names. A plan that only describes behaviour gets
no hint. A repository with little Git history gets few "changes together"
results.

**Gate:** a script replays finished plans against the commits that followed
them. The map must name a set share of the files the plans missed, and a set
share of its suggestions must be right. Both limits are fixed in the stage
document before the code is written. The hint stays silent on ordinary
documents that also name code files, such as an architecture document.

**Answered:**

- **What is a plan.** A Markdown file that Claude writes in plan mode, in Claude
  Code's `plans` folder, or with `plan` in its name (→ ADR-090).
- **Languages.** The more accurate links cover all four: Python, TypeScript,
  JavaScript and Rust (→ ADR-092).

**Requirements:** [wscontext-phase-7.md](wscontext-phase-7.md).

**Status:** released as 0.9.0 on 2026-12-26.

**Gate result, 2026-12-26:**

The replay ran on 33 finished steps of this repository. All four limits are met
on the 33 steps.

| Steps | Map: missed files named | Map: suggestions right | Hint: missed files named | Hint: suggestions right |
|---|---|---|---|---|
| Limit | 40% | 20% | 20% | 30% |
| All 33 | 42.4% | 20.9% | 33.3% | 34.0% |
| The 28 before stage 6 | 36.4% | 14.3% | 29.6% | 28.9% |
| The 5 of stage 6 | 52.4% | 45.8% | 45.8% | 55.0% |

- On the 28 older steps alone, three of the four limits are missed. The pass
  depends on the 5 steps of stage 6.
- The gate is a weaker proof than planned. After a first trial result, the rule
  changed: one step counts at most as many missed files as the list can show.
  The ranking was also chosen on the same steps.
- The map's second limit is met by a small margin: 72 suggestions right, 69
  needed.

| Check | Result |
|---|---|
| Test suite | 1420 passed on the Mac and on Linux |
| Free acceptance scripts | `stage5` to `stage7` and the replay green on the Mac; no script failed on Linux |
| Speed on a large repository, 0.8.0 → 0.9.0 | Medians in ms: session start 161 → 165, prompt 139 → 141, after an edit 156 → 157, before compaction 135 → 135, end of a turn 138 → 139, session end 137 → 140, commit 546 → 525. The plan hint: median 156, p95 186 |
| Paid scenarios, on the installed 0.9.0 | The new `plan_mode` scenario passed: one hint. The 13 older scenarios passed |
| Check by hand | Passed: a plan made in plan mode in this repository got the hint |

In one of 7 Linux runs, a commit with its `AI-Session` line got no checkpoint.
The cause is not known. 96 commits in a stress test were all linked, with 0.8.0
and with 0.9.0.

## Stage 8 — History without asking

Bring the reason for existing code to Claude at the moment it needs it.

**Planned:**

- **A short hint** when Claude changes a file that has relevant history, with
  its edit tools or with a shell command.
- **`ctx why` starts with the reason**, then shows the evidence.
- The reason is short and quotes what the user said. No paid model call is
  needed for each commit.
- Old reasoning is never shown as the current state. It carries its date, and it
  says when the code has changed since.

**First step, before building:** take past edits to older code from the captured
sessions and judge whether the history would have changed them. If it rarely
would, the hint is not built, and only `ctx why` is improved. The limits are in
the stage document.

**Result of the check, 2026-12-26: the hint is not built (→ ADR-100).**

The check took 40 past changes to older code. Two reviewers judged each one.

| | Result | Limit |
|---|---|---|
| Cases where the reason changes what would be done | 0 of 40 | at least 4 |
| Cases where the reason misleads | 0 of 40, by the reviewers | at most 2 |

- 30 of the 40 cases had a reason to show, 10 had none. All 80 answers were "no
  effect".
- The reasons were real decisions, but nearly always about another part of the
  same commit. The words belong to a commit, not to a file.
- The reviewers missed one point: in 3 cases, one of the two quoted answers had
  been reversed later. A strict judge could count these 3 as misleading.
- No case was left for the user to judge.

**What is built:** `ctx why` starts with the reason and leaves out automatic
messages. There is no hint and no setting for it. The gate and the questions
below that are about the hint do not apply.

**Answered:**

- **Git notes.** Not used. Claude would rarely see them, and a rebase loses them
  unless the clone has an extra Git setting.
- **A true reason without a paid model call.** It is a quote of the user's own
  words from the session. Without such words there is no reason.

**Gate:** in scripted sessions, Claude receives the reason without calling
`ctx`, and receives nothing where there is no relevant history. Hooks stay
inside their time budget.

**Requirements:** [wscontext-phase-8.md](wscontext-phase-8.md), reviewed 2026-12-26.

**Status:** released as 0.10.0 on 2026-12-26.

**Gate result, 2026-12-26**, for what was built:

| Check | Result |
|---|---|
| Test suite | 1520 passed on the Mac and on Linux |
| Repeats of the timing-sensitive tests | 5 runs of 193 tests, all green |
| Free acceptance scripts, with the 4 new `stage8.py` scenarios | No script failed on the Mac or on Linux |
| Speed on a large repository, 0.9.0 → 0.10.0 | Hooks and commits show no clear change. `ctx why`, first call after a commit, is about 50 ms slower (166 and 135 → 202 and 199 ms), because it updates the index first |
| Paid scenarios, on the installed 0.10.0 | `plan_mode` passed ($0.27). The 13 older scenarios passed |

## Stage 9 — After the change

Show what is left to do when a change is finished.

**Planned:**

- **Documents to check:** documents that mention the changed files.
- **Decisions made:** the decisions in the sessions behind these commits, each
  with its source. wscontext lists them and stores no second set of decisions.
  The user, or the kit, decides what to write down.
- **A notice after a commit** that removed a name a document still uses.

**First step, before building the list of decisions:** check that it finds
decisions that no document has. The limits are in the stage document.

**Result of the check, 2026-12-27: a limit is missed, and the list of decisions
is not built (→ ADR-108).**

The check took 96 entries from four releases. Two reviewers judged them.

| | Result | Limit |
|---|---|---|
| Entries that are decisions | 40 of 96 (42%) | at least half |
| Decisions that no document has | 7, not reviewed by the user | at least 3 that the user wants written down |

| Release | Entries | Decisions |
|---|---|---|
| 0.7.0 (40 of 398) | 40 | 14 |
| 0.8.0 | 41 | 18 |
| 0.9.0 | 8 | 3 |
| 0.10.0 | 7 | 5 |

- Of 48 answers 26 are decisions, of 48 typed sentences 14.
- With every arguable "no" counted as a decision it is 47 of 96, still under half.
- The user had nothing to review: one missed limit ends the list.

**What is built:** `ctx after` shows the documents to check, and `git commit`
prints the notice. There is no list of decisions and no `ctx show --at`.

**Gate:** the scenarios pass on finished changes of this repository. Each listed
decision links to the place in the session where it was made. The second sentence
does not apply: no decisions are listed.

**Requirements:** [wscontext-phase-9.md](wscontext-phase-9.md), reviewed
2026-12-27. A list of planned and changed files is left out: Git and Claude
already give it.

**Status:** released as 0.11.0 on 2026-12-27.

**Gate result, 2026-12-27:**

| Check | Result |
|---|---|
| Test suite | 1660 passed on the Mac and on Linux |
| Repeats of the timing-sensitive tests | 5 runs, all green |
| Free acceptance scripts | All passed on the Mac and on Linux |
| Removed names, replayed on this repository | 162 commits, 3 with a find, 29 names; all 29 were later taken out of the document (limit 90%) |
| Change map replay | Within its limits |
| Speed on a large repository, against the real 0.10.0 | A commit with a notice is 62 ms slower at the median, a commit without one 8 ms (limit 100 ms) |
| `speed.py`, notice on against off | 55 ms at the median (limit 100 ms) |
| Paid scenarios, on the installed 0.11.0 | 15 of 15 passed. A real session read the notice in the output of its commit, and said that the document is out of date |
| Check by hand | None: the check of the list of decisions left nothing to review |

- The first run at the end of the stage was red twice. A commit with a notice was
  102 ms slower than in 0.10.0; the search was made faster. A scenario on Linux
  found a fault that 0.10.0 also has: counts that hooks added while a session's
  final step ran were lost or counted twice. It is fixed
  (`_drop_counted`, src/wscontext/capture/worker.py).
- The first paid run of the notice tested nothing: a user setting that asks before
  `git commit` refuses it in a session without a person. The scenario now commits
  through the helper of the older scenarios.

## Stage 10 — claude-kit integration

Changes in claude-kit only, by the rules in
[wscontext and claude-kit](#wscontext-and-claude-kit). Each one applies when
wscontext is installed and is skipped without a message when it is not.

| Kit step | What it asks wscontext |
|---|---|
| Review of a build plan | The change map. Each strong suggestion is added to the plan or marked as not affected, with the reason |
| End of a stage, before and after the docs step | Documents to check. wscontext lists no decisions (→ ADR-108 in [adr.md](../adr.md)) |

The build-plan template asks for the list of files each step expects to change.
Steps that list the same file do not run at the same time. This works without
wscontext too.

**Left out after trials on 2026-12-27:** a search in past sessions for a roadmap or
a feature description, the change map for parallel steps, and a check of the
documents after each work package. The numbers are in the stage document.

**Gate:** the kit's full flow runs on a small feature with wscontext installed
and without it. Without it, nothing fails and nothing is mentioned.

**Requirements:** [wscontext-phase-10.md](wscontext-phase-10.md), reviewed 2026-12-27.

**Status:** built in claude-kit 0.4.0. wscontext stays at 0.11.0.

**Gate result, 2026-12-27:**

Real Claude Code sessions ran a small build plan in a throwaway repository. The
plan did not name a file that usually changes with a planned one, or a document
that the stage makes out of date.

| Run | Result | Cost |
|---|---|---|
| Old kit, wscontext set up, first try | Missed the file. Corrected the document: the test made it too easy to find | $0.36 |
| Old kit, second try | Corrected the document again, for the same reason | $0.37 |
| Old kit, third try | Missed the file and the document | $0.35 |
| New kit, wscontext set up | Passed: one strong suggestion, noted as not affected with a reason. The document was corrected | $0.37 |
| New kit, wscontext not installed | Passed: no check and no word about it. The document was missed | $0.34 |
| New kit, repository not set up | Passed: no check and no word about it. The document was missed | $0.33 |
| New kit, older plan without file lists | Passed: no check of the plan. The document was corrected | $0.37 |
| New kit, every `ctx` call fails | Passed: the report names both checks as not done. The document was missed | $0.39 |
| Total, 8 runs | | $2.88 |

- In a small repository, when the removal is part of the same run, Claude finds
  the out-of-date document without the check. The check helps when the removal is
  no longer in the diff of the run.
- No paid run added a file to a step. The one strong suggestion was noted as not
  affected.
- The kit's new script was tried on macOS only.

## Stage 11 — Proof

Answer "does it help?" in a repository other than this one.

- The same tasks run in three setups: project documents only; documents and
  wscontext; documents, wscontext and the kit.
- The first setup has no access to stored sessions. The earlier benchmarks did
  not have this.
- What is compared: correct results, files missed, rework and tokens.

**Gate:** the result is recorded, whatever it is. It decides whether search by
meaning and the automatic hints stay. Sharing stays as it is, off by default: no
task in this comparison can test it.

**Requirements:** [wscontext-phase-11.md](wscontext-phase-11.md), reviewed 2026-12-27.

**Status:** measured on 2026-12-27. No product code changed and there is no
release (→ ADR-109, ADR-110 in [adr.md](../adr.md)).

**Answer: no extra help was shown in a repository that already has kit
documents.** This is so for code changes and for questions. Running the build
with the kit, on top of wscontext, showed no extra help either. No harm was
shown.

The documents of this repository were written with claude-kit: its structure, its
decisions and its plans. All three setups had them. So "Documents" in the tables
means "a repository fully documented with the kit", not "a repository without
help". Whether wscontext helps where such documents are missing was not measured.

The comparison ran each task **once** in each setup, not twice. This was the
user's choice, so the limits were halved: 2 of 6 changes, 2 of 8 questions. It
used a Python repository. All 34 agreed runs are counted. With 2 repeated runs
the cost was $33.46.

| | Documents | wscontext | wscontext and kit |
|---|---|---|---|
| Changes right at once, of 6 | 6 | 6 | 6 |
| Changes right after one correction, or wrong | 0 | 0 | 0 |
| Files missed, names left in documents | 0 | 0 | 0 |
| Tokens of the changes, agents included | 8,243,097 | 7,773,756 | 8,488,343 |
| Minutes and cost of the changes | 29, $9.86 | 25, $9.68 | 27, $9.71 |
| Changes with a `ctx` call | 0 | 0 | 6, from the kit's checks |
| Questions right, of 8 | 7 | 8 | not run |
| Tokens of the questions | 1,123,340 | 1,035,100 | not run |
| Minutes and cost of the questions | 2, $1.80 | 2, $1.78 | not run |
| Questions with a `ctx` call | 0 | 5 | not run |
| Automatic hints of any kind | 0 | 0 | 0 |

| Task | Documents | wscontext | wscontext and kit |
|---|---|---|---|
| Change 1 | right, 883k | right, 1,347k | right, 1,744k |
| Change 2 | right, 974k | right, 749k | right, 691k |
| Change 3 | right, 1,716k | right, 2,135k | right, 2,109k |
| Change 4 | right, 3,019k | right, 1,908k | right, 2,105k |
| Change 5 | right, 981k | right, 972k | right, 965k |
| Change 6 | right, 670k | right, 662k | right, 875k |
| Question 1 | wrong, 354k | right, 197k | not run |
| Question 2 | right, 120k | right, 126k | not run |
| Question 3 | right, 92k | right, 143k | not run |
| Question 4 | right, 94k | right, 96k | not run |
| Question 5 | right, 95k | right, 93k | not run |
| Question 6 | right, 91k | right, 83k | not run |
| Question 7 | right, 152k | right, 168k | not run |
| Question 8 | right, 127k | right, 129k | not run |

The numbers after each result are tokens.

**What this comparison cannot say:**

- All changes were right without wscontext. There was no error left to prevent,
  so it could not show fewer errors.
- In the 6 changes with wscontext alone, Claude never called `ctx` and got no
  hint. The differences in tokens there are chance.
- No hint of any kind appeared in the paid runs. They say nothing about the
  brief, the plan hint or the commit notice.
- Only Question 1 could be answered from past sessions alone, and only wscontext
  answered it. One question is under the limit of 2. The documents or commit
  messages hold the answer to the other 7.
- The third setup had the same documents as the other two. It tests the kit's way
  to run a plan, which calls `ctx` at fixed moments. It does not test what the
  kit's documents are worth.
- One developer, one repository, 14 tasks. The hidden tests of one change are
  weak. "No extra help was shown" does not mean "it does not help".

**Free checks and the decision for each part:**

| Part | Result | Limit | Decision |
|---|---|---|---|
| Change map, in a Python and a Rust and TypeScript repository, 40 steps | 57.1% of missed files named; 25.3% of suggestions right | 40% and 20% | Passes; stays |
| Plan hint, same steps | 25.0% of suggestions right (21 of 84) | 30% | Off by default |
| Commit notice, Python repository | 24.4% of names right (47 of 193). Without documents with `plan` in their name, 47 of 48 | 90% | Fixed in the next release |
| Commit notice, Rust and TypeScript repository | No names in 37 commits | | |
| First-prompt brief, 20 questions in ordinary words | 5 of 7 briefs name the right session | half | Stays on |
| First-prompt brief, the same in other words than the session | 0 of 4 briefs name the right session | half | |
| Search by meaning, other words | 5 of 20 found, words alone 2: 3 more | 4 more | Removed |
| Search by meaning, ordinary words | 11 of 20 found, words alone 10: 1 more | 4 more | |
| Sharing | Not tested | | Not decided |

- **The brief stays on by the user's decision, not by the rule as written.** The
  stage document (§ 7) asks the questions in other words than the session. By
  that check the brief fails: 0 of 4. On 2026-12-27, before the first paid run,
  the user decided that ordinary words count: 5 of 7. A brief needs two
  distinctive words of a session, and a question in other words shares at most
  one.
- **The plan hint result is close to the limit.** One agent read the plans to
  list the files, and nobody checked the lists.
- **A fault found:** the plan hint reacts only to the `Write` and `Edit` tools.
  Claude often edits plans through the shell, so the hint rarely appears.

The next step is the user's decision about the future of wscontext. No new
feature is planned before it.

## The next release

Decided by stage 11 and **not made yet**. wscontext 0.11.0 still ships with the
plan hint on and with search by meaning available.

- The plan hint is off by default.
- The commit notice leaves out plans. Its free check is repeated.
- Search by meaning is removed.
- Fault to fix: the plan hint does not see an edit made through the shell.

## Open questions

| Question | Needed by |
|---|---|
| What is the future of wscontext, and is it for repositories with kit documents or without them? Stage 11 showed no extra help beside kit documents, and did not measure the other case. The user decides | Before any new feature is planned |

## Not planned

- A replacement for Claude's memory, or for the project's decision documents.
- A general code search. Claude's own search is enough.
- A web page, a server or a background service.
- Support for agents other than Claude Code.
