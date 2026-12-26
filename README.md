# wscontext

wscontext is a plugin for Claude Code. It saves your Claude Code sessions
(conversations) and links them to your Git commits. Later, you and Claude can ask
which session is behind a line of code, and search past work.

It is history, not the source of what is true now. When it disagrees with your
code or documents, they win.

## What you need

- Git, and Claude Code with plugin support.
- [uv](https://docs.astral.sh/uv/), a Python package manager.
- macOS on Apple silicon, Linux, or Windows 11 with
  [Git for Windows](https://git-scm.com/download/win). See [Systems](#systems).

## Install and get a first answer

`ctx` is the wscontext command. It works inside Claude Code, not in your normal
terminal. In the Claude Code prompt, a line that starts with `!` runs as a
command. Enter one at a time. If the prompt already shows a `!`, paste the line
without its own.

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

If you used Claude Code here before, `ctx init` asks whether to add those past
sessions. After `!ctx init` it cannot wait, so it prints a `Yes` and a `No`
command. Nothing is added without a yes.

**4. In the Claude Code prompt**, start a new session, so that it is captured
(saved) from its first message:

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

It shows the commit, the session behind it and what you asked.

**7. In the Claude Code prompt**, search past work:

```
!ctx find greet function
```

If an answer is empty, wait a few seconds and retry. Then commit
`.wscontext/config.toml` and `CLAUDE.md`.

### What `ctx init` does

It creates `.wscontext/config.toml`, adds a short block about `ctx` to
`CLAUDE.md`, and switches capture on for this clone. It adds Git hooks (scripts
that Git runs); your existing hooks still run first. For hooks outside `.git/`,
it prints lines to add by hand.

A commit message gets an `AI-Session: <id>` line for the session that made the
commit, and for each session that edited a file in it, if that edit was not
committed yet. This also works when you commit outside Claude Code. A session
that only talked about the change gets no link.

## Everyday commands

Run them with `!`, or ask Claude. Each has `--help`.

- `ctx init`: set up this repository.
- `ctx why <file>:<line>`: the commits and sessions behind the code.
- `ctx find <words>`: search past sessions and the commits linked to them.
- `ctx show <session-id>`: read one session.

## Privacy

### What is captured

wscontext captures in a repository where you ran `ctx init`, or a clone with a
committed `.wscontext/config.toml`, until you run `ctx uninstall` in it:

- The session transcript: your prompts, Claude's replies, tool calls and their
  results. This includes the content of files that Claude read, and the work of
  subagents (helper agents that Claude starts).
- If you run `ctx init` in the middle of a session and go on working, the whole
  session is copied, also the part before `ctx init`.
- Facts about the session: your Git email or name, branch, folder path, times,
  token counts, edited files.
- Which commits belong to which session.
- Logs of hook runs and of `ctx` calls, including search words.

Elsewhere the hooks record nothing. A `ctx` command there still keeps a search
index and a log of your `ctx` calls, with search words, in `.git/wscontext/`.

### What is masked

Before wscontext writes to its store or logs, it replaces known secret shapes
with `[REDACTED:<name>]`:

- private keys;
- AWS, Google, GitHub, GitLab and Slack tokens, and JSON Web Tokens;
- passwords inside URLs, and `Bearer` tokens;
- values of variables named like a secret (for example `API_TOKEN=...`), and
  random-looking values written after words such as `password` or `token`;
- the account IDs of your Claude login.

You can add your own [patterns](#settings).

**Masking finds known shapes only. It can miss a secret.** Treat the stored
sessions as sensitive. Claude Code's own transcript files are not changed.

### Where it is stored

Sessions, commit links, the search index and logs are in `.git/wscontext/`, on
your machine. Sessions and links are also in the Git ref
`refs/wscontext/history`, which stays local until you turn sharing on.

### What leaves your machine, and when

- **Sharing history:** only after you turn it on
  ([below](#share-history-with-a-team)).
- **Commit messages:** the `AI-Session:` line goes out with your own `git push`.
  It is an ID only.
- **What Claude reads:** `ctx` answers and the first-prompt brief (a short note
  about past sessions that match your first prompt) become part of your Claude
  Code conversation, like any other text Claude reads. They use a little of your
  Claude usage. wscontext makes no Claude calls of its own.
- **Downloads:** uv downloads Python and its packages. Search by meaning, if you
  add it, downloads its model once, and runs on your machine.

## Remove a session, or uninstall

### Remove one session that is not shared

**In the Claude Code prompt**, find its ID, preview, then remove:

```
!ctx sessions
!ctx forget <session-id> --dry-run
!ctx forget <session-id>
```

It refuses a session that is still running or already on a remote. Commits keep
their `AI-Session:` line. `ctx import` can offer the session again; decline it
there.

### Remove wscontext from a repository

End every Claude Code session in the repository. Then **in a terminal** (on
Windows: Git Bash), in the repository:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall
```

This removes the Git hooks and the `CLAUDE.md` block and switches capture off. It
**keeps the captured data** and the settings file.

### Delete the captured data too

**In the same terminal.** This shows a preview and prints a token:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data
```

The preview says how many sessions are on no remote: **these are lost for good**.
To delete, put the token in place of `TOKEN`:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data --offer TOKEN
```

It deletes `.git/wscontext/`, the local wscontext Git refs, and an untracked
settings file. **Shared history on a remote stays.** Git keeps the
deleted objects until its own clean-up; the output shows how to remove them now.

### Remove the plugin

First run `ctx uninstall` in **each** repository, and close Claude Code. Then
**in a terminal**:

```bash
claude plugin uninstall wscontext@wscontext
claude plugin marketplace remove wscontext
```

Captured data you did not delete stays. So do committed files, uv's cache, a
plugin copy in `~/.claude/plugins/cache/wscontext/`, and the search-by-meaning
model if you added it: `models--Qdrant--bge-small-en-v1.5-onnx-Q` and a large
file in `blobs`, both in `~/.cache/huggingface/hub/`.

## Special cases

### Share history with a team

Sharing is off by default. To send your history to a Git remote:

```
!ctx sync --setup --remote origin
```

`origin` is a Git remote's name, not a URL. Commit the changed settings file, so
teammates use the same remote. History then goes out with your own `git push`.
`!ctx sync` pushes now, and `!ctx sync --dry-run` previews it. A sync also sends
sessions that are still running.

**What teammates see:** your sessions with prompts, replies, tool calls and
results, and your Git email or name. A teammate installs the plugin, clones the
repository and runs `!ctx init`.

**A shared session cannot be taken back with a `ctx` command.** If you shared a
secret by mistake, replace the secret (revoke it and create a new one).

Sharing was tested only by one developer, with several clones.

A background push cannot ask for a password. Use an SSH key in the SSH agent or a
Git credential helper, or push yourself in a terminal with
`~/.claude/plugins/data/wscontext-wscontext/bin/ctx sync`.

### Search by meaning

`ctx find` matches words. Search by meaning also finds past work when you use
other words. Add it once for all your repositories:

```
!ctx meaning add
```

It downloads up to 65 MB of packages and a 67 MB model, and stays after updates.
It works on macOS 14 or later on Apple silicon and Linux (not Alpine). Windows is
untested. `!ctx meaning remove` removes it.

### Import past work

`ctx import` previews the earlier sessions of this repository that are still on
disk, and prints a token and the commands to add or decline them. Claude Code
deletes old transcripts, after 30 days by default.

### Check and browse

- `ctx stats`: is it working, what was captured, was it used.
- `ctx doctor`: check the setup, with a fix for each problem.
- `ctx sessions`: list sessions.
- `ctx rebuild`: rebuild the search index and code graph.

### Code graph

`ctx code <name>` shows where a name is defined. `ctx impact <name>` shows what
depends on it. They read Python, TypeScript, JavaScript and Rust.

### Settings

`.wscontext/config.toml` has:

- `[redaction] extra_patterns`: your own secret patterns to mask.
- `[sync] remote`: the Git remote for sharing.
- `[retention] raw_days`: days to keep local transcript copies (180). A copy is
  removed only after it is in the history ref, and on the remote when sharing.
- `[capture] tool_result_max_chars`: cut long tool results (0 keeps them whole).
- `[retrieval] prompt_brief`: `false` turns off the first-prompt brief.
- `[graph] exclude`: paths that the code graph leaves out.

### Update to a newer version

**In a terminal:**

```bash
claude plugin marketplace update wscontext
claude plugin update wscontext@wscontext
```

Then restart Claude Code. Your captured data and settings stay. **From 0.7.0**,
read [CHANGELOG.md](CHANGELOG.md) first.

## Known limits

- **Masking can miss a secret.**
- **A shared session cannot be removed** with a `ctx` command.
- A file changed only by a shell command, then committed by you outside Claude
  Code, gets no link.
- A link can be wrong after a thrown-away change, an aborted rebase or merge, or
  a conflict solved during `git am` or `cherry-pick`. `git reset --soft` can lose
  a link.
- A very busy computer can make a commit miss its link.
- With several clones, a shared session can keep an older copy after an update.
- `ctx impact` finds callers by name only.
- Only one developer has used wscontext so far. It is not proven to help.

## Systems

| System | 0.7.0 tested | 0.8.0 tested |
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
