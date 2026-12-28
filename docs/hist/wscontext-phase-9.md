# wscontext — stage 9 feature description

**Status:** Reviewed 2026-12-27. Not built yet.

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-9.md`, kept local and
not in the repository. The stage summary is in
[roadmap-0.11.0.md](roadmap-0.11.0.md#stage-9--after-the-change).

## 1. Purpose

When a change is finished, two things are easily forgotten:

- **Documents.** A document still describes a file, a command or an option that
  the change removed.
- **Decisions.** The user decided something in a session, and nobody wrote it
  down in the project's documents.

This stage shows both. Claude or the user then decides what to write.

## 2. What we are building

- **One command, `ctx after`.** It takes a finished change and shows the
  documents to check and the decisions made.
- **A short notice after a commit.** It appears only when the commit removed
  something that a document still names. Nobody has to ask for it.
- **A check before building** the list of decisions: does it find decisions
  that no document has?

## 3. Scope of stage 9

**In.**

- The command (§ 4).
- Documents to check (§ 5).
- Decisions made, if the check passes (§ 6 and § 7).
- The notice after a commit (§ 8).
- What Claude is told, statistics and one setting (§ 9).
- Update from 0.10.0 (§ 10).

**Out.**

- Planned and changed files. Git already lists the changed files, and Claude can
  compare them with a plan.
- Writing or changing a document. wscontext only lists.
- A stored list of decisions. The list is made again each time.
- Decisions that Claude took alone, without asking the user.
- A model that reads the session or judges a document.
- Line numbers in documents that no longer point to the right line.
- Any change in claude-kit. That is stage 10.

## 4. The command

**A user, or Claude, can:**

- Run `ctx after` with a commit or a range of commits, for example
  `ctx after v0.9.0..HEAD`.
- Run it with nothing. It then takes the commits that are not pushed yet and
  the changes that are not committed yet.
- Ask for the full lists with `--full`, and for JSON with `--json`, as with the
  other commands.

**A user can see, in this order:**

1. What was looked at: the number of commits, files and sessions.
2. Documents to check (§ 5).
3. Decisions made (§ 6).

**Required:**

- A part with nothing to show says so in one line.
- When a branch has no remote to compare with, the command asks for a range. It
  does not guess.
- The command changes nothing.

## 5. Documents to check

A document is a Markdown file in the repository.

**A user can see two groups:**

1. **Names something that is gone.** The change removed a file, a function, a
   class, a setting or an option, and the document still names it. Each entry
   gives the document, the line and the name.
2. **Names a changed file.** The document may need an update. Each entry gives
   the document and the changed files it names. A document that the same change
   already updated is not listed here.

**Required:**

- A name counts as gone only when it is nowhere in the code any more. A function
  that moved to another file is not gone.
- Common words do not count as names. `build` in a sentence is not the function
  `build`.
- Documents that record the past are not listed: a changelog, a decision log, an
  archive folder. They name removed things correctly. One line says how many
  were left out.
- The list is short: at most 10 entries in each group. When there are more, it
  says how many.
- It works for code in any language.

**Deliberately cannot:**

- Say that a document is wrong. Only the first group is close to certain.
- Find a document that describes the behaviour without naming a file, a setting
  or a function.
- Find every removed name. A name that is an ordinary word, such as a command
  called `impact`, is found only when the removed line defines it.

## 6. Decisions made

The list shows what the user said in the sessions behind the change, while the
change was being made. The rule for the user's words is the one `ctx why`
already uses.

**A user can see, for each entry:**

- the user's answer, with Claude's question, or the sentence the user typed;
- the date;
- the command that opens the session at that place.

**Required:**

- Answers to Claude's questions come first, then typed sentences. Each group is
  in order of time.
- An answer that only approves a step is left out, and so is a reply that only
  says to go on.
- Every entry is a quote. It may be cut, and then it shows that it was cut.
- Two answers to the same question are both listed, the later one marked as
  later.
- The list says that these are the user's words, and that some are not
  decisions.
- No model is called. Claude, in the open session, reads the list, compares it
  with the project's documents and proposes what to write down.

**Deliberately cannot:**

- Say which entries are real decisions, or which are already written down.
- Show a decision that is only in a document. If the user says "all recommended
  options are fine", the list shows that sentence and not the options.

## 7. The check before building the list

Stage 8 showed that a list can look useful and change nothing. So this list is
checked first. The check covers the four releases 0.7.0 to 0.10.0 of this
repository.

1. A script makes the list for each release. From the long list of 0.7.0 it
   takes 40 entries at random. The other three are taken whole, about 60
   entries.
2. A reviewer agent answers two questions for each entry: is it a decision about
   the product or the project? If yes, which document has it?
3. The user reads only the decisions that no document has, and rejects the ones
   that are not worth writing down.

**The limits, fixed before the check runs:**

| | Limit |
|---|---|
| Entries that are decisions | at least half |
| Decisions that no document has and the user wants written down | at least 3 |

**Result:**

- **Both limits are met.** The list is built.
- **A limit is missed.** The list is not built. `ctx after` shows only the
  documents to check.

The result is recorded in the roadmap in both cases.

## 8. The notice after a commit

A command helps only when somebody runs it, and Claude rarely runs `ctx` on its
own. The first group of § 5 is precise enough to appear without asking.

**Claude, or the user, can see:**

- After a commit that removed something a document still names: at most 5 lines
  in the output of `git commit`, with the document, the line and the name, and
  the `ctx after` command for the rest.
- Nothing in every other case.

**Required:**

- It appears for a commit by Claude and for a commit by a person.
- It appears after the commit is made. It never blocks or changes a commit.
- The same name in the same document is reported once, not again at the next
  commit.
- When the answer is not ready in time, there is no notice.
- A rebase, a merge or a cherry-pick gives no notice.

**The operator can:**

- Turn the notice off with one setting (§ 9).

**Deliberately cannot:**

- Know that the documents are planned for a later commit. The notice may then
  come early. It is still true.

## 9. What Claude is told, statistics and settings

**What Claude is told.** The skill that comes with the plugin describes
`ctx after`: use it when a change is finished, before saying that it is done.
The block in `CLAUDE.md` does not change.

**Statistics.** The `Used` line of `ctx stats` counts the notices. A `ctx after`
run counts as a lookup.

**Settings.** One setting is added:

| Setting | Reason to change it |
|---|---|
| Notice after a commit on or off, on by default | The user does not want extra text in the output of `git commit` |

## 10. Update from 0.10.0

This stage ends with a release, version 0.11.0.

**Required:**

- The update deletes no captured session or commit link.
- Nobody has to run a command after the update. One exception: in a repository
  that keeps its Git hooks in its own folder, for example with husky, wscontext
  may not change them. The notice then needs one changed line, and `ctx doctor`
  shows it.
- A teammate who still has 0.10.0 can share history with one who has 0.11.0, in
  both directions.

## 11. Cross-cutting requirements

- Everything works on macOS and Linux. Version 0.11.0 is not tested on Windows,
  and the README says so.
- A commit is at most 0.1 seconds slower than in 0.10.0. A session start and a
  prompt are not slower.
- Everything shown from a session comes from the stored history, which is
  already redacted.
- wscontext does not mention any other plugin or way of working.
- The README and the documents that describe wscontext match the new behaviour.

## 12. Acceptance

- The check in § 7 has a recorded result.
- The offline tests and the acceptance scenarios of the earlier stages pass.
- **Finished changes of this repository.** A script replays all commits. At
  least 90% of the entries in the first group of § 5 name something that a later
  commit really took out of that document.
- **The notice.** A script removes a file that a document names and commits. The
  notice appears once. There is none for a moved function, for a changelog, for
  a commit that also fixes the document, and with the setting off.
- **Decisions**, when the list is built. Each entry of a finished change opens
  the session at the place where it was said.
- The time limit in § 11 holds on the large repository of the earlier speed
  checks.
- One scenario with a real Claude Code session: Claude makes a commit that
  removes something a document names, and the notice reaches Claude. This
  scenario spends API usage.

The review in § 7 is the only step the user does by hand.

## 13. Feasibility

All counts are from this repository on 2026-12-26. One repository and one
developer, so they are a sign and not a proof.

- **Already known.**
  - **Something that is gone.** A trial over all commits found 20 names left in
    documents after the commit that removed them. All 20 were taken out later,
    within 10 commits. The trial left out the changelog, the decision log, the
    roadmap and the archive.
  - **A better rule was tried on 2026-12-27.** It also finds settings and needs no
    knowledge of the language. It found 26 names in the same 3 commits, and all 26
    were taken out later. In Twisted, a large public project, it found something in
    1 of 1,001 commits.
  - **It is fast.** The search takes about 0.02 seconds for most commits, and 0.28
    seconds for the slowest one in Twisted.
  - **This is rare.** The 20 names come from only 3 commits, all of them large
    removals. The documents were planned for the end of the stage, so here the
    notice would have reminded Claude of planned work.
  - **Names a changed file.** Per commit with code, 2 documents in the middle
    case, 7 at most. 65% of them were changed in that commit or the next 7. For
    any current document it is 28%.
  - **The list of decisions is short for a recent stage.** Up to 0.7.0: 418
    entries in 23 sessions. For 0.8.0: 41, for 0.9.0: 12, for 0.10.0: 8.
  - **Only some entries are decisions.** Of the 10 answers for 0.9.0 and 0.10.0,
    8 are decisions. Of the 10 typed sentences, almost none is.
- **New but straightforward.** The command, the setting, the count in
  `ctx stats`.
- **Known costs.**
  - Work after each commit, in a hook that has 2 seconds for everything.
  - The check and the real scenario spend API usage.
- **Not checked.**
  - Whether Claude acts on text in the output of `git commit`.
  - How precise the first group is in a repository with fewer documents or with
    another language.
  - Whether decisions are missing from the documents here. This repository
    writes down almost everything, so the check in § 7 may fail.
  - Windows.

## 14. Beyond stage 9

- The kit runs the command in its docs step (stage 10).
- Whether the notice stays is decided by the proof (stage 11).

## 15. Open questions

None. All four were answered on 2026-12-27 with the recommended choice:

1. **Planned and changed files.** Left out (§ 3). In 32 of 33 finished steps of
   this repository, files changed that the plan did not name, 9 in the middle
   case. A list of them would be long and say little.
2. **The notice after a commit.** It is built (§ 8).
3. **How decisions are found.** wscontext lists the user's words, and Claude in
   the open session picks the decisions (§ 6). There is no separate paid run.
4. **The limits of the check.** At least half of the entries are decisions, and
   at least 3 are missing from the documents (§ 7).

## 16. Notes for implementation planning

Working notes, not requirements.

The check in § 7 comes first. The user's words, their dates and the rule that
drops approvals exist since stage 8. That rule picks words for one commit. This
list takes all words in the time of a range, so the choice by shared words is
not used. The rule drops some real decisions that Claude asked as "Should I
...?", which matters more here than in `ctx why`.

A session is opened by page today, and a page can move while the session is
still running. Planning decides how an entry points to its place.

Removed names need no parser: a name on a removed line, written as code in a
document, and in no code file any more. The trial's first version took every word
and found "architecture" and "Superseded" too, so a name must look like one.

Documents that record the past have no common mark. Their file and folder names
are a start: changelog, adr, decisions, history, archive. A project with other
names needs a way out, perhaps the switch for the notice alone.

The Git hooks print nothing after a commit today. Only the push hook talks to
the person. An installed hook file throws the output of the others away, so it
has to be renewed on update. The new notice must keep the rule that a hook never
fails a commit.

A possible order: the check and its result; removed names and their replay; the
command; the notice; then skill, statistics, README and release.
