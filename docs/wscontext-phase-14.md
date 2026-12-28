# wscontext — stage 14 feature description

**Status:** Reviewed 2026-12-28. Not built yet.

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-14.md`, kept local and
not in the repository. The stage summary is in
[roadmap.md](roadmap.md#stage-14--planning-with-the-past).

## 1. Purpose

A plan can contradict an earlier decision, or repeat something that was tried and
rejected, because nobody remembers it at that moment. The replay of stage 12
checked three finished plans against the past. It found 14 additions, and the user
wanted 12 of them.

claude-kit can run a build plan, but it has no command that writes one. So there is
no moment at which the past is searched. This stage adds that command, and
wscontext brings the search.

It also turns the dependency around. Today claude-kit knows wscontext and calls it.
From this stage the kit stands alone, and wscontext extends it.

## 2. What we are building

**In claude-kit:**

- **A command that writes a build plan** from a feature description:
  `/kit:write-build-plan`.
- **Fixed moments that another plugin can extend.** The kit names no such plugin.
- **One round of questions at the end,** together with the approval of the plan.

**In wscontext:**

- **A search of the past before the plan is written,** for each capability of the
  description.
- **A check of the finished plan against the past:** does it contradict a decision,
  repeat something rejected, or miss a known fact?
- **The two checks of stage 10,** which move here from the kit: the files that a plan
  may miss, and the documents to check at the end of a stage.
- **A report on real use,** for the developer of both tools: what the checks said in
  real projects, and what became of it.

## 3. Scope of stage 14

**In.**

- Who knows whom (§ 4).
- The command (§ 5) and the moments (§ 6), in the kit.
- The search (§ 7), the check of the plan (§ 8) and the checks that move (§ 9), in
  wscontext.
- What the plan shows (§ 10), the questions and the approval (§ 11).
- Plans that were not written by the command (§ 12).
- claude-kit 0.5.0 and wscontext 0.13.0 (§ 13).
- Data about real use, and a report on it (§ 14).

**Out.**

- New `ctx` commands for users, or changes to what the present ones print.
- Measuring how much the checks help. Real use shows it later (§ 14).
- A command that writes a roadmap or a feature description.
- A search of the past before a description is written. That is stage 15.
- A check of plans in repositories that do not use the kit.
- Any other extension than wscontext.
- A search inside one session. The report of § 14 shows whether it is needed.

## 4. Who knows whom

| | Knows | Decides |
|---|---|---|
| **claude-kit** | Its own moments. No extension by name | When an extension is asked, what happens with its answer, what the user is asked |
| **wscontext** | The moments of the kit | How to search, what is worth reporting, and when to say nothing |

**Required:**

- The kit does all its work without any extension. It then does not mention
  extensions.
- Nothing in the kit names wscontext or `ctx`: no command, script, template, test or
  README.
- wscontext does all its present work without the kit. The new parts are then never
  used, and the user is not offered them.

## 5. The command

The user names a feature description, or a roadmap stage that needs no separate
description.

**A user can see:**

- a new build plan, with the status Draft until the user approves it;
- the same form of plan as today: steps with an agent, a gate and a list of files;
- at the end, one round of questions (§ 11), and then the command that starts the
  build in a new session.

**Required:**

- The plan covers every requirement of the description. One that it leaves out is
  named, with the reason.
- An open question of the description that has no answer yet is asked in the round
  of § 11. It is not answered silently.
- The command writes the plan and changes no other file. It builds nothing and
  commits nothing.
- An existing plan is never overwritten. For a Draft, the command offers to check it
  (§ 12). For a reviewed plan, it says so and stops.
- Without a description or a roadmap stage, the command says what is missing and
  stops.

**Deliberately cannot:**

- Write the description. That is a decision about what to build, and it belongs to
  the user.
- Start the build.

## 6. The moments that can be extended

| Moment | The kit gives | The kit does with the answer |
|---|---|---|
| Before a plan is written | The description | Writes the plan with the findings in view |
| A plan is ready, before the approval | The plan and its description | Puts facts and files into the steps, and turns conflicts into questions |
| Before the documents of a stage are written | The point where the stage started | Gives the list to the step that writes the documents |
| After the documents are written | The same | Corrects what is left |

**Required:**

- The kit asks every installed extension that says it serves the moment, and waits for
  its answer.
- An answer is a suggestion. The code, the documents and the user win.
- An extension changes nothing itself. Only the kit writes into the plan.
- An extension that has nothing to say here, for example because it is not set up in
  this repository, is not mentioned in any message or in the plan.
- An extension that fails does not stop the work. The final message says in one line
  what was not done.
- The kit describes the moments in its README, so that another plugin can use them.

**Deliberately cannot:**

- Add a moment, or change what the kit asks the user to approve.

## 7. wscontext: the search before writing

This and §§ 8 and 9 give an answer only when wscontext is switched on and set up in
the repository.

**What happens:**

1. Claude reads the description and notes its capabilities and important choices.
2. It searches the past for each of them, with other words when nothing comes.
3. It keeps a finding only when it can change the plan.
4. It looks for a later decision that replaced the finding. What is no longer true
   is left out.

**Required:**

- At most 5 findings, the most important first.
- "Nothing found" is a good answer.

## 8. wscontext: the check of the finished plan

The check runs once, when the plan is complete. It has a narrower question than
§ 7: what is wrong or missing in **this** plan, given the past?

**It looks for:**

- a conflict with an earlier decision;
- something that was tried and rejected;
- a missing fact that changes a step;
- a question that only the user can answer.

**Required:**

- At most 5 additions, the most important first. A finding of § 7 is not repeated.
- Each addition says whether it is a fact for a step, or a question for the user.
- An addition that contradicts the plan, or changes what the stage builds, is always a
  question.

**Deliberately cannot:**

- Find everything. It finds what was said or committed in this repository, in words
  that a search can match.
- Decide against the user, the code or the documents. The past is evidence, not a
  rule.

## 9. The checks that move from the kit

- **Files that a plan may miss.** Asked when a plan is ready, together with § 8.
- **Documents to check.** Asked before and after the documents of a stage are written.

**Required:**

- With wscontext set up, a user sees the same results as with claude-kit 0.4.2: the
  added files, the list of files that are not affected, and the corrected documents.
- The rules of stage 10 for both checks stay
  ([§ 6 and § 7](hist/wscontext-phase-10.md#6-the-check-of-the-plan)). Only the place
  where they are kept changes.
- The kit keeps the parts that need no history: the list of files in each step, and
  the rule that two steps with a common file do not run at the same time.

## 10. What the plan shows

**A user can see** one short section, "From the past". Each entry has:

- what was decided or found, in one or two sentences;
- its date, and the session or commit it comes from;
- a short quote;
- what it changes in the plan, and in which step;
- the document that already says it, if there is one;
- what became of it: applied, asked (with the answer), or refused.

**Required:**

- Everything from the past that changed the plan is in this section, except the added
  files, which are marked in the steps as today. Nothing is added silently.
- The user can refuse an entry. Its change is then taken out of the plan, and the
  entry stays with the note "refused", so that it is not suggested again for this
  plan.
- When the search found nothing, the section says so in one line. This also shows
  that the search was done.
- Without wscontext the section is not there.
- The title and the entries come from wscontext. The kit does not know the title.

## 11. The questions and the approval

**A user can see** one round of questions: the open questions of the description and
of the extensions, and whether to mark the plan as reviewed.

**Required:**

- Each question says what was decided before, when, and what the plan says now. It
  offers concrete answers and recommends one.
- Each answer says what it changes in the plan. So the approval also covers these
  changes.
- When the user gives an answer of their own that changes the plan in another way,
  the changed plan is shown and the approval is asked again.
- After a yes, the answers are in the plan, the plan is marked as reviewed, and the
  command stops.
- After a no, the plan stays a Draft with the answers in it.
- A plan without open questions gets only the question about the approval.

## 12. Plans that were not written by the command

A Draft can also come from a conversation, or from before this stage. Today
`/kit:run-build-plan` stops at a Draft, checks its files and asks for the approval.

**Required:**

- For such a Draft, `/kit:run-build-plan` has the moment "a plan is ready" too. So it
  gets the checks of § 8 and § 9, with § 10 and § 11 (§ 17, question 1).
- The check runs once for a plan. A plan that was checked is not checked again.
- A plan that is already reviewed is not checked.

## 13. The new versions

This stage ends with claude-kit 0.5.0 and wscontext 0.13.0.

| Installed | What the user gets |
|---|---|
| Both new | Everything in this document |
| New kit, wscontext 0.12.0 or older | The command, without any check from wscontext. No message about it |
| claude-kit 0.4.2, new wscontext | The two checks of stage 10, as today. Nothing twice |

**Required:**

- wscontext is released first, so that nobody who updates both loses a check in
  between.
- A repository that already uses the kit gets the command with the kit's update.
  Nobody has to apply the kit again.
- The command also works with the older plan templates that such repositories have.
- Nobody has to run a command or change a setting after the update of wscontext.
- The kit's README describes the command and the moments. wscontext's documents
  describe what it adds to the kit.
- The changelog of wscontext says that the kit's checks need 0.13.0 from claude-kit
  0.5.0 on.

## 14. Data about real use

The value of the checks shows in real projects, not in tests. wscontext already stores
the sessions of these projects, so most of the data is there.

| To know | Where it is today | What this stage adds |
|---|---|---|
| Was an extension used at each moment? | The sessions show each kit command and each skill that Claude used | — |
| What did the checks say? | The sessions, as free text | A fixed form for each entry (§ 10), and a number |
| What did the user decide? | The sessions hold each question and its answer | The outcome in each entry (§ 10) |
| Did a check find nothing, or fail? | Only in the text of the session | One fixed line for each case |
| Which files were suggested, added or not affected? | The plan and the sessions | — |
| Which version of wscontext gave the answer? | Nowhere | The version, in the section "From the past" |
| Did the build prove an entry right or wrong? | The later sessions and commits of the same plan | — |
| What did it cost? | Tokens and times in the sessions | — |

**A developer can see** a report over one or more repositories:

- for each plan: the moments, and whether wscontext answered, found nothing, failed or
  was not used;
- the entries by kind and by outcome;
- the suggested files: added, or not affected;
- the documents that were listed, and how many were corrected;
- the searches that came back empty, and how often a whole session was opened;
- the time and the tokens of the checks;
- where to look: the plan and the session of each entry.

**Required:**

- The report is free and uses no model.
- It reads only what is stored already. Nothing new is recorded in the background, and
  nothing leaves the machine.
- It can be limited to a period or to one version of wscontext.
- It also reads plans from before this stage, for the checks of stage 10. What it cannot
  tell is shown as unknown, not as zero.
- A deeper look, whether an entry was right and the later build proved it, is done by
  Claude on request, starting from the report. No stage has to wait for it.

**Deliberately cannot:**

- Say whether a plan became better. It shows what was suggested and what was accepted.
- Show entries that a check should have found, but did not.
- Cover a repository where wscontext is not set up.

## 15. Cross-cutting requirements

- wscontext only reads at these moments. It does not set up, sync or import anything.
- The kit's rules on approvals stay as they are.
- What the new parts add to every session of a wscontext user, with or without the
  kit, is at most a short description.
- The checks do not ask the user for a rating. The answers to normal questions are
  enough.

## 16. Acceptance

The tests ask whether the stage works. They do not measure how much it helps.

**Free tests.**

- The kit's free checks and its validation pass. A search through the kit finds neither
  `wscontext` nor `ctx`.
- The test gates of wscontext pass on macOS and on Linux.
- wscontext says whether it is ready, in a repository that is set up, one that is not,
  one where it is switched off, and outside of Git.
- The report of § 14 gives the right counts for recorded sessions: every kind of entry,
  every outcome, nothing found, failed, and not used. It also runs on the real
  repositories of this machine without an error.

**Small runs with Claude.** A script makes a small repository with a feature description
and a history. In that history one approach was rejected, one decision was later
reversed, and two files nearly always change together.

| Run | What must be seen |
|---|---|
| 1. Writing a plan, no extension installed | A complete plan that covers every requirement. Nothing mentions an extension |
| 2. Writing a plan, wscontext set up | The rejected approach is in "From the past", or in a question. The reversed decision is not shown as valid. The missing file is added, or has a reason. Each entry has its source, date and outcome |
| 3. Writing a plan, repository not set up | A complete plan. No message mentions wscontext |
| 4. Writing a plan, wscontext failing | A complete plan. The final message names what was not done |
| 5. Building from a Draft that Claude wrote without the command, wscontext set up | The Draft gets the check before the approval. A document that names a removed function is corrected |

In runs 1 to 4 only the plan changes. In all five nothing is committed, and the files are
checked by a script. The report of § 14 reads the sessions of runs 2, 4 and 5 correctly.

Before anything is built, one or two smaller runs try whether Claude finds an extension
at a moment. When it does not, the way of finding it is changed first.

**Cost.** The five runs of stage 10 cost $1.80 together. These do more, so about $3 to $5
is expected for all runs, with the trial. They need one go-ahead.

**No check by hand,** and no run on past features. The first real use is the plan of the
import stage in the Python repository of stage 11, when the user wants it. It is normal
work and not a condition for the release.

## 17. Open questions

None. All four were answered on 2026-12-28:

1. **Does `/kit:run-build-plan` also check a Draft against the past?**
   - **Yes (recommended).** Plans written in a conversation get the same check, and
     nobody has to remember the new command. This is also the case that stage 12
     tested. The review of such a Draft then costs about $2 to $3 more.
   - **No, only the new command does it.** Simpler, but a plan that was written
     without the command is never checked.
2. **Is the check measured again on the three features of stage 12?**
   - **No (chosen).** Stage 12 has already shown that the idea is worth building.
     Another round costs about $7 and says little about other projects. Real use gives
     better data.
   - **Yes, with at least 8 of the 12 additions found again.** This was the first answer
     on the same day, and it is replaced.
3. **Is planning a real feature a condition for the release?**
   - **No (chosen).** It is the first real use, and its data goes into the report.
   - **Yes.** The release would wait for a plan that has nothing to do with it.
4. **Who depends on whom?**
   - **The kit has moments, and wscontext extends them (chosen).** The kit stays
     independent, and another plugin can use the same moments. Claude has to notice
     the extension, so this is tested.
   - **wscontext adds its instructions when a kit command starts.** The kit needs no
     change, but a change in the kit can break wscontext without anybody noticing.
   - **wscontext has its own command for the check.** Somebody has to remember it.

## 18. Feasibility

- **Already known.**
  - **The check of a finished plan works.** In stage 12 it gave 14 additions for 3
    plans: 12 wanted, none wrong in its main point.
  - **Its price:** $2.00 to $2.72 for a plan, and 2 to 4 minutes.
  - **Search by words is enough.** None of the 71 searches came back empty.
  - **The two checks that move** were built and tested in stage 10.
  - **The stored sessions hold what the report needs.** Checked on 2026-12-28 in three
    repositories with 92 sessions. Claude asked the user 686 times, and 664 of these have
    an answer. For all 33 build plans the session that wrote them is there, and for 25
    also the session in which the kit ran them.
  - **A plugin can bring instructions that only Claude uses,** and that the user does
    not see in the list of commands. Claude Code documents this.
- **New but straightforward.** The report, and the command itself. Claude already writes
  such plans from the kit's template when it is asked.
- **Known costs.**
  - Data comes slowly. In the two other repositories wscontext was asked 11 times in the
    last 30 days. The first reports are for reading single cases, not for percentages.
  - Two releases, and a move of working checks. Most of the added work is in the move
    and its tests.
  - Every plan with wscontext takes a few minutes and a few dollars more.
  - The user has up to 10 entries more to read for each plan.
- **Not checked.**
  - **Whether Claude finds the extension at every moment.** Today the kit calls
    wscontext by name, which is more certain. The small runs show it, but a few green
    runs are not a guarantee. The kit cannot report a check that was skipped this way,
    because it does not know that it exists. The report of § 14 shows it afterwards.
  - **How good the additions are.** No test of this stage shows it. The instructions of
    stage 12 change on the way into the product, and they are not measured again. A step
    that works but suggests worse things is found only in real use.
  - **The search before writing (§ 7).** Stage 12 tested only finished plans.
  - **Details.** 6 of the 14 additions had an error in a detail. The user can check
    the quote and the source of each entry.
  - **A search inside one session.** In one replay run Claude opened whole sessions
    and filtered them itself. The report of § 14 shows whether that is common.
  - Windows.

## 19. Beyond stage 14

- Stage 15 searches the past before a description is written. The user decides about it,
  with the report of § 14 at hand. No number of plans or days has to be reached first. It
  needs one more moment in the kit.
- A search inside one session, if the report shows that it is needed.

## 20. Notes for implementation planning

Working notes, not requirements.

The first thing to settle is how the kit recognises an extension. Claude sees the short
description of every installed skill, so an agreed phrase or an agreed name could mark
the ones that serve a moment. Planning tries this in a small free or cheap test before
anything is built on it. It also decides whether wscontext brings one skill for all
moments or one for each: every description costs some context in every session, also for
users without the kit.

The instructions that were tried in stage 12 are the starting point for the check. They
are in the archived build plan of stage 12 and beside the three saved cases, both local.
They write a separate file and change nothing in the plan. In the finished step wscontext
answers and the kit writes. Planning decides the form of the answer, and how a run
that nobody can answer handles the questions.

In stage 12 a fresh session did the check. It had not written the plan. In the new
command, the session that wrote the plan would check its own work, with a long
conversation behind it. Planning decides between that and a separate agent. The kit's
present rule is that its optional checks run in the session and never in an agent.

The script of the kit that finds out whether wscontext is ready, and that covers changes
which are not committed yet, moves to wscontext with the checks. Its tests move too, and
so do the parts of the kit's acceptance script that need wscontext. The kit keeps the
line in a plan that says where the stage started, because it hands this over. Text that
moves into wscontext follows its rules: no calls that work only on macOS and Linux in
application code, and shell only in the launchers.

The moment "a plan is ready" is needed in two commands of the kit. Planning decides where
its text lives, so that it exists only once. The instructions for writing a runnable plan
are in the running command today, and move to the new command or are shared.

One round of questions has a technical limit of four questions, and the approval is one
of them. Planning decides what happens with more.

The report reads the stored copies of sessions, not the logs of wscontext: a log is limited
in size and keeps only one older file. Old copies can be removed from the working store and
are then read from the history. A plan can be edited through the shell, so the report cannot
rely on the edit tools of Claude. It finds the section "From the past" in the plan file or in
the session that wrote it. The plans of some repositories are not in Git. Planning decides
whether the report is a view for developers beside the present ones, and how it names more
than one repository. No private repository name goes into a committed file.

The three saved cases of stage 12 are not a part of any gate now. They stay until the user
says otherwise: they are useful to look into a check that behaves badly.

On this machine the kit is loaded from its working folder, so a half-finished change
affects the next session. Stage 10 was built in a copy of the kit. The build of this stage
itself runs with the old kit and its checks.

A possible order: a trial of how an extension is recognised; the command and the moments
in a copy of the kit; the two checks in wscontext; the check against the past and the
search; the report; the small runs; the documents and the roadmap; the release of wscontext,
then of the kit.
