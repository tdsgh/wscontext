# wscontext — stage 6 feature description

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-6.md`, kept local and
not in the repository. The stage summary is in
[roadmap_2.md](roadmap_2.md#stage-6--slim-down).

## 1. Purpose

wscontext 0.7.0 does more than a user needs. It has 18 commands, 33 settings
and a README of almost 600 lines. Some parts repeat what Claude already does
well. Others are useful only to the people who develop wscontext.

This stage removes the duplicates and makes the rest easy to understand. It
also makes the link between a commit and its session correct, because every
later stage depends on that link.

## 2. What we are building

- **Fewer parts.** The session-start brief, search in Markdown documents and
  decision records are removed.
- **A small install.** Search by meaning becomes a separate install.
- **Fewer commands and settings.** Four commands for a new user, and only the
  settings that a user has a reason to change.
- **A simpler setup.** `ctx init` offers the past sessions as one question.
- **Correct commit links.** A commit is linked only to the sessions that took
  part in it.
- **Cleaner results.** Sessions with no prompts are not shown.
- **A clear role for history.** Claude is told that `ctx` results are history,
  and that the code and the project's documents win.
- **An early warning.** wscontext says when Claude Code writes something it
  does not know.
- **A shorter README.**

## 3. Scope of stage 6

**In.**

- Removed parts (§ 4).
- Search by meaning as a separate install (§ 5).
- Commands, statistics and settings (§ 6).
- Setup and import (§ 7).
- Commit links (§ 8).
- Sessions with no prompts (§ 9).
- What Claude is told (§ 10).
- Warning about unknown transcript entries (§ 11).
- README (§ 12).
- Update from 0.7.0 (§ 13).

**Out.**

- Changes to the code graph. `ctx code` and `ctx impact` stay as they are until
  stage 7 replaces them.
- A short reason at the top of `ctx why`. Stage 8 decides how such a reason is
  made.
- A new layout for `ctx find` results.
- Changes to the first-prompt brief, except that it no longer names decision
  records.
- Correcting commit links that already exist.
- Changes to history sharing.

## 4. Removed parts

**Session-start brief.** A new session no longer gets a list of recent work,
and neither does a session after `/clear` or after compaction. The `ctx brief`
command is removed. The first-prompt brief stays. Notices, such as a failed
history push, still appear at the start of a session.

**Search in Markdown documents.** `ctx find` searches sessions and commits
only. `ctx import` offers sessions only. The documents themselves are not
touched.

**Decision records.** wscontext no longer makes, shows or searches them. The
`ctx decisions` and `ctx distill` commands are removed. After this, no part of
wscontext spends Claude usage by itself.

**The operator can:**

- Keep the decision records that already exist. They stay in the stored
  history, and wscontext does not read them.
- Keep the accepted records in `.wscontext/decisions/`. They are ordinary
  Markdown files that belong to the repository.
- Remove a session with `ctx forget`, or all data with `ctx uninstall --data`.
  Both still delete the decision records made from that data.

**Deliberately cannot:**

- Turn a removed part on again with a setting.

## 5. Search by meaning

**A user can see:**

- After a normal install, `ctx find` searches by words. It does not mention
  search by meaning, show a flag or download a model.
- The README describes search by meaning as an optional extra, with its size
  and the systems it works on.

**A user can:**

- Add search by meaning with one step, for the whole machine. The step says how
  much it will download before it starts.
- Remove it with one step. The step says where the downloaded model is, because
  other programs can use the same folder.
- Update wscontext and keep search by meaning, if it was added.

**Deliberately cannot:**

- Add it on a system where it does not work. The step says so and changes
  nothing.

## 6. Commands, statistics and settings

### Commands

| Group | Commands | Where a user meets them |
|---|---|---|
| Everyday | `init`, `why`, `find`, `show` | First in the README and in `ctx --help` |
| Special cases | `sessions`, `stats`, `doctor`, `import`, `forget`, `sync`, `uninstall`, `rebuild`, `code`, `impact` | Described apart, each with the case it is for |
| Removed | `brief`, `decisions`, `distill` | A removed command says that it was removed, and in which version |
| Developer tools | `eval` | Only in the guide for developing wscontext |

### Statistics

`ctx stats` becomes one screen that answers three questions:

- **Is it working?** Whether capture is on, whether anything failed, and when
  the last session was captured.
- **What was captured?** Sessions, commits, the share of commits with a link,
  and the size on disk.
- **Was it used?** How often Claude or the user looked something up, and how
  often a first-prompt brief was given. Setup, health and development commands
  do not count as use.

When something is wrong, the screen says which command to run next. The
detailed views move to the developer tools.

### Settings

A new settings file holds only these:

| Setting | Reason to change it |
|---|---|
| Extra patterns to mask | The project has its own kind of secret |
| Remote for sharing | To share history |
| Days to keep local transcript copies | Disk space |
| First-prompt brief on or off | The user does not want text added automatically |
| Paths that the code graph leaves out | Generated or copied code |

Every other value is fixed.

**The operator can see:**

- `ctx doctor` names each setting in an older file that no longer has an effect.
  It points out those that were changed from their default.

**Deliberately cannot:**

- Lose a settings file. wscontext does not rewrite or delete an existing one.

## 7. Setup and import

**A user can see:**

- `ctx init` sets up the repository first. If Claude Code still has earlier
  sessions of this repository, it then asks one question: add them? The question
  says how many sessions there are and which period they cover.

**A user can:**

- Say yes, and all of them are added.
- Say no, and `ctx init` does not ask about those sessions again. `ctx import`
  still offers them.
- Use `ctx import` to choose single sessions, as today.

**Deliberately cannot:**

- Have sessions added without a clear yes. When nobody can answer, for example
  in a script, `ctx init` finishes the setup, adds nothing and names the command
  that adds them.

## 8. Commit links

A session took part in a commit when at least one of these is true:

- the session, or a subagent it started, made the commit;
- the session, or a subagent it started, edited a file that is in the commit.

**The operator can see:**

- A commit is linked to every session that took part, and to no other. A second
  session that is only open in the same folder gets no link.
- The rule is the same when the commit is made outside Claude Code, for example
  in the VS Code Source Control panel.
- A commit in which no session took part has no link.

**Deliberately cannot:**

- See a guessed link. If a session only discussed a change, and the person then
  edited and committed the files by hand, the commit has no link.

Links that already exist do not change, because they are part of the commit
messages.

## 9. Sessions with no prompts

A session with no prompts is one that was opened and closed, or only cleared.

- It does not appear in `ctx find`, `ctx sessions`, the first-prompt brief, the
  import offer or the counts in `ctx stats`.
- It is not deleted. `ctx show` with its ID still opens it.
- A session that is still running appears as soon as it has its first prompt.

## 10. What Claude is told

Claude gets its instructions from two places: the block that `ctx init` writes
in `CLAUDE.md`, and the skill that comes with the plugin.

**Both say:**

- Past sessions of this repository are captured and linked to commits, and
  `ctx` can show them.
- `ctx` results are history. When they disagree with the code or the project's
  documents, the code and the documents win, and Claude mentions the
  disagreement.

**Neither says:**

- That Claude must run `ctx` before it searches, edits or starts on a topic.

`ctx` results themselves also say that they are past records, as today.

## 11. Unknown transcript entries

wscontext reads the session files that Claude Code writes. Their format is not
public and changes between versions. Today, a change can make wscontext lose
content while every check stays green.

**The operator can see:**

- `ctx doctor` warns when recent sessions contain kinds of entries that
  wscontext does not know. It names the kinds, how much of the data they are,
  the Claude Code version that wrote them, and what to do.
- `ctx stats` shows the same warning in one line.
- The warning goes away when an updated wscontext knows these entries.

**Required:**

- The entries that current Claude Code versions write are known when this stage
  is finished, so a healthy setup shows no warning.
- Unknown entries are kept in the stored copy, as today.

## 12. README

**A new user can read, in this order:**

- What wscontext does, in a few sentences, and what it is not: it is history,
  and not the source of what is true now.
- Install, set up one repository, and get a first answer.
- The four everyday commands.
- Privacy: what is captured, what is masked, and what leaves the machine.
- Removing a session, and uninstalling.
- Special cases, each in its own short part: sharing, search by meaning, import,
  the code graph, settings.
- Known limits and tested systems.

The statements about privacy, and about shared sessions that cannot be taken
back, stay as clear as they are now. The README is at most half as long as
today.

## 13. Update from 0.7.0

This stage ends with a release, version 0.8.0.

**A user can see:**

- The list of changes names each removed part. It also names the two actions a
  user may want to take: run `ctx init` again to get the new `CLAUDE.md` block,
  and add search by meaning again if they used it.
- `ctx doctor` says when the `CLAUDE.md` block is the old one.

**Required:**

- The update deletes no captured session, commit link or decision record.
- An old settings file and an old `CLAUDE.md` block cause no error.
- Automatic decision records stop, also where they were switched on.
- A teammate who still has 0.7.0 can share history with one who has 0.8.0, in
  both directions.

## 14. Cross-cutting requirements

- Everything that stays works as before on macOS, Linux and Windows 11.
- Nothing slows down a session or a commit more than in 0.7.0. This includes the
  check of who took part in a commit.
- wscontext does not mention any other plugin or way of working.
- The documents that describe wscontext match the smaller product.

## 15. Acceptance

- The offline tests pass, and so do the acceptance scenarios of the parts that
  remain. A scenario of a removed part is removed with it, and the report names
  each one.
- A repository captured with 0.7.0 is updated. The number of sessions, links and
  decision records before and after is the same.
- The size of a normal install is recorded before and after. It is under 20 MB.
- Search quality by words is not lower than in 0.7.0 on the same questions. With
  search by meaning added, the same holds for the questions in other words.
- Two sessions are open in one folder and one of them makes a commit. Only that
  one is linked. The same holds when a person commits the files outside Claude
  Code.
- For the past commits of this repository, the new rule keeps every link to a
  session that took part and drops the known wrong ones.
- After a normal install, `ctx find` gives an answer with no message about
  search by meaning.
- A session file with an invented kind of entry causes the warning. A session
  from the current Claude Code version does not.
- One check by hand: follow the new README in a fresh repository, up to the first
  answer.

## 16. Feasibility

- **Already proven.**
  - The rule in § 8 was tried on the 121 past commits of this repository that
    have a link. In all 115 with one linked session, that session took part. In
    all 6 with two, exactly one took part. Neither half of the rule is enough
    alone: looking only at edited files would lose 29 of the 115.
  - Almost all of the install belongs to search by meaning. The environment is
    164 MB, and the parts that stay are about 8 MB of it.
- **New but straightforward.** Removing the three parts, one statistics screen,
  the shorter settings file, hiding sessions with no prompts, the `CLAUDE.md`
  block, the README.
- **Known costs.**
  - Without search by meaning, `ctx find` finds less when the question uses
    other words than the session did. In the tests this was 3 of 15 questions
    by words and 11 of 15 with search by meaning.
  - After compaction, Claude no longer gets the list of recent work.
  - A user who changed a setting that is now fixed loses that change.
  - Some acceptance scenarios use Claude and spend API usage.
- **Blocked.** The Windows check needs the Windows PC to be set up again.

## 17. Open questions

1. **Are the five settings in § 6 the right ones?** The main doubt is the limit
   on the size of stored tool results. Someone may use it to store less.
   Recommended: leave it out, and bring it back if a user asks.
2. **Is Windows checked again in this stage?** The stage removes parts and
   changes how the environment is installed, and that differs between systems.
   Recommended: yes, with scripts only, on the install and the main commands.
3. **Is search by meaning added for the machine or for one repository?** The
   plugin has one environment for the whole machine. Recommended: for the
   machine, as § 5 says.

## 18. Beyond stage 6

- One command for the change map, in place of `ctx code` and `ctx impact`
  (stage 7).
- A short reason for each commit, shown to Claude without asking (stage 8).
- A list of the decisions behind a set of commits, without a second store of
  decisions (stage 9).
- A decision on whether search by meaning and sharing stay (stage 11).

## 19. Notes for implementation planning

Working notes, not requirements.

The rule for commit links has to run while the commit is being made, because the
link is written into the commit message. The files a session edited are already
recorded while it runs. Files changed by a shell command are not, so the "made
the commit" half matters: at that moment wscontext must know which session is
running the commit. Today a session stays a candidate for two hours after its
last activity, which is how the wrong links happen. Planning decides how the two
halves are detected, and what happens with amend, rebase and merge commits.
The trial in § 16 looked back at finished sessions. It did not test detection
during a commit.

`ctx init` is often run with `!` in the Claude Code prompt, where a command
cannot wait for an answer. The question in § 7 therefore has to work in two ways:
Claude asks it, or the output ends with the one command that means yes. The
import already requires a fresh preview before it writes, and planning decides
how one yes fits with that.

The plugin builds its environment from a fixed list of packages and builds it
again on every update. A separately added part must survive that. This is the
largest unknown in § 5, and it should be tried first.

The benchmark and the first-prompt brief use the switch that turns search off.
The benchmark is needed again in stage 11, so planning decides how it switches
wscontext off once that setting is gone.

Decision records are part of the shared history and are read in several places,
including forget and uninstall. Removing the readers must leave those two, and
the exchange with 0.7.0, working.

A possible order: commit links, then the three removals, then the separate
install, then commands, statistics and settings, then setup, and the README and
release last.
