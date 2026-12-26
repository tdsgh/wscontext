# What wscontext does

A short overview of the wscontext plugin: what a developer can do with it, how
it helps development, and how it affects Claude Code. The system itself is
described in [architecture.md](architecture.md); decisions are in
[adr.md](adr.md).

This document describes release 0.8.0. The effects on quality, speed and cost are expected outcomes,
not measured results. The benchmark runs of earlier versions are reported in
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
- It runs on macOS, Linux and Windows 11. 0.8.0 is not tested on Windows.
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
- `ctx why src/auth.py:42` shows the commits that last changed a line, the
  sessions behind them, and the prompts that led to the change.
- `ctx find "<topic>"` answers "has this been done or discussed before?" It
  lists the past sessions, and the commits linked to them, that discuss the
  topic. You can narrow the list by branch, author, date, file or kind.
- `ctx show <id>` pages through one session's redacted transcript.

**Special cases**
- `ctx sessions` lists captured sessions.
- `ctx forget <id>` removes a session that captured something it should not
  have. A session that was already shared cannot be removed this way.
- `ctx stats` is one screen: is it working, what was captured, was it used.
- `ctx doctor` checks the setup and names a fix for each problem.
- `ctx code <name>` answers "where is it defined?" and `ctx impact <name>`
  "what could this change break?", for Python, TypeScript, JavaScript and Rust.
- `ctx rebuild`, `ctx import`, `ctx sync`, `ctx meaning` and `ctx uninstall`
  are described below or in the [README](../README.md#special-cases).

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

**Search by meaning** (a separate install)
- `ctx meaning add` adds it for every repository on the machine. `ctx find`
  then also finds past work that is worded differently from the question. A hit
  found only by meaning is marked `by meaning`. The model runs on your machine.
- Without it, `ctx find` matches words only and says nothing about it.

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
  editing it (`ctx why`) and what an edit affects (`ctx impact`).
- **Past work comes back when it matters.** With the first prompt of a session,
  the agent gets a short brief of past sessions that match it, and nothing when
  none matches well. A skill tells the agent when `ctx` can help (ADR-048,
  ADR-089).
- **History does not overrule the present.** The CLAUDE.md block and the skill
  say that code and documents win over `ctx` results.
- **Retrieved text cannot steer the agent.** Results are framed as quoted data,
  not instructions.
- **Risk:** the agent is not told to run `ctx`, and may use it rarely.
  `ctx stats` shows how often it does.

### Speed

- **Fewer exploration steps.** One `ctx` call is meant to replace a chain of
  grep, read and glob calls.
- **Small overhead.**
  - Hooks only start Python and exit; the per-tool-call hook runs
    asynchronously, so tool calls do not wait for it.
  - Heavy work runs in detached workers.
  - Before answering, a query first indexes what is new since the last run, so
    nothing has to stay running.

### Costs

| Adds | Saves |
|---|---|
| Up to about 300 tokens when the first prompt of a session matches past work | Tokens spent on file dumps and repeated grep and read rounds |
| Up to about 1,500 tokens per `ctx` call (budgeted, with `--limit` and `--full`) | Turns spent finding context again or redoing rejected approaches |
| Local disk for the transcripts (only what wscontext reads) and the search index. By default, raw copies older than 180 days are removed locally | |

wscontext makes no Claude calls of its own. Search by meaning, when added, runs
locally; its packages and model take disk space.

The net effect is a hypothesis until measured. Stage 11 in
[roadmap.md](roadmap.md#stage-11--proof) is the measurement.
