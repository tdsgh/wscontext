<!-- kit:core/docs/adr v1 -->
# Architecture decisions

What was decided, and what follows from it. What the system *is* today lives in
[architecture.md](architecture.md).

Entries are **append-only**. A reversed decision gets a new entry and the old
one is marked `Superseded by ADR-NNN` — never rewritten. Each entry states the
decision and its implications. `Guardrail` appears only where the bare
statement would read as an oversight someone might helpfully "fix". Extended
reasoning belongs in its own file, linked from the entry.

---

### ADR-001 — Capture runs on Claude Code hooks, never on agent instructions

**Decision.** Sessions are captured by Claude Code hooks that copy what Claude
Code already records. No skill or CLAUDE.md text asks the agent to record
anything.

**Implications.**
- Capture works whether or not the agent cooperates, and survives context
  compaction.
- Instructions to the agent exist only on the retrieval side (→ ADR-012).

**Reasoning.** [design-rationale.md § Why capture runs on hooks](design-rationale.md#why-capture-runs-on-hooks)

### ADR-002 — Transcripts are read only through a versioned adapter; Claude Code is the only agent

**Decision.** The Claude Code transcript is treated as an unstable, internal
format and parsed by one adapter that checks the format version. Claude Code is
the only agent with an adapter.

**Implications.**
- An unrecognized version degrades to raw-copy-only: the transcript is still
  stored, but fields derived from it (turn tokens, exchanges) are absent.
- Fields the adapter does not know are kept in raw data and ignored by indexes.
- Another agent means another adapter behind the same seam; nothing else
  changes.
- Each store covers one repository; cross-repository search is out of scope.

**Reasoning.** [design-rationale.md § Why build it rather than reuse](design-rationale.md#why-build-it-rather-than-reuse)

### ADR-003 — A commit links to its sessions through an `AI-Session` trailer plus a checkpoint record

**Decision.** `prepare-commit-msg` adds an `AI-Session: <id>` trailer per active
session; `post-commit` writes a checkpoint record keyed by the commit SHA.
`post-rewrite` writes checkpoints for the rewritten SHAs.

**Implications.**
- `git log` alone shows which session produced a commit, on any Git host.
- A commit made with no active session gets no trailer and no checkpoint.
- Amend, rebase and cherry-pick keep the trailer; the old checkpoint stays and
  a new one is added for the new SHA.

Superseded by ADR-025 for the hooks that add the trailer; the rest stands.

Superseded in part by ADR-075: which sessions get a trailer. A commit links
only to the sessions that took part in it.

### ADR-004 — The runtime store lives under the Git common dir; only config and decisions live in the working tree

**Decision.** Raw data, records, indexes, state and logs live in
`<git-common-dir>/wscontext/`. Committed configuration and decision records
live in `.wscontext/` in the working tree.

**Implications.**
- All worktrees of a repository share one store.
- Nothing in the runtime store appears in `git status`, needs a gitignore entry,
  or is touched by checkout, stash or `git clean`.
- Deleting the clone deletes the local store; only sync (→ ADR-007) preserves it
  elsewhere.

**Reasoning.** [design-rationale.md § Why the store sits under the git common dir](design-rationale.md#why-the-store-sits-under-the-git-common-dir)

### ADR-005 — Raw transcripts and records are the source of truth; indexes are derived

**Decision.** Redacted raw transcripts and normalized records are the only
authoritative data. Every index and the code graph are rebuilt from them and
from the repository.

**Implications.**
- `ctx rebuild` regenerates every index; deleting an index is always safe.
- Indexes are never synced; each host builds its own.
- Index schemas can change without migrations: bump the version and rebuild.
- Record schemas carry a version field and are read by every later version.

### ADR-006 — Redaction happens on write; nothing unredacted is persisted

**Decision.** Transcripts, prompts, `ctx` query text and log lines pass through
the redactor before anything is written to the store.

**Implications.**
- Redaction rules live in `.wscontext/config.toml` and add to built-in rules.
- A redaction miss is fixed by `ctx forget` plus a rule change, not by editing
  stored files.
- Claude Code's own transcripts under the user's home are outside the harness's
  control.

**Guardrail.** There is no "raw mode" setting that skips redaction.

### ADR-007 — History is shared through an orphan branch written with Git plumbing

**Decision.** Raw transcripts and records are committed to the orphan branch
`wscontext/history` with `hash-object`, `mktree` and `commit-tree`, never
through the working tree.

**Implications.**
- Files on the branch are append-only and named by session ID or commit SHA, so
  merging two hosts' histories is a union and cannot conflict.
- Local ref updates are compare-and-swap, so concurrent sessions cannot lose
  each other's commits.
- Removing a session after it was pushed means rewriting the branch and
  force-pushing it.

**Reasoning.** [design-rationale.md § Why history lives on an orphan branch](design-rationale.md#why-history-lives-on-an-orphan-branch)

Superseded by ADR-031 for the branch name and location. The rest of this
entry still holds.

### ADR-008 — Sync is opt-in and pushes only alongside `git push` or on `ctx sync`

**Decision.** History stays local until a sync remote is set in
`.wscontext/config.toml`. Once set, the `pre-push` hook pushes the history ref
with the user's own pushes, and `ctx sync` pushes on demand. Session start and
`ctx` calls fetch, throttled.

**Implications.**
- A rejected history push fetches, union-merges and retries once, and never
  fails the user's code push.
- The sync remote can differ from `origin`, for public repositories.
- The setting is committed, so teammates inherit it.

**Guardrail.** Claude Code hooks never push.

**Reasoning.** [design-rationale.md § Why sync is opt-in](design-rationale.md#why-sync-is-opt-in)

Superseded by ADR-031 for the ref that is fetched and pushed. The rest of
this entry still holds.

### ADR-009 — Hooks never block the agent or a commit

**Decision.** Every hook exits 0 within a bounded time, logs its own failures,
and defers heavy work.

**Implications.**
- Every failure degrades to missing context, never to an error the agent or
  the user sees.
- Hook failures and latency are recorded and reported by `ctx stats hooks`
  (→ ADR-019).
- Tool-call capture runs as an async hook so it adds no latency to tool calls.

Superseded in part by ADR-080: hook failures are reported by `ctx doctor` and
`ctx dev stats hooks`.

### ADR-010 — No daemon

**Decision.** Nothing stays running. Hooks append data and may spawn a short
detached worker; every `ctx` query first indexes any gap between the newest
records and the index watermark.

**Implications.**
- A missed hook or a record synced from another host is picked up at the next
  query.
- Work keys are content hashes, so re-indexing is idempotent.

### ADR-011 — One CLI, `ctx`, with budgeted, structured, data-framed output

**Decision.** A single `ctx` entrypoint serves agent commands (`why`, `find`,
`code`, `impact`, `show`, `sessions`) and admin commands (`init`, `stats`,
`sync`, `doctor`, `rebuild`, `forget`, `uninstall`, `hook`). Agent-facing
output has a token budget, carries type, ID, date and links per result, flags
superseded or stale results, and is framed as retrieved data.

**Implications.**
- `--json` is available on every read command.
- Text found in old transcripts is never presented as an instruction.
- There is no separate `harness` executable.

**Reasoning.** [design-rationale.md § Why results carry freshness and supersession](design-rationale.md#why-results-carry-freshness-and-supersession)

Extended in stage 2 with the `brief` and `eval` commands. The rest of this
entry still holds.

Superseded in part by ADR-079 and ADR-080: `brief` is removed, and `eval` is
`ctx dev eval`.

### ADR-012 — Retrieval is push plus pull, and adoption is measured

**Decision.** A `SessionStart` hook injects a short brief of relevant prior
work; a skill and a short CLAUDE.md block tell the agent when to call `ctx`.
Adoption is measured from captured data.

**Implications.**
- The CLAUDE.md block states triggers only; the command reference lives in the
  skill.
- Low adoption is answered by tighter triggers or a richer brief, not longer
  instructions.

**Reasoning.** [design-rationale.md § Why push and pull and why adoption is measured](design-rationale.md#why-push-and-pull-and-why-adoption-is-measured)

Superseded in part by ADR-079 (no `SessionStart` brief) and ADR-089 (the
CLAUDE.md block and the skill give no order to run `ctx`).

### ADR-013 — Indexes are SQLite in WAL mode; full-text first, vectors optional

**Decision.** The history index uses SQLite FTS5. Semantic search adds local
embeddings stored with sqlite-vec, merged by reciprocal rank fusion, and is
optional.

**Implications.**
- Concurrent sessions can write while the agent queries.
- Embeddings run locally; no text leaves the machine for indexing.
- Search works with FTS5 alone when no embedding model is installed.

Superseded in part by ADR-067: sqlite-vec is not used; vectors are BLOBs in `history.db`, ranked with numpy.

Superseded in part by ADR-113: there are no vectors and no semantic search.

### ADR-014 — The code graph is tree-sitter based, name-matched, and incremental

**Decision.** The graph stores files and symbols as nodes and `defines`,
`imports`, `calls`, `co_changes` and `touched_by` as edges, parsed with
tree-sitter and re-parsed per file when its content hash changes.

**Implications.**
- `calls` edges are matched by name and are ambiguous with overloads and
  duplicate names.
- Precise references (SCIP or LSP indexers) are added only for languages where
  the ambiguity hurts.
- Query time reflects uncommitted edits by comparing against the working tree.

**Reasoning.** [design-rationale.md § Why the code graph comes third](design-rationale.md#why-the-code-graph-comes-third)

Changed by ADR-092: a `calls` edge ties a call to a file only through an import
of that file, not by name alone.

### ADR-015 — Distillation is asynchronous and marked machine-written until reviewed

**Decision.** Decision records are extracted from finished sessions by an LLM
off the critical path, and stay marked machine-written until a person reviews
them.

**Implications.**
- Decision records carry status (active or superseded) and an optional link to
  the record they replace.
- Reviewed decision records can be committed to `.wscontext/decisions/` through
  normal pull requests.

**Reasoning.** [design-rationale.md § Why distill decisions instead of searching raw history](design-rationale.md#why-distill-decisions-instead-of-searching-raw-history)

Superseded by ADR-079: decision records are removed.

### ADR-016 — Python 3.13, with a stdlib-only hook path

**Decision.** wscontext is written in Python 3.13. Code reachable from a hook
entrypoint imports only the standard library.

**Implications.**
- Configuration models on the hook path are dataclasses read with `tomllib`.
- Third-party packages (tree-sitter, sqlite-vec, embedding runtimes) are
  imported only by commands and background workers.

**Reasoning.** [design-rationale.md § Why Python with a stdlib-only hook path](design-rationale.md#why-python-with-a-stdlib-only-hook-path)

### ADR-017 — Distributed as a Claude Code plugin; repository wiring is an explicit `ctx init`

**Decision.** This repository is a plugin marketplace holding one plugin,
`wscontext`, which ships the Claude Code hooks, the `ctx` launcher in `bin/`,
and the skills. `ctx init` installs the Git hooks and the CLAUDE.md block in a
repository.

**Implications.**
- The launcher keeps a uv-managed environment in the plugin data directory and
  re-syncs it when the lockfile changes; `uv` is a prerequisite.
- Hooks call the launcher by absolute path under the plugin root.
- The launcher passes plugin paths to Python as arguments; application code
  reads no environment variables.
- Teammates get the plugin through committed `extraKnownMarketplaces` and
  `enabledPlugins` settings; where it is not enabled, no Claude Code hook fires.
- Installed Git hooks chain to existing ones and exit 0 when the launcher is
  missing.

**Guardrail.** The plugin's environment is a runtime artifact outside the repo,
not a second development venv.

**Reasoning.** [design-rationale.md § Why a plugin](design-rationale.md#why-a-plugin)

Superseded by ADR-023 for the launcher re-sync and Git-hook launcher implications; the rest stands.

### ADR-018 — Monitoring is a CLI report

**Decision.** Statistics are shown by `ctx stats` and its views (`data`,
`code`, `turns`, `queries`, `hooks`, `session <id>`), as terminal tables or
`--json`. There is no web UI.

**Implications.**
- Any dashboard is built outside wscontext on the `--json` output.

Superseded in part by ADR-080: `ctx stats` is one screen, and the detailed
views are developer tools.

### ADR-019 — Monitoring reads hooks, `ctx`'s own call log, and the transcript adapter; not OpenTelemetry

**Decision.** Tool calls and turn timing come from hooks, `ctx` call details
from `ctx`'s own log, and token figures from the transcript adapter on a
best-effort basis.

**Implications.**
- Raw hook and `ctx` call logs are per host and never synced.
- Per-session counts (tool calls by type, `ctx` calls, turn tokens) are written
  into the session record, so team-wide adoption figures survive sync.
- Token figures are absent for sessions whose transcript version the adapter
  does not recognize.
- Baseline tool-call figures are collected from stage 1 on.

**Reasoning.** [design-rationale.md § Why not OpenTelemetry for monitoring](design-rationale.md#why-not-opentelemetry-for-monitoring)

Superseded by ADR-029 for the baseline implication; the rest stands.

Extended by ADR-087: a `ctx` call line carries the ID of the session that ran
it.

### ADR-020 — Portable across macOS, Linux and Windows

**Decision.** All logic is in Python. Shell is limited to one-line launcher and
Git-hook shims, shipped in both `sh` and `.cmd` form.

**Implications.**
- Locks, detached workers and paths use portable mechanisms.
- The offline test suite runs on Windows CI from stage 1; a real Windows
  click-through happens in the Finalize stage.

**Guardrail.** No POSIX-only calls (`fork`, `fcntl`, `setsid`) in application code.

**Reasoning.** [design-rationale.md § Why portable from stage 1](design-rationale.md#why-portable-from-stage-1)

Superseded by ADR-021 for the Windows CI implication; the rest stands.

Superseded by ADR-022 for the shell-limits decision; the rest stands.

### ADR-021 — Tests run on macOS only until Finalize; portability is held by a guard test

**Decision.** Stages 1 to 4 run the offline suite on macOS only, with no CI. A
portability guard test and platform branches written as pure functions keep
Windows support honest; the first Windows run is on a Windows VM in the
Finalize stage.

**Implications.**
- A test scans application code for POSIX-only modules and calls and fails the
  suite when one appears.
- Each platform-specific behaviour (detach flags, launcher path, hook shim
  text) is a pure function of the platform, tested for both `win32` and POSIX
  on macOS.
- Windows-only defects can surface late, in Finalize.
- CI is added only when a runner exists; the Gitea Actions runner can run on
  the macOS host.

**Reasoning.** [design-rationale.md § Why portable from stage 1](design-rationale.md#why-portable-from-stage-1)

### ADR-022 — Shell is limited to the plugin launchers and the Git-hook shims

**Decision.** All logic is in Python. Shell is limited to the plugin launcher
(`bin/ctx` in POSIX `sh`, `bin/ctx.cmd`), the stable launcher `ctx init` writes,
and the Git-hook shims, which are `sh` on every platform.

**Implications.**
- The launcher is a short script, not a one-liner: it keeps the uv environment,
  takes a `mkdir` build lock, and execs `ctx` (bin/ctx:5-30).
- For `hook` and `git-hook` calls it never waits for a build and exits 0 when
  `uv` or the environment is missing (bin/ctx:20-27).
- Git-hook shims have no `.cmd` form: Git runs hook files through `sh`, Git for
  Windows included (src/wscontext/githooks/install.py:1-4).
- `bin/ctx.cmd` is not exercised before Finalize (bin/ctx.cmd:2; → ADR-021).

**Guardrail.** No logic moves into a launcher or shim.

Superseded by ADR-070 for the `bin/ctx.cmd` implication; the rest stands.

Changed by ADR-106: the stable launcher holds one test.

### ADR-023 — Git hooks call a stable launcher in the data directory; the plugin environment is rebuilt from a stamp

**Decision.** `ctx init` writes `<data>/bin/ctx`, and every Git-hook shim embeds
that path. It forwards to the plugin launcher under the root recorded in
`<data>/plugin-root`, which every plugin launcher run refreshes. The launcher
rebuilds `<data>/venv` when the stamp in `<data>/venv/.lock-hash` (plugin root,
`cksum` of `uv.lock`, `cksum` of `.claude-plugin/plugin.json`) differs.

**Implications.**
- Git hooks survive plugin updates without re-running `ctx init`
  (src/wscontext/cli/init.py:1-6, 34-49).
- The rebuild is `uv sync --frozen --no-dev --no-editable --reinstall-package wscontext`
  (bin/ctx:14). The installed package is a copy of the plugin sources, refreshed
  when `plugin.json` or the plugin root changes.
- The data directory comes from `--plugin-data`. Without it (a Bash-tool call)
  the launcher uses `~/.claude/plugins/data/wscontext-wscontext`, which holds
  only while marketplace and plugin are both named `wscontext` (bin/ctx:5).
- `ctx doctor` flags a shim that points into `plugins/cache/`, is not
  executable, is not the stable launcher, or records a root that is gone
  (src/wscontext/cli/doctor.py:71-86).

**Guardrail.** A shim never points into the versioned plugin cache.

Extended by ADR-077: the stamp also covers the `meaning` marker file.

Changed by ADR-113: the stamp no longer covers a marker file.

### ADR-024 — wscontext never edits Claude Code settings; team rollout is manual

**Decision.** Neither the plugin install nor `ctx init` writes to
`.claude/settings.json`. The `init` skill tells the operator to add
`enabledPlugins` and `extraKnownMarketplaces` to the committed file by hand
(skills/init/SKILL.md:15-20).

**Implications.**
- A teammate gets the plugin once that entry is committed. Each teammate still
  runs `ctx init` in their clone.
- No code path under `src/` references a settings file.

### ADR-025 — The `AI-Session` trailer is added by `prepare-commit-msg` and `commit-msg`

**Decision.** Both hooks run the same handler. It adds one trailer per active
session in the worktree, and does nothing during a rebase or `git am`.
`prepare-commit-msg` also skips an empty message. The editor flow is linked by
`commit-msg`, once the message has text.

**Implications.**
- Replayed commits keep their original trailers and get no new ones
  (src/wscontext/githooks/handlers.py:92-106; HANDLERS at :143-144).
- The checkpoint stays in `post-commit` and `post-rewrite` (→ ADR-003).

**Guardrail.** `commit-msg` is not redundant: Git would commit a trailer-only
message after an aborted editor.

Superseded by ADR-030 for the checkpoint implication; the rest stands.

Superseded in part by ADR-075: the trailers are one per session that took
part, not one per active session. The rest stands.

### ADR-026 — `ctx forget` squashes history-branch commits not yet pushed

**Decision.** Forgetting a session that is not on a remote removes its files
from the branch, then replaces every unpushed history commit with one commit
holding the current tree.

**Implications.**
- Blobs held only by earlier local commits become unreachable, so a later push
  cannot send them (src/wscontext/cli/forget.py:110-115;
  src/wscontext/history/branch.py:151-173).
- A session already on a remote is refused (src/wscontext/cli/forget.py:60-67; → ADR-007).
- Logs are not edited. Their lines are redacted at write (→ ADR-006).

### ADR-027 — `hook`, `worker` and `git-hook` are internal commands on a stdlib-only path

**Decision.** `ctx hook <event>`, `ctx worker …` and `ctx git-hook <hook>` sit
beside the user-facing commands. They load neither argparse nor the store
commands.

**Implications.**
- Shims and `hooks.json` call them. They are not part of the documented
  surface (src/wscontext/cli/main.py:1-4, 27, 96-97; → ADR-011, ADR-016).

Changed by ADR-093: the hook path imports the graph modules that use the
standard library.

### ADR-028 — The test suite runs in parallel with pytest-xdist

**Decision.** `pytest-xdist` is a dev dependency, and `addopts` is
`-n auto --dist load` (pyproject.toml:17-21, 33).

**Implications.**
- The suite and the timing-sensitive repeat rule are in root `CLAUDE.md` § Test gates.

### ADR-029 — Stage gates check requirements; real use and value are measured at Alpha and Beta

**Decision.** A stage gate passes when the stage's acceptance scenarios pass:
the offline suite, a scripted run against the installed plugin with real Git
and headless Claude Code, and a short manual checklist. Real use starts at
Alpha, after stage 3; Beta, after stage 4, adds a second developer. Value is
measured by a fixed task set run headless with wscontext's brief and search
off, then on.

**Implications.**
- No stage waits on calendar time.
- The scripted acceptance run and the benchmark spend API usage and need a
  logged-in Claude Code.
- Stage 2 adds a configuration switch that turns the brief and search off.
- Stage-1 sessions are not a baseline; the benchmark's off arm is.

Superseded in part by ADR-068: there is no Beta. The rest stands.

Superseded in part by ADR-078 and ADR-084: there is no switch for the brief and
search, and the benchmark's off side runs without wscontext.

### ADR-030 — A merge commit made in the repository is checkpointed by `post-merge`

**Decision.** `post-merge` writes the checkpoint for a merge commit this merge
created when it carries `AI-Session` trailers. A fast-forward and `--squash`
write none; a squash is checkpointed by the later `git commit`.

**Implications.**
- A fast-forward is told apart by the first parent against `ORIG_HEAD` and by
  the reflog subject, which Git writes untranslated
  (src/wscontext/githooks/handlers.py:138-151).
- With reflogs disabled, a fast-forward onto someone else's merge commit whose
  first parent is the local `HEAD` is checkpointed as local.

### ADR-031 — Shared history lives at `refs/wscontext/history`, outside `refs/heads/`

**Decision.** The history ref is `refs/wscontext/history`. Remote-tracking
copies live at `refs/wscontext/remotes/<remote>/history` and
`refs/wscontext/remotes/<remote>/legacy-history`
(src/wscontext/history/branch.py:18-20; src/wscontext/history/sync.py:33-41).

**Implications.**
- A plain clone or `git fetch --prune` neither downloads nor deletes it. The
  Git host does not list it among the branches, and branch protection does not
  apply to it.
- Before it writes, every history writer moves a local
  `refs/heads/wscontext/history` (the stage-1 location) into the new ref. It
  union-merges the old ref into the new one, then deletes the old ref by
  compare-and-swap: the delete applies only if the old ref has not changed
  since it was read (src/wscontext/history/branch.py:239-259).
- A fetch reads both locations on the remote. A push writes the new ref. In
  the same atomic push, it deletes the remote's old branch, but only once the
  local tip contains that branch (src/wscontext/history/sync.py:66-141).
- A teammate still on stage 1 can recreate the old branch. The next fetch then
  merges it, and the next push deletes it again.

**Guardrail.** The code that reads the old location runs on every fetch; it is not dead code.

### ADR-032 — Stored copies are reduced per entry kind, for new captures only

**Decision.** The transcript adapter sorts every transcript line into a kind
of entry, and a list for each kind names what is dropped and what is kept
once. Everything the list does not name is kept, and sessions captured before
this change are never re-copied.

**Implications.**
- "Kept once" means stored only on the first line that carries the field,
  and again when its value changes.
- Dropped: bookkeeping lines, the signatures of thinking blocks, every usage
  key except the four token keys, `wireToolInputs`, all of `toolUseResult`
  except `agentId`, the body text of `origin`, and the `rendered` fields
  (src/wscontext/adapters/claude_code.py:23-37, 228-264).
- Kept once per session, and again when the value changes: the fields in
  `KEEP_ONCE` (src/wscontext/adapters/claude_code.py:37).
- Re-copying an already shared session in the smaller form would not take
  effect: the merge keeps the larger blob, so the smaller copy loses
  (src/wscontext/history/branch.py:228).
- Tool results are kept whole by default. The committed setting
  `capture.tool_result_max_chars` cuts each result at that many characters and
  marks it as cut.
- PreCompact snapshots are off by default (`capture.precompact_snapshot`).
- When Claude Code adds a new line type or attachment type, it is added by name
  to the adapter's lists. `ctx show`, `ctx why`, the index, the brief and the
  turn statistics read only what the adapter parses.
- Size warnings apply to each stored session and to each store. The local store
  and shared history are counted separately (src/wscontext/config.py:54-57).

**Guardrail.** A rule drops only what it names explicitly.

Superseded in part by ADR-078 and ADR-079: `capture.precompact_snapshot` and
the size limits are fixed values, and there is no session-start brief.

### ADR-033 — `raw/` is a local cache of the history ref, pruned by retention

**Decision.** The `raw/` files of sessions older than `retention.raw_days`
are removed (pruned). A file is pruned only when its final copy is on the
local history ref and, with sync on, also on a shared tip: a remote's history
as of the last fetch or push. Objects on the ref are never pruned.

**Implications.**
- `state/pruned.json` lists the pruned paths. When a fetch copies shared
  history into `raw/` and `records/` (materialize), it never writes these
  paths back (src/wscontext/capture/worker.py:225-271).
- `ctx show`, `ctx why` and the index read a pruned copy from the ref. The
  index rows stay.
- Session and commit records are kept. `ctx forget` works on a pruned
  session the same way as on any other (→ ADR-026).
- Removing shared history still requires a rewrite (→ ADR-007).

### ADR-034 — Idle sessions are finalized by a detached `sweep` worker

**Decision.** `SessionStart`, `post-commit` and the `ctx` read commands spawn
the `sweep` worker in two cases: a session has been idle longer than
`capture.stale_session_minutes`, or the last sweep ran more than a day ago.
The sweep runs a session's final step from the original transcript. When the
original is gone, it uses the raw copy.

**Implications.**
- The sweep merges its counts into the session's existing record. When a
  finalized session continues, it becomes active again and is linked to later
  commits (src/wscontext/capture/handlers.py:65-72).
- The record's `ended_by` is `idle` and `ended_at` is the last activity
  (src/wscontext/store/records.py:52).
- Nothing runs on a timer (→ ADR-010). A sweep that changes nothing writes no
  hook-log line.

Superseded in part by ADR-075 and ADR-078: a continued session is linked to a
commit only when it takes part, and the staleness window is a fixed value.

### ADR-035 — The brief reads the index read-only inside the `SessionStart` hook

**Decision.** `capture/brief.py` opens `index/history.db` read-only. It does
not first index records that are not in the index yet (the gap check,
→ ADR-010). It returns nothing when the index is missing. The hook returns
the brief as `hookSpecificOutput.additionalContext`, within 500 tokens. It
does so on `startup`, `clear` and `compact`, never on `resume` or `fork`
(src/wscontext/capture/brief.py:13,56; src/wscontext/capture/handlers.py:18).

**Implications.**
- The brief reaches the agent only when the hook finishes inside
  `hooks.time_budget_ms`.
- Code reachable from the hook stays standard-library only (→ ADR-016).
- Workers and read commands keep the index current (→ ADR-010).

Superseded by ADR-079: the session-start brief is removed.

### ADR-036 — One setting switches the brief and search off; the CLAUDE.md block follows it

**Decision.** `[retrieval] enabled` turns off the brief and `ctx find`
together. `[retrieval] brief` turns off only the brief
(src/wscontext/config.py:47-50). With retrieval off, `ctx init` writes the
CLAUDE.md block without the line that tells the agent when to run `ctx find`
(src/wscontext/cli/init.py:28-35). `ctx doctor` flags a CLAUDE.md block that
does not match `[retrieval] enabled` (src/wscontext/cli/doctor.py:182-190).

**Implications.**
- Capture, `ctx why` and statistics run either way. Each session record says
  whether retrieval was on (src/wscontext/store/records.py:53).
- The setting is made in the committed config, before a run (→ ADR-029).

Superseded by ADR-078 and ADR-079: there is no switch for search, and no
session-start brief. ADR-078 says what an old `enabled = false` still does.

### ADR-037 — `ctx find` lists a matching commit right after its session

**Decision.** When a commit matches a search and a session it is linked to is
among the results, the commit is listed directly after the best-ranked such
session. `--kind session` turns this off
(src/wscontext/index/search.py:62-102).

**Implications.**
- A session contains its own commit's message, because the session ran the
  `git commit` command. Without this rule, a commit never ranks above its
  session.
- Each commit listed this way moves the other sessions below it down one
  place. These commits count toward the result limit.
- The `score` field in `ctx find --json` is a bm25 score, where lower is
  better. A commit listed this way can score worse than the result after it,
  so the scores are not always in order.

**Guardrail.** A commit whose score is out of order right after a session is intended, not a sort bug.

### ADR-038 — Each language is a part behind one contract, with its own version

**Decision.** The graph core speaks only to the `LanguagePart` contract
(src/wscontext/graph/languages/base.py:78). A language is one module that
exposes `PART`. The registry maps a language name to its module and is the only
place that names one (src/wscontext/graph/languages/__init__.py:12-16). Each
part has a `version`, and each file row stores the version that parsed it.

**Implications.**
- Raising a part's `version` reparses that language's files only.
- A language removed from `[graph] languages` has its rows removed at the next
  refresh. A part that fails to load is reported as unavailable and never
  raises (src/wscontext/graph/languages/__init__.py:19-37).
- Adding a language is a module, a registry line, a grammar dependency,
  fixtures with an `expected.json`, and a test file
  (src/wscontext/graph/languages/README.md). A shared contract test runs over
  every registered language (tests/graph/test_language_contract.py).
- An `expected.json` is load-bearing. Changing one is a named, deliberate act.
- Core graph tests opt into the `unknown_language` fixture, which registers a
  dummy language that no test enables
  (tests/graph/graph_support.py:103-107). A core test that hard-codes the
  registry fails at once, not when the next language lands.

**Guardrail.** A core test that lists registered languages by name is a defect.

### ADR-039 — The graph worker is its own module, outside `ctx worker`

**Decision.** `python -m wscontext.graph.worker refresh <root>` runs a full
graph refresh in a detached process (src/wscontext/graph/worker.py:1-8). The
Git-hook handlers start it by module name and never import `wscontext.graph`
(src/wscontext/githooks/handlers.py:126-133).

**Implications.**
- `ctx worker` stays on the stdlib-only path (→ ADR-027).
- The worker never waits for `index/graph.lock`. When another writer holds it,
  it logs `skipped` and exits. It always exits 0.
- A budgeted refresh that ends incomplete starts the worker after it releases
  the lock. Unbudgeted refreshes, `ctx rebuild` and busy refreshes start none.
- `index/graph.worker` is created before a start and removed by the worker
  just before it tries the lock. While it exists no other refresh starts a
  worker. A claim older than 60 seconds is replaced
  (src/wscontext/graph/build.py:38-40, 329-348).
- `post-checkout` (branch checkout only) and `post-merge` start the worker
  only when `index/graph.db` exists.

Superseded in part by ADR-093 and ADR-094: `wscontext.graph.start` starts the
worker, the Git hooks import it, the hooks start the worker with or without a
graph, and the claim stays until the refresh is done.

### ADR-040 — Sessions are linked to definitions through the changed lines of their linked commits

**Decision.** For each checkpoint whose commit is present and is not a merge,
the changed new-side lines of the commit are mapped onto the definitions
parsed from that commit's version of each file. Each overlap is a row of
session, commit, path and qualname (src/wscontext/graph/history.py:166).

**Implications.**
- A session that never committed is linked to files only, through
  `files_touched` in its record. `ctx impact` on a file lists it, marked "no
  linked commit" (src/wscontext/cli/impact.py:161-164).
- Every changed file also gets a link with an empty qualname, in any language.
- A commit missing from the clone is retried at every refresh and does not
  count as pending. History from other clones never keeps an answer
  incomplete.
- A session's rows are removed when its record is removed and return with it
  (→ ADR-026).
- Session links record excluded files. A session that changed vendored code
  still says so. Co-change does not count them
  (src/wscontext/graph/history.py:90-95).

`ctx impact` is removed (→ ADR-096). No command lists a session that never
committed by the files it edited.

### ADR-041 — Graph commands refresh the graph at query time, within a budget

**Decision.** Every graph command runs `refresh` with `[graph] query_budget_ms`
before it answers (src/wscontext/cli/data.py:127-141). A refresh compares size
and mtime of the listed files with their rows and reparses changed content by
hash. It updates co-change when `HEAD` moved and adds session links for new
checkpoints.

**Implications.**
- Answers match the working tree, uncommitted edits included (→ ADR-010,
  ADR-014).
- A held lock gives an answer from the graph as it is, flagged `graph-busy`.
  An exhausted budget commits what was parsed, starts the graph worker, and
  flags `graph-incomplete` (src/wscontext/cli/data.py:144-157).
- A budgeted refresh parses at least one file. The budget counts files parsed,
  not files examined.
- `ctx stats code` never refreshes, locks or starts a worker
  (src/wscontext/stats/code.py:1).

Changed by ADR-094: a command waits for a graph that another process is
building. `ctx code` and `ctx impact` are removed (→ ADR-096).

### ADR-042 — The first runtime dependencies are tree-sitter and one package per grammar

**Decision.** `tree-sitter`, `tree-sitter-python`, `tree-sitter-javascript` and
`tree-sitter-typescript` are runtime dependencies (pyproject.toml:6-11),
pinned in `uv.lock`. This extends ADR-016, which allowed third-party packages
in commands and workers.

**Implications.**
- Each grammar must ship a wheel for macOS (arm64, x86_64), Linux (x86_64,
  aarch64) and Windows (amd64), so the plugin builds with no compiler. Check
  `uv.lock` when adding one.
- The packages import only inside functions of `graph/parse.py` and the
  language modules. Nothing on the hook path imports them (→ ADR-016).
- A dependency change needs a version bump, so an installed plugin rebuilds its
  environment (→ ADR-023).
- Each grammar is a separate package, so a language's grammar comes and goes
  with its part (→ ADR-038).

### ADR-043 — The benchmark lives in `eval/bench/` and runs from `acceptance/benchmark.py`

**Decision.** `eval/bench/tasks.toml` lists the tasks. Each has a check in
`checks/`, a known-good patch in `solutions/`, and its results go to
`runs/<date>-<version>.json` and `.md`. `acceptance/benchmark.py` runs each
task headless in a fresh clone of the stage 2 story repository, once with
`[retrieval] enabled = false` and once with `true`
(acceptance/benchmark.py:1-25).

**Implications.**
- A task is done when its check and the story's own tests pass. The check is
  copied in only after the session ends.
- `--verify-checks` proves offline that a check fails on the untouched story
  and passes with its patch.
- Figures come from `ctx --json --full stats session`. Turns and cost come
  from claude's result line (acceptance/benchmark.py:164-185).
- The benchmark is not part of the offline suite and spends API usage (→ ADR-029).
- The stage gate requires the run to finish end to end. The value judgement
  moves to Alpha.

Superseded in part by ADR-047 for the subject: the runner takes a subject
folder, and the story repository is one such subject. The rest stands.

Superseded in part by ADR-084: the off side runs without the plugin and
without the store. The rest stands.

### ADR-044 — The retrieval switch also turns off `ctx code` and `ctx impact`

**Decision.** With `[retrieval] enabled = false`, `ctx code` and `ctx impact`
answer that they are switched off (src/wscontext/cli/code.py:49,
src/wscontext/cli/impact.py:90), and `ctx init` writes the CLAUDE.md block
without their triggers (src/wscontext/cli/init.py:24-39). `ctx why` keeps
working in both arms. This extends ADR-036.

**Implications.**
- The two arms of the benchmark differ in every retrieval command except
  `ctx why` (→ ADR-043).
- Re-run `ctx init` after changing the switch, so the block matches.

Superseded by ADR-078: there is no retrieval switch.

`ctx code` and `ctx impact` are removed (→ ADR-096).

### ADR-045 — Tool names are not indexed

**Decision.** The search index keeps the text each tool call was given and not
the tool's name (src/wscontext/index/build.py:84,
src/wscontext/adapters/claude_code.py:343).

**Implications.**
- A word like `bash` no longer matches every session that ran a shell command.
- The index schema version is 2 (src/wscontext/index/db.py:8), so every older
  index rebuilds itself on first use.
- Search has no filter by tool.

### ADR-046 — The operator's account identifiers are masked by digest

**Decision.** A UUID-shaped token equal to the operator's account ID or
organization ID becomes `[REDACTED:account-id]` wherever the redactor runs
(src/wscontext/redact/rules.py:23-30). The store keeps only the SHA-256 digest
of each value (src/wscontext/redact/account.py:24-25). The digests come from
the `session-owner` lines of a transcript while it is copied
(src/wscontext/capture/worker.py:73-76,
src/wscontext/adapters/claude_code.py:228-239) and from `oauthAccount` in
Claude Code's account file, `~/.claude.json`
(src/wscontext/redact/account.py:54-62). This extends ADR-006.

**Implications.**
- The digests live in `state/account_ids.json`: host-local, never in history,
  never in `.wscontext/config.toml` (src/wscontext/redact/account.py:24-25,
  src/wscontext/redact/redactor.py:14-19).
- No account ID is written in clear anywhere, including state and logs.
- Only the capture worker reads the account file, at the start of each action
  (src/wscontext/capture/worker.py:314). Hook handlers read the digest file
  only (src/wscontext/capture/dispatch.py:72), so the hook path stays within
  ADR-016 and ADR-009.
- A function that loads config adds the digests with `with_account_ids`. A test
  fails when one does not (tests/redact/test_account.py:110-127).
- Identifiers of other people are not masked.
- The account file is found at `~/.claude.json` only; `CLAUDE_CONFIG_DIR` is
  not honoured (src/wscontext/redact/account.py:20-21). A UUID without hyphens
  is not matched (src/wscontext/redact/rules.py:18-20).

**Guardrail.** The IDs are not a `[redaction]` setting; the config file is
committed.

### ADR-047 — The benchmark takes a subject folder; the Alpha subject is local only

**Decision.** `acceptance/benchmark.py` runs the tasks of one subject folder,
chosen with `--subject` (default `eval/bench`). The folder holds
`subject.toml`, `tasks.toml`, `checks/`, `solutions/` and `runs/`
(acceptance/benchmark.py:83-112, 477-479). `eval/bench/` is the story subject
and is committed. `eval/alpha/` is the Alpha subject: a bundle of this
repository and a copy of its session store, cut by
`acceptance/snapshot_subject.py`. It is gitignored. This supersedes ADR-043 in
part, for the subject.

**Implications.**
- `subject.toml` names the bundle, branch, store, the suite command, the setup
  (`none` or `uv-venv`) and optional extra tools. The runner reads the clone,
  the suite and the tools from it.
- Both arms start from the same store copy. The off arm can search the raw
  transcripts.
- The check and the suite see the subject's own retrieval switch, not the
  arm's (acceptance/benchmark.py:286-292).
- A task may list `absent` strings. `--verify-checks` fails when one is in the
  subject's tracked files or commit messages.
- The reports go to `<subject>/runs` unless `--out` is given.
- Only the runner code, the story subject and the roadmap's result figures
  are committed. The Alpha tasks, checks, solutions, bundle, store and reports
  are not, because they are built from session history.

**Guardrail.** `eval/alpha/` stays out of Git; its absence from a fresh clone
is intended.

Superseded in part by ADR-084: the two arms do not start from the same store,
and the off arm has no switch. The rest stands.

### ADR-048 — The first prompt of a session also gets a brief

**Decision.** On a session's first `UserPromptSubmit`, the hook searches the
index with the prompt's words and returns up to 3 past sessions as additional
context, within about 300 tokens. It uses the same quoted-data frame as the
session brief. When no session clears the relevance floor, it returns nothing.
Later prompts get nothing (src/wscontext/capture/handlers.py:65-99,
src/wscontext/capture/brief.py:18,90-114). This extends ADR-012.

**Implications.**
- The switch is `[retrieval] prompt_brief`. `enabled = false` turns it off too.
  `brief = false` does not (src/wscontext/config.py:47-52).
- The floor: one past exchange must share at least two distinctive words with
  the prompt, and that match must be unlikely by chance
  (src/wscontext/index/search.py:165-279).
- The search reads the index read-only, never refreshes it, and does not wait
  on a writer. A missing or busy index gives no prompt brief
  (src/wscontext/index/search.py:182-192).
- The prompt text is not stored. The session state and the session record keep
  the token count and the IDs of the sessions named
  (src/wscontext/store/records.py:55-57).
- Hook output carries the name of the event that produced it
  (src/wscontext/capture/dispatch.py:16,79).
- A session's title is its first prompt with Claude Code's wrapper blocks
  removed. The tag list lives in the transcript adapter (→ ADR-002)
  (src/wscontext/adapters/claude_code.py:74-85, src/wscontext/index/build.py:97-102).
  The indexed search text keeps the full prompt.
- The index schema version is 3 (src/wscontext/index/db.py:8), so older indexes
  rebuild on first use. This replaces the version recorded in ADR-045.
- `ctx eval` scores `[[prompt]]` entries against the prompt brief
  (src/wscontext/cli/eval.py:1-8, eval/stage2/questions.toml).
- `ctx stats` reports sessions given a prompt brief, its tokens, and how many of
  those sessions then ran `ctx show` or `ctx find`
  (src/wscontext/stats/queries.py:119-129).

**Guardrail.** The floor is strict on purpose: no brief beats an unrelated one.
Change it only on measured noise and follow-through figures.

Superseded in part by ADR-078 and ADR-079: `[retrieval] prompt_brief` is the
only switch, there is no session brief or decision record beside the prompt
brief, and the index schema version is in `src/wscontext/index/db.py`.

### ADR-049 — The hook and the stats read a shell command the same way; shares count prompted sessions

**Decision.** Shell redirections (`2>/dev/null`, `2>&1`, `>file`, `<file`) are
not arguments of a `ctx` call. `drop_redirections` removes them for the hook
and for the stats join (src/wscontext/capture/kinds.py:17-37,
src/wscontext/stats/queries.py:16-18). Adoption shares count only sessions that
have a transcript. Sessions never prompted are reported as their own count
(src/wscontext/stats/data.py:29-33, src/wscontext/stats/queries.py:95-113).

**Implications.**
- Call logs written before the change join correctly, because the join applies
  the rule at read time.
- A session record with no turns, no tool calls, no `ctx` calls and no stored
  transcript is not a session for any share.

Superseded in part by ADR-081: one function decides which sessions count.

### ADR-050 — A definition can be marked as a test; `ctx impact` reads the mark

**Decision.** `Definition` has a `test` field, set by a language part for a
definition that is a test by the language's in-file rules
(src/wscontext/graph/languages/base.py:30-32). `symbols` stores it as the
`test` column, and graph schema version 3 adds it (src/wscontext/graph/db.py:8,
15-18). Only the Rust part sets it. `is_test(path)` is unchanged and still
decides test files for every language.

**Implications.**
- `ctx impact` lists a caller under `tests` when its file is a test file or its
  calling definition has `test` set (src/wscontext/cli/impact.py:142).
- On a file target, `ctx impact` skips calls made from inside the same file,
  unless the calling definition has `test` set (src/wscontext/cli/impact.py:59-62).
- Importers stay per file. A `use` inside a `#[cfg(test)]` module makes its
  file an importer, not a test.
- The schema change rebuilds every repository's graph once after the update
  (src/wscontext/graph/db.py:87-95).
- A part sets `test` only for in-file rules. A rule about a whole file goes in
  `is_test` (src/wscontext/graph/languages/README.md:30-31).

**Guardrail.** Python and the ECMAScript languages never set `test`. Their
tests are found by file name.

Superseded in part by ADR-096: `ctx impact` is removed, and no command reads a
definition's `test` mark. Graph format 4 (→ ADR-092) marks test files.

### ADR-051 — A change of language parts links every past commit again

**Decision.** `link_sessions` stores the loaded parts as sorted `name:version`
pairs in `meta` under `link_parts`. When the stored value differs from the
current one, it deletes all `touched` and `touched_done` rows in one
transaction and stores the new value. The commits are then linked again within
the refresh budget (src/wscontext/graph/history.py:172-181).

**Implications.**
- Switching a language on or off, a part's `version` going up, and a grammar
  becoming unavailable each cause a re-link.
- The graph worker finishes what the budget leaves. Answers carry
  `graph-incomplete` meanwhile (→ ADR-039, ADR-041).
- A commit that is no longer in the clone loses its links on a re-link, file
  level included (→ ADR-040).
- A grammar that fails and then recovers causes two full re-links.
- A repository that has never stored the value re-links once on the first
  refresh after the update.
- A session link for a language switched on later is made at the next refresh.
  No manual step is needed.

### ADR-052 — Rust imports resolve through `Cargo.toml`, and stop at the package

**Decision.** The Rust part resolves `mod x;`, `crate::`, `self::` and
`super::` to files in the repository. The package is the nearest folder above
the file that has a `Cargo.toml`. The crate roots are `src/lib.rs`,
`src/main.rs`, `src/bin/*.rs`, and `*.rs` directly in `tests/`, `benches/` and
`examples/`. A crate root or a `mod.rs` keeps its child modules in its own
folder. Any other `a/b.rs` keeps them in `a/b/`
(src/wscontext/graph/languages/rust.py:308-382). The grammar is
`tree-sitter-rust` 0.24 (pyproject.toml:11; extends ADR-042).

**Implications.**
- A path that starts with any other name stays unresolved: another crate, the
  standard library, a registry crate, or a bare child-module name
  (src/wscontext/graph/languages/rust.py:361-362).
- Inside an inline module, `self::` and `super::` are rewritten relative to the
  file when the import is read. The resolver needs no scope
  (src/wscontext/graph/languages/rust.py:127-146).
- A `crate::` path that matches no module file resolves to the crate root
  only for a crate root, and for other files under `src/` outside `src/bin/`.
  For a file under `src/bin/`, `tests/`, `benches/` or `examples/` that is not
  a crate root, it resolves to nothing. A binary crate's `crate` is the binary,
  not the library (src/wscontext/graph/languages/rust.py:370-381).
- An integration test's `use mycrate::...` stays unresolved. The test still
  shows as a caller by name.
- `is_test` sees only the path. A file is a test when a `tests` folder is in its
  path with no `src` folder before it. A test module in its own file, such as
  `src/foo/tests.rs`, is not a test (src/wscontext/graph/languages/rust.py:384-391).
- A grammar that cannot load makes Rust unavailable. The other languages still
  load (→ ADR-038).

**Guardrail.** The missing `src/bin/` fallback to `lib.rs` is deliberate. Do not
add one.

### ADR-053 — One qualname twice in one file is answered once by `ctx impact`

**Decision.** When every definition a target matches has the same file and
qualname, `ctx impact` answers for them as one target. Callers and session
links are keyed by name, so they are the same for each. The head block lists
the lines of each definition (src/wscontext/cli/impact.py:115-116, 180-184).
`ctx why` keeps its candidate list. Each candidate's link is `ctx why
FILE:START-END`, and the note says to rerun with a line range
(src/wscontext/cli/why.py:169-176).

**Implications.**
- This applies to any language: Rust `Foo.fmt` from two trait impls, and a
  Python `@property` with its setter.
- A `ctx impact` target that matches definitions with different qualnames or in
  different files still asks the caller to pick one.
- To see the session behind one of the definitions, use the line range.

Superseded in part by ADR-096: `ctx impact` is removed. What this entry says
about `ctx why` holds.

### ADR-054 — The Claude Code adapter reads `CLAUDE_CONFIG_DIR`

**Decision.** Transcripts are read from `$CLAUDE_CONFIG_DIR/projects` when the
variable is set and non-empty, else from `~/.claude/projects`. One function
reads the variable: `config_dir()` in
src/wscontext/adapters/claude_home.py:14-16. It is the only place in
application code that reads the environment.

**Implications.**
- This is a root-level exception to `.claude/rules/kit-python-config.md`,
  written in `CLAUDE.md` § Cross-cutting rules.
- Tests replace `config_dir` with an autouse fixture, so no test reads the
  operator's real folder (`tests/conftest.py`).
- The acceptance script sets `CLAUDE_CONFIG_DIR` to a throwaway folder for each
  `ctx` call.
- The account file is still `~/.claude.json` only (→ ADR-046).

Superseded in part by ADR-076: the adapter also reads
`CLAUDE_CODE_SESSION_ID`.

### ADR-055 — A transcript belongs to the repository by its recorded working folder

**Decision.** Every folder under `projects/` is scanned, and its name is
ignored. A transcript belongs to the repository when the first `cwd` it records
is the repository root, a worktree from `git worktree list --porcelain`, or
inside one. Paths are compared after `resolve()` and `os.path.normcase`
(src/wscontext/capture/importer.py:132-173).

**Implications.**
- A `cwd` that still exists must have a Git top level equal to the root or a
  worktree. A separate repository nested inside the folder is left out.
- A `cwd` that no longer exists is accepted by path alone, so the session of a
  removed worktree inside the repository folder is still offered.
- A file with no `cwd` line, an unsafe name stem, or a stem that is not its
  `sessionId` is skipped (src/wscontext/adapters/claude_home.py:51-100).
- The same session ID in two folders is offered once; the first found wins.

### ADR-056 — An imported session record carries `imported_at`, with no schema bump

**Decision.** `SessionRecord` gains `imported_at`, the time of the import. Live
capture never sets it. The session schema stays at 2
(src/wscontext/store/records.py:60-61).

**Implications.**
- A reader without the field ignores it. A teammate on an older version sees an
  imported session as an ordinary finished one.
- An imported record is built from the transcript alone. `head_start`,
  `head_end`, `ended_by`, `retrieval`, `brief_tokens` and the prompt-brief
  fields stay unset (src/wscontext/capture/importer.py:400-431).
- `session_status` returns `imported` when the field is set
  (src/wscontext/cli/data.py:61-63). `ctx sessions`, `ctx show`, `ctx why`,
  `ctx find` and `ctx stats` show the mark.
- The `turns` and `queries` stats views and everything built on them leave
  imported sessions out (src/wscontext/cli/stats.py:35-40). `ctx stats data`
  counts them apart (src/wscontext/stats/data.py:366).
- A local record with `imported_at` that is not on the local history tip is the
  trace of an interrupted import. It is offered again, and importing it
  finishes the job (src/wscontext/capture/importer.py:327).

### ADR-057 — An import links a commit only through its own `git commit` result

**Decision.** A tool use is a `git commit` when its tool is `Bash` and its
command matches `\bgit\b[^\n|;&]*\bcommit\b`. Each line of its result that
matches Git's summary line, `[<branch> <sha>] `, names a commit
(src/wscontext/capture/importer.py:43-45, 180-188). The prefix is resolved with
`git cat-file --batch-check` and links only when it names exactly one commit
object (src/wscontext/capture/importer.py:201-213).

**Implications.**
- Subagent tool uses count for the parent session.
- When several sessions name one commit, the earliest result timestamp wins and
  ties go to the smaller session ID.
- A commit with a checkpoint record, or with an `AI-Session` trailer, is never
  linked, even when this machine holds no checkpoint for it
  (src/wscontext/capture/importer.py:224-251).
- `git commit -q` prints no summary line, so its commit stays unlinked.
- A link made by one run stays with its session. A session imported in a later
  run never takes it, even when its result came first.
- Exception: a local checkpoint that is not on the history tip and names
  exactly one candidate session is that session's own interrupted link. The
  rerun finishes it (src/wscontext/capture/importer.py:241-247).
- Links are never guessed from time or from changed files.

**Guardrail.** The summary-line match is stricter than "any hex token" on
purpose. Do not loosen it.

### ADR-058 — Every write of `ctx import` needs the offer token of a fresh preview

**Decision.** The preview numbers its items and prints a token: the first 8
hex digits of the SHA-256 of the ordered item keys
(src/wscontext/capture/importer.py:396). Every form that writes needs
`--offer TOKEN`. The command recomputes the offer, and refuses with "the list
changed; run `ctx import` again" when the token differs
(src/wscontext/cli/import_.py:17, 135-138, 158-159).

**Implications.**
- The preview writes nothing.
- A session that goes idle between the preview and the choice cannot shift the
  numbers.
- Declined items shown by `--declined` count in the token. A call that takes
  one by number repeats `--declined`.
- `--offer` without a choice, and a choice without `--offer`, are errors.
- Declined sessions and documents are kept in `state/import.json`, host-local
  (src/wscontext/capture/importer.py:121-129). Taking a declined item removes it
  from the file.

Extended by ADR-083: `--not-now` is one more form that needs the token.
Superseded in part by ADR-079: documents are not offered.

### ADR-059 — Documents are rows in the one history index and never appear in the briefs

**Decision.** A Markdown document section is a `kind='document'` row of the
same FTS5 table as sessions and commits. Index schema 4 adds the rows and
`sessions.imported` (src/wscontext/index/db.py:8, 16-28). The session brief
reads the `sessions` table, and the prompt brief counts and matches only
`kind='session'` rows (src/wscontext/index/search.py:167, 172, 206;
src/wscontext/capture/brief.py:98-100).

**Implications.**
- A document never appears in either brief and never changes the prompt
  brief's floor.
- bm25 takes term statistics and the average row length from the whole table.
  Documents therefore change every session's raw score, in `ctx find` and in
  the prompt brief's pick of up to 3. Same sessions, same order and same text
  hold for the test corpus; two close sessions could swap in a different
  corpus. The operator accepted this at the stage gate.
- `ctx find` ranks documents with sessions and commits. The gate's ten queries
  were judged acceptable, with one session question where documents took the
  top two places and one document question with no document in the top 10
  (→ hist/roadmap-0.7.0.md § Import).
- `[retrieval] enabled = false` turns off `ctx find`, so documents are out of
  search with no extra switch.
- A document is read from the working folder, not from Git history.

**Guardrail.** One table, not two. A second table would leave session scores
untouched but leave `ctx find` merging two rankings on different scales.

Superseded by ADR-079: search in Markdown documents is removed.

### ADR-060 — `ctx forget` deletes; it never declines

**Decision.** `ctx forget` removes a session, imported or captured live, and
does not touch `state/import.json`. Declining is done only in `ctx import`.
When the session's transcript is still in Claude Code's folder, forget's
output says that `ctx import` will offer it again
(src/wscontext/cli/forget.py:20-21, 82-83).

**Implications.**
- After a forget, the next `ctx import` lists the session like any other past
  session. `ctx import --offer TOKEN --decline N` keeps it out for good.
- `ctx import --all` run right after a forget brings the session back.
- The hint is the same for an imported and a live-captured session.

**Guardrail.** Keep forget and decline separate; forget does not decline even
an imported session.

### ADR-061 — Sync results live in one state file; notices reach the operator through `systemMessage`

**Decision.** `state/sync.json` holds the last fetch and the last push with
time, `ok`, Git's first error line and the remote. Pending notices to the
operator live in `state/notices.json`, keyed by kind. The `SessionStart` and
`UserPromptSubmit` handlers take them and return them as `systemMessage`, and
as one line each in `additionalContext` for the agent
(src/wscontext/history/sync.py:48-70; src/wscontext/store/notices.py:19-53;
src/wscontext/capture/dispatch.py:82-92).

**Implications.**
- `ctx doctor`, `ctx sync --status` and the notice read one file, so they agree.
- A notice is shown once. A new failure, or a new day of unusual distillation
  spending, posts it again.
- The VS Code panel does not show `systemMessage`. The agent's line tells it to
  repeat the notice at the start of its next reply.
- A `push-failed` notice also asks the operator to run `ctx sync` in a terminal
  outside Claude Code. The agent never runs `ctx sync` itself. Any successful
  `sync.push` clears the notice, whoever ran it.
- `pre-push` prints one reminder line to stderr when the last history push
  failed, and still starts the background push
  (src/wscontext/githooks/handlers.py:123-134).

**Guardrail.** A notice is not a sync result. Do not clear `push-failed` from
anywhere but a successful push.

Superseded in part by ADR-079: `push-failed` is the only kind of notice that
is posted and shown.

### ADR-062 — A push shares open sessions, and a finished record wins a merge

**Decision.** Before it pushes, `sync.push` commits the current `raw/` copy and
record of every session in `state/active.json`, each under that session's worker
lock. In `union_merge` and `materialize`, a finished session record (`ended_at`
set) wins over an unfinished one at the same path, whatever their sizes;
otherwise the larger blob wins as before
(src/wscontext/history/sync.py:81-108, 202; src/wscontext/history/branch.py:200-231;
src/wscontext/history/sync.py:297-381).

**Implications.**
- Another clone sees a running session as `unfinished`, and sees it finished
  after the session ends and the next push.
- A raw copy only grows, so the final copy wins by size.
- A session whose lock is held is left out of that push.
- Amends ADR-008: a push can carry sessions that are still open.

Corrected by ADR-088: a raw copy only grows under the same version and
settings. The final copy can be shorter than an older one, and lose the merge.

### ADR-063 — The distiller is headless Claude Code with hooks off

**Decision.** Decision records are made by `python -m wscontext.distill.worker`,
one at a time under the claim `index/distill.worker`. Each call is
`claude -p` with a JSON schema, `--tools ""`, MCP tools disallowed, a turn limit,
`--no-session-persistence`, hooks disabled by `--settings`, and
`--max-budget-usd` set to `[distill] max_item_usd`. It runs from a temporary
folder with the prompt on stdin (src/wscontext/distill/run.py:47-54, 76-80;
src/wscontext/distill/worker.py:1-30).

**Implications.**
- The distiller spends the user's Claude Code usage. It is off until
  `[distill] enabled = true`.
- Its own calls fire no hook, so they are not captured as sessions.
- The capture worker starts it by module name and never imports it, so the
  hook path stays standard library only (→ ADR-016).
- It needs `claude` on `PATH`. When missing, the worker logs it and posts a
  `distill-failed` notice.
- Every run is logged in `logs/distill.jsonl`. A notice is posted when a day's
  spending passes `[distill] daily_notice_usd`, or one item costs far more than
  usual. Distillation is never stopped by cost.

**Guardrail.** Do not add tools or hooks to the call. They would let the
distiller touch the repository or record itself.

Superseded by ADR-079: decision records are removed.

### ADR-064 — Decision records never change on the ref; changes are events; reviewed records are files

**Decision.** `records/decisions/<source>/<run>.json` holds one distillation
run of one source, and `records/decision-events/<event>.json` holds one change
(`supersede`, `restore`, `reject`). Neither is edited after it is written. The
current state is the newest run of each source with all events applied in time
order. `ctx decisions accept ID` writes `.wscontext/decisions/<id>.md`; the
record is reviewed while that file exists, and the distiller never edits it
(src/wscontext/store/decisions.py:1-6, 143-162, 206-254).

**Implications.**
- Two clones that distill one source at once both write a run. The newer run
  wins, so no duplicates show.
- Records of an older run are hidden, unless reviewed.
- Merging the history ref needs no record-level rule: files never collide.
- A machine-written supersession of a reviewed record is an event like any other.
- `ctx forget` removes a session's `records/decisions/<session-id>/`.
- Reviewed files go to Git through normal pull requests (→ ADR-015).

Superseded by ADR-079: decision records are removed. The files stay and are
handled by path only.

### ADR-065 — The distiller works through a fixed automatic set

**Decision.** With `[distill] enabled`, the distiller takes the
`backlog_sessions` most recent finished sessions by end time, and every section
of the documents in `[documents] paths` whose text hash differs from its last
run's. Older sessions are distilled only through `ctx distill`
(src/wscontext/distill/sources.py:139-162).

**Implications.**
- A new session is always among the most recent, so it is always distilled.
- The worker starts after a session's final step, after `ctx import` writes and
  from `ctx distill`. A run works through everything pending, newest first.
- `ctx distill` previews and writes nothing; every form that starts a run needs
  the token of a fresh preview.
- A source whose runs failed 3 times, each at a cost or by timeout, is not
  retried automatically (src/wscontext/distill/run.py:31-36, 174-183).

Superseded by ADR-079: decision records are removed.

### ADR-066 — Decisions are ranked apart from sessions and reach the prompt brief beside ADR-059

**Decision.** Current decision records are rows of their own FTS5 table
`decisions_fts`, beside a `decisions` table (index schema 6). `ctx find` shows
at most 2 active decisions in a block above its list, picked by words; the main
ranking holds no decision row. `--kind decision` ranks decisions alone. A
superseded record never ranks above the record that replaced it, and is
labelled. The prompt brief adds up to 2 active decision records that pass the
same distinctive-word floor, computed over decision rows
(src/wscontext/index/db.py:8; src/wscontext/cli/find.py:22, 158-201;
src/wscontext/capture/brief.py:19, 95-140; src/wscontext/index/search.py:356).

**Implications.**
- Decision rows change no session, commit or document score (→ ADR-059).
- The prompt brief is byte-identical when no decision row matches. Its session
  part and floor are unchanged.
- `ctx why` lists the active records whose files contain the blamed path.
- Shown records carry freshness flags, `code-changed` or `code-gone`, computed
  at display time (src/wscontext/cli/freshness.py:1-8).
- `[retrieval] enabled = false` hides decision records (→ ADR-036, ADR-044).

**Guardrail.** Decision rows stay out of `docs_fts`. In `docs_fts` they crowded
the main ranking in the stage 4 eval.

Superseded by ADR-079: decision records are removed.

### ADR-067 — Search by meaning is bge-small through fastembed, with chunked vectors and weighted fusion

**Decision.** `ctx find` fuses its word ranking with a ranking by meaning.
The model is `BAAI/bge-small-en-v1.5`, run by `fastembed`, with the bge query
prefix, every text embedded alone. A row longer than about `[search] chunk_chars`
is split into chunks, one float32 vector per chunk, stored as BLOBs in the
`vectors` table of `history.db`; a row scores by its best chunk. Rows below
`[search] min_similarity` cosine are left out. Fusion is
`1/(60 + word rank) + vector_weight/(60 + vector rank)`
(src/wscontext/index/embed.py:55-77, 210-272; src/wscontext/index/search.py:127-166).
Supersedes ADR-013 in part: sqlite-vec is not used.

**Implications.**
- `index/embed.py` is the one contract a runtime sits behind: `identity()`,
  `embed_rows(texts)`, `embed_query(text)`. A model fastembed runs is a settings
  change; another runtime is a new class behind the contract.
- `history.db` `meta` records the embedder's identity. When it differs from the
  settings, `embed_missing` drops all vectors and embeds again; word search
  keeps working meanwhile.
- Only `ctx find` (within `embed_budget_ms`), `ctx eval` and `ctx rebuild` embed.
  `refresh` and the hooks never do, so nothing on the hook path imports
  `fastembed`, `onnxruntime` or `numpy` (→ ADR-016).
- The model downloads once, by a detached worker, and is loaded from the local
  folder only. Until it is there, `ctx find` answers by words and flags
  `meaning-off`. Intel macOS has no runtime and stays on words.
- The briefs never use vectors.
- A new model is judged with `ctx eval`: the paraphrase score and the eval set
  show whether it helps. The gate is at least 10 of 15 paraphrases in the top 3
  and at least 3 more than words alone.
- `[search] semantic = false` gives word search alone, byte-identical to before.

**Guardrail.** `min_similarity` is 0.60 on purpose. bge-small's cosines for
unrelated queries (up to 0.63) overlap those of true paraphrases (0.53 to 0.65).
At 0.60, 1 of 10 unrelated queries still gets a hit found only by meaning.

Extended by ADR-071 to Windows on ARM.

Superseded in part by ADR-077 (how search by meaning and its model are
installed), ADR-078 (`[search]` values are fixed) and ADR-079 (no briefs but
the prompt brief).

Superseded by ADR-113: search by meaning is removed.

### ADR-068 — There is no Beta; stage 5 follows stage 4 and ends in the release

**Decision.** wscontext has one developer. The Beta milestone, a trial with a
second developer, is dropped. Supersedes ADR-029 in part: real use is measured
at Alpha only.

**Implications.**
- The release does not wait for team use.
- Sharing is tested between several clones, not by a real team. The
  release README has to say so.
- A benchmark run after Alpha is decided per stage.

### ADR-069 — Capture runs only where the repository is set up

**Decision.** A Claude Code hook or Git hook does nothing unless the repository
is set up. It is set up when the clone's Git config says
`wscontext.capture = on`, or when that key is unset and
`.wscontext/config.toml` is in the working tree. `ctx init` writes `on`;
`ctx uninstall` writes `off`.

**Implications.**
- A repository that is not set up gets no file, no log line and no brief
  (src/wscontext/capture/state.py:20-33,
  src/wscontext/capture/dispatch.py:82-91).
- A checkout of an old branch with no config file keeps capturing. A clone whose
  committed config stays after an uninstall does not capture.
- A store that already exists in such a repository is left alone. `ctx`
  commands answer from it, and keep an index and a call log in the Git
  directory.
- The graph and distill workers have no check of their own: `ctx` commands start
  them too, and the hooks that lead to them are checked.
- In a clone that is switched off, `SessionEnd` takes an open session off the
  active list. Nothing else is stored.

**Guardrail.** Do not add a second setup check elsewhere. `setup_state` is the
one place that decides.

Changed by ADR-094: the graph worker checks the setup state, with
`setup_state`.

### ADR-070 — `bin/ctx` is the one launcher on every system

**Decision.** `bin/ctx` (`sh`) is the launcher on every system. `bin/ctx.cmd`
finds Git's `sh` and hands over to `bin/ctx`, for PowerShell and `cmd`. The
stable launcher always starts `bin/ctx`. Git for Windows is required on Windows.

**Implications.**
- A change to the launcher is made in `bin/ctx` only.
- Supersedes ADR-022 in part: `bin/ctx.cmd` is no second launcher.
- Without Git, `bin/ctx.cmd` exits 0 for `hook` and `git-hook` calls and prints
  an error otherwise (bin/ctx.cmd).
- The stable launcher is an `sh` script, so PowerShell cannot start it.

### ADR-071 — There is no search by meaning on Windows on ARM

**Decision.** Windows on ARM installs neither `fastembed` nor `onnxruntime`,
through the same dependency marker as Intel Macs (pyproject.toml:14-15). An
Intel Python under emulation is not supported.

**Implications.**
- `ctx find` matches words only there and flags `meaning-off`.
- Extends ADR-067.

Superseded in part by ADR-077: without the runtime, `ctx find` answers by
words with no flag.

Superseded by ADR-113: search by meaning is removed.

### ADR-072 — Deleting captured data is a preview, then a token

**Decision.** `ctx uninstall` keeps the captured data. `ctx uninstall --data`
prints what would go and a token, and changes nothing.
`ctx uninstall --data --offer TOKEN` deletes.

**Implications.**
- The token changes when the captured data changes, and an old token is refused,
  as in `ctx import` (→ ADR-058).
- The preview says how many sessions are on no remote and are lost for good.

### ADR-073 — A complete uninstall deletes local data only

**Decision.** The deletion removes the store folder, the local wscontext refs
and a `.wscontext/config.toml` that Git does not track, in the worktree where
the command runs. It never contacts a remote.

**Implications.**
- Shared history on a remote and committed files stay. The wscontext block in
  `CLAUDE.md` is removed also when the file is committed.
- Other untracked files in `.wscontext/` are listed and left.
- Capture is switched off before anything is deleted, so no hook brings the
  store back.
- It refuses while a session is active or a worker holds a lock or claim. A
  session is active when it was used within `capture.stale_session_minutes`, so
  a crashed session does not block the deletion for ever.
- A fetch or push worker holds no lock and cannot be detected. A second run
  removes what it wrote back.
- Git keeps the unreachable objects until its own clean-up.

**Guardrail.** Nothing is deleted through a link.

### ADR-074 — Releases are a `release` branch that moves only to a tagged version

**Decision.** `master` is for work. `release` moves only to a tagged version.
The README installs from `tdsgh/wscontext@release`.

**Implications.**
- A commit on `master` alone is no update for a user.
- An installed plugin takes a release only when the version in
  `.claude-plugin/plugin.json` changes.
- The plugin's source in `marketplace.json` stays `"./"`, so an install from a
  local folder works.
- The team settings block pins `"ref": "release"`.

### ADR-075 — A commit links to the sessions that made it or have uncommitted edits in it

**Decision.** A commit gets an `AI-Session` trailer for the session that makes
it, when that session is active in a worktree of this clone, and for each
session with an uncommitted edit of a file in the commit
(src/wscontext/githooks/handlers.py:84-102). `state/edits.json` lists those
edits per worktree, with the session and the time
(src/wscontext/capture/handlers.py:106-124,
src/wscontext/capture/state.py:44-47).

**Implications.**
- A session that is only open gets no link.
- A session that has ended keeps its entries, so a person's later commit of its
  edits is linked.
- After a commit, an edit of a file with no change left is taken off the list.
  An edit that is already committed never links the next commit of that file.
- During a merge, only files that differ from both sides count
  (src/wscontext/githooks/handlers.py:62-81).
- Files held in a stash or by `--autostash` stay listed
  (src/wscontext/githooks/handlers.py:147-199).
- `ctx forget` takes the session off the list.
- `acceptance/commit_links.py` applies the same function to past commits.
- No link: a file changed only by a shell command and then committed outside
  Claude Code; a link lost by `git reset --soft` and a new commit by a person.
- A false link stays possible: after a thrown-away edit; after an aborted
  rebase or merge, or one whose commits Git all drops; after a conflict solved
  during `git am`, or during a `cherry-pick` that ends with the current side
  unchanged; for files of an old stash.

**Guardrail.** Links are never guessed from time.

### ADR-076 — The adapter also reads `CLAUDE_CODE_SESSION_ID`

**Decision.** `calling_session()` returns the session whose shell tool runs a
process, from `CLAUDE_CODE_SESSION_ID`, which Git passes on to its hooks. With
`config_dir()`, it is all that application code reads from the environment
(src/wscontext/adapters/claude_home.py:14-23).

**Implications.**
- The rule is in root `CLAUDE.md` § Cross-cutting rules.
- A subagent's shell has the ID of its parent session.
- The Git hooks and the `ctx` call log use it (ADR-075, ADR-087).

### ADR-077 — Search by meaning is an optional group plus a marker file

**Decision.** `fastembed`, `onnxruntime` and `numpy` are the optional group
`meaning` (pyproject.toml:14-22). The file `meaning` in the plugin data folder
makes the launcher add the group to every build. `ctx meaning add` and
`ctx meaning remove` are the one step (bin/ctx:9-12, 32-48;
src/wscontext/cli/meaning.py).

**Implications.**
- The normal install has no embedding runtime. `ctx find` then answers by
  words, with no flag and no note (src/wscontext/cli/find.py:47-53).
- The marker survives a plugin update.
- `ctx meaning add` downloads the model. Nothing else downloads it. With the
  runtime and no model, `ctx find` flags `meaning-off` and names the command.
- A failed build leaves the marker as it was and the old environment in use.
- The launcher does the build, because Windows cannot replace `ctx.exe` while it
  runs.

Superseded by ADR-109 from the next release: search by meaning is removed.
0.11.0 still ships it, as described here.

Superseded by ADR-113: search by meaning is removed in 0.12.0.

### ADR-078 — Six settings are read; every other value is fixed

**Decision.** A settings file can change `redaction.extra_patterns`,
`sync.remote`, `retention.raw_days`, `capture.tool_result_max_chars`,
`retrieval.prompt_brief` and `graph.exclude`
(src/wscontext/config.py:7-9). The config dataclasses hold every other value.

**Implications.**
- The names are those of 0.7.0, so an old file keeps working. Anything else in
  it is ignored without a log line.
- `ctx doctor` names the ignored settings, the changed ones first.
- A file with `[retrieval] enabled = false` keeps the prompt brief off
  (src/wscontext/config.py:124-128). Search stays on.
- Tests pass other fixed values in through the dataclasses
  (tests/conftest.py, `fixed_values`).

Changed by ADR-095: there is a seventh setting, `graph.plan_hint`.

Changed by ADR-107: there is an eighth setting, `graph.commit_notice`.

Changed by ADR-112: `graph.plan_hint` is not read any more.

### ADR-079 — The session-start brief, document search and decision records are removed

**Decision.** wscontext has no `SessionStart` brief, no index of Markdown
documents and no distiller. No part of it starts `claude`.

**Implications.**
- `ctx brief`, `ctx decisions` and `ctx distill` exit 2 and say "removed in
  0.8.0" (src/wscontext/cli/main.py:39-44, 146-154).
- The prompt brief and the notices stay.
- Stored decision records stay in the history and are not read. `ctx forget` and
  `ctx uninstall --data` delete them by path, and history exchange carries them
  as files. `ctx show <decision id>` names the file
  (src/wscontext/cli/show.py:94-105).
- Files in `.wscontext/decisions/` are never touched.
- Pending `distill-spend` and `distill-failed` notices of 0.7.0 are dropped, not
  shown
  (src/wscontext/store/notices.py:13).
- A changed index schema rebuilds the index by itself; nothing is migrated
  (src/wscontext/index/db.py:8).

### ADR-080 — Developer views are under `ctx dev`

**Decision.** `ctx dev eval` and `ctx dev stats <view>` are developer tools
(src/wscontext/cli/main.py:37-38). `ctx --help` does not list them. `ctx stats`
is one screen (src/wscontext/cli/stats.py).

**Implications.**
- `ctx eval` and `ctx stats <view>` exit 2 and name the new place.
- `ctx --help` shows the everyday commands, then the special cases
  (src/wscontext/cli/main.py:15-34).

### ADR-081 — One function decides whether a session had a prompt

**Decision.** A prompt is counted by `count_prompts` in the transcript adapter.
Claude Code's own `/clear` line does not count
(src/wscontext/adapters/claude_code.py:104-114). Readers ask `had_prompt`
(src/wscontext/cli/data.py:135-153).

**Implications.**
- A session with no prompt is left out of lists, search, the prompt brief, the
  import offer and counts. It is still stored and shared, and `ctx show` opens
  it.
- A finished record holds the count in `prompts`, with no schema change. For a
  record without it, the stored transcript decides.
- The capture worker and the importer call the adapter directly.

### ADR-082 — Unknown transcript entries are found when asked, not at capture

**Decision.** `ctx doctor` and `ctx stats` read the stored copies of at most 20
sessions written in the past 14 days, subagents included
(src/wscontext/stats/data.py:100, 239-265).

**Implications.**
- The warning goes away by itself after an update that knows the kinds.
- The stored copy keeps an unknown entry.
- A transcript of an unknown major version counts as unknown as a whole
  (src/wscontext/adapters/claude_code.py:223-263).

### ADR-083 — A "no" in `ctx init` has its own list

**Decision.** `state/import.json` holds `asked_sessions`: sessions that
`ctx init` asked about and got a "no" for
(src/wscontext/capture/importer.py:117-129).

**Implications.**
- It changes only what `ctx init` asks. `ctx import` still offers these
  sessions.
- The declined list of `ctx import` is separate and unchanged.
- `ctx init` asks only in a terminal. Elsewhere it prints a yes command and a
  `--not-now` command, and adds nothing
  (src/wscontext/cli/init.py:177-200).
- The end of input is not remembered.

### ADR-084 — The benchmark's off side runs without the plugin and without the store

**Decision.** `acceptance/benchmark.py` runs its off arm with the plugin
disabled, no wscontext block, no store, ref or Git hooks, and no `AI-Session`
lines in the history.

**Implications.**
- The product has no switch for it.
- Both arms are measured from Claude Code's own transcript, read through the
  adapter.
- Reports with another off side do not compare.

### ADR-085 — Windows is not checked in stage 6

**Decision.** 0.8.0 is not tested on Windows. The code keeps the portability
rules, and the guard test stays.

**Implications.**
- The README and the changelog say so, and that 0.7.0 was tested there.
- Adding search by meaning on Windows is unproven.

### ADR-086 — Search by meaning is added for the whole machine

**Decision.** `ctx meaning add` installs it for every repository on the machine.
No setting turns it on for one repository.

**Implications.**
- The command needs no repository and is not in the call log
  (src/wscontext/cli/main.py:53-54).

Superseded by ADR-113: search by meaning is removed.

### ADR-087 — A `ctx` call from Claude's shell counts as Claude's

**Decision.** A line of the call log carries the ID of the session whose shell
ran the call (src/wscontext/cli/main.py:85-99). `ctx stats` counts a call with
a session as Claude's, and every other call as the user's
(src/wscontext/stats/screen.py:52-53).

**Implications.**
- A call inside a loop or script that Claude runs counts as Claude's, although
  the hook does not see it.
- Older log lines keep their old meaning.
- `ctx dev stats` adoption figures read the session records, which only the hook
  fills, so they can show less use than `ctx stats`.
- A call can count twice when its shell command runs for more than 60 seconds
  after it and the shell changed its text.

### ADR-088 — The longer copy still wins a history merge

**Decision.** 0.8.0 keeps the merge rule: at one path the larger blob wins, and
a finished session record wins over an unfinished one
(src/wscontext/history/branch.py:209-241). This corrects ADR-062: a raw copy
only grows under the same version and settings.

**Implications.**
- A newer, smaller copy of a shared session can lose against an older one. The
  session record stays correct.
- It needs sharing, a session shared before the update or before a lower
  `capture.tool_result_max_chars`, that goes on after it, a smaller new copy
  and a second clone.
- The change of the rule is in
  [roadmap.md](roadmap.md#later-the-changed-copy-wins-a-merge).

### ADR-089 — Claude is told what `ctx` holds, not to run it

**Decision.** The CLAUDE.md block and the `ctx` skill say what `ctx` holds, and
that its results are history: code and documents win
(src/wscontext/cli/init.py:31-39, skills/ctx/SKILL.md).

**Implications.**
- No block, skill, message or file of the plugin names another plugin.
- `ctx doctor` says when the block is an older one, and `ctx init` replaces it.

### ADR-090 — The plan hint comes when Claude writes the plan file

**Decision.** The hint runs after `Write` and `Edit` of a Markdown file, not on
`ExitPlanMode`. A Markdown file is a plan when the session is in plan mode, the
file is in Claude Code's `plans` folder, or its name contains `plan`, in any
case (src/wscontext/capture/plan_hint.py:25-37).

**Implications.**
- The hint reaches Claude before the user is asked to approve the plan.
- `/plan` in Claude Code works as without the plugin.
- A plan written in any other way, for example by a shell command, gets no hint.
- A plan file gets at most one hint in a session. An edit that gave no hint
  leaves no mark (src/wscontext/capture/handlers.py:168-191).

**Guardrail.** Do not add a hook on `ExitPlanMode`: a plugin hook on it stops
`/plan` from opening the plan sidebar.

Superseded by ADR-112: the plan hint is removed.

### ADR-091 — A second `PostToolUse` entry waits for its answer

**Decision.** `hooks.json` has a second `PostToolUse` entry that Claude Code
waits for, with one handler for `Write` and one for `Edit`, both for `*.md`
files only (hooks/hooks.json:34-47). The async entry for all tools stays and
does the capture.

**Implications.**
- Claude waits for this hook after it writes or edits a Markdown file. Other
  tools and other files are not slower.
- The waiting entry counts no tool call.
- The two handler commands end in `Write` and `Edit`, so that they differ. The
  word is not read.

Superseded by ADR-112: the plan hint is removed.

### ADR-092 — Each call keeps what it goes through

**Decision.** The graph stores the path before a called name (`calls.via`) and
the local names each import creates. A call is a link to a file only when its
first name means an import of that file
(src/wscontext/graph/query.py:228-274). The graph format is 4.

**Implications.**
- A call to a package or the standard library is no link to an own definition of
  the same name.
- Calls through `self` or a variable are no link to another file.
- Variables are not tracked: one with the name of an import counts as that
  import.
- No call links are found for a Rust full path without `use`, or for
  `export … from`.
- Each language part fills both fields. A graph of an older format is rebuilt.

### ADR-093 — One ranking serves the change map and the plan hint

**Decision.** `graph/rank.py` ranks the files for `ctx map` and for the hint.
The hint is the top of the same list with a higher bar. The module and what it
imports use the standard library only.

**Implications.**
- The map and the hint agree.
- The hook path imports only the graph modules that use the standard library.
  Tree-sitter and the language parts never load in a hook.
- The values are fixed numbers in the code
  (src/wscontext/graph/rank.py:16-27). `acceptance/map_replay.py` checks them
  against finished plans.

**Guardrail.** Change a ranking value only together with a replay run.

Superseded in part by ADR-112: there is no hint. The ranking serves `ctx map` only.

### ADR-094 — The graph worker starts without being asked

**Decision.** The worker starts after every commit, branch switch, merge and
rebase, after `ctx init`, and at a session start when the graph is missing or has
another format. All starts share one claim file
(src/wscontext/graph/start.py:30-59).

**Implications.**
- A repository that updates from 0.8.0 gets its graph at the next session start,
  with no `ctx init`.
- At most one worker is waiting. A running worker looks at `HEAD` after it gives
  up the claim, and refreshes again when a commit came in.
- The worker does nothing where capture is not on
  (src/wscontext/graph/worker.py:24-26).
- A graph command waits for a build by another process: within its query budget
  for a first build, at most 1 second when a finished graph is being refreshed
  (src/wscontext/cli/data.py:164-195).
- `git am` and `git reset` start no worker.

### ADR-095 — `graph.plan_hint` switches the hint, on by default

**Decision.** `[graph] plan_hint` is a setting. An old settings file with
`[retrieval] enabled = false` keeps the hint off too
(src/wscontext/config.py:122-126).

**Implications.**
- A user who had switched all of retrieval off gets no new text after an update.
- `ctx init` writes the line into a new settings file. It keeps an existing file.

Superseded in part by ADR-109 from the next release: the hint is off by default.
0.11.0 still ships it on.

Superseded by ADR-112: the setting is removed.

### ADR-096 — `ctx map` replaces `ctx code` and `ctx impact`

**Decision.** `ctx map <file>...` is the one command on the code graph beside
`ctx why`. `ctx code` and `ctx impact` exit 2 and name 0.9.0 and `ctx map`
(src/wscontext/cli/main.py:38-46).

**Implications.**
- `ctx map` takes files, not folders or names.
- Where a name is defined is left to Claude's own search. `ctx why <file>#<name>`
  still shows the sessions behind it.
- Calls of the removed commands in an old log still count in `ctx stats`.

### ADR-097 — The transcript adapter returns the user's words

**Decision.** `user_words` in the adapter returns each sentence the user typed
and each question the user answered, whole, with its time
(src/wscontext/adapters/claude_code.py:569-608). Nothing else reads a transcript
for this.

**Implications.**
- `origin` says who wrote a line. The text decides only where a line has no
  `origin`; an interrupted request is left out in both cases
  (src/wscontext/adapters/claude_code.py:136-142).
- Sentences sent while Claude was working count.
- Automatic messages, slash commands, refused questions and pasted blocks are
  left out. Subagent transcripts are not read for this.
- A turn whose prompt is automatic is marked, and `ctx why` does not show it
  (src/wscontext/cli/why.py:124).

### ADR-098 — A commit's reason is chosen by the words it shares with the commit

**Decision.** The reason of a commit is at most two quotes of the user's words.
They are the ones that share the most with the commit's message and paths,
corrected for the length of the quote. When none shares enough, there is no
reason (src/wscontext/index/reasons.py:158-181, 209-231). No model is called.

**Implications.**
- The words belong to a commit, not to a file or a line.
- The words come from a time window that ends at the commit's author date and
  starts at the session's previous commit
  (src/wscontext/index/build.py:396-403, 406-460). An amend or a rebase keeps
  that date. An earlier version of the commit is no previous commit, else the
  window would be empty.
- Commits of one session within 60 seconds of each other share the window.
- When several sessions took part, each has its own window, and the best words of
  all of them are used. An imported session counts only for the commits it is
  linked to.
- Only a commit with a checkpoint gets a reason. A commit known only by its
  `AI-Session` line gets none.
- A change to the rule or its values raises `RULE_VERSION`, and every reason is
  chosen again (src/wscontext/index/reasons.py:17).

### ADR-099 — Reasons are kept in the search index, in tables of their own

**Decision.** Reasons are in two tables of `index/history.db`
(src/wscontext/index/db.py:36-45). Every writer connection creates them, and the
index schema version stays 8.

**Implications.**
- An update keeps the vectors of search by meaning.
- The tables are derived. Nothing is shared, and `ctx rebuild` makes them again.
- `ctx forget` removes the quotes of its session
  (src/wscontext/index/build.py:139).
- A read-only reader of an index without the tables gets no reason
  (src/wscontext/index/reasons.py:234-248).

**Guardrail.** A change to these tables does not raise the schema version: a new
version deletes the vectors.

Changed by ADR-113: an index has no vectors. A new schema version still builds the
whole index again.

### ADR-100 — The history hint is not built

**Decision.** wscontext adds no history on its own when Claude changes code.
`ctx why` is the one place that shows a reason. The hint of
[wscontext-phase-8.md](hist/wscontext-phase-8.md) § 7 missed the first limit of the
check in § 4 ([roadmap-0.11.0.md](hist/roadmap-0.11.0.md#stage-8--history-without-asking)).

**Implications.**
- There is no hook for it and no setting `retrieval.history_hint`.
- In the check, a reason was nearly always about another part of its commit.
  Anything that shows a reason next to one file or line has this limit.
- A second try needs a new check on 40 new cases. The rule is not changed and run
  again on the same cases.

**Guardrail.** Do not build the hint without a check that meets the limits of
§ 4.

### ADR-101 — A removed name is found by text, not by parsing

**Decision.** A name is gone when three things are true. A removed line has it.
No added line and no code file has it. A Markdown document writes it as code. It
must look like a name: it has an underscore, inner capitals or leading dashes, or
the removed line defines it with a word such as `def`, `class` or `fn`. A deleted
file counts by its full path (src/wscontext/graph/documents.py:84-144, 178-183).

**Implications.**
- It works for code in any language, with no parser.
- Code is every file except `.md`, `.markdown`, `.mdx`, `.rst` and `.adoc`. A
  name that any such file still has, in a comment or a test too, is not gone.
- A function that moved to another file is not gone.
- A removed name that is an ordinary word is missed, unless the removed line
  defines it.
- A name counts in a document only between backticks or in a code block. A file
  path counts anywhere.
- `acceptance/document_replay.py` checks the rule against past commits
  ([developing.md](developing.md#removed-names)).

### ADR-102 — One module serves `ctx after` and the commit notice

**Decision.** `graph/documents.py` finds the removed names for both. It uses the
standard library and Git only, and compares two states of the repository.

**Implications.**
- A range is judged by its end: a name that was removed and put back is not gone.
- The module is on the hook path, so it imports no package from outside the
  standard library.
- It also holds the search for file names in a text, which the plan hint uses
  (src/wscontext/graph/documents.py:274-306).

Changed by ADR-112: the plan hint is removed. `ctx after` still uses the search for
file names.

### ADR-103 — Documents that record the past are known by their path

**Decision.** A document records the past when a folder name, or the file name
without its suffix, is `changelog`, `history`, `hist`, `archive`, `adr`,
`decisions`, `news` or `roadmap` (src/wscontext/graph/documents.py:19-22, 55-59).

**Implications.**
- `ctx after` and the commit notice do not list such a document. `ctx after` says
  how many it left out.
- There is no setting for more words. A project with other names can only switch
  the notice off.

Extended by ADR-114: a plan is such a document too.

### ADR-104 — The commit notice is printed by `post-commit`, on its error output

**Decision.** The Git hook `post-commit` prints the notice to stderr. No Claude
Code hook takes part (src/wscontext/githooks/handlers.py:244-296).

**Implications.**
- A person and Claude read the same lines in the output of `git commit`, also for
  a commit made outside Claude Code.
- The notice comes after the commit, so it cannot block or change it.
- The `post-commit` hook file lets stderr through, as `pre-push` does. The other
  hook files discard both outputs.
- A hook file or a pasted line that discards stderr gives no notice, and nothing
  is remembered as reported (src/wscontext/githooks/handlers.py:234-241).

**Guardrail.** Do not move the notice into a Claude Code hook: it would miss the
commits of a person.

### ADR-105 — A session start renews the `post-commit` file

**Decision.** `SessionStart` updates a `post-commit` hook file of 0.10.0 or older,
so that it lets stderr through. It changes only a file with the wscontext mark,
and only its redirect (src/wscontext/githooks/install.py:137-152).

**Implications.**
- Nobody has to run `ctx init` after an update.
- The same step replaces the stable launcher of 0.10.0 or older (→ ADR-106).
- In a repository with its own hooks folder (`core.hooksPath`) nothing is
  changed. `ctx doctor` gives the new line to paste.

**Guardrail.** Do not edit a hook file that has no wscontext mark.

### ADR-106 — The stable launcher ends a Git-hook call without a word when the plugin is gone

**Decision.** The stable launcher exits 0, and prints nothing, for every
`git-hook` call when the plugin's `bin/ctx` is not there
(src/wscontext/githooks/install.py:24-31). This is one test in a launcher, an
exception to the guardrail of ADR-022.

**Implications.**
- Uninstalling the plugin does not remove the Git hooks. `ctx uninstall` does, in
  each repository.
- A default uninstall also deletes the launcher, and the hook files then do
  nothing. The test is for a launcher that stayed, for example after
  `claude plugin uninstall --keep-data`.
- Without it, every commit and every push would print shell errors then, because
  `post-commit` and `pre-push` let stderr through (→ ADR-104).
- Every other call goes to the plugin launcher and reports the error.
- `ctx init` writes this launcher. A session start replaces a launcher that is
  byte for byte the one of 0.10.0.

**Guardrail.** The launcher holds this one test and no other logic.

### ADR-107 — `graph.commit_notice` switches the notice, on by default

**Decision.** `[graph] commit_notice` is a setting. An old settings file with
`[retrieval] enabled = false` keeps the notice off, as for the plan hint
(src/wscontext/config.py:124-128).

**Implications.**
- A file can now change eight settings (src/wscontext/config.py:8-10).
- `ctx init` writes the line into a new settings file. It keeps an existing file.
- The setting does not change `ctx after`.

Changed by ADR-112: there is no plan hint, and a file can change seven settings.

### ADR-108 — There is no list of decisions

**Decision.** wscontext does not list the decisions made in the sessions behind a
change. `ctx after` lists documents only. The list of
[wscontext-phase-9.md](hist/wscontext-phase-9.md) § 6 missed the first limit of the
check in § 7 ([roadmap-0.11.0.md](hist/roadmap-0.11.0.md#stage-9--after-the-change)).

**Implications.**
- Of 96 entries 40 are decisions (42%). The limit was half.
- 7 decisions are in no document. The second limit, at least 3 such decisions
  that the user wants written down, was not checked: the user did not review them.
- `ctx show` has no `--at` option.
- The `ctx` skill asks Claude to propose what to write down from the open session
  (skills/ctx/SKILL.md).

**Guardrail.** Do not build the list without a new check that meets the limits of
§ 7.

### ADR-109 — No extra help was shown beside kit documents; parts are switched by fixed rules

**Decision.** In a repository that already has claude-kit documents, the comparison
of stage 11 showed no extra help from wscontext, for code changes or for
questions, none from running the build with claude-kit on top of it, and no harm.
In the next release the plan hint is off by default, the commit notice leaves out plans,
and search by meaning is removed. The first-prompt brief stays on and the change
map stays. Sharing is not decided. The numbers are in
[roadmap-0.11.0.md](hist/roadmap-0.11.0.md#stage-11--proof).

**Implications.**
- The result does not cover a repository without such documents. That case was not
  measured.
- None of the changes is built. 0.11.0 ships the plan hint on and `ctx meaning add`.
- The brief stays on by the user's decision of 2026-12-27, made before the first
  paid run, that questions in ordinary words count. This departs from § 7 of
  [wscontext-phase-11.md](hist/wscontext-phase-11.md), where the brief fails.
- When search by meaning is removed, ADR-067, ADR-071 and ADR-086 no longer
  apply.
- The plan hint reacts only to `Write` and `Edit` (hooks/hooks.json:47). An edit
  of a plan through the shell gets no hint. The next release has this fault to
  fix.
- No new feature is planned before the user decides about the future of
  wscontext.

**Guardrail.** Do not read this as "wscontext does not help": all setups had the kit
documents, and it was one run of each of 14 tasks in one repository.

Superseded in part by ADR-112: the plan hint is removed, not off by default.

### ADR-110 — The proof is its own script with three setups; its data is local

**Decision.** `acceptance/proof.py` compares documents only, wscontext, and
wscontext with claude-kit, and uses the functions of `acceptance/benchmark.py`.
The benchmark keeps its two setups. Tasks, tests, answers, session copies and
reports live in `eval/proof/`, which Git ignores.

**Implications.**
- Older benchmark reports still compare.
- Committed files name no private repository and no task that tells one. They say
  "a Python repository" and "a Rust and TypeScript repository".
- The paths of the private repository are in `eval/proof/project.toml`.
- Without `eval/proof/` the comparison cannot be run again.

### ADR-111 — The replay passed, so planning with the past is built in claude-kit

**Decision.** The replay of stage 12 passed its limits: a check of a finished plan
against the past gave useful additions for all 3 features. claude-kit gets a
planning step that uses wscontext (stage 14), after the clean-up of stage 13. The
numbers are in [roadmap.md](roadmap.md#result-2026-12-28).

**Implications.**
- Stage 15, related decisions before a description is written, is built only if
  stage 14 helps.
- wscontext is also for repositories with kit documents: the documents held the
  facts, but not what they mean for the plan. Repositories without documents were
  not tested.
- The result depends on two readings of the limits that were chosen after the
  runs. With either stricter reading it does not pass.
- The result does not show how much the step helps.
- The replay searched by words only, so it does not depend on search by meaning.

**Guardrail.** Do not read this as "the documents alone would have missed these
additions": no run without wscontext was made.

Superseded in part by ADR-115: the planning step of claude-kit names no
wscontext. wscontext brings the search and the check.

### ADR-112 — The plan hint is removed

**Decision.** wscontext has no plan hint. No hook makes Claude wait after it
writes or edits a file, and `graph/rank.py` has no list of strong suggestions.
This replaces ADR-090, ADR-091 and ADR-095, and the parts of ADR-093 and
ADR-109 about the hint.

**Implications.**
- `ctx map <file>...` gives the files. Its files, tests and their order are as
  before.
- `graph.plan_hint` has no effect. `ctx init` does not write it, and
  `ctx doctor` names it with 0.12.0 (src/wscontext/cli/doctor.py:263-280).
- An old `[retrieval] enabled = false` still keeps the commit notice and the
  prompt brief off (src/wscontext/config.py:124-128).
- A `PlanHint` call from a session that was open during the update exits 0,
  prints nothing and logs nothing.
- `plan_hints` in a session record is only read and kept
  (src/wscontext/store/records.py:64-65). Nothing counts or shows it, and
  `ctx stats --json` has no `plan_hints`.

**Reasoning.** [design-rationale.md § Why the plan hint was removed](design-rationale.md#why-the-plan-hint-was-removed)

### ADR-113 — Search by meaning is removed

**Decision.** `ctx find` searches by words only. wscontext has no embedding
runtime, search model, `[search]` value or command for meaning. Opening the index
for writing drops the `vectors` table and the `embedder` row of `meta`
(src/wscontext/index/db.py:30-35, 101-102). The `meaning` marker file in the
plugin data folder is ignored and stays. This replaces ADR-067, ADR-071, ADR-077
and ADR-086, and the vector part of ADR-013.

**Implications.**
- `ctx meaning` exits 2 and names 0.12.0 (src/wscontext/cli/main.py:47).
- The update itself removes the packages: the launcher's `uv sync` takes out what
  `uv.lock` no longer asks for. No command is needed.
- The index schema version stays 8, so the index is not built again and the
  reasons stay.
- The downloaded model is not deleted. The
  [changelog](../CHANGELOG.md) says where it is.
- A user who goes back to 0.11.0 gets search by meaning again, through the
  marker.
- `ctx find --json` has no `by_meaning`, and `ctx rebuild --json` has no
  `meaning`.
- The search check keeps its questions in other words, as a measure without a
  limit (src/wscontext/cli/eval.py:1-10).

**Guardrail.** Keep the drop of `vectors`: `ctx forget` does not clean a table that is left behind.

**Reasoning.** [design-rationale.md § Why search by meaning was removed](design-rationale.md#why-search-by-meaning-was-removed)

### ADR-114 — A plan counts as a document that records the past

**Decision.** A document records the past also when a folder name, or the file
name without its suffix, has the word `plan` or `plans`. A word ends at anything
that is not a letter (src/wscontext/graph/documents.py:19-22, 55-59). This extends
ADR-103.

**Implications.**
- The commit notice and `ctx after` do not list a plan. `ctx after` counts it
  among the documents it left out.
- `build-plan-api.md`, `plans/api.md`, `plan2.md` and `my_plan.md` are plans.
  `explanation.md`, `planets.md` and `buildPlan.md` are not.
- A plan that is not built yet and names something that is gone gets no warning.
- There is no setting for it.

**Reasoning.** [design-rationale.md § Why plans count as documents about the past](design-rationale.md#why-plans-count-as-documents-about-the-past)

### ADR-115 — wscontext extends claude-kit through one hidden skill

**Decision.** claude-kit has four fixed moments, `before-plan`, `plan-ready`,
`before-docs` and `after-docs`, and asks every skill whose name, without the
plugin's prefix, is `kit-extension`. It names no extension. wscontext brings one
such skill for all moments (skills/kit-extension/SKILL.md). This replaces the
part of ADR-111 that puts the step into the kit.

**Implications.**
- The kit finds an extension by its name, not by its description.
- The kit names neither wscontext nor `ctx`. The checks of stage 10 are part of
  wscontext.
- The skill is hidden from the `/` menu. Every session pays for one description
  of at most 300 characters, also without the kit.
- An answer is `nothing to say`, `failed: <reason>`, or parts that the kit writes
  into the plan (skills/kit-extension/answer.md). The extension changes no file.
- The extension decides that a plan was already checked. A check that failed does
  not count as done.
- A failed check is noted in the section "From the past" of the plan, so it
  differs from "nothing found". When `ctx dev ready` itself fails, only the final
  message names it.
- Both new versions are needed. With claude-kit 0.5.0 and wscontext 0.12.0 or
  older, a plan is written without the checks.

**Guardrail.** Do not rename the skill, and do not name wscontext in the kit.

### ADR-116 — The check against the past runs in an agent of its own

**Decision.** The search before a plan is written and the check of a finished
plan each run in a separate `general-purpose` agent. The session that wrote the
plan does not check its own work.

**Implications.**
- The skill runs in the session. It asks whether wscontext is ready before it
  starts an agent, so a clone that is not set up pays for none.
- The answers of `ctx` stay out of the conversation of the session.
- `before-docs` and `after-docs` run no agent.
- claude-kit no longer has the rule that its optional checks never run in an
  agent.
- The agent is told to change no file. No Claude Code setting enforces it.

**Guardrail.** Do not move the search into the session, and do not add the
session's view of the plan to the agent's prompt.

### ADR-117 — `ctx dev ready` and `ctx after --from` serve the extension

**Decision.** `ctx dev ready` says whether wscontext may be asked in a clone.
`ctx after --from <commit>` lists the documents for everything since a commit,
changes that are not committed too. Neither is in the help.

**Implications.**
- They take the place of the script that claude-kit had, and of its temporary
  commit.
- `ctx dev ready` writes nothing and is not logged. Outside Git it says `off`. A
  repository that Git cannot read is a failure (src/wscontext/cli/main.py:185-192).
- `--from` adds a hash of each listed document. The report uses it to tell which
  documents were corrected.
- `--from` counts as `after` in the statistics.
- `--f` is no longer a short form of `--full` on `ctx after`.
- `ctx --help` and `ctx after --help` do not change.

### ADR-118 — The report on build plans reads stored sessions, and shows what it cannot tell as unknown

**Decision.** `ctx dev stats plans` is built from the stored sessions and the plan
files alone. What it cannot tell is `unknown`, never 0.

**Implications.**
- Nothing new is recorded in the background. It uses no model and writes nothing
  in the repositories that it reports on.
- `--repo PATH`, given once or more, names other repositories. No repository name
  is kept in a file.
- The form of the section "From the past" is shared by
  skills/kit-extension/answer.md and src/wscontext/stats/plans.py. Change them
  together.
- It shows what was suggested and what was accepted. It does not say whether a
  plan became better, or what a check missed.
