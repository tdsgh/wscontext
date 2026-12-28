<!-- kit:core/docs/architecture v1 -->
# Architecture

What wscontext is, today. Decisions behind it are in [adr.md](adr.md); the
reasoning behind those is in [design-rationale.md](design-rationale.md).

Stages 1 to 11, 13, 14 and the import stage are built. § Stages tracks what each
stage delivers. This document describes version 0.13.0, stage 14. Stage 10 changed
claude-kit only, stage 11 only measured, and stage 12 was a test.

## Purpose and data flow

wscontext is a local harness for Claude Code. It captures every agent session,
links sessions to the Git commits they produced, indexes them alongside a code
graph, and gives the agent one tool, `ctx`, to search both. Nothing leaves the
machine except through an opt-in Git remote.

```
 Claude Code session ──hooks──▶ capture ──▶ raw/ + records/ ──▶ history.db ─┐
        ▲                          ▲          (source of truth)              ├─▶ ctx ──▶ agent context
        │                          │                             graph.db ──┘          (prompt brief on
        │                 git hooks (trailer,        ▲                                  the first prompt,
        │                 checkpoint, rewrite)       └── repository working tree       pull via skill)
        │                                                + git log
        └───────────────────────────────── ctx output ◀────────────────────────────────┘

 raw/ + records/ ◀──── refs/wscontext/history ────▶ sync remote   (opt-in)
```

History flows down the left path, code structure down the right. They meet in
`ctx`.

## Requirements

Goals:

- Capture every Claude Code session deterministically (→ ADR-001).
- Link each commit to the sessions that took part in it (→ ADR-003, ADR-075).
- Answer in one call each: what was done before (`ctx find`), why code exists
  (`ctx why`), what else a change may touch (`ctx map`, → ADR-096).
- Show the documents to check after a change (`ctx after` and the commit notice,
  → ADR-102).
- Add what past sessions and commits say to the build plans of claude-kit
  (→ ADR-115).
- Share history across hosts and teammates through Git alone, with every
  derived artifact rebuildable (→ ADR-005, ADR-007).
- Report statistics on collected data, code, Claude Code turns and `ctx` calls
  (→ ADR-018, ADR-080).
- Never block the agent or a commit (→ ADR-009).
- Run on macOS, Linux and Windows (→ ADR-020). Versions 0.8.0 to 0.13.0 are not
  tested on Windows (→ ADR-085).

Non-goals:

- Agents other than Claude Code (→ ADR-002). Other agents in the same IDE, such
  as Copilot Chat, are not captured.
- Cross-repository search.
- A web UI (→ ADR-018).
- Compiler-grade code intelligence (→ ADR-014).

## Topology

Three places hold wscontext's parts.

**Per machine — the plugin.** Installed from the marketplace in this repository
(→ ADR-017). Claude Code keeps the plugin under its plugin cache and gives it a
persistent data directory, where the launcher keeps a uv-managed environment.
Works the same from the terminal, the VS Code extension and any client that
fires Claude Code hooks. The data directory holds `venv/`, `bin/ctx` (the stable
launcher `ctx init` writes), `plugin-root` and the build `lock` (→ ADR-023).
Claude Code creates the directory on first use in a session, not at install.
The plugin's `bin/` is on `PATH` only inside Claude Code's Bash tool and `!`
commands, not in the user's terminal. `CLAUDE_PLUGIN_*` variables reach hook
commands only, not the Bash tool. Uninstalling the plugin does not stop hooks in
sessions already running.

- **One launcher.** `bin/ctx` (`sh`) is the launcher on every system. On
  Windows it runs in the `sh` of Git for Windows, hands Python `C:/...` paths
  and runs `venv/Scripts/ctx.exe`. `bin/ctx.cmd` is for PowerShell and `cmd`: it
  finds Git's `sh` and hands over to `bin/ctx`. Without Git it exits 0 for
  `hook` and `git-hook` calls and prints an error otherwise. The stable launcher
  `ctx init` writes is an `sh` script that starts `bin/ctx`
  (src/wscontext/githooks/install.py:24-31, src/wscontext/cli/init.py:53-56).
  → ADR-070. For a `git-hook` call it ends without a word when the plugin is gone
  (→ ADR-106).
- **Build.** The launcher builds the environment when the stamp changes
  (→ ADR-023). A `hook` or `git-hook` call starts the build in the background and
  does not wait for it. Input and output are redirected outside the subshell, so
  the hook's caller does not wait on Linux (`dash`) (bin/ctx:21-27). Other
  commands wait for the build.
