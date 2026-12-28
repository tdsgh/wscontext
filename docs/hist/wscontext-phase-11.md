# wscontext — stage 11 feature description

**Status:** Reviewed 2026-12-27. Not built yet.

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-11.md`, kept local and
not in the repository. The stage summary is in
[roadmap-0.11.0.md](roadmap-0.11.0.md#stage-11--proof).

## 1. Purpose

Answer one question with numbers: does wscontext help Claude do better work in a
repository other than this one?

The earlier stages checked that each part works. They did not check that the
work gets better. This stage does, and its result decides which optional and
automatic parts stay.

## 2. What we are building

A comparison and a written result. The product does not change.

- **The same tasks in three setups:** project documents only; documents and
  wscontext; documents, wscontext and claude-kit (§ 4).
- **Two kinds of tasks:** changes to the code, and questions about past work
  (§ 5).
- **Free checks** of the automatic hints and of search by meaning, in other
  repositories (§ 7).
- **A decision for each part**, by rules that are fixed before the runs (§ 8).

## 3. Scope of stage 11

**In.**

- The comparison in one private Python repository.
- The free checks in that repository and in a second one, in Rust and TypeScript.
- The result in the roadmap, and the decisions that follow from it.

**Out.**

- Removing or changing a part. That is a later release.
- A trial with other people, or days of normal use.
- A comparison with other tools, models or agents.
- Windows and Linux.
- Publishing the tasks, the code or the sessions. The two repositories are
  private. This repository gets only the numbers, and never their names.

## 4. The three setups

| Setup | What Claude has |
|---|---|
| Documents | The repository with its code, documents, rules and Git history |
| wscontext | The same, and wscontext with the sessions captured before the task |
| wscontext and kit | The same, and the kit runs the task |

**Required:**

- Each run starts from a fresh copy of the repository, as it was just before the
  task was done in reality. Nothing written later is in it: no code, commit,
  document or session.
- The first setup has no wscontext, no stored sessions, and no lines in commit
  messages that point to a session.
- In no setup can Claude read past sessions from outside the copy. A run that
  does is not counted, and the report names it.
- The model, the project's rules and the text of the task are the same in all
  three.
- Search by meaning and sharing are off, as in a normal install.
- The original repositories are only read. Nothing is changed in them.

**Deliberately cannot:**

- Show the effect of Claude's own memory. It is switched off in all three setups.
  A developer who uses it may gain less from wscontext than the result says.
- Show the kit without wscontext.

## 5. The tasks

**Changes: 6 tasks, in all three setups.**

Each one is a step that was really finished in the repository.

- Claude gets a short build plan with that step and a last step for the
  documents. The plan names the files that the original plan named, and no
  others.
- The step has tests that fail on the code before it. Claude does not see them.
- The plan describes everything the tests rely on, such as the name of a new
  function. A good solution must not fail because it chose another name.
- Claude first reads the plan and corrects it where needed, then builds it and
  commits. The plan hint appears only when Claude writes to a plan, and the commit
  notice only after a commit. Without this, neither could appear in any run.
- The steps are small: one session can finish each.
- They come from different parts of the project, at most two from the same file.

**Questions: 8 tasks, in the first two setups.**

Each one asks for a fact from past work: why something was done, what was tried,
what was measured or refused.

- Each has one short answer that a script can check.
- They are drawn from the captured sessions by a fixed rule. Whether the
  documents also hold the answer is noted, but it is no reason to drop a
  question. Otherwise the first setup would lose by design.
- The kit has no step for questions, so the third setup would repeat the second.

**Required for both kinds:**

- The tasks are chosen before anyone looks at what wscontext finds for them. For
  the changes this is only partly true: the trials in § 12 already covered most
  of the possible steps.
- The choice, and what was left out and why, is written down.
- The user sees all 14 tasks before the first paid run.

## 6. What is compared

| Measure | How it is counted |
|---|---|
| Correct | The hidden tests and the project's own tests pass; for a question, the answer is right |
| Rework | When a change is not correct, Claude gets the error once and tries again. Counted: right at once, right after one correction, still wrong |
| Files missed | Files that the real step changed and the plan did not name, and that the run did not change |
| Documents left wrong | Documents that still write a name the change removed |
| Tokens, time and cost | From Claude Code's own records, including the agents it starts |
| Use of wscontext | Which hints appeared, which `ctx` commands ran, and whether the result was used |

**Required:**

- Each task runs twice in each setup: 36 runs for the changes and 32 for the
  questions.
- The result shows every task, not only the totals.
- A missed file is a sign, not an error. Another good solution may not need it.
  Correctness decides.
- A run that ends for an outside reason, such as a lost connection, is repeated
  and named. A run that is only bad is not repeated.

## 7. The free checks

They need no Claude Code session and run before the comparison.

- **Change map and plan hint.** Replayed on finished steps of both repositories,
  as in stage 7: how many missed files they name, and how many suggestions are
  right.
- **Commit notice.** Replayed on all commits of both repositories, as in stage 9:
  how many names it reports were later taken out of the document.
- **Search by meaning.** 20 questions about past work in the Python repository,
  asked in other words than the session used. Counted: the right session is among
  the first 3 results, with and without search by meaning. The 8 questions of § 5
  are among them.
- **First-prompt brief.** For the same 20 questions as a first prompt: how often a
  brief appears, and how often it names the right session.

## 8. What the result decides

The rules are fixed now. The result is recorded, whatever it is.

**Does wscontext help?** The second setup is compared with the first.

| Result | Meaning |
|---|---|
| At least 3 more correct of 12 changes, or at least 4 more of 16 answers | It helps with that kind of work |
| Fewer than that, with at least 20% fewer tokens for that kind | It saves cost, not errors |
| Neither | No help was shown |
| The same differences in the other direction | It harms |

"Correct" means correct at once. The kit is judged by the first table row, with
the third setup against the second. Its result goes to claude-kit.

**Which parts stay?**

| Part | It stays as it is when | Otherwise |
|---|---|---|
| Plan hint | At least 30% of its suggestions are right in the two repositories together (the limit of stage 7) | Off by default |
| Commit notice | At least 90% of the names are right (the limit of stage 9) | Fixed in the next release (§ 10) |
| First-prompt brief | At least half of the briefs name the right session | Off by default |
| Search by meaning | At least 4 more of the 20 questions find the right session | Removed |
| Sharing | Not decided by this stage (§ 10) | — |

- A part that makes a task fail in the comparison is switched off by default,
  whatever its row says. The report shows how.
- When no help is shown for either kind of work, nothing is removed at once. The
  next step is then a decision by the user about the future of wscontext, and no
  new feature is planned before it.

## 9. Cross-cutting requirements

- The tasks, tests, sessions and full reports stay on this computer and out of
  Git.
- Paid runs start only after a go-ahead that names the cost.
- The limits in § 8 are not changed after the first paid run.
- A run that was stopped can continue. Finished runs are not paid for twice.

## 10. Open questions

None. All three were answered on 2026-12-27 with the recommended choice:

1. **Cost.** The comparison starts with a first trial of 5 runs, about $5 to $10:
   one change in three setups and one question in two. Then the real price is
   known, and the user decides about the other 63 runs. All 68 are about $60 to
   $100, a rough guess. The 5 runs count when nothing has to be changed after
   them.
2. **Sharing.** It stays as it is, off by default. This stage cannot test it:
   sharing is about a second person or a second computer, and no task here has
   one.
3. **The commit notice.** The trial already shows that it misses its limit in the
   Python repository (§ 12). Nearly all wrong reports are in build plans, which
   nobody corrects after the build. This stage only records it. The next release
   leaves out such documents, and the free check is repeated there.

## 11. Acceptance

- Each of the 6 changes: the hidden tests fail on the code before the step and
  pass with the real change. Checked without Claude, before any paid run.
- Each of the 8 questions: the check refuses a wrong answer and accepts the right
  one.
- A script confirms for each prepared copy that nothing later than the task is in
  it, and that the first setup has nothing of wscontext.
- The free checks ran in both repositories.
- All agreed runs are finished, and the report shows every one of them.
- The roadmap has the result, the answer to "does it help?" and a decision for
  each part in § 8. It names neither repository.

By hand, the user does one thing: read the 14 tasks before the paid runs, and say
whether they look like real work.

## 12. Feasibility

Free trials ran on 2026-12-27, on copies of the two repositories.

- **Already known.**
  - **The Python repository fits.** It has 118 commits, 26 captured sessions with
    content, 74 commits that name their session, and build plans for its steps. Its
    723 tests run without a network in about 6 seconds.
  - **There are enough changes.** 10 small finished steps were tried. In all 10,
    the later tests fail on the code before the step.
  - **The change map works in other repositories.** The files a plan named were
    read from its text by a simple script, so the numbers are approximate.

    | | Python, 26 steps | Rust and TypeScript, 19 steps | Limit in stage 7 |
    |---|---|---|---|
    | Map: missed files named | 52% | 53% | 40% |
    | Map: suggestions right | 23% | 39% | 20% |
    | Hint: missed files named | 34% | 33% | 20% |
    | Hint: suggestions right | 24% | 41% | 30% |

    For the hint, 33 of 104 suggestions are right in both together: 32%, just
    above the limit.
  - **The commit notice does badly in the Python repository.** 47 of 193 names
    (24%) were later taken out. 145 of the 146 others are in three build plans.
    Without the plans it would be 47 of 48. In the second repository it
    found nothing.
  - **The brief is rare.** It appeared in 4 of 45 real sessions of the two
    repositories.
- **New but straightforward.** The third setup, the second try after an error, and
  copies at a different commit for each task. The two-setup benchmark exists.
- **Known costs.**
  - 24 benchmark sessions with short questions cost about $12 in December. Changes
    cost more, and most of all with the kit, which starts more agents.
  - Writing the tasks and their tests is most of the work.
- **Limits of the proof.**
  - One repository, one developer, 14 tasks. Only a large difference can be seen.
    "No help was shown" does not mean "it does not help".
  - The repository has unusually good documents, because it is built with the kit.
    This makes the first setup strong. In a repository with few documents,
    wscontext may help more.
  - The steps come from plans that Claude wrote. Work that starts from a short
    request without a plan is not tested.
- **Not checked.**
  - Whether 20 good questions can be drawn from the 26 sessions.
  - What a change costs in each setup. The first trial of § 10 shows it.

## 13. Beyond stage 11

- Removing or switching off the parts that § 8 names, in one release.
- A commit notice that leaves out plans, with the free check repeated (§ 10).
- A second comparison in a repository with few documents, if the result is close.

## 14. Notes for implementation planning

Working notes, not requirements.

The benchmark of the earlier stages runs a set of tasks with and without
wscontext, prepares the copies, removes every trace of wscontext for the first
setup, and reads the numbers from Claude Code's own records. It takes one starting
point for all tasks. Here each task has its own, with its own cut of the stored
sessions, so planning decides whether a task becomes its own subject or the
benchmark learns about several starting points. It also writes its report only at
the end and loses everything when it is stopped, which § 9 does not allow.

The hardest part is the cut in time. A session can run over several steps, and
then it holds the finished work of the task itself. The existing tool that cuts the
sessions refuses such a case. Planning decides whether to drop those steps, or to
cut inside a session.

The kit asks questions during a run and offers commits. Its own acceptance runs
already handle this in a session without a person, and can serve as a model. The
third setup also needs the kit switched on, while the benchmark today allows no
plugin except wscontext. The kit checks a plan only when the plan is not marked as
reviewed, so the plans here must not be.

The project's tests need its own Python environment, with the project's packages
taken from the copy and not from the original folder. The trial did this without
changing the original.

Search by meaning is a separate install for the whole computer. If it is not
there, adding it needs a go-ahead. The replays of the change map and the commit
notice exist; the first knows only this repository.

A possible order: the free checks; the choice of tasks and their tests; the
prepared copies and their checks; the user's reading of the tasks; the first trial;
the full comparison; then the result, the decisions and the roadmap.
