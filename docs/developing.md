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

### Search quality

```bash
.venv/bin/ctx eval --words-only
```

It scores search on the fixed corpus in `eval/stage2/`. `--words-only` loads no
model.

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

## Benchmark

The benchmark runs each task with retrieval off and on.

```bash
.venv/bin/python acceptance/benchmark.py --list           # the tasks
.venv/bin/python acceptance/benchmark.py --verify-checks  # offline
.venv/bin/python acceptance/benchmark.py --dry-run        # the plan; no claude call
.venv/bin/python acceptance/benchmark.py --runs 3         # spends API usage
```

`--tasks A,B` picks tasks. `--max-budget-usd` caps each session. `--subject DIR`
names a folder with the tasks, checks and reports; the default is `eval/bench/`.
The report goes to `<subject>/runs/`. It is written after the last session, so a
run that is killed loses its results.

## Try a plugin change

- A local-folder marketplace runs the plugin straight from the folder. Change
  the version in `.claude-plugin/plugin.json` to make an installed plugin take
  the change.
- To test an update like a user gets it, use a Git-backed marketplace: a local
  `marketplace.json` whose plugin source is
  `{"source": "url", "url": "file:///.../wscontext.git"}`. It installs into
  `plugins/cache/<marketplace>/wscontext/<version>`. `file://` as the
  marketplace URL itself is rejected.
- `CLAUDE_PLUGIN_*` variables are not set in the Bash tool; the launcher falls
  back to `~/.claude/plugins/data/wscontext-wscontext`.
- Uninstalling the plugin does not stop hooks in sessions already running.
