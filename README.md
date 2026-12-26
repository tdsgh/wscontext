# wscontext

wscontext is a plugin for Claude Code. It saves your Claude Code sessions
(conversations) and links them to your Git commits. Later, you and Claude can ask
which session is behind a line of code, search past work, and see what else a
change may touch.

It is history, not the truth about your code now. When they disagree, your code
and documents win.

## What you need

- Git, and Claude Code with plugin support.
- [uv](https://docs.astral.sh/uv/), a Python package manager.
- macOS on Apple silicon, Linux, or Windows 11 with
  [Git for Windows](https://git-scm.com/download/win). See [Systems](#systems).

## Install and get a first answer

`ctx` is the wscontext command. It works inside Claude Code, not in your
terminal. In the Claude Code prompt, a line that starts with `!` runs as a
command. Enter one at a time. If the prompt already shows `!`, leave yours out.

**1. In a terminal**, install the plugin:

```bash
claude plugin marketplace add tdsgh/wscontext@release
claude plugin install wscontext@wscontext
```

**2. In a terminal**, go to a Git repository and start Claude Code:

```bash
cd path/to/your/repository
claude
```

**3. In the Claude Code prompt**, set up this repository:

```
!ctx init
```

The first run needs the network and takes a while.

If you used Claude Code here before, `ctx init` offers to add those sessions: it
prints a `Yes` and a `No` command. Nothing is added without a yes.

**4. In the Claude Code prompt**, start a new session, to capture (save) it from
its first message:

```
/clear
```

**5. In the Claude Code prompt**, ask for a change and a commit:

```
Create a file hello_wscontext.py with a function greet() that returns "hello". Then commit it.
```

**6. In the Claude Code prompt**, when Claude has finished:

```
!ctx why hello_wscontext.py:1
```

It shows the commit, its session and what you asked.

**7. In the Claude Code prompt**, search past work:

```
!ctx find greet function
```

If an answer is empty, retry in a few seconds. Then commit
`.wscontext/config.toml` and `CLAUDE.md`.

### What `ctx init` does

It creates `.wscontext/config.toml`, adds a short `ctx` block to `CLAUDE.md`, and
switches capture on for this clone. It adds Git hooks (scripts that Git runs);
your own hooks still run first. For hooks outside `.git/`, it prints lines to add
by hand. It builds the code graph in the background.

A commit message gets an `AI-Session: <id>` line for the session that made the
commit, and for each session with an uncommitted edit to a file in it, also when
you commit outside Claude Code. Talk alone gives no link.

## Everyday commands

Run them with `!`, or ask Claude. Each has `--help`.

- `ctx init`: set up this repository.
- `ctx why <file>:<line>`: the commits and sessions behind the code.
- `ctx find <words>`: search past sessions and the commits linked to them.
- `ctx show <session-id>`: read one session.

## See what else a change touches

Before a change, give `ctx map` the files you expect to change:

```
!ctx map src/login.py src/session.py
```

It lists other files and tests that may need a change, with reasons, and past
sessions about your files:

```
[file src/auth.py] changed together with `src/login.py` in 6 of its 9 commits
[test tests/test_login.py] imports `src/login.py` and calls `check()`
```

Here "its" means `login.py`. The list is a suggestion: open a file before you
rely on it. `ctx map` takes files, not folders.

Its code graph updates by itself. It reads imports and calls in Python,
TypeScript, JavaScript and Rust.

### The plan hint

When Claude writes or edits a plan, wscontext may give Claude a short hint: up
to 5 files that the plan does not name. A plan is a Markdown file that Claude
writes in plan mode, or in Claude Code's `plans` folder, or with `plan` in its
name.

It is a suggestion and blocks nothing. It comes once per plan in a session
(a continued session can get it again). To turn it off, in
`.wscontext/config.toml`:

```toml
[graph]
plan_hint = false
```

There is no hint when the plan names no files (or only documents), when it is not
written to a Markdown file, when the graph is not built yet, or when no file
matches strongly enough.

## Privacy

### What is captured

wscontext captures where you ran `ctx init`, or in a clone with a committed
`.wscontext/config.toml`, until you run `ctx uninstall` there:

- The session transcript: your prompts, Claude's replies, tool calls and results,
  including files that Claude read and the work of subagents (helper agents).
- A session in which you run `ctx init` is copied whole.
- Facts about the session: your Git email or name, branch, folder path, times,
  token counts, edited files.
- Which commits belong to which session.
- Logs of hook runs and of `ctx` calls, including search words.

Elsewhere the hooks record nothing. A `ctx` command there still keeps indexes and
a log of your `ctx` calls, with search words, in `.git/wscontext/`.

### What is masked

In its store and logs, wscontext replaces known secret shapes with
`[REDACTED:<name>]`:

- private keys;
- AWS, Google, GitHub, GitLab, Slack, `Bearer` and JSON Web Tokens;
- passwords inside URLs;
- values of variables named like a secret (for example `API_TOKEN=...`), and
  random-looking values written after words such as `password` or `token`;
- the account IDs of your Claude login.

**Masking finds known shapes only. It can miss a secret.** Treat stored sessions
as sensitive. Claude Code's own transcripts are not changed.

### Where it is stored

Sessions, commit links, the search index, the code graph and logs are in
`.git/wscontext/`, on your machine. Sessions and links are also in the Git ref
`refs/wscontext/history`, which stays local until you turn sharing on.

### What leaves your machine, and when

- **Sharing history:** only after you turn it on
  ([below](#share-history-with-a-team)).
- **Commit messages:** the `AI-Session:` line, an ID only, goes out with your
  own `git push`.
- **What Claude reads:** `ctx` answers, the [plan hint](#the-plan-hint) and the
  first-prompt brief (a short note about past sessions that match your first
  prompt) become part of your conversation and use a little of your Claude usage.
  wscontext makes no Claude calls of its own.
- **Downloads:** uv downloads Python and its packages, and
  [search by meaning](#search-by-meaning) downloads its model.

## Remove a session, or uninstall

### Remove one session that is not shared

**In the Claude Code prompt**, find its ID, preview, then remove:

```
!ctx sessions
!ctx forget <session-id> --dry-run
!ctx forget <session-id>
```

It refuses a running or shared session. Commits keep their `AI-Session:` line.
`ctx import` can offer the session again; decline it there.

### Remove wscontext from a repository

End every Claude Code session in the repository. Then **in a terminal** there
(on Windows: Git Bash):

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall
```

This removes the Git hooks and the `CLAUDE.md` block and switches capture off,
but **keeps the captured data** and settings.

### Delete the captured data too

**In the same terminal**, get a preview and a token:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data
```

The preview says how many sessions are on no remote: **these are lost for good**.
To delete, put the token in place of `TOKEN`:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data --offer TOKEN
```

It deletes `.git/wscontext/`, the local wscontext refs, and an untracked
settings file. **Shared history on a remote stays.** The output shows how to
remove the deleted objects from Git at once.

### Remove the plugin

Run `ctx uninstall` in **each** repository, close Claude Code, then **in a
terminal**:

```bash
claude plugin uninstall wscontext@wscontext
claude plugin marketplace remove wscontext
```

What stays: data you did not delete, committed files, uv's cache,
`~/.claude/plugins/cache/wscontext/`, and the search-by-meaning model
(`models--Qdrant--bge-small-en-v1.5-onnx-Q` and a large file in `blobs`, in
`~/.cache/huggingface/hub/`).

## Special cases

### Share history with a team

To send your history to a Git remote (off by default):

```
!ctx sync --setup --remote origin
```

`origin` is a remote's name, not a URL. Commit the changed settings file for your
team. History then goes out with your own `git push`. `!ctx sync` pushes now,
running sessions included; `!ctx sync --dry-run` previews it.

**What teammates see:** your sessions with prompts, replies, tool calls and
results, and your Git email or name. A teammate installs the plugin and runs
`!ctx init`.

**A shared session cannot be taken back with a `ctx` command.** If you shared a
secret by mistake, revoke it and create a new one.

A background push cannot ask for a password. Use the SSH agent, a credential
helper, or run in a terminal
`~/.claude/plugins/data/wscontext-wscontext/bin/ctx sync`.

### Search by meaning

`ctx find` matches words. Search by meaning also finds past work that uses other
words. Add it once for all your repositories:

```
!ctx meaning add
```

It downloads up to 65 MB of packages and a 67 MB model, and survives updates.
It needs macOS 14+ on Apple silicon or Linux (not Alpine); Windows is untested.
`!ctx meaning remove` removes it.

### Import past work

`ctx import` previews earlier sessions of this repository, with commands to add
or decline them. Claude Code deletes transcripts after 30 days by default.

### Check and browse

`ctx stats` shows whether it works, `ctx doctor` checks the setup, `ctx sessions`
lists sessions, `ctx rebuild` rebuilds the indexes.

### Settings

`.wscontext/config.toml` has:

- `[redaction] extra_patterns`: your own secret patterns to mask.
- `[sync] remote`: the Git remote for sharing.
- `[retention] raw_days`: days to keep local transcript copies (180). A copy that
  is not in the history ref (or on the remote, when sharing) stays.
- `[capture] tool_result_max_chars`: cut long tool results (0: never).
- `[retrieval] prompt_brief`: `false` disables the first-prompt brief.
- `[graph] exclude`: paths the code graph skips.
- `[graph] plan_hint`: `false` disables the [plan hint](#the-plan-hint).

### Update to a newer version

**In a terminal:**

```bash
claude plugin marketplace update wscontext
claude plugin update wscontext@wscontext
```

Then restart Claude Code. Your data and settings stay. **From 0.7.0**,
read [CHANGELOG.md](CHANGELOG.md) first.

## Known limits

- A file changed only by a shell command, then committed outside Claude Code,
  gets no link.
- A link can be wrong after a thrown-away change, an aborted rebase or merge, or
  a conflict solved during `git am` or `cherry-pick`. `git reset --soft` or a very
  busy computer can lose a link.
- With several clones, a shared session can keep an older copy after an update.
- A new or renamed file has little history, so `ctx map` and the hint say little
  about it.
- Only one developer has used wscontext, sharing included. It is not proven to
  help.

## Systems

| System | 0.7.0 tested | 0.9.0 tested |
|---|---|---|
| macOS, Apple silicon | yes | yes |
| Linux (Debian container, ARM) | yes | yes |
| Windows 11, Intel | yes | no |
| Mac with an Intel processor | no | no |
| Windows on ARM | no | no |

With 0.7.0, on a large public repository (32,000 commits), each commit was about
half a second slower.

## Developing wscontext

See [docs/developing.md](docs/developing.md) and
[docs/architecture.md](docs/architecture.md). License: [MIT](LICENSE).
