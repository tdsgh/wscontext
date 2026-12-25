# Roadmap 2

**Status:** Draft, in review.

The stages after release 0.7.0. The first roadmap, stages 1 to 5, is finished
and kept as history in [roadmap.md](roadmap.md). What exists now:
[architecture.md](architecture.md).

## Goal

> Install it, run `ctx init` once, and forget it. Every commit remembers why it
> was made. Claude sees that reason when it plans a change or edits the code.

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
| First-prompt brief | Appears only on a match; benefit not proven | Keep |
| Import of past sessions | Works; useful on the first day | Keep; becomes one question in `ctx init` |
| Sharing through Git | Works between checkouts; not tried by a team | Keep as an option, off by default |
| Code graph | Rarely used while coding; can report wrong callers | Keep; its job becomes planning (stage 7) |
| Search by meaning | Good in tests; not proven in use; most of the install size | Separate install, off by default |
| Session-start brief | Repeats what Claude's memory holds | Remove |
| Search in Markdown documents | Does what grep does | Remove |
| Decision records | Not reviewed in practice; compete with decision documents and go out of date | Remove; the idea returns in stage 9 |
| Detailed statistics, `ctx eval` | Useful for developing wscontext only | Move to developer tools |

## Overview

| # | Stage | Result for the user | Status |
|---|---|---|---|
| 6 | Slim down | A small plugin with few commands and settings | Not started |
| 7 | Change map | Claude sees what a planned change touches | Not started |
| 8 | History without asking | Claude sees why code exists, without calling `ctx` | Not started |
| 9 | After the change | What differed from the plan, which docs are out of date, what was decided | Not started |
| 10 | claude-kit integration | The kit uses wscontext at the right step when it is installed | Not started |
| 11 | Proof | A measured answer to "does it help?" | Not started |

Each stage can be used on its own. Later stages may change or be dropped when
an earlier one shows that they are not needed. The loop for one stage is the
one in [roadmap.md](roadmap.md#the-loop-for-every-stage).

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
  at most once for each plan in a session.

**What is known:** a first check on finished plans of this repository found that
the two signals together point to about half of the changed files that the plans
did not name. "Changes together" is right much more often than "depends on".
This is one repository, so it is a sign and not a proof.

**Limits:** the map needs file names. A plan that only describes behaviour gets
no hint. A repository with little Git history gets few "changes together"
results.

**Gate:** a script replays finished plans against the commits that followed
them. The map must name a set share of the files the plans missed, and a set
share of its suggestions must be right. Both limits are fixed in the stage
document before the code is written. The hint stays silent on ordinary
documents that also name code files, such as an architecture document.

## Stage 8 — History without asking

Bring the reason for existing code to Claude at the moment it needs it.

- **Try two ways** and keep the better one, or both:
  - a short reason attached to each commit as a Git note, which `git log` and
    `git show` print;
  - a short hint when Claude is about to edit a file that has relevant history.
- The reason is short and comes from what the user asked for. No paid model
  call is needed for each commit.
- Old reasoning is never shown as the current state. It carries its date, and it
  says when the code has changed since.

**First step, before building:** take past edits to older code from the captured
sessions and judge whether the history would have changed them. If it rarely
would, this stage ends there, and `ctx why` and `ctx find` stay as tools for a
person.

**Gate:** in scripted sessions, Claude receives the reason without calling
`ctx`, and receives nothing where there is no relevant history. Hooks stay
inside their time budget.

## Stage 9 — After the change

Show what is left to do when a change is finished. Each part answers from a list
of files or a range of commits.

- **Planned and changed:** files that changed but were not planned, and planned
  files that did not change.
- **Documents to check:** documents that mention the changed files.
- **Decisions made:** the decisions in the sessions behind these commits, each
  with its source. wscontext lists them and stores no second set of decisions.
  The user, or the kit, decides what to write down.

**Gate:** the scenarios pass on finished changes of this repository. Each listed
decision links to the place in the session where it was made.

## Stage 10 — claude-kit integration

Changes in claude-kit only, by the rules in
[wscontext and claude-kit](#wscontext-and-claude-kit). Each one applies when
wscontext is installed and is skipped without a message when it is not.

| Kit step | What it asks wscontext |
|---|---|
| Roadmap | Past ideas and postponed items |
| Feature description | Was this discussed or rejected before? |
| Build plan | The change map. Each strong suggestion is added to the plan or marked as not affected, with the reason |
| Parallel steps | Do the two steps touch connected files? |
| After each work package | Planned and changed files |
| Docs step | Documents to check, and decisions that are missing from the ADRs |

The build-plan template asks for the list of files each step expects to change.

**Gate:** the kit's full flow runs on a small feature with wscontext installed
and without it. Without it, nothing fails and nothing is mentioned.

The build-plan row can be tried as soon as stage 7 has a working command.

## Stage 11 — Proof

Answer "does it help?" in a repository other than this one.

- The same tasks run in three setups: project documents only; documents and
  wscontext; documents, wscontext and the kit.
- The first setup has no access to stored sessions. The earlier benchmarks did
  not have this.
- What is compared: correct results, files missed, rework and tokens.

**Gate:** the result is recorded, whatever it is. It decides whether search by
meaning, sharing and the automatic hints stay.

## Open questions

| Question | Needed by |
|---|---|
| How is search by meaning installed separately, with one simple step? | Stage 6 |
| Which settings does a user really change? | Stage 6 |
| How does wscontext know that a session took part in a commit, also when the commit is made outside Claude Code? | Stage 6 |
| How does wscontext tell a plan from another document that names code files? | Stage 7 |
| Does the change map need all four languages from the start? | Stage 7 |
| How do Git notes behave after a rebase, and should they be shared? | Stage 8 |
| How is a short, true reason made without a paid model call? | Stage 8 |
| How are decisions found in a session: by Claude in the open session, or by a separate paid run? | Stage 9 |
| Which repository and which tasks are used for the proof? | Stage 11 |

## Not planned

- A replacement for Claude's memory, or for the project's decision documents.
- A general code search. Claude's own search is enough.
- A web page, a server or a background service.
- Support for agents other than Claude Code.
