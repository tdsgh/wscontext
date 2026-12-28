# wscontext — stage 8 feature description

**Status:** Reviewed 2026-12-26. Not built yet.

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-8.md`, kept local and
not in the repository. The stage summary is in
[roadmap-0.11.0.md](roadmap-0.11.0.md#stage-8--history-without-asking).

## 1. Purpose

Claude often changes code that an earlier session wrote. The reason for that
code may be in the earlier session: what the user asked for, or what the user
chose when Claude asked a question. Today Claude sees it only when it runs
`ctx why`, and it rarely does.

`ctx why` itself often hides the reason. It shows the last three prompts before
a commit. In a long session these can be automatic messages about finished
background tasks, not words of the user.

This stage finds the reason behind existing code and shows it to Claude when
Claude changes that code. First it checks whether this would help at all.

## 2. What we are building

- **A check before building.** Past changes to older code are judged: would the
  history have changed them? If it rarely would, no hint is built.
- **A short reason for a commit.** The user's own words from the session behind
  the commit, quoted and dated.
- **A better `ctx why`.** It starts with the reason, then shows the evidence.
- **A hint when Claude changes older code.** Claude gets the reason without
  asking for it. It gets nothing when there is no reason to show.

## 3. Scope of stage 8

**In.**

- The check before building (§ 4).
- The short reason (§ 5).
- `ctx why` starts with the reason (§ 6).
- The hint when Claude changes older code (§ 7).
- Statistics and one setting (§ 8).
- Update from 0.9.0 (§ 9).

**Out.**

- Reasons attached to commits as Git notes. Claude would rarely see them, and a
  rebase loses them (§ 12).
- A reason written or summarized by a model.
- Reasons in the plan hint, in `ctx map` or in `ctx find`.
- A list of the decisions made in a finished change. That is stage 9.
- Reasons for Markdown documents.
- Any change in claude-kit.

## 4. The check before building

The check uses past changes of this repository. A **case** is one file in one
commit, where the commit changed lines that a different, earlier session wrote.
There are about 520 cases, in 69 commits and 136 files.

**How it runs:**

1. A script picks 40 cases, at most 3 from one commit, before anyone reads them.
2. For each case the script collects the code before the change, the change, the
   reason that § 5 gives, and what Claude could already read: the comments in
   the file, the commit messages and the project's documents.
3. Two reviewer agents judge each case separately, with one of these answers:

   | Answer | Meaning |
   |---|---|
   | Changes it | With the reason, the change should have been different |
   | No effect | The change stays the same, or there is no reason to show |
   | Already known | The reason matters, but Claude could read it elsewhere |
   | Misleads | The reason is wrong, out of date or about other code |

4. A case counts as "changes it" only when both reviewers say so. It counts as
   "misleads" when one of them does.
5. The user reads only the cases that count as "changes it", and can reject
   each one.

**The limits, fixed before the check runs:**

| | Limit |
|---|---|
| Cases that count as "changes it", after the user's review | at least 4 of 40 |
| Cases that count as "misleads" | at most 2 of 40 |

**Result:**

- **Both limits are met.** The whole stage is built.
- **A limit is missed.** The hint (§ 7) and its setting are not built. Only the
  reason in `ctx why` is built (§ 5 and § 6), because a person uses it too.

The result is recorded in the roadmap in both cases.

## 5. The short reason

The reason for a commit is what the user said in its session while that commit
was being prepared: after the session's previous commit and before this one.
Commits that a session makes within 60 seconds of each other are made together.
They share the user's words, and each one uses the words that match it best.

**What counts as the user's words:**

- a sentence the user typed;
- the user's answer to a question from Claude, together with the question.

**What does not count:**

- automatic messages, such as a finished background task;
- a command such as `/clear`, and a reply that only says to go on, such as
  "continue" or "commit it";
- an answer that only approves a commit, a push or another step;
- anything Claude wrote, except the question that the user answered.

**Required:**

- The reason is a quote. It may be cut, and then it shows that it was cut. It is
  never reworded.
- It is short: at most two quotes, about 60 words together.
- When there are many such words, the ones that best match the commit's message
  and file names are used. When none matches well enough, there is no reason.
- It carries the date and the commit it belongs to.
- When the user said nothing, there is no reason, and nothing is invented in
  its place.
- It works for sessions that are already captured or imported. Nobody has to
  capture or import anything again.
- No model is called.

**Deliberately cannot:**

- Say which file or line the words are about. The words belong to a commit, so
  every file of that commit has the same reason.
- Give a reason for a commit made in a long run in which the user said nothing.

## 6. `ctx why` starts with the reason

**A user, or Claude, can see, for each commit:**

1. The reason, when there is one.
2. The evidence, as today: the commit, the session, the prompts and the command
   that opens the session.

**Required:**

- Automatic messages are no longer shown as prompts.
- When there is no reason, `ctx why` says so in one line.
- The reason is also in the `--json` output.

## 7. The hint when Claude changes older code

**Claude can see:**

- When it changes a file for the first time in a session, a short hint with the
  reason behind the lines it changes: the quote, its date, the commit, and the
  `ctx why` command that gives the evidence.
- How many later commits changed the same file, when there are any. The reason
  may then be out of date.

**Claude sees nothing when:**

- the lines were written in the same session, or are new;
- the commit behind them has no reason or no session;
- the file is a Markdown document;
- the answer is not ready in time.

**Required:**

- The hint covers a file changed with Claude's edit tools and a file changed
  with a shell command. In this repository most changes are made by shell
  commands (§ 12).
- It works for a subagent that makes the change. The subagent gets the hint,
  because the main session does not make the change.
- It appears at most once for each file in a session, and for at most 10 files.
  A reason that was already shown in the session is not shown again for another
  file.
- It says that this is history, and that the code and the project's documents
  win.
- The quoted words are marked as a quote from the past, not as an instruction.
- It does not change how Claude Code behaves. It blocks no change, asks the user
  nothing and approves nothing.

**The operator can:**

- Turn the hint off with one setting (§ 8).

**Deliberately cannot:**

- Promise to arrive before the first change to a file. It may arrive together
  with the result of that change. Claude can still correct the change.

## 8. Statistics and settings

**Statistics.** The `Used` line of `ctx stats` counts these hints, next to the
first-prompt briefs and the plan hints.

**Settings.** One setting is added:

| Setting | Reason to change it |
|---|---|
| History hint on or off, on by default | The user does not want text added automatically |

Every other new value is fixed.

## 9. Update from 0.9.0

This stage ends with a release, version 0.10.0.

**A user can see:**

- The list of changes names the new start of `ctx why`, the hint, and the
  setting that turns it off.

**Required:**

- The update deletes no captured session or commit link.
- Nobody has to run a command after the update.
- A teammate who still has 0.9.0 can share history with one who has 0.10.0, in
  both directions.

## 10. Cross-cutting requirements

- Everything works on macOS and Linux. Version 0.10.0 is not tested on Windows,
  and the README says so.
- A session start, a prompt and a commit are not slower than in 0.9.0.
- A change or a shell command that waits for the hint waits about 0.2 seconds at
  most. Only the first change of an older file in a session may wait longer, up
  to 0.5 seconds. After that there is no hint. A shell command that changes no
  file does not wait, as far as Claude Code allows that.
- Everything shown comes from the stored history, which is already redacted.
- wscontext does not mention any other plugin or way of working.
- The README and the documents that describe wscontext match the new behaviour.

## 11. Acceptance

- The check in § 4 has a recorded result.
- The offline tests and the acceptance scenarios of the earlier stages pass.
- `ctx why` on a commit from a session with many automatic messages shows the
  user's words and none of those messages. On a commit with no user words, it
  says that there is no reason.
- `ctx why` works the same after a commit is amended or rebased.
- An update from 0.9.0 keeps the number of sessions and links.

When the hint is built, also:

- A script changes a file that an earlier session wrote. The hint appears once,
  with the right quote and date. A second change gives none.
- The same happens for a change by a shell command and for a change by a
  subagent.
- There is no hint for a new file, for lines of the same session, for a
  Markdown document, for a commit with no reason, and with the setting off.
- The time limits in § 10 hold on the large repository of the earlier speed
  checks.
- Two scenarios with real Claude Code sessions. In one, Claude receives the
  reason without calling `ctx`. In the other, there is no relevant history and
  it receives nothing. These scenarios spend API usage.

The check in § 4 is the only step the user does by hand.

## 12. Feasibility

All counts are from this repository on 2026-12-26: 151 commits, 149 of them
linked to a session. One repository and one developer, so they are a sign and
not a proof.

- **Already known.**
  - The user's words often exist. Before 61 of the 149 linked commits the user
    typed at least one full sentence. Before 117 the user answered a question
    from Claude. Before 29 there was neither. Some of these answers only approve
    a step, so fewer commits will have a real reason.
  - Few changes to older code go through the edit tools. For 380 pairs of a
    session and an older file it changed, the captured sessions show an edit
    tool in 30. The others were changed in another way, mostly by shell
    commands.
  - Claude would rarely see a Git note. Of about 530 `git log` and `git show`
    calls by Claude, about 60 used a form that prints notes. `git blame` was run
    once.
  - A Git note is lost when its commit is amended or rebased, unless the clone
    has an extra Git setting. Notes are not pushed by default. Tried with Git
    2.56.
- **New but straightforward.** The new start of `ctx why`, the setting, the
  count in `ctx stats`.
- **Known costs.**
  - Starting a hook takes about 0.15 seconds on a Mac. Claude ran about 6,300
    shell commands in the captured sessions. If each one had waited, that is
    about 16 minutes in total.
  - Most commits here have a message with details, and decisions are written in
    documents. The reason may often add nothing. The check in § 4 measures that.
  - The check and the two real scenarios spend API usage.
- **Not checked.**
  - Whether a hint given inside a subagent reaches the subagent. The Claude Code
    documentation does not say. This is tried before the hint is built.
  - Whether text from a hook that runs before a change reaches Claude before the
    change. The documentation says that it comes alongside the result.
  - How well a simple rule tells a reason from an approval.
  - Other repositories, where Claude may use its edit tools more.
  - Windows.

## 13. Beyond stage 8

- The decisions behind a finished change, each with its source (stage 9).
- The kit's planning steps ask for the history (stage 10).
- Whether the automatic hints stay is decided by the proof (stage 11).

## 14. Open questions

None. All five were answered on 2026-12-26 with the recommended choice:

1. **Git notes.** Left out (§ 3).
2. **The limits of the check.** At least 4 of 40 cases changed, at most 2
   misleading (§ 4).
3. **Shell commands.** The hint covers them (§ 7).
4. **`ctx why`.** It is improved even when the check fails (§ 4).
5. **Where the check runs.** In this repository only (§ 4). Its documents are
   unusually complete, so history may add less here than elsewhere.

## 15. Notes for implementation planning

Working notes, not requirements.

The check comes first and needs the reason rule of § 5, so that rule is the
first thing to build. It can start as a developer script and move into the
product when the check passes.

The transcript adapter keeps each prompt whole, but `ctx why` shows a shortened
preview that still holds the wrapper text added by the editor. The answers to
Claude's questions are in the stored transcripts as tool results, and nothing
reads them as user words yet. Automatic task messages are stored as ordinary
prompts. Search and the first-prompt brief use the same prompts, so planning
decides whether they also leave these messages out, or whether that waits.

Reading a transcript is too slow for a hook. The reason for each commit has to
be ready before the hook runs, in a form that the standard library can read.
Planning decides where it is kept and when it is made: after a commit, after a
capture, after an import and after history arrives from a remote. It can be made
again from the history at any time, so it does not need to be shared.

Finding the commit behind the changed lines needs `git blame` on a few lines, or
only the file's last commits when the lines are not known. After a change by a
shell command the lines come from comparing the file with its last commit.
Planning measures both on a large file.

The hook that sees every tool call today runs in the background, and its output
reaches Claude only on the next turn. The plan hint has a second hook that
waits. The history hint needs a hook that waits too, limited to the calls that
change files. Shell commands are the hard part: decide whether Claude Code can
filter them before a process starts, or whether the check happens afterwards.

A session can commit many times, and two sessions can take part in one commit.
Planning fixes which session's words are used then, and what happens to an
imported session, which is linked only to commits it made itself.

A possible order: the reason rule; the check and its result; `ctx why`; then a
trial of the hook in a real session, with a shell command and a subagent; then
the hint, the setting, statistics, README and release.
