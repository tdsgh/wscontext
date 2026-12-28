# What wscontext does

A short overview of the wscontext plugin: what a developer can do with it, how
it helps development, and how it affects Claude Code. The system itself is
described in [architecture.md](architecture.md); decisions are in
[adr.md](adr.md).

This document describes version 0.13.0. The effects on quality, speed and cost
described here are expected outcomes. A comparison in another repository, which
already had claude-kit documents, showed no extra help ([Costs](#costs)). The benchmark runs of earlier versions are reported in
[roadmap-0.7.0.md](hist/roadmap-0.7.0.md).

wscontext holds the history of how the code came to be. It is not the source of
what is true now: when it disagrees with the code or the project's documents,
they win.

## What a developer can do with it

**Set it up once, then it runs on its own**
- Install the plugin once per machine, and run `ctx init` once per repository.
  That installs the Git hooks and a short CLAUDE.md block, and switches capture
  on.
- Only repositories that are set up are captured. In any other repository the
  hooks record nothing. A clone with a committed `.wscontext/config.toml` counts
  as set up.
- It runs on macOS, Linux and Windows 11. 0.9.0 to 0.13.0 are not tested on
  Windows.
  [README.md](../README.md#systems) says what was tested where.
- From then on, every Claude Code session is captured and redacted
  automatically, including subagents and sessions from any worktree. Neither
  the developer nor the agent has to remember anything.

**Know which session is behind a commit**
- A commit gets an `AI-Session` line for the session that made it, and for each
  session that edited a file in it, if that edit was not committed yet. This
  also works for a commit made outside Claude Code. A session that is only open
  gets no link.
- `git log` then shows the session, on any Git host.

**The everyday commands**
- `ctx init` sets up the repository.
- `ctx why src/auth.py:42` shows the commits that last changed a line. Each
  commit starts with its reason: your own words from the session behind it,
  quoted and dated. Then come the sessions and the prompts that led to the
  change.
  - The reason is a sentence you typed, or your answer to a question from Claude,
    with the question. It is never reworded, and no model is called.
  - It is picked by words shared with the commit message and file names. When
    nothing matches, `ctx why` says that no reason was found.
  - It belongs to the commit, so it may be about another file or line. You may
    have changed your mind later.
  - The prompts leave out automatic messages, such as the notice that a
    background task finished.
- `ctx find "<topic>"` answers "has this been done or discussed before?" It
  lists the past sessions, and the commits linked to them, that discuss the
  topic. It searches by words. You can narrow the list by branch, author, date,
  file or kind.
- `ctx show <id>` pages through one session's redacted transcript.

**See what else a change touches**
- `ctx map <file>...` takes the files you expect to change. It lists other files
  and tests that may need a change too, each with its reason, and past sessions
  about your files. The reasons are: changed together in past commits, or it
  imports your file.
- It takes files, not folders or names. The list is a suggestion.
- The links between files are read from Python, TypeScript, JavaScript and Rust
  code. "Changed together" works for files of any kind.
- The code graph behind it is built and updated in the background. You do not
  have to do anything.

**Check the documents after a change**
- `ctx after` lists Markdown documents to check. First come those that still name
  a function, setting, option or file that the change removed. Then come those
  that name a changed file.
- With nothing, it takes the commits that are not pushed and the changes that are
  not committed. It also takes a commit or a range.
- Changelogs, decision logs, roadmaps, archives and plans are left out. A plan
  has `plan` or `plans` as a word in its file or folder name.
- It changes no file, and it says nothing about decisions. Claude is told to run
  it when a change is finished.

**The commit notice** (on by default)
- When a commit removes a name that documents still use, the output of
  `git commit` names up to 3 of them, with document and line. It appears for your
  commits and for Claude's.
- It leaves out the same documents as `ctx after`. Each name is reported once
  for each document. A rebase, a merge and a cherry-pick give none.
- It blocks nothing. To turn it off, set `commit_notice = false` under `[graph]`.
- With your own Git hooks folder, such as husky's, one line needs a change.
  `ctx doctor` shows it.

**Add the past to a build plan (with claude-kit)**
- claude-kit is a separate plugin that writes and runs build plans. From version
  0.5.0 it asks wscontext at fixed moments. This works only where wscontext is
  set up. Without it, the plan is written as usual.
- Before a plan is written, wscontext searches past sessions and commits for
  what the plan has to know.
- When the plan is complete, and before you approve it, wscontext checks it
  against the past. It also checks for files that the plan may miss. A Draft
  plan that was written in another way gets this check from
  `/kit:run-build-plan`.
- Before and after the documents of a stage are written, it names the documents
  to check.
- The plan gets a section "From the past". Each entry says what was decided or
  found, with its date, its session or commit and a short quote. It also says
  what changes in the plan, and what became of the entry. When nothing is found,
  the section says so.
- A conflict with the plan, or a change to what the stage builds, is asked as a
  question. You can refuse an entry. Its change is then taken out of the plan.
- The search and the check each run in a separate agent. When a check fails,
  the plan is still written and you are told what was not done.
- It cannot find everything: only what was said or committed in this repository,
  in words that a search can match.

**Special cases**
- `ctx sessions` lists captured sessions.
- `ctx forget <id>` removes a session that captured something it should not
  have. A session that was already shared cannot be removed this way.
- `ctx stats` is one screen: is it working, what was captured, was it used.
- `ctx doctor` checks the setup and names a fix for each problem.
- `ctx rebuild`, `ctx import`, `ctx sync` and `ctx uninstall` are described
  below or in the [README](../README.md#special-cases).

Sessions with no prompts, such as one that was opened and closed, are not
listed, searched or counted.

**Bring in past work**
- `ctx init` asks whether to add the earlier Claude Code sessions of the
  repository that are still on disk. Nothing is added without a yes. A "no" is
  remembered for those sessions.
- `ctx import` previews the sessions and the commits they made. You then import
  all of them, some of them or none, and can decline some for good.
- A commit is linked to an imported session only when that session ran the
  `git commit` itself.

**Share history with teammates and other machines** (off by default)
- `ctx sync --setup` names a remote, either `origin` or a separate private one.
  After that, history travels with each normal `git push`.
- A fresh clone plus `ctx init` recovers the whole shared history. A plain
  clone alone does not download it.
- A running session is shared with the next push, and a finished record wins
  over an unfinished one.
- When a history push fails, the operator gets one notice in the open Claude
  Code session and a reminder line at the next `git push`. `ctx sync` run in a
  terminal pushes it. `ctx sync --dry-run` shows what a sync would bring and
  send.

**Switch it off and remove it**
- `ctx uninstall` switches capture off for the clone and removes the Git hooks
  and the CLAUDE.md block. It keeps the captured data and says how large it is.
- `ctx uninstall --data` shows what would be deleted, including the sessions
  that are on no remote. It deletes only when you run it again with the token
  from the preview. Shared history on a remote and committed files stay.
- The [README](../README.md#remove-a-session-or-uninstall) says how to remove
  the plugin and what stays behind.

## How it helps development

- **The reason behind code stops getting lost.** Without wscontext, the "why"
  behind agent-written code disappears when the session ends. With it, that
  reasoning is tied to the commit and lives in Git.
- **Less rediscovery.** Past work and rejected approaches are searchable.
- **Team memory without a server.** History is shared through a Git ref that is
  not a branch, and every machine builds its own indexes
  ([architecture.md](architecture.md#topology)). Only one developer has used it
  so far.
- **Safe by default.**
  - Hooks never block a commit or a session; a failure means missing context
    (ADR-009).
  - Known secret shapes are masked before anything is stored. Masking can miss a
    secret (ADR-006).
  - Nothing leaves the machine through wscontext unless sync is turned on
    (ADR-008).
- **Workflow unchanged.** It works the same from the terminal, the VS Code
  extension or any other client that runs Claude Code. There is no daemon and
  no web UI.

## How it affects Claude Code

### Quality

- **Better grounded changes.** The agent can check why code exists before
  editing it (`ctx why`; nothing adds the reason on its own) and what else a
  change may touch (`ctx map`). After the change, `ctx after`
  and the commit notice name the documents to check.
- **Past work comes back when it matters.** With the first prompt of a session,
  the agent gets a short brief of past sessions that match it, and nothing when
  none matches well. A skill tells the agent when `ctx` can help (ADR-048,
  ADR-089).
- **History does not overrule the present.** The CLAUDE.md block and the skill
  say that code and documents win over `ctx` results.
- **Retrieved text cannot steer the agent.** Results are framed as quoted data,
  not instructions.
- **Risk:** outside the moments of claude-kit, the agent is not told to run
  `ctx`, and may use it rarely.
  `ctx stats` shows how often it does, and how many commit notices were given.
- **Risk:** a suggestion can be wrong, and a new or renamed file has little
  history. On finished plans of this repository, about one suggestion of the map
  in five was right
  ([roadmap-0.11.0.md](hist/roadmap-0.11.0.md#stage-7--change-map)).

### Speed

- **Fewer exploration steps.** One `ctx` call is meant to replace a chain of
  grep, read and glob calls.
- **Small overhead.**
  - A commit does a little more work, to look for removed names. The notice has
    0.3 seconds; after that there is none.
  - Hooks only start Python and exit; the per-tool-call hook runs
    asynchronously, so tool calls do not wait for it.
  - Heavy work runs in detached workers.
  - Before answering, a query first indexes what is new since the last run, so
    nothing has to stay running.

### Costs

| Adds | Saves |
|---|---|
| Up to about 300 tokens when the first prompt of a session matches past work, and a few lines for a commit notice | Tokens spent on file dumps and repeated grep and read rounds |
| Up to about 1,500 tokens per `ctx` call (budgeted, with `--limit` and `--full`) | Turns spent finding context again or redoing rejected approaches |
| Local disk for the transcripts (only what wscontext reads), the search index and the code graph. By default, raw copies older than 180 days are removed locally | |

The hooks and `ctx` commands make no Claude calls. The search and the check for
a build plan start an agent, which uses your Claude usage.

**Measured: no extra help was shown in a repository that already has claude-kit
documents.** In stage 11 the same tasks ran with and without wscontext. The
documents were there both times and held most of the answers. Code changes were right both ways, and questions about past work were
right 7 times of 8 without it and 8 of 8 with it. Neither difference reaches the
limit set before the runs. No harm was shown.

Whether wscontext helps in a repository without such documents was not measured.
The other limits of this result: one repository, one developer, 14 tasks, one run of
each. No automatic hint appeared in these runs. Details:
[roadmap-0.11.0.md](hist/roadmap-0.11.0.md#stage-11--proof).

**Measured before the build plan part was built (stage 12).** An earlier form of
the check ran on the finished plans of 3 past features, in three repositories. It
suggested 14 additions. The developer found 12 useful and was not sure about 2.
None was wrong in its main point. Each run cost $2.00 to $2.72 and took 2 to 4
minutes.

The limits of this result: no run without wscontext was made, a document had the
background fact for 13 of the 14 additions, and the result depends on how two
limits were read after the runs. The search before writing was not part of the
test. How much the checks help in real work is not measured. Details:
[roadmap.md](roadmap.md#result-2026-12-28).
