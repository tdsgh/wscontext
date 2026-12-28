# Roadmap

**Status:** Draft, in review.

The stages after 0.11.0. Stages 6 to 11 are finished and kept as history in
[roadmap-0.11.0.md](hist/roadmap-0.11.0.md), stages 1 to 5 in
[roadmap-0.7.0.md](hist/roadmap-0.7.0.md). What exists now:
[architecture.md](architecture.md).

## Goal

> When a feature is planned, what was decided, tried and rejected before is on
> the table, without anybody having to remember it.

Until 0.11.0 wscontext helped mostly while code was written. Stage 11 showed no
extra help there, in a repository that already has claude-kit documents
([the result](hist/roadmap-0.11.0.md#stage-11--proof)). Claude got every change
right from a finished plan. So the next stages help one step earlier: when the
plan is made.

## Rules for every feature

A feature is built, or kept, only when all three answers are yes:

1. **Does it help when nobody remembers it exists?** The kit has a
   moment for it, and wscontext answers there. Nobody has to think of it.
2. **Does it add something the documents and the code do not already say?**
3. **Is there a sign that it helps, before it is built?** From past features or from
   real use. See [How we measure](#how-we-measure).

And for everything that is shown or added:

- It is short, and it says nothing when there is nothing useful to say.
- It names its source and date. The user sees each addition and can refuse it.
- Past decisions are evidence, not rules. The code, the documents and the user
  win.

## wscontext and claude-kit

| | Its job |
|---|---|
| **wscontext** | Remembers and finds. It has no model, so it cannot judge what matters |
| **Claude** | Searches with `ctx`, opens what it finds, compares it with the documents, and decides what matters |
| **claude-kit** | Says when this happens and where the result goes |

- **claude-kit stands alone.** It has fixed moments that any plugin can extend, and it
  names no such plugin. Without an extension it does not mention the moments.
- **wscontext extends claude-kit.** It knows the kit's moments and brings its own
  instructions for them. All integration work is done in wscontext.
- wscontext still works without the kit. These parts are then not used.
- **Changed on 2026-12-28:** until stage 13 it was the other way round. The kit called
  wscontext, and wscontext did not know the kit. Stage 14 makes the change.
- **Changed from the last roadmap:** a feature no longer has to be useful without
  the kit.

## The new pipeline

| Step | Before stage 14 | With the new pipeline | Stage |
|---|---|---|---|
| Decide what to build | The user names a roadmap stage, or describes a feature | Related past decisions are listed before the description is written | 15, not decided |
| Description → plan | Claude reads the documents and the code | Claude also searches the past for each capability of the description | 14, done |
| Plan is ready: files | The kit asks `ctx map` for files the plan may miss | The same result. The check is part of wscontext | Built in stage 10, moved in 14 |
| Plan is ready: decisions | Nothing | Claude checks the plan against the past: does it contradict a decision, or repeat something rejected? | 14, done |
| Plan is refreshed | Nothing | Additions go into the plan. Conflicts and real gaps become open questions for the user | 14, done |

## How we measure

The old way ran whole tasks with and without wscontext. It was slow and
expensive, and it could not show a difference, because Claude was right without
help. It also tested building, not planning.

**Changed on 2026-12-28: a stage tests that a feature works, and real use shows whether
it helps.**

- The paid runs of a stage are few, small and functional.
- wscontext stores the sessions of real projects. From stage 14 a free report shows what
  the checks said there, and what the user did with it.
- No stage waits for a number of plans or days. The user decides with the data that
  exists.
- A replay is used only for a new idea that has no real use yet.

**The replay, used in stage 12.** Around 20 past features in three
repositories have a description, a plan or both, and nearly all have the sessions
in which they were written.

1. **Take a past feature** as it was: the request, the description and the first
   finished plan. The repository and the stored sessions are cut at that moment,
   so nothing later can leak in.
2. **Run only the new step.** One Claude session reads them, searches the past and
   lists its additions. No code is written and nothing is built.
3. **Look at the difference.** Every addition gets one line and four answers:

| Question | Who answers |
|---|---|
| Is it true, and was it still valid at that moment? | A reviewer agent, from the source |
| Did the documents or the plan already say it? | A reviewer agent |
| Did the later build prove it: was it corrected, asked or fixed afterwards? | A reviewer agent, from the later sessions and commits |
| Would it have helped? | The user, on one page, at most 15 items |

**The second answer also shows who wscontext is for.** An addition that the
documents already hold is worth nothing to a repository with kit documents, but
could be worth something without them. So one replay covers both cases, and no
second run without documents is needed.

**Rules for cost and time:**

- Three features are enough. The question is whether the step finds anything useful,
  not how much it helps.
- One session for each feature. Repeat it only when a fault of the test spoiled it.
- The limits and the budget are fixed before the first run, and the user approves
  both.
- What a script can check without a model is checked by a script.
- A stage that changes only claude-kit runs the kit's tests, not the wscontext
  suite, the acceptance scripts or Linux.
- `acceptance/proof.py` and `acceptance/benchmark.py` stay, but no stage
  runs their paid parts.

## Overview

| # | Stage | Result for the user | Where | Status |
|---|---|---|---|---|
| 12 | Replay | An answer: would past context have made past plans better? | Local test only | Done: passed |
| 13 | Clean-up | The parts that failed are fixed or removed | wscontext 0.12.0 | Done |
| 14 | Planning with the past | A plan that knows earlier decisions, and asks about conflicts | claude-kit 0.5.0 and wscontext 0.13.0 | Done |
| 15 | Starting with the past | Related decisions listed before a feature is described | claude-kit and wscontext | Waits for the user's decision, from real use of 14 |

## The loop for every stage

1. **Requirements.** Copy `templates/feature-phase.md` to
   `wscontext-phase-N.md` and fill it from the stage summary below. Review it
   until the requirements are right.
2. **Build plan.** Copy `templates/build-plan.md` to
   `build-plan-wscontext-phase-N.md`. Route every work package to a layer agent
   in `.claude/agents/`; add an agent only when the stage opens a new layer.
3. **Build.** `/kit:run-build-plan docs/build-plan-wscontext-phase-N.md`.
4. **Gate.** Check the stage's requirements, not real use, as
   [CLAUDE.md](../CLAUDE.md) § Test gates and [How we measure](#how-we-measure)
   say. Record the result here and in the build plan.
5. **Record.** Update `architecture.md` and append ADR entries for decisions taken
   during the build.
6. **Archive.** At the end of the stage, ask the user whether to archive its
   documents. On a yes, `git mv` the requirements into `hist/`, move the build
   plan there too, and fix links (see [CLAUDE.md](CLAUDE.md) § Archiving). On a
   no, they stay until the user asks for it.

Stage 12 is a test, so it needs no separate description: its build plan is enough.

## Stage 12 — Replay

Find out, before building anything, whether past context would have improved past
plans. **Done, 2026-12-28: passed** ([Result](#result-2026-12-28), ADR-111 in
[adr.md](adr.md)).

**What was tried:** the instructions for the new planning step, as plain text given
to Claude. They become wscontext's part of the planning step in stage 14.

- Search the past for each capability of the description, with `ctx find`,
  `ctx show` and `ctx why`.
- Keep a finding only when it could change the plan. Look for a later decision
  that replaced it.
- Compare it with the plan and the documents.
- List at most 5 additions for each plan. Each is one of: a missing fact, a
  conflict with a decision, something tried and rejected, or an open question.
- "Nothing found" is a good answer.

**Features:** 3, one from each of three repositories: the latest one that was built
as planned and has enough later sessions to show what mattered.

**Limits, fixed before the first run:**

| | Passes | The user decides | Stages 14 and 15 are dropped |
|---|---|---|---|
| Plans with at least one useful addition that no document had | 2 or 3 of 3 | 1 of 3 | 0 of 3 |
| Additions that are wrong or were out of date | At most 1 in 5, rounded up | — | More than that |

"Useful" is the user's answer. Useful additions that a document already had are
counted apart: the kit's repositories have documents, so those do not help there.
When only those exist, wscontext is a tool for repositories without good
documents, and the user decides whether to go on in that direction.

**Known weak points:**

- The user knows how each feature ended, and may judge more kindly or more
  strictly than at that time. The answer about the later build is a second,
  neutral sign.
- One of the features is about wscontext itself, so its history is richer than
  usual. The result is shown for each feature.
- With 3 features only a clear result counts.

### Result, 2026-12-28

One session for each feature, none repeated. Each added item was checked against
its source by a reviewer agent and then judged by the user.

| Feature | Additions | Useful | Not sure | Useful, and shown by the later work | Wrong or out of date | Price of the run |
|---|---|---|---|---|---|---|
| Data, in a Python repository | 5 | 4 | 1 | 2 | 0 | $2.33 |
| UI and engine, in a Rust and TypeScript repository | 5 | 5 | 0 | 3 | 0 | $2.00 |
| Change map and plan hint, in wscontext | 4 | 3 | 1 | 1 | 0 | $2.72 |
| **Together** | **14** | **12** | **2** | **6** | **0** | **$7.05** |

**By the limits: passed.** 3 of 3 plans have a useful addition that no document
had. 0 of 14 additions are wrong or out of date; at most 3 were allowed.

**What must be said with the result:**

- Two readings of the limits were not settled before the runs. They were chosen
  after the runs, but before the user read what happened later:
  - An addition is wrong only when its main point is wrong.
  - A document "had" an addition only when it also said what the addition means
    for the plan.
- With the stricter reading of "wrong", 6 of 14 additions have an error in a
  detail, and stages 14 and 15 are dropped.
- With the stricter reading of "a document had it", only one addition counts. That
  is 1 of 3 plans, and the user decides.
- For 13 of 14 additions a document had the background fact.
- No run without wscontext was made. So it is not shown that the documents alone
  would have missed these additions.
- The later work showed 8 of the 14 additions. These include both "not sure" ones.
- The result shows that the idea is worth building. It does not show how much the
  step helps.

**What follows:**

- Stage 14 goes ahead, after stage 13.
- Stage 15 keeps its own condition: only if stage 14 helps. Since 2026-12-28 the user
  decides this from real use.

**Who wscontext is for:** also repositories with kit documents. It found useful
additions there, where the documents held the facts but not what they mean for the
plan. Repositories without documents were not tested.

## Stage 13 — Clean-up

Release what stage 11 decided.

**Requirements:** [wscontext-phase-13.md](hist/wscontext-phase-13.md), reviewed 2026-12-28.

- The plan hint is removed.
- The commit notice and `ctx after` leave out plans. The free check of the notice
  is repeated.
- Search by meaning is removed.
- No change to `ctx find` or `ctx show` is needed for stage 14: no search of the
  replay came back empty. In one run Claude often opened a whole session and
  filtered it by words itself. A search inside one session is not added: stage 14
  will show whether it is needed.

**Gate:** the test gates of the repository. No paid comparison.

### Result

**Done.** The test gates passed on macOS and on Linux, with no paid run
(→ ADR-112, ADR-113, ADR-114 in [adr.md](adr.md)).

The free check of the commit notice. The limit was 90% in each repository.

| Repository | 0.11.0 | 0.12.0 |
|---|---|---|
| wscontext | 29 of 29 names right | 29 of 29 |
| The Python repository of stage 11 | 47 of 193 (24%) | 47 of 48 (98%) |

## Stage 14 — Planning with the past

claude-kit gets a planning step. Before this stage it had a template for a build
plan, but no command that writes one. **Done, 2026-12-28** ([Result](#result-1),
→ ADR-115 to ADR-118 in [adr.md](adr.md)).

**Requirements:** [wscontext-phase-14.md](hist/wscontext-phase-14.md), reviewed 2026-12-28.

- **From description to plan:** the plan is written with the past in view. A short
  section lists what was found: the decision, its date, its source, and what it
  changes.
- **Check of the finished plan:** Claude looks for conflicts with past decisions
  and for things tried and rejected.
- **Refresh:** additions go into the steps they concern. Conflicts and real gaps
  become open questions, asked together with the approval of the plan.
- Without wscontext the planning step works from the documents and the code alone.
- **The dependency turns around:** the kit gets moments that a plugin can extend, and
  names none. wscontext brings the search, the check, and the two checks of stage 10,
  which leave the kit.

- **Report on real use:** what the checks said in real projects, and what became of it.

**Gate:** functional tests only: the free tests of both repositories, and five small
runs with Claude. The additions are not measured again.

### Result

**Done, 2026-12-28.**

**The free gate passed:** 1798 tests on macOS and on Linux, all free acceptance
scripts, and five repeats of 353 timing-sensitive tests. The check that claude-kit
names neither wscontext nor `ctx` passed once the kit's README was rewritten.

**The trial before the build passed.** In a session with Sonnet ($0.21) and one
with Opus ($0.41), a test extension was asked at all four moments, once each, and
every answer arrived before the next step.

**The five runs passed,** with Sonnet, on 2026-12-28.

| Run | What was tried | Result | Cost |
|---|---|---|---|
| 1 | Writing a plan, claude-kit alone | Passed | $0.16 |
| 2 | Writing a plan, with a past in wscontext | Passed, then repeated: 2 entries, both applied. The check of the finished plan found nothing new | $0.45, repeat $0.43 |
| 3 | Writing a plan, repository not set up | Passed | $0.18 |
| 4 | Writing a plan, `ctx` fails | Passed: three checks noted as failed | $0.33 |
| 5 | Running a Draft that was written without the command | Passed: 1 entry, asked. 1 document listed and corrected | $0.61 |

All paid runs of the stage, with the trial and the repeat: $2.78.

**What must be said with the result:**

- The first run 2 passed its judge but had a defect that the judge missed. The
  section of the first search reached the plan late. So entries were repeated,
  and their count was wrong. The texts and the judge were corrected, and the
  repeat passed.
- In the small repository of run 2, its two agents cost about $0.25 together. This
  says nothing about the price in a real repository.

**Not measured:**

- How much the checks help in real work.
- The price of the search before writing, in real use.
- Windows.

## Stage 15 — Starting with the past

Before a description is written, Claude lists related past decisions.

**Status:** not decided. The user decides with the report on build plans
(`ctx dev stats plans`). It needs one more moment in claude-kit.

**Why it comes last:** the first prompts of past features say little, mostly "start
stage 9". The request is in the roadmap section they point to. So Claude has to
read the request first and search then. A search with the words of the prompt
alone has little to work with. The first-prompt brief of wscontext does exactly that
today; this stage also decides whether it stays.

## Later: the changed copy wins a merge

When only one side changed a session's copy, keep the changed one, whatever its
size. Today the longer copy wins (→ ADR-088 in [adr.md](adr.md)). No stage is
assigned yet.

## Open questions

None.

## Not planned

- A list of all past decisions, or a second store of them. Stage 9 checked it and
  did not build it (→ ADR-108).
- History shown while code is edited. Stage 8 checked it and did not build it
  (→ ADR-100).
- A replacement for Claude's memory, or for the project's decision documents.
- A general code search. Claude's own search is enough.
- A web page, a server or a background service.
- Support for agents other than Claude Code.