- **Supported systems.** macOS on Apple silicon, Linux, and Windows 11, where
  Git for Windows is required. Intel Macs and Windows on ARM have not been tried.
  What each version was tested on is in [README.md](../README.md#systems)
  (→ ADR-085).
- **Releases.** `master` is for work. A `release` branch moves only to a tagged
  version, and the [README](../README.md#install-and-get-a-first-answer)
  installs from it. The plugin's source in `marketplace.json` stays `"./"`, so
  an install from a local folder takes that folder. → ADR-074.

**Per repository — wiring and store.** `ctx init` installs Git hooks (chained to
existing ones) and the CLAUDE.md block, and switches capture on for the clone.
The store is split (→ ADR-004):

```
.wscontext/                                        committed, working tree
  config.toml                                      seven settings (→ ADR-078, ADR-107, ADR-112)
  decisions/<id>.md                                accepted records of 0.7.0; never read or touched

<git-common-dir>/wscontext/                        local, shared by all worktrees
  raw/sessions/<date>-<session-id>.jsonl           redacted transcripts           synced
  raw/sessions/<date>-pc<stamp>-<session-id>.jsonl PreCompact snapshots of 0.7.0  host-local
  raw/subagents/<session-id>/<agent-id>.jsonl      redacted subagent transcripts  synced
  records/sessions/<session-id>.json               normalized sessions            synced
  records/checkpoints/<sha>.json                   commit ↔ session links         synced
  records/decisions/, records/decision-events/     decision records of 0.7.0      synced, not read
  index/history.db                                 FTS5, reasons                  derived
  index/graph.db                                   code graph                     derived
  index/graph.lock                                 graph writer lock              host-local
  index/graph.worker                               claim of the graph worker           host-local
  state/    active.json, edits.json, account_ids.json, import.json, turns/<session>.json, materialized.json, pruned.json, last_fetch, sync.json, notices.json, commit_notices.json, last_sweep, locks/, rewrites/   host-local
  logs/     hooks.jsonl, ctx-calls.jsonl (one rotated generation each, .1)            host-local
```

- For new captures, the stored transcript is reduced: a list for each kind of
  entry names what is dropped and what is stored only once (→ ADR-032).
  Copies captured in stage 1 are not trimmed again.
- `raw/` is a local cache of the history ref (→ ADR-033). The `raw/` files of
  sessions older than `retention.raw_days` are removed (pruned). A file is
  pruned only when its final copy is on the local ref and, with sync on, also
  on a remote's history as of the last fetch or push (a shared tip). The
  pruned files' paths on the ref go into `state/pruned.json`. The step that
  copies fetched history into `raw/` and `records/` (materialize) never writes
  these files back (src/wscontext/history/sync.py:297-380; pruning itself is
  `_prune` in src/wscontext/capture/worker.py:291). `ctx show`, `ctx why` and
  the index read a pruned copy from the ref. The index rows of a pruned session
  stay.
- `state/edits.json` lists, per worktree, the edited files that are not
  committed yet, with the sessions and times (src/wscontext/capture/state.py:44-47;
  → ADR-075).
- `state/import.json` holds the sessions declined in `ctx import` and the
  sessions `ctx init` got a "no" for (src/wscontext/capture/importer.py:108-129;
  → ADR-083).
- `ctx import` and `ctx init` read Claude Code's own folder, read only. The
  folder is `$CLAUDE_CONFIG_DIR/projects` when that variable is set, else
  `~/.claude/projects`. Every `*.jsonl` directly inside a folder under it is a
  candidate, whatever the folder is called
  (src/wscontext/adapters/claude_home.py:14-16, 26-27, 79; → ADR-054, ADR-055).
  Nothing is written there.

### Setup state

- A clone is `on` when its own Git config says `wscontext.capture = on`, or when
  that key is unset and `.wscontext/config.toml` is in the working tree. It is
  `none` when both are missing, and `off` for any other value of the key
  (`setup_state`, src/wscontext/capture/state.py:20). → ADR-069.
- `ctx init` writes `on`; `ctx uninstall` writes `off`.
- The Claude Code hooks, the Git hooks and the capture and Git-hook workers act
  only when the clone is `on`. Otherwise they write no file, log line or brief
  (src/wscontext/capture/dispatch.py:100-107, src/wscontext/githooks/dispatch.py:25,
  src/wscontext/capture/worker.py:361, src/wscontext/githooks/worker.py:109).
  One exception: in an `off` clone, `SessionEnd` takes a session that was open
  off the active list.
- The graph worker checks the state too. Where it is not `on`, it gives up its
  claim and does nothing else (src/wscontext/graph/worker.py:24-26).
- `ctx` commands also work in a clone that is not `on`. They answer from a store
  that is already there, and keep an index and a call log in the Git directory.
  A graph command there that runs out of time gets no worker; the next command
  carries on.
- `ctx doctor` tells the three states apart and names the fix
  (src/wscontext/cli/doctor.py:69-78).

### Setup and import

- `ctx init` writes a settings file with the seven settings, or keeps the
  existing one, installs the hooks, adds or replaces the CLAUDE.md block and
  switches capture on (src/wscontext/cli/init.py:59-86, 115-163).
- It then starts the graph worker and does not wait for it
  (src/wscontext/cli/init.py:161-162; → ADR-094).
- The block says what `ctx` holds and that its results are history: code and
  documents win. It gives no order to run `ctx` (src/wscontext/cli/init.py:32-40;
  → ADR-089).
- Then it looks for earlier sessions not asked about yet. In a terminal it asks
  once and imports on `y` or `yes` only. Elsewhere it prints a yes command and a
  `--not-now` command and adds nothing (src/wscontext/cli/init.py:164-201;
  → ADR-083).
- `ctx import` previews sessions only. Every form that writes needs the token of
  a fresh preview (src/wscontext/cli/import_.py; → ADR-058).

### Uninstall

- `ctx uninstall` switches capture off, removes the Git hooks and the CLAUDE.md
  block, and keeps the captured data and `.wscontext/config.toml`. It says how
  much data is left, where it is and how to delete it.
- `ctx uninstall --data` is a preview. It lists sessions, commit links, decision
  records of 0.7.0, the size and what is on no remote, prints a token and changes
  nothing. `ctx uninstall --data --offer TOKEN` deletes. The token changes when
  the captured data changes (src/wscontext/cli/uninstall.py:173-235, 443; → ADR-072).
- The deletion switches capture off first. It removes the store folder, the
  local wscontext refs (the history ref, its copies of remotes, the old branch
  location) and a `.wscontext/config.toml` that Git does not track, in the
  current worktree. It also removes the Git hooks and the CLAUDE.md block. A
  link is removed, never followed. It contacts no remote (→ ADR-073).
- It refuses while a session is active or a worker holds a lock or claim, and
  names it (src/wscontext/cli/uninstall.py:238-284). A session counts as active
  for 120 minutes after its last activity (`capture.stale_session_minutes`,
  fixed).
- Git keeps the unreachable objects until its own clean-up. The output names the
  command that removes them.

**Per sync remote — the history ref.** `refs/wscontext/history` holds `raw/`
and `records/` only, written with Git plumbing (→ ADR-007, ADR-031). It sits
outside `refs/heads/`, so a plain clone or fetch does not download it
(src/wscontext/history/branch.py:19). It is pushed only when sync is
configured, alongside the user's `git push` or on `ctx sync` (→ ADR-008).
Remote-tracking copies live under `refs/wscontext/remotes/<remote>/`
(src/wscontext/history/sync.py:39-44). A fresh clone recovers history with
`ctx init`, which fetches the ref; indexes rebuild on the first query
(→ ADR-010). Fetches and pushes run in background workers that cannot ask for
a credential. Sharing therefore needs a credential that works without a prompt:
an SSH key loaded in the SSH agent, or a Git credential helper. When no such
credential exists, the person pushes with `ctx sync` in a terminal (see
Sync state, notices and open sessions below).

### Hook events

Every hook below acts only in a clone that is set up (see [Setup state](#setup-state)).

| Hook | Fires when | Records |
|---|---|---|
| `SessionStart` | A session starts, resumes, clears or compacts | Session record (ID, branch, HEAD, start, author), kept on resume; marks the session active for the worktree; detached history fetch when sync is configured; spawns the sweep worker when a session is idle or the last sweep ran more than a day ago; starts the graph worker when the graph is missing or has another format (→ ADR-094); renews an old `post-commit` file and stable launcher (→ ADR-105); returns pending notices and no other text (src/wscontext/capture/handlers.py:44-70) |
| `UserPromptSubmit` | A prompt is sent | Turn start time; if the session was finalized while idle, marks it active again; on a session's first prompt, returns the prompt brief as additional context (→ ADR-048); on every prompt, returns pending notices (src/wscontext/capture/handlers.py:73-111) |
| `PostToolUse` (all tools, async) | A tool call finishes | Tool name, file path for edits, `ctx` invocation and output size; an edited file goes on the list of uncommitted edits of the worktree that holds it (src/wscontext/capture/handlers.py:114-170; → ADR-075) |
| `PreCompact` | Before context compaction | The transcript path only. Snapshots are off: `capture.precompact_snapshot` is a fixed value (src/wscontext/capture/handlers.py:201-204) |
| `Stop` | A turn ends | Turn end time; detached worker copies, redacts and reduces the transcript, then re-indexes the session |
| `SessionEnd` | A session ends | Deactivates the session; detached worker writes the final redacted copy, subagent copies, session record with counts and turns, commits them to the history ref, and re-indexes the session |
| Git `prepare-commit-msg`, `commit-msg` | A commit is being made | `AI-Session` trailer per session that takes part; skipped during rebase and `am`; `prepare-commit-msg` skips an empty message (src/wscontext/githooks/handlers.py:136-152; → ADR-075) |
| Git `post-commit` | After a commit | Detached worker writes the checkpoint and commits it to the history ref, when `HEAD` has trailers; takes the committed edits off the list, except during a rebase; spawns the sweep worker under the same condition as `SessionStart`; starts the graph worker, except during a rebase; prints the [commit notice](#documents-after-a-change) (src/wscontext/githooks/handlers.py:210-231, 287-296) |
| Git `post-rewrite` | After amend or rebase | Queues old to new pairs; detached worker writes checkpoints for the rewritten SHAs; after a rebase, cleans the list of edits and starts the graph worker (src/wscontext/githooks/handlers.py:317-323) |
| Git `pre-push` | Before a push | Detached worker pushes `refs/wscontext/history` when sync is configured; when the last history push failed, prints one reminder line to stderr first (src/wscontext/githooks/handlers.py:326-336); the shim runs wscontext only if the chained original exited 0 |
| Git `post-merge` | Merge | Starts the graph worker, for every merge. A merge commit created here that carries `AI-Session` trailers is also checkpointed like `post-commit`; a fast-forward and `--squash` write no checkpoint (src/wscontext/githooks/handlers.py:339-353) |
| Git `post-checkout` | Branch switch | Starts the graph worker. During a rebase, only when the rebase has nothing to replay. A file checkout does nothing (src/wscontext/githooks/handlers.py:356-367) |
| `ctx` read commands | `why`, `sessions`, `show`, `find`, `map`, `after`, `dev stats` | Throttled history fetch when sync is configured; spawns the sweep worker under the same condition as `SessionStart` (src/wscontext/cli/main.py:53, 195-200) |

`ctx stats` works offline, writes nothing and is not logged
(src/wscontext/cli/stats.py:33-43). A hook whose shell folder is inside the Git
folder records for the working tree of that folder
(src/wscontext/capture/dispatch.py:68-81).

### Commit links

- A commit links to the session that makes it, named by
  `CLAUDE_CODE_SESSION_ID` and active in this clone, and to each session with an
  uncommitted edit of one of its files (src/wscontext/githooks/handlers.py:92-110;
  → ADR-075, ADR-076).
- The session that commits is listed first, then the others by edit time.
- The files of a commit are those where Git's index differs from `HEAD`; of a
  merge, those that differ from both sides
  (src/wscontext/githooks/handlers.py:70-89).
- An edit leaves the list when its file has no change left in the working
  folder. Files held in a stash or `--autostash` stay
  (src/wscontext/githooks/handlers.py:155-207). `PostToolUse` drops an edit that
  was committed before the hook listed it
  (src/wscontext/capture/handlers.py:128-132).
- `acceptance/commit_links.py` applies the same rule to past commits and only
  reads.

### Sync state, notices and open sessions

- **Sync state.** `state/sync.json` holds the last fetch and the last push, each
  with time, `ok`, Git's first error line and the remote. `history.sync.fetch`
  and `history.sync.push` write it, so the fetch worker, the Git worker and
  `ctx sync` all do (src/wscontext/history/sync.py:57-71, 155, 181, 226, 234).
  `ctx doctor` and `ctx sync --status` read it (src/wscontext/cli/doctor.py:184-198).
  `state/last_fetch` stays the fetch throttle stamp. → ADR-061.
- **Notices.** `state/notices.json` holds pending notices to the operator, keyed
  by kind. `push-failed` is the one kind posted; pending `distill-spend` and
  `distill-failed` notices of 0.7.0 are dropped (src/wscontext/store/notices.py:13,
  39-47; src/wscontext/githooks/worker.py:125). The `SessionStart` and
  `UserPromptSubmit` handlers take them. The dispatcher returns them as
  `systemMessage` and as one line each in `additionalContext`, after the brief;
  the line tells the agent to repeat the notice, and for `push-failed` also to
  ask the operator to run `ctx sync` in a terminal outside Claude Code
  (src/wscontext/capture/dispatch.py:20-24, 108-122). A notice is shown once; a
  new failure posts it again. Any successful `sync.push` clears a pending
  `push-failed` (src/wscontext/history/sync.py:226-228). → ADR-061.
- **Open sessions on push.** Before it pushes, `sync.push` commits the current
  `raw/` copy and record of every session in `state/active.json`, each under
  that session's worker lock; a session whose lock is held is left out of that
  push (src/wscontext/history/sync.py:81-108). A finished session record
  (`ended_at` set) wins over an unfinished one at the same path, whatever their
  sizes; otherwise the larger blob wins. The rule holds in `union_merge` and in
  `materialize` (src/wscontext/history/branch.py:209-241,
  src/wscontext/history/sync.py:297-380). A newer copy that is smaller can lose
  (→ ADR-062, ADR-088).
- **`ctx sync`.** It pushes only, so a passphrase is asked for once. It fetches
  only when the push is rejected, then retries. `--dry-run` fetches into the
  tracking ref, lists what a sync would bring and send, and changes nothing
  else. When a push fails and stdin is not a terminal, the error names the
  terminal step (src/wscontext/cli/sync.py:21, 45, 133, 177).
- **Known limit.** The VS Code panel does not show `systemMessage`. The agent's
  repeated line is how the operator sees a notice there.

### Search, prompt brief and idle sessions

- **Index.** One SQLite file, `index/history.db`. One FTS5 table holds
  exchanges (prompt, reply, tool calls) and linked commit messages
  (src/wscontext/index/db.py:26-28). When a session's source changes, the whole
  session is re-indexed (src/wscontext/index/build.py:1-5). The capture worker
  re-indexes a session after each copy. The fetch worker refreshes the index
  after a fetch that changed history. `ctx find`, `ctx why` and `ctx dev eval`
  first index any records the index does not have yet (→ ADR-010, ADR-013).
  `ctx why` waits at most 2 seconds for another process that updates the index
  (src/wscontext/cli/why.py:29, 144-157). `ctx rebuild`
  deletes the index and builds it again. The schema is version 8; another
  version recreates the file (src/wscontext/index/db.py:8). A writer connection
  drops the `vectors` table and the `embedder` row that 0.11.0 and earlier left
  (src/wscontext/index/db.py:30-35, 101-102; → ADR-113).
- **Ranking.** Word search: bm25 ranks a match in the prompt highest, then in
  the commit message, then in the reply, then in tool calls
  (src/wscontext/index/search.py:13). Common English words are dropped from the
  query, unless no other word is left. A search first looks for rows that
  contain every word; words found in half the indexed rows or more are left out
  of this step. If that finds fewer rows than the limit, rows that match any
  word fill the rest. A matching commit is listed right after the best-ranked
  session it is linked to (→ ADR-037) (src/wscontext/index/search.py:62-102).
- **Sessions with no prompts.** `had_prompt` decides: `/clear` alone is no
  prompt (src/wscontext/cli/data.py:151-169,
  src/wscontext/adapters/claude_code.py:112-123). Such a session is left out of
  `ctx sessions`, `ctx find`, the prompt brief, the import offer and the counts.
  It is still stored and shared, and `ctx show` opens it. A running session is
  listed from its first prompt, and searchable from its first answer
  (→ ADR-081).
- **Prompt brief.** Inside the `UserPromptSubmit` hook, on a session's first
  prompt only, `capture/brief.py` searches the index with the prompt's
  distinctive words. It returns up to 3 past sessions within about 300 tokens
  (src/wscontext/capture/brief.py:15-39). It returns nothing unless a past
  exchange clears a strict relevance floor, or when the index is missing or busy
  (src/wscontext/index/search.py:165-192; → ADR-048). `[retrieval] prompt_brief
  = false` turns it off, and so does `enabled = false` in an old file
  (src/wscontext/config.py:124-128).
- **Session titles.** A session's title is its first prompt with Claude Code's
  wrapper blocks removed, cut to 80 characters
  (src/wscontext/index/build.py:31, 106-112). Claude Code's own `/clear` line is
  not a title, is not indexed, and `ctx why` does not show it as a prompt
  (src/wscontext/index/build.py:90, src/wscontext/cli/why.py:131).
- **Idle sessions.** The `sweep` worker finalizes active sessions that have
  been idle longer than 120 minutes. Then it prunes `raw/`. A sweep that starts
  while another one runs does nothing (`sweep`,
  src/wscontext/capture/worker.py:340-356; → ADR-034).
- **Eval.** `ctx dev eval` scores search on a fixed corpus in `eval/stage2/`:
  the sessions, the questions, and a Git bundle of the repository the scripted
  sessions worked in. `acceptance/record_corpus.py` recorded the corpus once.
  `[[prompt]]` entries in `questions.toml` score the prompt brief: the expected
  session must be among those it names, and a prompt with no related past work
  must get none. `[[paraphrase]]` entries are questions that share at most one
  distinctive word with their session. Their score measures what words alone miss
  and has no limit (src/wscontext/cli/eval.py:1-10).
- **Benchmark.** `acceptance/benchmark.py` runs the tasks of one subject folder
  headless, without wscontext and with it (→ ADR-047, ADR-084). The default
  subject is `eval/bench/`; `--subject DIR` picks another. It is not part of the
  offline suite.

### Reasons and `ctx why`

- **What `ctx why` shows.** For each commit: the reason, then the commit, the
  sessions and the prompts before the commit
  (src/wscontext/cli/why.py:178-203). The prompts are shown without wrapper
  blocks, cut at 200 characters. Automatic messages are left out
  (src/wscontext/cli/why.py:118-134).
- **Reason lines.** A quote with its date, and for an answer the question Claude
  asked. A commit with a session and no quote gets one line that says why there
  is none: no words match, the index is busy, or the index does not cover the
  commit (src/wscontext/cli/why.py:30-33, 160-175). `--json` has `reason` for
  each commit.
- **The user's words.** The adapter gives typed sentences and answered questions
  (`user_words`, src/wscontext/adapters/claude_code.py:632-671; → ADR-097).
  They are read from the main transcript copies, from the history ref when a
  copy is pruned (src/wscontext/index/build.py:367-380).
- **Which words count.** Those said after the session's previous commit and not
  after this one, by author date (src/wscontext/index/build.py:396-403,
  406-460; → ADR-098).
- **How a reason is chosen.** Replies that only say to go on, and answers that
  only approve a step, are dropped. A word shared with the commit's message or
  paths counts more when few earlier commits have it, and more again when it is
  in the subject line. The sum is corrected for the length of the quote. At most
  two quotes above a fixed bar are kept, about 60 words together. The values are
  fixed numbers in the code (src/wscontext/index/reasons.py:17-33, 119-136,
  158-231).
- **Where it is kept.** `history.db` has `reasons`, one row for each quote (sha,
  rank, session, date, question, text), and `reason_basis`, one row for each
  commit looked at, with or without quotes
  (src/wscontext/index/db.py:36-45; → ADR-099).
- **When it is made.** An index refresh chooses the reason of each commit that
  has none or whose basis changed: the rule version, its sessions' transcripts
  or their commits (src/wscontext/index/build.py:406-473). The capture worker,
  the fetch worker, `ctx find` and `ctx why` refresh the index, so sessions
  captured or imported before 0.10.0 get reasons too. A commit made in a running turn is
  looked at again after the turn ends.

### Commands and settings

- **Commands.** `ctx --help` shows two groups (src/wscontext/cli/main.py:15-34):
  everyday (`init`, `why`, `find`, `show`) and special cases (`sessions`,
  `stats`, `doctor`, `import`, `forget`, `sync`, `uninstall`, `rebuild`, `map`,
  `after`). `ctx dev eval`, `ctx dev stats` and `ctx dev ready` are developer tools
  (src/wscontext/cli/main.py:38-39; → ADR-080, ADR-117).
  `brief`, `decisions`, `distill`, `code`, `impact` and `meaning` exit 2 and name
  the version that removed them; `code` and `impact` also name `ctx map`, and
  `meaning` says that `ctx find` searches by words
  (src/wscontext/cli/main.py:40-49; → ADR-096, ADR-113).
- **`ctx stats`.** One screen: `Working`, `Captured`, `Used`, and a `Problem`
  line with a command for each thing that is wrong
  (src/wscontext/stats/screen.py). A lookup is `why`, `find`, `show`,
  `sessions`, `map` or `after`; `code` and `impact` calls in an old log still
  count (src/wscontext/stats/screen.py:18-20). A lookup whose log line names a session
  is Claude's, every other one the user's (→ ADR-087). `Used` also counts the
  first-prompt briefs and the commit notices.
- **Settings.** A file can change `redaction.extra_patterns`, `sync.remote`,
  `retention.raw_days`, `capture.tool_result_max_chars`,
  `retrieval.prompt_brief`, `graph.exclude` and `graph.commit_notice`
  (src/wscontext/config.py:8-10). `prompt_brief` and `commit_notice` are on by
  default; an old `[retrieval] enabled = false` turns both off
  (src/wscontext/config.py:124-128; → ADR-107). `ctx doctor` names every other
  setting in the file, with the version that stopped reading it: 0.12.0 for
  `graph.plan_hint`, 0.8.0 for the others (src/wscontext/cli/doctor.py:263-280;
  → ADR-078, ADR-112).
- **Unknown transcript entries.** `ctx doctor` and `ctx stats` warn about kinds
  the adapter does not know in recent stored copies (→ ADR-082).

### Code graph

- **Store.** `index/graph.db`, SQLite in WAL mode, with a schema version in
  `meta`. A version mismatch recreates the file. A read-only connection never
  waits on a writer (src/wscontext/graph/db.py:8, 75-100). It holds files,
  symbols, imports, calls, co-change counts and session links
  (src/wscontext/graph/db.py:13-42). Schema version 4 adds the local names of
  imports, the path before a called name (`calls.via`) and a test mark for each
  file. It is derived and rebuildable (→ ADR-005).
- **Files read.** The paths `git ls-files -co --exclude-standard` lists, minus
  deleted ones and minus `[graph] exclude`, whose extension belongs to a
  language (src/wscontext/graph/build.py:60-72). A file over 1 MB is recorded as
  skipped (src/wscontext/graph/scope.py:8).
- **Language parts.** Each language is one part behind the `LanguagePart`
  contract (src/wscontext/graph/languages/base.py:87). The registry names the
  parts: Python, TypeScript, JavaScript and Rust
  (src/wscontext/graph/languages/__init__.py:12-17). Core modules know only the
  contract (→ ADR-038). Which languages are on is a fixed value
  (src/wscontext/config.py:80-88). The recipe for a new language is
  [src/wscontext/graph/languages/README.md](../src/wscontext/graph/languages/README.md).
- **Definitions.** Functions, classes and methods; for TypeScript also
  interfaces, type aliases and enums, as kind `type`
  (src/wscontext/graph/languages/_ecmascript.py:20, 167). For Rust: functions,
  methods, `macro_rules!` macros, and structs, enums, unions, traits and type
  aliases as kind `type`. A method in an `impl` is `Type.name`. An item in an
  inline `mod x` is `x.name`, and the module is not a definition. Constants,
  statics, enum variants, fields and associated types are not definitions. A
  definition starts at its first attribute or doc comment
  (src/wscontext/graph/languages/rust.py:75-87, 239-299).
- **Tests.** `files.test` holds what the language part's `is_test(path)` says
  about each file (src/wscontext/graph/build.py:195-199). The map lists tests by
  this mark. A definition also carries a `test` mark for tests that sit inside a
  file; only Rust sets it (src/wscontext/graph/languages/rust.py:90-100, 257,
  289). It is stored, and no command reads it (→ ADR-050).
- **Imports.** Resolved to files in the repository only
  (src/wscontext/graph/languages/python.py:168,
  src/wscontext/graph/languages/_ecmascript.py:327). Rust resolves `mod`,
  `crate::`, `self::` and `super::` paths from the nearest `Cargo.toml`. A path
  that starts with any other name stays unresolved (→ ADR-052). An import keeps
  the local names it creates
  (src/wscontext/graph/languages/base.py:36-44).
- **Calls.** Stored as the callee's short name, the path before it (`via`) and
  the enclosing definition (src/wscontext/graph/languages/base.py:48-56). A call
  is a link to a file only when its first name means an import of that file
  (src/wscontext/graph/query.py:228-274; → ADR-092). Calls through `self` or a
  variable are no link to another file. Variables are not tracked: one that has
  the name of an import counts as that import. No call links are found for a
  Rust full path without `use`, or for `export … from`.
- **Co-change.** Pairs of files changed by the same non-merge commit, over the
  last 2000 commits (`graph.cochange_commits`, fixed). A commit that touches
  more than 30 files is skipped (src/wscontext/graph/history.py:26, 56). The
  graph also keeps the number of commits the counts come from
  (src/wscontext/graph/history.py:81-110).
- **Session links.** The changed lines of each linked commit, mapped onto the
  definitions in that commit's files (src/wscontext/graph/history.py:164;
  → ADR-040). When the set of loaded language parts or one part's version
  changes, every commit is linked again
  (src/wscontext/graph/history.py:170-179; → ADR-051).
- **Built without asking.** The graph worker starts after every commit, branch
  switch, merge and rebase, after `ctx init`, and at a session start when the
  graph is missing or has another format (→ ADR-094). `graph/start.py` holds the
  claim and the start (src/wscontext/graph/start.py:30-59).
- **Refresh.** `ctx map`, and `ctx why` on a name, refresh within a fixed time
  budget of 5 seconds before they answer (src/wscontext/cli/data.py:180-211;
  → ADR-041). While another process holds the graph lock, the command waits:
  for a first build up to the rest of that budget, and for a finished graph that
  is being refreshed at most 1 second. Then it answers from the graph as it is.
  The answer carries `graph-busy` or `graph-incomplete` when it may be missing
  results (src/wscontext/cli/data.py:214).
- **Graph worker.** `python -m wscontext.graph.worker refresh <root>` runs a
  full refresh in its own process (src/wscontext/graph/worker.py:22-56;
  → ADR-039). `index/graph.worker` is its claim: while it is there, no second
  worker starts. After a refresh the worker gives up the claim, looks at `HEAD`,
  and refreshes again when a commit came in. A claim older than 60 seconds is
  replaced (src/wscontext/graph/start.py:21).
- **Doctor.** `ctx doctor` says whether the graph is being built, is missing,
  has stale files or is behind `HEAD`, and shows a failed graph worker
  (src/wscontext/cli/doctor.py:164-172, 300-345).
- **Graph commands.** `ctx map`, `ctx why` on `#name`, `ctx rebuild --graph`,
  `ctx dev stats code` (reads only). A name defined twice in one file under one
  qualname is listed by `ctx why` with line-range links (→ ADR-053).
- **Hook path.** Hooks import only the graph modules that use the standard
  library: `start`, `db`, and after a commit `documents` (→ ADR-102).
- **Dependencies.** One package per grammar, plus `tree-sitter`
  (pyproject.toml:6-12; → ADR-042). They load only inside functions of
  `graph/parse.py` and the language modules.

### Change map

- **One ranking.** `graph/rank.py` takes a list of files and gives other files
  and tests, each with its reasons: the commits that changed both, and the
  imports of a listed file. It leaves out the listed files, documents and files
  that are gone. Files that changed together come before files that only import.
  The values are fixed numbers in the code (src/wscontext/graph/rank.py:16-30,
  67-102; → ADR-093). Documents are `.md`, `.mdx`, `.markdown`, `.rst`, `.adoc`
  and `.txt`.
- **`ctx map <file>...`** shows three sections: files, tests and past sessions,
  by default at most 10, 5 and 5 (src/wscontext/cli/map.py:18-26). It takes
  files, not folders or names. A path that does not exist is reported as new.
  `--full` lifts the limits, and `--limit N` applies to each section. The
  sessions are those whose commits changed a listed file, newest first
  (src/wscontext/cli/map.py:83-98).

### Documents after a change

- **One module.** `graph/documents.py` uses the standard library and Git only
  (→ ADR-102). It gives the removed names that documents still write (`gone`,
  src/wscontext/graph/documents.py:62-144) and the documents that name a changed
  file (`naming`, src/wscontext/graph/documents.py:309-326). A document names a
  file by the full path, or by an ending that only one file has
  (src/wscontext/graph/documents.py:274-306).
- **Gone names.** The rule is in ADR-101. Names come from the diff; with no
  removed name and no deleted file, nothing else runs. Documents are the `.md`,
  `.markdown` and `.mdx` files. Documents that record the past, plans too, are
  kept apart (src/wscontext/graph/documents.py:19-22, 55-59; → ADR-103,
  ADR-114).
- **`ctx after [<commit>|<range>]`.** A commit is compared with its first parent.
  A range starts at the last commit that both sides have. With no argument it
  takes the commits that the upstream branch does not have, with the changes and
  untracked files of the working folder; without an upstream it asks for a range
  (src/wscontext/history/trace.py:36-76).
  - It prints what was looked at (commits, files, linked sessions), then the
    documents that name something gone, then those that name a changed file. A
    document that the change updated is not in the second group.
  - Each group has at most 10 entries, and an entry without `--full` at most 4
    changed files. The token budget, `--limit`, `--full` and `--json` apply. One
    line counts the documents about the past that were left out
    (src/wscontext/cli/after.py:18-21, 68-136).
  - It changes no file of the repository. It is a read command: it can start the
    background fetch and the sweep.
- **`ctx after --from <commit>`.** Not in the help. It takes everything from the
  commit to the working folder, changes that are not committed too. It adds a
  line with a short content hash of each listed document
  (src/wscontext/cli/after.py:62-65, 89-92; → ADR-117). In the statistics it
  counts as `after`.
- **The notice.** `post-commit` prints it after a commit that has one parent, with
  `graph.commit_notice` on (→ ADR-104, ADR-107). It has at most 5 lines: at most 3
  names, each with its document and line, and the `ctx after` command for the
  commit (src/wscontext/githooks/handlers.py:244-296).
  - No notice for a merge, a first commit, a rebase or a cherry-pick, or without a
    reflog. An amend reports only what the amend itself removes. A revert and a
    commit after `git merge --squash` can give one.
  - All of it has 0.3 seconds. After that there is no notice and nothing is
    remembered, so `ctx after` still shows the names.
  - Each pair of document and name is reported once in a clone.
    `state/commit_notices.json` keeps the pairs, redacted, with the date and the
    commit (src/wscontext/capture/state.py:50-53). `ctx stats` counts the notices
    from it.
- **Renewal at a session start.** `renew_post_commit` removes the stderr redirect
  from a `post-commit` shim of 0.10.0 or older, and replaces an old stable
  launcher. The launcher lies in the plugin data folder. A failure leaves the old
  files in use (src/wscontext/githooks/install.py:137-152,
  src/wscontext/capture/handlers.py:66-69; → ADR-105, ADR-106).
- **Doctor.** `ctx doctor` warns about a `post-commit` file or pasted line that
  discards the notice, also in husky's own hook file
  (src/wscontext/cli/doctor.py:117-141).

### Build plans of claude-kit

claude-kit is a separate plugin that writes and runs build plans. From 0.5.0 it
has four fixed moments at which it asks every skill named `kit-extension`. It
names no extension. wscontext works without the kit, and then these parts are not
used (→ ADR-115).

| Moment | When the kit asks | What wscontext answers |
|---|---|---|
| `before-plan` | Before a plan is written | What the past says that the plan has to know |
| `plan-ready` | A plan is complete, before its approval | Conflicts with the past, things tried and rejected, files the plan may miss |
| `before-docs` | Before the documents of a stage are written | The documents to check |
| `after-docs` | After they are written | The documents that are left |

- **The extension.** `skills/kit-extension/` holds `SKILL.md`, `before-plan.md`,
  `plan-ready.md` and `answer.md`. The skill is not in the `/` menu
  (skills/kit-extension/SKILL.md:1-5).
- **Ready.** At every moment the skill first runs `ctx dev ready`. It prints
  `ready <version>` in a clone that is set up, and else `off`, also outside Git.
  It writes nothing and is not logged (src/wscontext/cli/ready.py,
  src/wscontext/cli/main.py:185-192). On `off` the answer is `nothing to say`,
  and wscontext is mentioned nowhere.
- **The search and the check.** For `before-plan` and `plan-ready` the skill
  starts one `general-purpose` agent with the instructions, the plan, the
  description and the version (skills/kit-extension/SKILL.md:30-49; → ADR-116).
  The agent uses `ctx find`, `show` and `why`, and for a finished plan also
  `ctx map`. It keeps at most 5 entries and changes no file.
- **The documents.** `before-docs` and `after-docs` run
  `ctx after --from <commit>` in the session.
- **The answer** is `nothing to say`, `failed: <reason>`, or parts for the kit:
  sections, changes, questions and documents
  (skills/kit-extension/answer.md). Only the kit writes into the plan.
- **In the plan.** The section "From the past" has the version of wscontext, one
  line for each check and the entries, each with its source, a quote and an
  outcome. `## Files not affected` holds the suggested files that no step
  changes. A check that fails is noted in the section, except when
  `ctx dev ready` itself fails.
- **Once for a plan.** The skill finds its own lines in the plan and answers
  `nothing to say`. A check that failed is tried again on the next run of a Draft
  (skills/kit-extension/plan-ready.md:8-14). Of two lines of one check, the last
  one counts.

### Report on build plans

`ctx dev stats plans` shows what the checks said in real projects and what became
of it (src/wscontext/stats/plans.py; → ADR-118).

- It reads the stored sessions that started `write-build-plan` or
  `run-build-plan`, and their plans. It changes nothing in the repositories and
  uses no model.
- A plan is known by the **Build plans** value in the root `CLAUDE.md`. Its text
  comes from the file, else from Git, else from the sessions
  (src/wscontext/stats/plans.py:306-316, 385-406).
- For each plan it gives the moments, the entries with their outcomes, the
  suggested files, the documents, and the time and tokens of each agent. Sums
  come first. What cannot be told is `unknown`, not 0.
- `--repo <path>`, given once or more, takes the place of the current repository.
  `--since` and `--version` limit the plans
  (src/wscontext/cli/dev_stats.py:21-24, 37-44).
- It reads the skill starts and the subagent IDs through the transcript adapter
  (`skill_uses`, src/wscontext/adapters/claude_code.py:578).
- It also reads plans of the checks of claude-kit 0.4.x. For a kit older than
  that it can tell nothing.

### Redaction

Every write to the store or a log passes through the redactor
(src/wscontext/redact/redactor.py:41-64). A hit becomes `[REDACTED:<rule>]`.
Rules apply in this order:

- **Built-in.** `private-key`, `aws-key`, `gcp-api-key`, `github-token`,
  `gitlab-token`, `slack-token`, `jwt`, `credential-uri`, `bearer-token`,
  `env-secret`, `high-entropy-assignment` (src/wscontext/redact/rules.py:45-68).
  `credential-uri` replaces the whole `user:password@` of a URL, so the marker
  sits between `://` and the host (src/wscontext/redact/rules.py:57-60).
- **Configured.** Each `[redaction] extra_patterns` regex becomes `custom-N`.
  An invalid pattern is logged and skipped
  (src/wscontext/redact/redactor.py:30-38).
- **`account-id`.** A UUID-shaped token whose SHA-256 digest is a known account
  digest. The digests are in `state/account_ids.json` (→ ADR-046).

## Data model

Every record carries a schema version and the Git author who produced it.

- **Session** — ID, agent name, branch, HEAD at start and end, start and end
  time, worktree, files touched, subagent IDs, and per-session counts: turns,
  tool calls by tool, `ctx` calls by command, turn tokens where available.
  Schema 2 adds: how the session ended (`session-end` or `idle`), how many
  prompt-brief tokens it was given and which sessions that brief named (never
  the prompt text), and transcript sizes in bytes (source, stored, and stored
  per kind of entry). Readers still accept schema 1. `imported_at`, set only by
  `ctx import` (→ ADR-056), and `prompts`, set when a session is finished
  (→ ADR-081), are fields with no schema bump. `retrieval` and `brief_tokens`
  of 0.7.0 are only read. So is `plan_hints` of 0.9.0 to 0.11.0, kept when the
  record is written; nothing counts or shows it
  (src/wscontext/store/records.py:33-66; → ADR-112).
- **Event** — one prompt, assistant message or tool call in a session, with role
  and timestamp. Lives in the raw transcript; the index stores exchanges
  (prompt plus response).
- **Checkpoint** — commit SHA, the session IDs behind it, diff stats, and the
  SHA it was rewritten from, if any.
- **Hook run** (host log) — event, duration, outcome.
- **`ctx` call** (host log) — timestamp, source (`cli` or `hook`), cwd, redacted
  argv, exit code, latency, output bytes, result count, flags, and the session
  whose shell ran it, when one did. Stats pair the `cli` and `hook` lines of one
  call by session, argv and time (src/wscontext/stats/queries.py:26-74;
  → ADR-019, ADR-087).

## Components

| Component | What it is | Where | Stage |
|---|---|---|---|
| `ctx` CLI | Single entrypoint for agent and admin commands (→ ADR-011); developer tools under `ctx dev` (→ ADR-080); internal `hook`, `worker`, `git-hook` (→ ADR-027) | `src/wscontext/cli/` | 1+ |
| Config | Loads the seven settings of `.wscontext/config.toml` into dataclasses (→ ADR-016, ADR-078, ADR-107, ADR-112) | `src/wscontext/config.py` | 1 |
| Store | Resolves the store under the Git common dir; reads and writes records | `src/wscontext/store/` | 1 |
| Hook handlers | One handler per Claude Code event; exit 0, bounded time (→ ADR-009); act only where the clone is set up (→ ADR-069) | `src/wscontext/capture/` | 1 |
| Uninstall | `ctx uninstall` and, with `--data`, the deletion of captured data (→ ADR-072, ADR-073) | `src/wscontext/cli/uninstall.py` | 5 |
| Transcript adapter | Versioned parser of Claude Code transcripts (→ ADR-002); `claude_home.py` lists the transcripts in Claude Code's folder and names the calling session (→ ADR-054, ADR-076) | `src/wscontext/adapters/` | 1 |
| Importer | `ctx import` and the question in `ctx init`: finds past sessions and the commits they made; writes each accepted session whole through the live-capture path; links a commit only through its own `git commit` result (→ ADR-055, ADR-056, ADR-057, ADR-058, ADR-060, ADR-083) | `src/wscontext/capture/importer.py`, `src/wscontext/cli/import_.py` | Import |
| Redactor | Pattern rules applied before every write, including the operator's account IDs by digest (→ ADR-006, ADR-046) | `src/wscontext/redact/` | 1 |
| History ref | Plumbing writer, union merge, fetch and push of `refs/wscontext/history` (→ ADR-007, ADR-008, ADR-031) | `src/wscontext/history/` | 1 |
| Git hooks | Shims plus handlers for commit links, checkpoint, rewrite, push; chaining installer | `src/wscontext/githooks/` | 1 |
| Stats | The one screen of `ctx stats`, and the developer views `data`, `turns`, `queries`, `hooks`, `code` and `session` (→ ADR-018, ADR-019, ADR-080) | `src/wscontext/stats/` | 1+ |
| History index | SQLite FTS5, with reasons; updated incrementally, and each query first indexes anything missing (→ ADR-013) | `src/wscontext/index/` | 2 (FTS5), 8 (reasons) |
| Reasons | The user's words behind each commit, shown by `ctx why` (→ ADR-098, ADR-099) | `src/wscontext/index/reasons.py`, `src/wscontext/index/build.py`, `src/wscontext/cli/why.py` | 8 |
| Reason check | Picks past changes to older code and collects what a reviewer needs to judge each reason ([developing.md](developing.md)) | `acceptance/reason_check.py` | 8 |
| Prompt brief | Related past sessions on a session's first prompt (→ ADR-048) | `src/wscontext/capture/brief.py` | 2 |
| Eval | `ctx dev eval`, which scores search on the recorded corpus, and the script that records the corpus | `src/wscontext/cli/eval.py`, `eval/`, `acceptance/record_corpus.py` | 2 |
| Code graph | tree-sitter definitions, imports, calls, co-change and session links, incremental by content hash (→ ADR-014, ADR-092); language parts under `graph/languages/` (→ ADR-038); graph worker (→ ADR-039, ADR-094) | `src/wscontext/graph/` | 3 |
| Change map | One ranking and `ctx map` (→ ADR-093, ADR-096) | `src/wscontext/graph/rank.py`, `src/wscontext/cli/map.py` | 7 |
| Map replay | Replays finished plans against their commits and checks the limits of the ranking ([developing.md](developing.md#change-map)) | `acceptance/map_replay.py`, `eval/map/` | 7 |
| Documents after a change | Removed names and documents that name a changed file, `ctx after`, the commit notice (→ ADR-101 to ADR-107) | `src/wscontext/graph/documents.py`, `src/wscontext/cli/after.py`, `src/wscontext/githooks/` | 9 |
| Kit extension | The hidden skill that claude-kit asks at its moments, and `ctx dev ready` (→ ADR-115, ADR-116, ADR-117) | `skills/kit-extension/`, `src/wscontext/cli/ready.py` | 14 |
| Report on build plans | `ctx dev stats plans` (→ ADR-118) | `src/wscontext/stats/plans.py`, `src/wscontext/stats/render.py`, `src/wscontext/cli/dev_stats.py` | 14 |
| Removed-name replay | Runs the removed-name search on past commits and checks its limit ([developing.md](developing.md#removed-names)) | `acceptance/document_replay.py` | 9 |
| Benchmark | The task set and its runner, without and with wscontext (→ ADR-047, ADR-084) | `eval/bench/`, `acceptance/benchmark.py` | 3 |
| Proof | The same tasks with documents only, with wscontext and with claude-kit too (→ ADR-110); its data is local | `acceptance/proof.py`, `eval/proof/` (ignored by Git) | 11 |
| Speed, system and release checks | Timing of hooks, commits and commands in a large repository; the Linux run in Docker; the stage 5 to stage 9, stage 13 and stage 14 scenarios; the replay of commit links ([developing.md](developing.md)) | `acceptance/speed.py`, `acceptance/linux/`, `acceptance/stage5.py`, `acceptance/stage6.py`, `acceptance/stage7.py`, `acceptance/stage8.py`, `acceptance/stage9.py`, `acceptance/stage13.py`, `acceptance/stage14.py`, `acceptance/commit_links.py` | 5, 6, 7, 8, 9, 13, 14 |
| Plugin package | Marketplace and plugin manifests, `hooks/hooks.json`, `bin/ctx`, `bin/ctx.cmd`, stable launcher, skills (→ ADR-017, ADR-070) | repo root: `.claude-plugin/`, `hooks/`, `bin/`, `skills/` | 1 |

## Stages

Stages 1 to 5 and the import stage are built and passed their acceptance gates
(stage 5 without two checks); they are in [roadmap-0.7.0.md](hist/roadmap-0.7.0.md). Stages 6
to 11 are built; their gate results are in [roadmap-0.11.0.md](hist/roadmap-0.11.0.md). Stage 11 measured the
product and changed no product code (→ ADR-109). In stage 8
the history hint failed the check before the build and was not built
(→ ADR-100). In stage 9 the list of decisions failed its check and was not built
(→ ADR-108). Stage 12 was a test of planning with the past and changed no product
code (→ ADR-111). Stage 13 removed the plan hint and search by meaning, and left
plans out of the commit notice (→ ADR-112, ADR-113, ADR-114); it is in
[roadmap.md](roadmap.md#stage-13--clean-up). Stage 14 added the extension of
claude-kit and the report on build plans (→ ADR-115 to ADR-118); it is in
[roadmap.md](roadmap.md#stage-14--planning-with-the-past).

| Stage | Delivers | Requirements | Status |
|---|---|---|---|
| 1 — Capture and trace | Plugin, capture, redaction, commit linking, history sync, `ctx why/sessions/show/forget`, `ctx stats` | [wscontext-phase-1.md](hist/wscontext-phase-1.md) | built |
| 2 — History search | FTS5 index, `ctx find`, session brief, skill and CLAUDE.md block, adoption stats, idle-session finalization, stored-volume reduction, retention pruning, moving shared history out of the branches | [wscontext-phase-2.md](hist/wscontext-phase-2.md) | built |
| 3 — Code graph | Graph with switchable language parts, `ctx code`, `ctx impact`, `ctx why` on a name, refresh at query time and from Git hooks, code stats, tool names out of search, the on/off benchmark | [wscontext-phase-3.md](hist/wscontext-phase-3.md) | built |
| Import — past work | Preview and import of past sessions, the commits they made, and decision and design documents, in a repository already in progress | [import-phase-1.md](hist/import-phase-1.md) | built |
| 4 — Distillation and semantic search | Decision records with supersession, local embeddings, hybrid ranking, Alpha sync fixes | [wscontext-phase-4.md](hist/wscontext-phase-4.md) | built |
| 5 — Finalize | Version 0.7.0, capture only where set up, one launcher, README, complete uninstall, Windows and Linux verification, speed check, past-work benchmark | [wscontext-phase-5.md](hist/wscontext-phase-5.md) | built |
| 6 — Slim down | Version 0.8.0: links to the sessions that took part, fewer parts, commands and settings, search by meaning apart, one-screen statistics, the import question in `ctx init` | [wscontext-phase-6.md](hist/wscontext-phase-6.md) | built |
| 7 — Change map | Version 0.9.0: more accurate links between files, `ctx map` in place of `ctx code` and `ctx impact`, the graph built without asking, the plan hint | [wscontext-phase-7.md](hist/wscontext-phase-7.md) | built |
| 8 — History without asking | Version 0.10.0: `ctx why` starts with the reason behind a commit. No history hint | [wscontext-phase-8.md](hist/wscontext-phase-8.md) | built |
| 9 — After the change | Version 0.11.0: `ctx after` and the commit notice name the documents to check. No list of decisions | [wscontext-phase-9.md](hist/wscontext-phase-9.md) | built |
| 10 — claude-kit integration | claude-kit 0.4.0: its build-plan run asks `ctx map` about the plan and `ctx after` about the documents, when wscontext is set up. No change in wscontext | [wscontext-phase-10.md](hist/wscontext-phase-10.md) | built |
| 11 — Proof | The comparison of three setups on tasks from another repository, and its result. No change in the product | [wscontext-phase-11.md](hist/wscontext-phase-11.md) | built |
| 13 — Clean-up | Version 0.12.0: no plan hint, no search by meaning, no plans in the commit notice and `ctx after` | [wscontext-phase-13.md](hist/wscontext-phase-13.md) | built |
| 14 — Planning with the past | Version 0.13.0, with claude-kit 0.5.0: a search before a build plan is written, a check of the finished plan, the two checks of stage 10, the report on build plans | [wscontext-phase-14.md](hist/wscontext-phase-14.md) | built |

## Known issues / accepted debt

- A secret scanner that walks every ref (`git log --all`, the default of
  gitleaks-style tools) also reads `refs/wscontext/history`. Redacted
  transcripts can still match a scanner's generic rules, for example a test
  fixture quoted in a session.
- The transcript format is internal to Claude Code and changes between versions;
  derived fields disappear until the adapter catches up (→ ADR-002).
- A variable with the name of an import counts as that import, so a reason
  "calls" can be wrong. The listed file does import the target (→ ADR-092).
- Imports resolve within the repository only. Package imports and `tsconfig`
  path aliases are not resolved
  (src/wscontext/graph/languages/_ecmascript.py:327). In Rust, a path that
  starts with another crate, the standard library or a bare child-module name
  is not resolved (→ ADR-052).
- A file rename or move starts a new history for its definitions and its
  co-change pairs. Co-change reads `git log --no-renames`
  (src/wscontext/graph/history.py:48-49).
- A session with no linked commit is linked to files only, not to definitions.
  `ctx map` does not list it (src/wscontext/cli/map.py:83-98).
- A commit link can be missing or wrong in the cases ADR-075 lists. A file that
  is stashed, changed by a normal commit, then unstashed and committed by a
  person, loses its link (read from the code, not tested).
- The Git hooks have a time budget of 2 seconds. On a very busy computer a
  commit can go through without its link.
- Whether a command typed with `!` gets `CLAUDE_CODE_SESSION_ID` is not proven.
- Events that happen while the shell is in a folder outside the repository are
  not captured.
- A newer, smaller copy of a shared session can lose a history merge
  (→ ADR-088).
- `ctx why` falls back to a regex match for the first definition of a name in
  a file the graph does not parse, or when the graph fails
  (src/wscontext/cli/why.py:57-79, 303-304).
- Removing a session after it was pushed requires rewriting and force-pushing
  the history branch (→ ADR-007).
- Host squash-merges may drop `AI-Session` trailers; checkpoints then exist only
  for the pre-merge SHAs.
- Redaction hits found when materializing shared history are logged as a
  warning, not persisted, so `ctx dev stats data` does not count them
  (src/wscontext/history/sync.py:297-380).
- `ctx forget` does not edit host logs; their lines were redacted at write
  (src/wscontext/cli/forget.py).
- Page boundaries of `ctx show` are computed per call from the growing raw copy,
  so they shift while the session is active (src/wscontext/cli/show.py:80).
- `git am` and `git reset` start no graph worker.
- A commit made while a graph command holds the graph lock can leave the graph
  behind until the next worker start or graph command.
- Linked worktrees share one graph.
- Documents are never suggested, so neither is `requirements.txt`
  (src/wscontext/graph/rank.py:29).
- No real Claude Code session has run on Linux. The offline suite and the
  unpaid acceptance scripts pass there.
- Windows on ARM and Intel Macs have not been tried. Versions 0.8.0 to 0.13.0
  are not tested on Windows (→ ADR-085). On Windows it is not
  known whether a discarded stderr is detected
  (src/wscontext/githooks/handlers.py:234-241).
- A fetch or push worker holds no lock, so `ctx uninstall --data` cannot detect
  it. It can write files again; a second run removes them.
- `ctx why` fails when Git's `i18n.logOutputEncoding` is not UTF-8.
- A reason belongs to a commit, so it can be about another file of that commit.
  An answer that the user reversed later can still be quoted (→ ADR-098).
- Some pasted program output and some questions of the user pass as a reason.
  Some decisions that Claude asked as "Should I ...?" are dropped as approvals
  (src/wscontext/index/reasons.py:87-97).
- Search, the prompt brief and `ctx map` still use automatic messages: they are
  indexed, and one can be a session's title.
- If `CLAUDE.md` had no final line end, `ctx init` and then `ctx uninstall`
  leave one.
- `.claude-plugin/plugin.json` has no author field; plugin validation warns.
- Hooks keep firing in sessions that were already running when the plugin is
  uninstalled.
- Stored size is kept in check, but it has no upper limit. New captures drop
  Claude Code's bookkeeping lines and duplicated fields (→ ADR-032). Sessions
  captured in stage 1 keep their full copies. Tool results are kept whole
  unless a repository sets `capture.tool_result_max_chars`. Size warnings only
  warn; they enforce nothing (src/wscontext/config.py:73-77). Pruning removes
  only local `raw/` files. The shared ref only grows, and removing anything
  from it requires a history rewrite (→ ADR-007).
- The shared ref is not a branch on the Git host, so the host's branch
  protection does not apply to it.
- Teammates still on stage 1 who push to a remote recreate
  `refs/heads/wscontext/history` there. The next fetch merges it, and the next
  push deletes it again (→ ADR-031).
- An abandoned session is finalized only when wscontext next runs in the
  repository after the staleness window of 120 minutes has passed: at a
  session event, a commit or a read command. Nothing runs on a timer
  (→ ADR-034).
- If a prompt or tool call arrives while its session's final step runs, its
  counts stay in the turn state for the session's next final step
  (`_drop_counted`, src/wscontext/capture/worker.py). A session that does not
  go on has none, so its record then misses them.
- If the history commit of a final step fails after the session record is
  written, a later final step counts that part twice.
- After a plugin update the first session start can still run the old code
  while the new environment is built. The `post-commit` file is then renewed at
  the next one, and until then a commit gives no notice.
- In a repository with its own hooks folder there is no notice until the user
  replaces the `post-commit` line by hand. `ctx doctor` gives the line.
- The removed-name search misses a name that is an ordinary word, unless the
  removed line defines it, and a deleted file in the root folder with a hyphen
  and no extension. It does not find a document that describes behaviour without
  a name (→ ADR-101).
- For a commit or a range, `ctx after` finds the documents that name a changed
  file in the working folder, not at the end of the range
  (src/wscontext/graph/documents.py:309-326).
- Account-ID masking finds the account file at `~/.claude.json` only, and
  matches hyphenated UUIDs only (src/wscontext/redact/account.py:20-21,
  src/wscontext/redact/rules.py:18-20; → ADR-046).
- The index keeps the text each tool call was given, not the tool's name
  (→ ADR-045).
- `ctx find` matches words only. It finds no session that shares no word with the
  question (→ ADR-113).
- A plan is known only by `plan` or `plans` in its path. One with another name,
  such as `next-steps.md` or `buildPlan.md`, is checked like any document. A plan
  that is not built yet and names something that is gone gets no warning
  (→ ADR-114).
- A session that was open during an update still uses the old launcher. While it
  is open it can build the old environment again, with search by meaning when the
  `meaning` marker is there. This ends when the session is closed.
- The index file does not shrink when the vectors of 0.11.0 are dropped. SQLite
  uses the space again.
- A build that is killed leaves its lock folder, and a command then waits up to
  15 minutes (bin/ctx:13, 28).
- The VS Code panel does not show a notice's `systemMessage`; the agent repeats
  the notice instead.
- The checks of a build plan need claude-kit 0.5.0 and wscontext 0.13.0. With
  claude-kit 0.5.0 and an older wscontext, a plan gets no check from wscontext
  and no message about it.
- No paid run had a real question dialog. An answer in the user's own words, a
  refused entry and more than three questions are not tried with Claude.
- `write-build-plan` with an existing plan, or without a description, is not run
  with Claude.
- Claude can forget a moment. Only the report shows it, as `not used`.
- The agent of a check can write files. Its instructions forbid it, and no
  Claude Code setting enforces that for a general agent.
- The documents that the report counts as corrected can include one that was
  changed for another reason.
- How much the checks help in real work is not measured.
- Background fetches and pushes cannot ask for a credential. Without a
  credential that works with no prompt, they fail, and `ctx doctor` warns.
- Import links a commit only through the summary line of its own `git commit`
  result. `git commit -q` prints none, and Claude Code may cut the output
  before it, so those commits stay unlinked (→ ADR-057).
- A link made by one import run never moves to a session imported in a later
  run, even when the later session's result came first (→ ADR-057).
- A commit with an `AI-Session` trailer is never linked by import, even when
  this machine has no checkpoint for it. It stays unlinked here until the
  history that holds its checkpoint is fetched
  (src/wscontext/capture/importer.py:224-251).
- A forgotten session whose transcript is still in Claude Code's folder is
  offered again by the next `ctx import`. Forget says so in its output and
  does not decline it (src/wscontext/cli/forget.py:88-90; → ADR-060). An
  imported session without a prompt gets the same note and is not offered.
- Whether Claude Code sends a prompt event for `/clear` is not proven. If it
  does, a running session with only `/clear` is listed.
- A notice that a Git hook prints while the environment is being rebuilt is
  lost.
- The cleanup period shown by `ctx import` ignores managed settings
  (src/wscontext/adapters/claude_home.py:30-45).
- The suite fails on any warning (pyproject.toml, `filterwarnings`). A SQLite
  connection that is freed only when an xdist worker shuts down is not reported; run with
  `-n 0` to catch it.
