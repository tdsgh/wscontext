# wscontext — stage 13 feature description

**Status:** Reviewed 2026-12-28. Not built yet.

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-13.md`, kept local and
not in the repository. The stage summary is in
[roadmap.md](../roadmap.md#stage-13--clean-up).

## 1. Purpose

Stage 11 measured the parts of wscontext. Three of them missed their limits: the
plan hint, search by meaning and the commit notice. Version 0.11.0 still ships
all three as they were.

This stage removes two of them and corrects the third. The parts that stay are the
ones that stage 11 decided to keep.

## 2. What we are building

- **No plan hint.** Claude no longer gets a list of files after it writes a plan.
- **No search by meaning.** `ctx find` searches by words only, on every machine.
- **A correct commit notice.** It no longer names plans.
- **Version 0.12.0,** an update that needs no action from the user.

## 3. Scope of stage 13

**In.**

- The plan hint (§ 4).
- Search by meaning (§ 5).
- The commit notice and `ctx after` (§ 6).
- Statistics, settings and what Claude is told (§ 7).
- Update from 0.11.0 (§ 8).

**Out.**

- A search inside one session (§ 12, question 2).
- Changes to the results of `ctx find` by words, `ctx show`, `ctx why` or
  `ctx map`.
- Changes to the first-prompt brief. Stage 15 decides about it.
- Changes to history sharing.
- Any change in claude-kit. That is stage 14.
- A paid comparison.

## 4. The plan hint

The hint is removed, not only switched off (§ 12, question 1).

**A user can see:**

- No hint after Claude writes or edits a plan.
- The same files on request, with `ctx map <files>`. Claude is already told to
  use it before it writes a plan for a change to several files.
- With claude-kit, no difference in its own check: the kit runs `ctx map` when
  it runs a plan, and does not use the hint.

**Required:**

- Claude no longer waits for wscontext after it writes or edits a Markdown file.
- `ctx map` gives the same results as in 0.11.0.

**Deliberately cannot:**

- Turn the hint back on.

## 5. Search by meaning

**A user can see:**

- `ctx find` with the results that a machine without search by meaning already
  gets in 0.11.0. No result is marked `by meaning`.
- `ctx meaning add` and `ctx meaning remove` answer in one line: the command was
  removed in 0.12.0, and `ctx find` searches by words.
- A smaller install on a machine that had it.

**Required:**

- wscontext downloads no search model and none of its packages.
- The model that was already downloaded, 67 MB, is not deleted: other programs
  can use the same folder. The changelog says where it is and how to delete it.

**Deliberately cannot:**

- Find a session that shares no word with the question. Claude tries other words,
  as it did in the replay of stage 12.

## 6. The commit notice and `ctx after`

A plan names things that a later step removes. That is correct in a plan, so it
needs no change afterwards.

**A user can see:**

- No plan in a commit notice.
- No plan in either list of `ctx after`. A plan counts as a document that records
  the past, like a changelog. The line that says how many such documents were
  left out counts it.

**Required:**

- A document is a plan when its file name, or a folder in its path, has the word
  `plan` or `plans`: `build-plan-api.md`, `plans/api.md`. Capital letters do not
  matter.
- A word that only contains these letters does not count: `explanation.md` and
  `planets.md` are still checked.
- Everything else about the notice and `ctx after` stays as it is.

**Deliberately cannot:**

- Recognise a plan with another name, for example `next-steps.md`.
- Warn that a plan which is not built yet names something that is gone.

## 7. Statistics, settings and what Claude is told

- `ctx stats` no longer counts plan hints.
- The setting for the plan hint is removed. Seven settings stay. A new settings
  file does not have the line.
- The skill that comes with the plugin no longer describes `ctx meaning`.
- The README and the documents that describe wscontext match the new behaviour.
  The README says nothing about the removed parts.
- The changelog names each removed part, and what to use instead.

## 8. Update from 0.11.0

This stage ends with a release, version 0.12.0.

**Required:**

- Nobody has to run a command or change a file after the update.
- The update deletes no captured session or commit link.
- It works the same on a machine with search by meaning and on one without it.
- A settings file that still has the plan-hint line gives no error and no
  warning. `ctx doctor` says that the line has no effect.
- A user who switched the commit notice or the first-prompt brief off keeps them
  off.
- A teammate who still has 0.11.0 can share history with one who has 0.12.0, in
  both directions.

## 9. Cross-cutting requirements

- Everything works on macOS and Linux. Version 0.12.0 is not tested on Windows,
  and the README says so.
- No hook, commit or command is slower than in 0.11.0.
- No new part, command or setting is added.

## 10. Acceptance

- The offline tests pass, on macOS and on Linux. So do the free acceptance
  scenarios of the earlier stages, without those that test a removed part.
- **The commit notice.** The free check of stage 11 runs again on the same Python
  repository, and on this one. In each, at least 90% of the names are later taken
  out of the document. The result is recorded in the roadmap.
- **A plan and the notice.** A script removes a function that a plan, an
  `explanation.md` and a README name, and commits. The notice names the last two
  only.
- **The plan hint.** A script writes a plan that got a hint in 0.11.0. Nothing is
  added to the conversation.
- **Search by words.** For the questions of the search check, `ctx find` gives the
  same results as 0.11.0 does without search by meaning.
- **Update.** A script updates a throwaway install of 0.11.0 twice, with and
  without search by meaning. The first session and the first `ctx find` work, and
  the packages of search by meaning are gone.

No step spends API usage. The user has no check to do by hand.

## 11. Feasibility

- **Already known.**
  - **Plan hint:** 21 of 84 suggestions were right (25%, the limit was 30%). It
    also misses most plans, because Claude mostly edits them through the shell.
    In the last 30 days this repository got 2 hints.
  - **Search by meaning:** for questions in other words than the session, it found
    3 more of 20 than words alone. The limit was 4 more. For questions in ordinary
    words it found 1 more.
  - **Commit notice in the Python repository:** 47 of 193 names were right (24%).
    Without plans it is 47 of 48 (98%). A trial on 2026-12-28 with the rule of § 6
    gave the same 47 of 48.
  - **Commit notice in this repository:** 29 of 29 were right. The rule of § 6
    changes nothing here.
  - **Stage 14 does not need search by meaning.** The replay searched by words
    only, and none of its 71 searches came back empty.
- **New but straightforward.** The rule for plans. Most of the work is removal.
- **Known costs.**
  - A user without claude-kit loses the only automatic suggestion of files. It was
    right in one of four cases.
  - A user of search by meaning loses a few results.
- **Not checked.**
  - The commit notice in a third repository with documents. The Rust and
    TypeScript repository of stage 11 gave no names at all.
  - Windows.

## 12. Open questions

None. All three were answered on 2026-12-28 with the recommended choice:

1. **Is the plan hint removed, or repaired and off by default?**
   - **Removed (recommended).** A hint that is off helps only a user who knows
     about it and turns it on, and the roadmap asks for features that help when
     nobody remembers them. `ctx map` gives the same files, and claude-kit already
     calls it.
   - **Repaired and off.** It would also have to see edits through the shell, so
     wscontext would check for a changed plan after shell commands. The
     suggestions would still be right in only one of four cases.
2. **Does this stage add a search inside one session?**
   - **No (recommended).** In one of the three replay runs, Claude filtered the
     text of whole sessions itself, in 21 of 28 `ctx show` calls. It still found
     its additions, and the price of the run was between the other two. Stage 14 will show
     whether this is a real problem.
   - **Yes.** `ctx show` would get an option that shows only the places with given
     words. It could save tokens in stage 14, but nothing shows how many. It would
     be the only new feature of this release.
3. **Does `ctx after` leave out plans too, or only the commit notice?** The
   roadmap names only the notice.
   - **Both (recommended).** The two use one rule today, and a finished plan is as
     misleading in one as in the other.
   - **Only the notice.** `ctx after` would then still show a plan that is not
     built yet and names something that is gone. It would also list every finished
     plan that names a changed file.

## 13. Beyond stage 13

- Stage 14 adds the planning step to claude-kit. It uses `ctx find`, `ctx show`
  and `ctx why` as they are.
- Stage 15 decides whether the first-prompt brief stays.

## 14. Notes for implementation planning

Working notes, not requirements.

The removal of search by meaning touches more than its command: the launcher, the
optional packages, the search index, `ctx rebuild`, the developer statistics, the
search check, and several test and acceptance files. The launcher part is the most
delicate, because every hook goes through it. A machine that has search by meaning
keeps a marker in the plugin's data folder. Planning decides whether that marker is
deleted or only ignored, and what happens to the stored vectors in an existing
index.

The search check of this repository scores some questions in other words than their
session. Without search by meaning these will mostly fail. Planning decides whether
they stay as a measure or go.

The plan hint shares code with `ctx map` (the ranking) and with `ctx after` (the
search for file names in a text). Both must stay. Session records of older versions
hold a count of hints, and must still open. `ctx doctor` tells the user that
settings lost their effect "since 0.8.0", which would be wrong for this one. It also
names the plan hint in its advice about an old switch.

The script that measures the change map also measures the hint. Only the hint part
goes. The scripts of the paid comparisons name both removed parts. The roadmap keeps
those scripts, so they must still load and pass their free checks.

A removed command already has a standard answer that names the version and the
replacement.

A possible order: the commit notice and its check; the plan hint; search by meaning;
then the skill, the documents and the release.
