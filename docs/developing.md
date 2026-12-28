# Developing wscontext

Rules for changes are in [CLAUDE.md](../CLAUDE.md). The system is described in
[architecture.md](architecture.md). All commands below run in a terminal at the
repository root.

## Set up and test

```bash
uv sync
.venv/bin/pytest
```

The suite runs offline. Test gates are in [CLAUDE.md](../CLAUDE.md) § Test gates.

### Linux, in Docker

```bash
acceptance/linux/run.sh
acceptance/linux/run.sh --platform linux/amd64 --suite-only
```

The script tests the working tree, uncommitted changes included. It runs the
suite and the acceptance scripts with `--no-claude` in separate containers. It
needs Docker and a network, and spends no API usage.

### Speed

```bash
.venv/bin/python acceptance/speed.py --clone <url>
.venv/bin/python acceptance/speed.py --repo <path-to-a-full-clone>
```

It times the hooks, commits, the first graph build and the `ctx` commands in a
large repository. It works in a throwaway clone under `~/.cache/wscontext-speed`
(`--work` changes that) and never writes to the given repository. `--clone`
downloads once. It spends no API usage. Run nothing else at the same time.

Two lines time the commit notice: commits that each remove a function that a
document names, with `graph.commit_notice` on and off in turn. The run fails when
a commit with the setting on gives no notice, when one with it off gives one, or
when the notice adds over 0.1 seconds at the median.

### Search quality

```bash
.venv/bin/ctx dev eval
```

It scores search on the fixed corpus in `eval/stage2/`. The score of the
questions in other words than their session has no limit: it shows what search by
words misses.

### Change map

```bash
.venv/bin/python acceptance/map_replay.py
.venv/bin/python acceptance/map_replay.py --repo <path-to-another-clone> --steps <file.toml>
```

The second form measures the finished steps of another repository. It has no limit.

