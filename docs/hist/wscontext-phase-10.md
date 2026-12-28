# wscontext — stage 10 feature description

**Status:** Reviewed 2026-12-27. Not built yet.

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-10.md`, kept local and
not in the repository. The stage summary is in
[roadmap-0.11.0.md](roadmap-0.11.0.md#stage-10--claude-kit-integration).

This document asks for less than the first version of the roadmap: four of its
six rows are left out or changed, because trials on this repository spoke against
them. § 9 lists them.

## 1. Purpose

wscontext can show what a planned change touches, and which documents to check
after it. Claude rarely asks for either on its own.

claude-kit has fixed moments where these answers are useful: when a build plan
is reviewed, and when the documents of a stage are written. This stage makes the
kit ask at those moments. The user does not have to remember it.

## 2. What we are building

All changes are in claude-kit.

- **A list of files for each step** of a build plan. It is useful without
  wscontext too.
- **A check of the plan before it runs.** The kit asks wscontext what else the
  listed files touch. Each strong suggestion gets an answer in the plan.
- **A check of the documents at the end of a stage.** The kit asks wscontext
  which documents to check, and the docs step works through them.
- **Silence without wscontext.** The kit then works as it does today.

## 3. Scope of stage 10

**In.**

- When the kit asks wscontext (§ 4).
- The list of files in a build plan (§ 5).
- The check of the plan (§ 6).
- The check of the documents (§ 7).
- A new kit version, and repositories that already use the kit (§ 8).

**Out.**

- Any change in wscontext, except its roadmap and this document.
- A search in past sessions when a roadmap or a feature description is written
  (§ 9).
- wscontext's opinion on which steps can run at the same time (§ 9).
- A check of the documents after each step (§ 9).
- A new kit command that writes roadmaps, feature descriptions or build plans.
- Measuring whether the result is better work. That is stage 11.

## 4. When the kit asks wscontext

The kit asks only when both are true:

- wscontext is installed and switched on;
- the repository is set up for it.

**Required:**

- In every other case the kit says nothing about wscontext. It does not suggest
  installing it or setting it up.
- The kit finds out without running a wscontext search. In a repository that is
  not set up, a search does not fail: it answers "No results" and creates a
  data folder inside `.git`.
- When wscontext is set up but a call fails or gives no answer, the run goes on.
  The final report says in one line which check was not done.
- What wscontext returns is a suggestion. The code, the plan and the project's
  documents win.
- The kit only reads. It never sets up, syncs, imports or changes anything in
  wscontext.

**Deliberately cannot:**

- Be switched off separately. Who does not want the checks switches wscontext
  off for the repository.

## 5. The list of files in a build plan

Each step of a build plan lists the files it expects to change or create.

**A user can see:**

- under each step, the list of files, with new files marked as new.

**Required, with and without wscontext:**

- Two steps that list the same file do not run at the same time, even when the
  plan says they can. The kit names the shared file and runs them one after the
  other.
- A step that changes no files, such as a check by hand, says so.
- The list is an expectation. A step may change other files, and the plan does
  not have to be corrected afterwards.
- A plan without these lists still runs. The kit then skips the check in § 6
  and says nothing about it.

## 6. The check of the plan

The kit already stops at a plan that nobody has reviewed yet, and asks whether
to mark it as reviewed. The new check runs just before that question.

**What happens:**

1. For each step that is not done, the kit asks wscontext what else the step's
   files touch.
2. It keeps the strong suggestions: files that changed together with a listed
   file at least twice, and in at least half of the listed file's commits. At most 5
   for each step.
3. Claude opens each suggested file and decides. Either the file is added to a
   step, or it is noted as not affected, with a short reason.
4. The user gets the plan with these answers, and the usual question.

**A user can see:**

- in the plan, the added files, marked as suggested by the check;
- in the plan, one list of the files that are not affected, each with its
  reason;
- in the question, how many files were added and how many were not affected.

**Required:**

- A file that any step of the plan already lists needs no answer.
- A file suggested for several steps is answered once.
- A reason says something about the file. "Not relevant" is not a reason.
- An added file that changes what the stage builds is not added silently. It is
  shown to the user as a question.
- The check runs once for a plan. It does not run again when a run continues on
  another day.
- A plan that was marked as reviewed before this stage is not checked.

**Deliberately cannot:**

- Suggest anything for a new file, or in a repository with little history.
- Find every missed file. See the numbers in § 12.

## 7. The check of the documents

The check runs once for a stage, before its docs step.

**What happens:**

1. The kit asks wscontext for the documents to check, for everything the stage
   changed: commits already made and changes not committed yet.
2. The docs step gets the list in addition to its own work.
3. After the docs step, the kit asks again.

**Required:**

- **A document that names something the stage removed** is corrected, or the
  report says why the line stays.
- **A document that names a changed file** is opened. It is changed only when it
  is wrong. The report names the ones that needed no change in one line.
- Corrections stay uncommitted for the user's review, like every other document
  change.
- A plan without a docs step gets the check after its last step. Claude then
  makes the corrections itself, under the same rules.
- A run that covers only some steps of a plan, and not the last one, does no
  check.
- The check works without a remote branch, and for changes that are not committed
  yet.
- When the start of the stage cannot be determined, the check is not done, and
  the report says so (§ 4). This can happen with an older plan that is half done.

**Deliberately cannot:**

- List decisions to write down. wscontext has no such list. The docs step takes
  them from the plan, as today.
- Find a document that describes behaviour without naming a file, a setting or a
  function.

## 8. The new kit version

This stage ends with a new version of claude-kit. wscontext gets no release.

**Required:**

- A repository that already uses the kit gets the two checks with the kit's
  update. Nobody has to run a command in it.
- The list of files comes with the kit's template for build plans. A repository
  gets the new template the usual way, by applying the kit again.
- No file that the kit copies into a repository mentions wscontext. A teammate
  without it would otherwise read about a tool they do not have.
- The kit's README describes the two checks in one short section, and says that
  wscontext is optional.

## 9. What changed against the first roadmap, and why

| Roadmap row | Here | What the trial showed (§ 12) |
|---|---|---|
| Roadmap: past ideas and postponed items | Left out | The search found 2 of 6 known past topics. Both are also in the project's documents |
| Feature description: was this discussed or rejected before? | Left out | The same |
| Build plan: the change map | Built (§ 6) | — |
| Parallel steps: do they touch connected files? | Replaced by comparing the lists of files (§ 5) | A link in the full map said nothing about whether two steps later changed the same file |
| After each work package: documents that name something removed | Moved to the end of the stage (§ 7) | Rare, and the documents are planned for the end anyway |
| Docs step: documents to check | Built (§ 7) | — |

There is a second reason for the first two rows. The kit has templates for a
roadmap and a feature description, but no command that writes them. There is no
moment at which the kit could ask.

## 10. Open questions

None. All three were answered on 2026-12-27 with the recommended choice:

1. **Past sessions when a feature is described.** Left out (§ 9). Claude can still
   search when the user asks, and the first prompt of a session already brings up
   past sessions that match well.
2. **Documents.** Checked once, at the end of a stage (§ 7). After each step, the
   answer would repeat the findings of the earlier steps, because the kit commits
   at the end of a run.
3. **How strong suggestions are recognised.** By the rule in § 6, from the reasons
   that wscontext prints. wscontext has a better rule for its own plan hint: 34% of
   its suggestions were right, against 26%. Its command does not show which files
   pass that rule, and showing it would need a wscontext release.

## 11. Acceptance

A script makes a small repository with some history, the kit, and a build plan
of three steps. Two steps list the same file and are marked to run at the same
time. The plan misses one file that nearly always changes with a listed one. One
step removes a function that a document names. The same plan runs in three
setups:

| Setup | What must be seen |
|---|---|
| wscontext set up | The missed file is in the plan, added or with a reason. The document no longer names the removed function |
| wscontext not installed | The run finishes. Nothing in it mentions wscontext or `ctx` |
| wscontext installed, repository not set up | The run finishes. The kit runs no `ctx` command and does not mention wscontext |

In all three:

- the two steps with a shared file run one after the other;
- every step passes its gate, and nothing is committed without a yes.

Also:

- An older plan, without lists of files, runs in the first setup as it does today,
  and the documents are still checked.
- With wscontext set up but failing, the run finishes and the report names the
  check that was not done.
- The kit passes its own validation, and no file that it copies mentions
  wscontext.

The five runs use real Claude Code sessions and spend API usage. They need one
go-ahead, with a cost estimate in the build plan. There is no check by hand.

## 12. Feasibility

All numbers are from this repository. One repository and one developer, so they
are a sign and not a proof. The trials ran on 2026-12-27.

- **Already known.**
  - **The map finds missed files.** On 33 finished steps, the full list has 14
    files in the middle case, and 21% are right. That is too many to answer one
    by one.
  - **The rule in § 6 makes it shorter.** 4 files for each step in the middle
    case. 26% are right (28 of 108), and they are 27% of the missed files that
    count. So about three of four answers will be "not affected".
  - **Parallel steps.** 46 pairs of steps from the same plan list no common file.
    20 of the pairs (43%) later changed a common file. Of the 23 pairs that the
    full map links, 9 did (39%), so a link says nothing. Of the 6 pairs with a
    strong link, 4 did. That is better, but it is too few to rely on, and it
    finds 4 of 20.
  - **Past topics.** Six topics that were discussed or rejected here were
    searched by a few words, looking at the first 4 results. For 2 of them a
    result was about the topic. The search always returned something, so Claude
    would have to read wrong results each time. This was a quick trial, with
    search by meaning only partly prepared.
  - **Documents after a stage.** For the last three releases the list had 4 to 7
    entries.
  - **Removed names are rare.** 3 of 162 commits left one in a document.
- **New but straightforward.** The list of files in the template, the comparison
  of two lists, the section in the README.
- **Known costs.**
  - The check of the plan adds up to about 1,500 tokens for each step, and the
    reading of the suggested files. It happens once for a plan.
  - Writing the list of files is more work for each plan.
  - The acceptance runs spend API usage.
- **Not checked.**
  - Whether the answers make a plan better, or only longer. Stage 11 can show
    it.
  - Whether Claude follows the new instructions every time. The kit consists of
    instructions, not of code, so one green run is not a guarantee.
  - How many answers a whole plan needs. Files that other steps already list
    need none, so it is less than the sum of the steps.

## 13. Cross-cutting requirements

- Every kit step works the same without wscontext.
- wscontext does not learn about the kit. Its code, commands, skills, messages
  and README do not change.
- The kit's rules on approvals stay as they are. The checks add no new question,
  except the one in § 6 for a file that changes what the stage builds.

## 14. Beyond stage 10

- Whether the two checks help is measured in stage 11, in the setup with
  documents, wscontext and the kit.

## 15. Notes for implementation planning

Working notes, not requirements.

The kit's only command that handles a build plan is the one that runs it. It
already reads the plan, stops at an unreviewed one, and starts each step, so
both checks and the comparison of lists fit there. It is loaded live from the
kit, which is why repositories get it without applying the kit again. The
template for build plans is copied, and every adopted repository found on this
machine has an older version of it. Planning decides what the command does with
a plan that lists files in its own way, as the older plans here do under their
headings.

The answers of wscontext cover either a range of commits or everything that is
not pushed, together with uncommitted changes. A range leaves out uncommitted
changes, and the second form leaves out what was pushed during the stage. A
stage can have both, so planning decides how its start is remembered and whether
two calls are needed. The kit also supports projects without version control;
wscontext has nothing to say there.

A set-up repository can be recognised by its wscontext settings file. Whether
the command can be found is a separate question, because the plugin can be
switched off while the file stays.

The build happens in another repository, which has no tests and no layer agents.
On this machine the kit is loaded from its working folder, so a half-finished
change affects the next session, including the run that builds this stage.
Planning decides whether to build in a copy. The acceptance script belongs to
the kit, since wscontext does not mention it in its code.

A possible order: the list of files and the comparison; the check of the plan;
the check of the documents; the acceptance script and its runs; then README,
version and roadmap.
