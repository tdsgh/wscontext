# wscontext

wscontext is a Claude Code plugin. It saves your sessions (conversations) and
links them to your Git commits. Later, you and Claude can ask which session is
behind a line of code, search past work, and see what else a change may touch.

It is history. When it disagrees with your code or documents, they win.

## What you need

- Git, and Claude Code with plugin support.
- [uv](https://docs.astral.sh/uv/), a Python package manager.
- Mac (Apple silicon), Linux, or Windows 11 with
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

It starts with [the reason](#the-reason-in-ctx-why), in your words, then shows
the commit and session.

**7. In the Claude Code prompt**, search past work:

```
!ctx find greet function
```

If an answer is empty, retry in a few seconds. Then commit
`.wscontext/config.toml` and `CLAUDE.md`.

### What `ctx init` does

It creates `.wscontext/config.toml`, adds a short `ctx` block to `CLAUDE.md`,
turns capture on for this clone and adds Git hooks (scripts Git runs); your own
hooks still run first. For hooks outside `.git/`, it prints lines to add by hand.
It builds the code graph in the background.

A commit message gets a line `AI-Session: <id>` for the session that made the
commit, and for each session whose edits are in it. This also works when you
commit outside Claude Code.

## Everyday commands

Use `!`, or ask Claude. Each has `--help`.

- `ctx why <file>:<line>`: the reason, commits and sessions behind the code.
- `ctx find <words>`: search past sessions and the commits linked to them, by
  words.
- `ctx show <session-id>`: read one session.
- `ctx map <file>`: [what else a change touches](#see-what-else-a-change-touches).
- `ctx after`: [documents to check](#check-documents-after-a-change).

### The reason in `ctx why`

A reason quotes what you said while preparing the commit:

```
reason (2026-11-04): "Keep the old timeout, slow networks need it."
```

An answer to Claude comes with its question. No model rewords it. Limits:

- It is picked by words shared with the commit message and file names, so it can
  miss. If you write in another language than your commits, often there is none.
- It may be about another file or line of the commit.
- You may have changed your mind later.

### The first-prompt brief

With your first prompt in a session, Claude may get a short note on up to 3 past
sessions that match it. [Settings](#settings) can turn it off.

## See what else a change touches

Give `ctx map` the files you expect to change:

```
!ctx map src/login.py src/session.py
```

It lists other files and tests to check, with reasons, and past sessions about
your files:

```
[file src/auth.py] changed together with `src/login.py` in 6 of its 9 commits
[test tests/test_login.py] imports `src/login.py` and calls `check()`
```

So 9 commits changed `login.py`, and 6 of them also changed `auth.py`. Open a
suggested file before you rely on it. `ctx map` takes files, not folders.

The code graph updates itself. It reads imports and calls in Python, TypeScript,
JavaScript and Rust.

## Check documents after a change

`ctx after` lists Markdown files to check:

```
!ctx after
!ctx after HEAD~3..HEAD
```

Without a range, it looks at what you have not pushed or not committed. For this,
your branch must follow a remote branch.

It lists documents that name a removed function, setting, option or file, then
those naming a changed file. It can miss a document.

It skips changelogs, decision logs, roadmaps, archives and plans, and so does
the commit notice. A plan has `plan` or `plans` as a word in its file or folder
name: `build-plan-api.md`, `plans/api.md`, but not `explanation.md`.

### The commit notice

When a commit removes a name documents still use, `git commit` says so:

```
wscontext: this commit removed names that documents still use.
- docs/guide.md:12 `load_settings`
Check these lines. All documents to check: ctx after 1a2b3c4
```

Each name comes once per document. Rebases, merges and cherry-picks give none.

## With claude-kit

claude-kit is a separate plugin that writes and runs build plans. From version
0.5.0, it asks wscontext at these moments, where wscontext is set up:

- **Before a plan is written** by `/kit:write-build-plan`: a search of the past.
- **Before you approve the finished plan:** a check against the past, and for
  files that the plan may miss. `/kit:run-build-plan` also does this for a Draft
  plan that was not checked.
- **Before and after a stage's documents are written:** which documents to check.

The plan gets a section "From the past". Each entry has what was decided or
found, its date and source, a short quote, what it changes, and what became of
it. A conflict with the plan is put to you as a question. You can refuse an
entry by its number.

The search and the check each run in a separate agent and use your Claude usage.
A test of an earlier form of the check cost $2.00 to $2.72 and took 2 to 4
minutes for one real plan. The price of the search was not measured.

## Privacy

### What is captured

Capture runs where you ran `ctx init`, or in a clone with a committed
`.wscontext/config.toml`, until `ctx uninstall`:

- The session transcript: your prompts, Claude's replies, tool calls and results,
  including files that Claude read and the work of subagents (helper agents).
- If you run `ctx init` in a running session, the part before it is saved too.
- Facts about the session: your Git email or name, branch, folder path, times,
  token counts, edited files.
- Which commits belong to which session.
- Logs of hook runs and of `ctx` calls, including search words.
- Names in commit notices.

Elsewhere the hooks record nothing. A `ctx` command there still keeps indexes and
a log of your `ctx` calls, with search words, in `.git/wscontext/`.

### What is masked

Before wscontext saves anything, it replaces secrets that it recognizes with
`[REDACTED:<name>]`:

- private keys;
- AWS, Google, GitHub, GitLab, Slack, `Bearer` and JSON Web Tokens;
- passwords inside URLs;
- values of variables named like a secret (for example `API_TOKEN=...`), and
  random-looking values written after words such as `password` or `token`;
- the account IDs of your Claude login.

**Masking can miss a secret.** Treat stored sessions as sensitive. Claude Code's
own transcripts are not changed.

### Where it is stored

Sessions, links, indexes and logs are in `.git/wscontext/`, on your machine.
Sessions and links are also in the Git ref `refs/wscontext/history`, local until
you turn sharing on.

### What leaves your machine, and when

- **Sharing history:** only after you turn it on
  ([below](#share-history-with-a-team)).
- **Commit messages:** the `AI-Session:` line, an ID only, goes out with your
  own `git push`.
- **What Claude reads:** `ctx` answers, the
  [first-prompt brief](#the-first-prompt-brief) and the
  [commit notice](#the-commit-notice) join your conversation and use a little
  Claude usage. Only the [checks with claude-kit](#with-claude-kit) start an
  agent of their own.
- **Downloads:** uv downloads Python and its packages.

## Remove a session, or uninstall

### Remove one session that is not shared

**In the Claude Code prompt**, find its ID, preview, then remove:

```
!ctx sessions
!ctx forget <session-id> --dry-run
!ctx forget <session-id>
```

Running and shared sessions are refused. Commits keep their `AI-Session:` line.
If `ctx import` offers the session again, decline it.

### Remove wscontext from a repository

End all Claude Code sessions there. Then **in a terminal** there (on Windows: Git
Bash):

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall
```

This removes the Git hooks and `CLAUDE.md` block and turns capture off, but
**keeps captured data** and settings.

### Delete the captured data too

**In the same terminal**, get a preview and a token:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data
```

It counts sessions on no remote: **these are lost for good**. To delete, replace
`TOKEN` with the token:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data --offer TOKEN
```

It deletes `.git/wscontext/`, local wscontext refs and an untracked settings
file. **Shared history on a remote stays.** The output shows how to purge the
deleted objects from Git at once.

### Remove the plugin

Run `ctx uninstall` in **each** repository, close Claude Code, then **in a
terminal**:

```bash
claude plugin uninstall wscontext@wscontext
claude plugin marketplace remove wscontext
```

What stays: data you did not delete, committed files, uv's cache, and for a while
Claude Code's copy of the plugin.

### If you removed the plugin first

Git still works, but the Git hooks and the `CLAUDE.md` block stay. To clean up,
[install the plugin](#install-and-get-a-first-answer) again. In each repository
run `!ctx init`, close Claude Code, and
[remove wscontext](#remove-wscontext-from-a-repository). Then remove the plugin.

## Special cases

### Share history with a team

To send history to a Git remote (off by default):

```
!ctx sync --setup --remote origin
```

`origin` is a remote's name, not a URL. Commit the settings file for your team.
History then goes out with your `git push`. `!ctx sync` pushes now,
running sessions included; `!ctx sync --dry-run` previews it.

**What teammates see:** your sessions with prompts, replies, tool calls and
results, and your Git email or name. A teammate installs the plugin and runs
`!ctx init`.

**No `ctx` command takes back a shared session.** If you shared a secret, revoke
it and create a new one.

A background push cannot ask for a password. Use the SSH agent, a credential
helper, or a terminal:
`~/.claude/plugins/data/wscontext-wscontext/bin/ctx sync`.

### Import past work

`ctx import` previews this repository's earlier sessions, with commands to add or
decline them. Claude Code deletes transcripts after 30 days by default.

### Check and browse

`ctx stats` shows whether it works, `ctx doctor` checks the setup, `ctx sessions`
lists sessions, `ctx rebuild` rebuilds the indexes.

## Settings

`.wscontext/config.toml` has:

- `[redaction] extra_patterns`: your own secret patterns to mask.
- `[sync] remote`: the Git remote for sharing.
- `[retention] raw_days`: days to keep local transcript copies (180). A copy that
  is not in the history ref (or on the remote, when sharing) stays.
- `[capture] tool_result_max_chars`: cut long tool results (0: never).
- `[retrieval] prompt_brief`: `false` disables the first-prompt brief.
- `[graph] exclude`: paths the code graph skips.
- `[graph] commit_notice`: `false` disables the [commit notice](#the-commit-notice).

## Update to a newer version

**In a terminal:**

```bash
claude plugin marketplace update wscontext
claude plugin update wscontext@wscontext
```

Restart Claude Code. Data and settings stay. [CHANGELOG.md](CHANGELOG.md) says
if a version needs anything else from you.

## Known limits

- A file changed only by a shell command, then committed outside Claude Code,
  gets no link.
- A link can be wrong after a thrown-away change, an aborted rebase or merge, or
  a conflict solved during `git am` or `cherry-pick`. `git reset --soft` or a very
  busy computer can lose a link.
- A new or renamed file has little history, so `ctx map` says little about it.
- Only one developer has used wscontext, sharing included. It is not proven to
  help.

## Systems

- Tested with 0.13.0: Mac (Apple silicon), Linux (ARM, Debian container).
- Last tested with 0.7.0: Windows 11 (Intel). 0.13.0 is not tested on Windows.
- Not tested: Mac (Intel), Windows (ARM).

In a very large repository (32,000 commits), a commit is about 0.5 sec slower.

## More

[What wscontext does](docs/what-wscontext-does.md) describes each feature in more
detail. To work on wscontext, see [docs/developing.md](docs/developing.md) and
[docs/architecture.md](docs/architecture.md). License: [MIT](LICENSE).
