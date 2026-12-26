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
`uv sync` also installs the packages of search by meaning (the `meaning` group,
`pyproject.toml`), so the suite needs no extra step and no model.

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

### Search quality

```bash
.venv/bin/ctx dev eval --words-only
```

It scores search on the fixed corpus in `eval/stage2/`. `--words-only` loads no
model.

Without `--words-only` the model is needed. This downloads it into the Hugging
Face cache in your home folder, and leaves the installed plugin's data folder
alone:

```bash
bin/ctx --plugin-root "$PWD" --plugin-data ~/.cache/wscontext-dev meaning add
.venv/bin/ctx dev eval
```

### Change map

```bash
.venv/bin/python acceptance/map_replay.py
```

It runs the ranking of `ctx map` and the plan hint on the finished steps in
`eval/map/steps.toml`, each in a clone at the commit before the step. It prints
one line for each step, then four results, and exits 1 when a result for all
steps is under its limit ([the limits](hist/wscontext-phase-7.md#13-how-the-map-is-measured)).
The clones stay in `~/.cache/wscontext-map-replay` (`--work` changes that). It
needs the Git history of this repository, not a shallow clone. It uses no network
and spends no API usage. Run it after a change to a ranking value in
`src/wscontext/graph/rank.py`.

## Developer commands

`ctx --help` does not list them.

```bash
.venv/bin/ctx dev eval                                  # score search
.venv/bin/ctx dev stats data                            # or turns, queries, hooks, code
.venv/bin/ctx dev stats session <session-id>
```

`ctx dev stats` takes `--since 7d` and `--json`.

## Commit links on past commits

```bash
.venv/bin/python acceptance/commit_links.py --known acceptance/commit_links_known.txt
```

It applies the commit-link rule to the linked commits of a repository (`--repo`,
default: this one), from its stored sessions. It reads only and spends no API
usage. It exits 1 when a commit loses every session it links to today and
`--known` does not list it.

## Acceptance runs

`acceptance/stage1.py` to `stage4.py`, `stage4_sync.py`, `graph_rust.py` and
`import_past.py` run against the installed plugin. `--list` shows the scenarios
and `--no-claude` skips the paid ones.

`acceptance/stage5.py` tests the working tree in temporary folders instead, and
does not use the installed plugin. Its `no_private_names` scenario needs a local
file `acceptance/private-names.txt`, one name per line. The paid `first_answer`
needs a login token in `CLAUDE_CODE_OAUTH_TOKEN` (`claude setup-token`).

```bash
.venv/bin/python acceptance/stage4.py --no-claude
```

Without `--no-claude` a run spends API usage.

The `stage4.py` scenarios about search by meaning report SKIP unless the model is
on the machine and `ctx meaning add` was run for the plugin's data folder.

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

## Try a plugin change

- A local-folder marketplace runs the plugin straight from the folder. The
  launcher rebuilds the environment when `uv.lock`, `.claude-plugin/plugin.json`
  or the `meaning` marker changes. A change under `src/` alone does not rebuild
  it: change the version in `plugin.json`.
- To test an update like a user gets it, use a Git-backed marketplace: a local
  `marketplace.json` whose plugin source is
  `{"source": "url", "url": "file:///.../wscontext.git"}`. It installs into
  `plugins/cache/<marketplace>/wscontext/<version>`. `file://` as the
  marketplace URL itself is rejected.
- `CLAUDE_PLUGIN_*` variables are not set in the Bash tool; the launcher falls
  back to `~/.claude/plugins/data/wscontext-wscontext`.
- Uninstalling the plugin does not stop hooks in sessions already running.
