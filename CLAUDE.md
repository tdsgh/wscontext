<!-- kit:core/CLAUDE.root v1 -->
# wscontext — orientation for Claude Code

A local harness for Claude Code that captures agent sessions, links them to Git
commits, indexes them alongside a code graph, and gives the agent one search
tool (`ctx`) over both. Stages 1 to 10 and the import stage are built. The current
release is 0.11.0 (stage 9); stage 10 changed claude-kit only.
The system itself is described in
[docs/architecture.md](docs/architecture.md).

This file owns the rules that hold everywhere in this repo. Subtrees
(none yet) each have a `CLAUDE.md` that adds rules for that subtree and does
not repeat these. Precedence and conflict handling:
[.claude/rules/kit-precedence.md](.claude/rules/kit-precedence.md).

## Project facts

Skills and agents read these by slot name. Change a value freely; keep the slot
names.

| Slot | Value |
|---|---|
| Docs dir | `docs/` |
| Build plans | `docs/build-plan-*.md` |
| Test command | `.venv/bin/pytest` |
| Subtrees | none yet |
| Python version | `3.13` |
| Venv | `.venv` |
| Config loader | `wscontext.config.load_config()` |
| Config file | `.wscontext/config.toml` |
| Secret field type | `SecretStr` |
| Test paths | `tests/` |
| Test fakes | `tests/conftest.py` (`git_repo`, `shared_remote`, `run_git`, `put_store_file`, `branch_blob`, `set_identity`, `git_sh`, `script_command`, `sh_path`, `fixed_values`); `tests/cli/cli_support.py`, `tests/capture/support.py`, `tests/githooks/githook_support.py`; recorded inputs in `tests/fixtures/` |

## Non-negotiable rules

The bullets tagged **(non-negotiable)** under Cross-cutting rules below and in
`.claude/rules/kit-*.md`, plus everything under Execution guardrails. They hold
in every subtree and no subtree file can override them.

## Cross-cutting rules

Rules here apply repo-wide. Where a subtree or an ADR owns the details, point at
it instead of restating them — `→ ADR-0NN` refers to
[docs/adr.md](docs/adr.md).

- Code reachable from a hook entrypoint imports only the standard library and
  always exits 0 within its time budget (→ ADR-009, ADR-016). *(non-negotiable)*
- Everything written to the store or a log passes through the redactor first
  (→ ADR-006). *(non-negotiable)*
- Read Claude Code transcripts only through an adapter (→ ADR-002).
- Push the history ref only from the `pre-push` hook and `ctx sync`
  (→ ADR-008).
- `src/wscontext/adapters/claude_home.py` reads `CLAUDE_CONFIG_DIR` for the
  Claude Code folder and `CLAUDE_CODE_SESSION_ID` for the session that runs a
  command. Nothing else in application code reads the
  environment. Root-level exception to `kit-python-config.md`.
- No POSIX-only calls in application code; shell stays in the plugin launchers
  (`bin/ctx`, `bin/ctx.cmd`), the stable launcher `ctx init` writes and the
  Git-hook shims (→ ADR-020, ADR-022).
- Put launcher logic in `bin/ctx` only, except the plugin-gone test in the
  stable launcher (→ ADR-106). `bin/ctx.cmd` only finds Git's `sh` and
  hands over to `bin/ctx` (→ ADR-070).

## Test gates

- During a step, an agent runs only the tests of the code it changes. It does not
  run the full suite.
- At the end of a step that changes code, the session runs the full suite once.
- Run an acceptance scenario at the end of a step only when the step changes what
  that scenario covers.
- When a step changes timing-sensitive code — locks, concurrent writers,
  history merge or compare-and-swap, detached workers, hooks under a time
  budget, retries — also run the changed and affected test files 5 more times
  and name the reason in the gate report.
- After a step that changes only documents, run only the tests that read them.
- At the end of a stage, run everything once: the full suite, the repeats, all free
  acceptance scripts, and Linux.
- Run nothing else heavy next to a timing-sensitive check.
- A test that fails and then passes on a rerun makes the gate red. Investigate
  it as a flake.
- The suite fails on any warning (`filterwarnings = ["error"]`). A run that
  adds a warning is red. Fix a warning at its source; a `filterwarnings` entry
  is narrow and carries a comment naming the reason.

## Command index

| I want to... | See |
|---|---|
| Understand the system as a whole | [docs/architecture.md](docs/architecture.md) |
| Understand what wscontext does for a developer | [docs/what-wscontext-does.md](docs/what-wscontext-does.md) |
| Check what's already been decided | [docs/adr.md](docs/adr.md) |
| Run the tests | `.venv/bin/pytest`; gates in [Test gates](#test-gates) |
| Install the plugin | [README.md](README.md) § Install and get a first answer |
| Try a plugin change, test on Linux, run acceptance or the benchmark | [docs/developing.md](docs/developing.md) |
| Understand why a decision was taken | [docs/design-rationale.md](docs/design-rationale.md) |
| See the stages after 0.7.0 and how to run one | [docs/roadmap.md](docs/roadmap.md) (draft) |
| See the finished stages, up to 0.7.0 | [docs/hist/roadmap-0.7.0.md](docs/hist/roadmap-0.7.0.md) |
| Read a stage's requirements | Finished stages, up to stage 9, are in [docs/hist/](docs/hist/). Stage 10, built in claude-kit: [docs/wscontext-phase-10.md](docs/wscontext-phase-10.md). Later stages are listed in [docs/roadmap.md](docs/roadmap.md) and have no requirements yet |
| Build the current stage | `docs/build-plan-wscontext-phase-N.md` (local only) via `/kit:run-build-plan` |
## Execution guardrails

Ask before:

- `git push` of any ref, including `wscontext/history`.
- Installing, updating or uninstalling the plugin at user scope
  (`claude plugin …`, `/plugin …`).
- Writing anywhere under `~/.claude/`.
- Running `ctx init`, `ctx uninstall` or `ctx sync` against any repository
  other than a throwaway one under a test's `tmp_path`.
- Running a script that spends API usage (acceptance runs, the benchmark).
- Touching anything matching the repo's secret-shaped gitignore patterns.

Move the `release` branch only to a tagged version (→ ADR-074).

<!-- wscontext:begin -->
## wscontext

Past Claude Code sessions in this repository are captured and linked to commits.
`ctx why <file>:<line>` shows the session behind a line, `ctx find <words>`
searches past sessions and commits, and `ctx show <id>` opens one.
These results are history. When they disagree with the code or the project's
documents, the code and the documents win. Say that they disagree.
<!-- wscontext:end -->