It runs the ranking of `ctx map` on the finished steps in
`eval/map/steps.toml`, each in a clone at the commit before the step. It prints
one line for each step, then two results, and exits 1 when a result for all
steps is under its limit ([the limits](hist/wscontext-phase-7.md#13-how-the-map-is-measured)).
The clones stay in `~/.cache/wscontext-map-replay` (`--work` changes that). It
needs the Git history of this repository, not a shallow clone. It uses no network
and spends no API usage. Run it after a change to a ranking value in
`src/wscontext/graph/rank.py`.

### Removed names

```bash
.venv/bin/python acceptance/document_replay.py
.venv/bin/python acceptance/document_replay.py --repo <path-to-another-clone>
```

It runs the removed-name search of the commit notice and `ctx after` on every
commit up to `HEAD`. It prints each find, and whether a later commit took the
name out of the document. It exits 1 when fewer than 90% of the finds were taken
out ([the limit](hist/wscontext-phase-9.md#12-acceptance)). With `--repo` it prints
the results for another clone and applies no limit. It needs the Git history, not
a shallow clone. It uses no network and spends no API usage.

### Reason check

```bash
.venv/bin/python acceptance/reason_check.py pick
.venv/bin/python acceptance/reason_check.py write
```

It prepares the check of the `ctx why` reason
([the check](hist/wscontext-phase-8.md#4-the-check-before-building)). A case is one
file in one commit that changed lines written by other sessions. The script does
not judge the cases.

- `pick` takes 40 cases with a fixed seed, at most 3 from one commit, and writes
  their commits and paths to `cases.json`.
- `write` reads `cases.json` and writes `case-01.md` to `case-40.md`, each with
  the reason, the change and the code before it. It also makes a local clone in
  `clone/`. The repository's own search index stays as it is.

Neither step replaces existing files. The files go to
`~/.cache/wscontext-reason-check` (`--out` changes that; `--repo` picks the
repository). **The case files quote private sessions. Keep them out of the
repository.** The script refuses an `--out` folder inside the repository. It uses
no network and spends no API usage.

## Developer commands

`ctx --help` does not list them.

```bash
.venv/bin/ctx dev eval                                  # score search
.venv/bin/ctx dev stats data                            # or turns, queries, hooks, code
.venv/bin/ctx dev stats session <session-id>
.venv/bin/ctx dev stats plans
.venv/bin/ctx dev ready
```

`ctx dev stats` takes `--since 7d` (or a date) and `--json`.

`ctx dev ready` prints `ready <version>` when wscontext is switched on and set up
in this clone, and else `off`, also outside Git. It writes nothing. From `.venv`,
the version is the one of your last `uv sync`. The
`kit-extension` skill runs it first. The skill also runs
`ctx after --from <commit>`, which is not in the help: it lists the documents for
everything since the commit, uncommitted changes included.

### Report on build plans

```bash
.venv/bin/ctx dev stats plans
.venv/bin/ctx dev stats plans --repo <path> --repo <another-path>
.venv/bin/ctx dev stats plans --since 30d --version 0.13.0 --json
```

It reads the stored sessions and the plan files of the build plans that claude-kit
wrote or ran. It shows sums first, then one block for each plan: the moments, the
entries and their outcomes, the suggested files, the documents, and the time and
tokens of the checks. What cannot be told is `unknown`. It uses no model and
changes nothing in the repositories that it reports on.

- `--repo <path>` reports on that repository instead of the current one. Give it
  once or more.
- `--since` takes only the plans used in that period.
- `--version` takes only the plans checked by that version of wscontext.
- `--full` shows blocks that are cut; `--limit N` shows at most N plans.

## Commit links on past commits

```bash
.venv/bin/python acceptance/commit_links.py --known acceptance/commit_links_known.txt
```

It applies the commit-link rule to the linked commits of a repository (`--repo`,
default: this one), from its stored sessions. It reads only and spends no API
usage. It exits 1 when a commit loses every session it links to today and
`--known` does not list it.

## Acceptance runs

`acceptance/stage1.py` to `stage3.py`, `stage4_sync.py`, `graph_rust.py` and
`import_past.py` run against the installed plugin. `--list` shows the scenarios
and `--no-claude` skips the paid ones. `stage4.py` has no scenarios: it is a
module of helpers for the other scripts.

`acceptance/stage5.py` to `stage9.py`, `stage13.py` and the free scenarios of
`stage14.py` test the working tree in temporary folders instead. They do not use the installed plugin, except for the
paid `removed_name` of `stage9.py` with `--installed`. `stage6.py` to `stage9.py`,
`stage13.py` and `stage14.py` also run the code of an earlier release, so they
need the tags `v0.7.0` to `v0.12.0`. `stage6.py`, `stage7.py`, `stage8.py` and `stage13.py`
have no paid scenario. Without `--installed`, the paid scenario of `stage9.py`
needs the login token below. The `no_private_names` scenario of `stage5.py` needs
a local file `acceptance/private-names.txt`, one name per line. Its paid
`first_answer` needs a login token in `CLAUDE_CODE_OAUTH_TOKEN`
(`claude setup-token`).

`stage13.py` updates a throwaway install of 0.11.0, with and without search by
meaning. The scenario with it needs a network, and reports SKIP without one.

```bash
.venv/bin/python acceptance/stage2.py --no-claude
```

Without `--no-claude` a run spends API usage.

### With claude-kit

`acceptance/stage14.py` tests claude-kit and wscontext together. `--kit` names a
folder with claude-kit 0.5.0.

```bash
.venv/bin/python acceptance/stage14.py --list
.venv/bin/python acceptance/stage14.py --kit <kit-folder>             # free
.venv/bin/python acceptance/stage14.py --kit <kit-folder> --rehearse  # no session
.venv/bin/python acceptance/stage14.py --kit <kit-folder> --paid      # spends API usage
.venv/bin/python acceptance/stage14.py --judge <folder-of-one-run>    # free
```

- The free scenarios test the working tree. `update` needs the tag `v0.12.0`.
  `kit_text` and `old_kit` read the kit, and report SKIP without `--kit`.
  `old_kit` needs the kit's Git history, with claude-kit 0.4.2 (commit
  `3324c1e`).
- `--rehearse` and `--paid` use your login and the installed plugin, which must
  run from this working tree. They write to the plugin's data folder under the
  Claude Code config folder.
- `--rehearse` builds the repositories of the paid runs and stops before the
  sessions.
- `--paid` starts four sessions side by side, with Sonnet. On 2026-12-28 they
  cost about $1.60 together. Each spends at most $2.00 (`--max-budget-usd`).
  `--only <name>` runs one.
- The folders of the paid runs are kept. `--judge` checks one again, with no new
  session.

## Benchmark

The benchmark runs each task twice:

- **on:** the plugin is enabled, the store holds the subject's recorded sessions,
  and `CLAUDE.md` has the wscontext block;
- **off:** no plugin, no block, no store, history ref or Git hooks, and no
  `AI-Session` lines in the commit messages.

Reports made with another "off" side do not compare.

```bash
.venv/bin/python acceptance/benchmark.py --list           # the tasks
.venv/bin/python acceptance/benchmark.py --verify-checks  # offline
.venv/bin/python acceptance/benchmark.py --dry-run        # the plan; no claude call
.venv/bin/python acceptance/benchmark.py --runs 3         # spends API usage
```

`--tasks A,B` picks tasks. `--max-budget-usd` caps each session. `--subject DIR`
names a folder with the tasks, checks and reports; the default is `eval/bench/`.
The report goes to `<subject>/runs/`. It is written after the last session, so a
run that is killed loses its results. Run nothing else heavy at the same time,
and never two benchmarks at once: a slow computer can mark a good solution as
failed.

## Proof

`acceptance/proof.py` runs the tasks of `eval/proof/` in three setups: documents
only, wscontext, and wscontext with claude-kit (→ ADR-110). Git ignores
`eval/proof/`: it holds private tasks and sessions, so the script runs only where
that folder exists.

```bash
.venv/bin/python acceptance/proof.py --check                  # every copy and check; no session
.venv/bin/python acceptance/proof.py --dry-run                # the runs and commands
.venv/bin/python acceptance/proof.py --report                 # the report from the saved runs
.venv/bin/python acceptance/proof.py --max-total-usd 45       # spends API usage
```

`--only A,B` picks tasks, `--setup` setups, `--run 1` one of the two runs. A
saved run is not paid for again; `--again` repeats one that was not counted.
`--max-total-usd` starts no run that could pass the sum, finished ones included.

## Try a plugin change

- A local-folder marketplace runs the plugin straight from the folder. The
  launcher rebuilds the environment when `uv.lock` or
  `.claude-plugin/plugin.json` changes. A change under `src/` alone does not
  rebuild it: change the version in `plugin.json`.
- To test an update like a user gets it, use a Git-backed marketplace: a local
  `marketplace.json` whose plugin source is
  `{"source": "url", "url": "file:///.../wscontext.git"}`. It installs into
  `plugins/cache/<marketplace>/wscontext/<version>`. `file://` as the
  marketplace URL itself is rejected.
- `CLAUDE_PLUGIN_*` variables are not set in the Bash tool; the launcher falls
  back to `~/.claude/plugins/data/wscontext-wscontext`.
- Uninstalling the plugin does not stop hooks in sessions already running.
