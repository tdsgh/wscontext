# wscontext

wscontext is a plugin for Claude Code. It saves your Claude Code sessions in a
repository and links them to your Git commits. Later, you and Claude can ask why
a line of code exists (`ctx why`) and search past work (`ctx find`).

It stores a copy of each session (your prompts, Claude's replies, tool calls and
their results) in your repository's `.git/wscontext/` folder. Nothing is shared
with other people unless you turn sharing on.

## What you need

- Git.
- Claude Code with plugin support.
- [uv](https://docs.astral.sh/uv/), a Python package manager. wscontext uses it
  to build its own Python environment.
- macOS 14 or later on Apple silicon, Linux, or Windows 11.
- On Windows:
  [Git for Windows](https://git-scm.com/download/win).

[Systems](#systems) says what was tested and what is missing where.

## Install and get a first answer

`ctx` is the wscontext command. It works inside Claude Code. It is not on the
`PATH` of your normal terminal. In the Claude Code prompt, a line that starts
with `!` runs as a command. Enter one command at a time. If the prompt already
shows a `!`, paste the line without its own `!`.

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

**3. In the Claude Code prompt**, set up wscontext for this repository:

```
!ctx init
```

The first `ctx` command builds the Python environment. This needs the network
and can take a while.

**4. In the Claude Code prompt**, start a new session, so that it is captured
from its first message:

```
/clear
```

**5. In the Claude Code prompt**, ask Claude for a small change and a commit:

```
Create a file hello_wscontext.py with a function greet() that returns "hello". Then commit it.
```

**6. In the Claude Code prompt**, when Claude has finished, ask why the first
line of that file exists:

```
!ctx why hello_wscontext.py:1
```

The answer shows the commit, the session behind it and what you asked.

**7. In the Claude Code prompt**, search past work by words:

```
!ctx find greet function
```

wscontext saves the session in the background. If an answer is still empty, wait
a few seconds and run it again. The first answers of `ctx find` say
`meaning-off`: see [Search flags](#search-flags).

Commit `.wscontext/config.toml` and the short block that `ctx init` added to
`CLAUDE.md`. The block tells Claude when to use `ctx`, so you can also just ask
Claude your question.

To check the setup, run `!ctx doctor` in the Claude Code prompt.

If you already used Claude Code in this repository, run `!ctx import` to see the
past sessions you can add ([Import past work](#import-past-work)).

### What `ctx init` changes

- Creates `.wscontext/config.toml`, the settings file.
- Adds Git hooks (small scripts that Git runs, for example at each commit).
  Your existing hooks still run first. If your hooks live in a folder outside
  `.git/`, it prints the lines to add by hand.
- Adds a short block to `CLAUDE.md`.
- Switches capture on for this clone (`wscontext.capture = on` in its Git
  config).

When a session makes a commit, or edited a file in it, wscontext adds an
`AI-Session: <id>` line to the commit message. This line is how a commit is
linked to its session. A session that is only open adds nothing.

### A repository that is not set up

The plugin is installed for your whole user account, but it captures only in
repositories that are set up. A repository is set up after `ctx init`. A clone
that has a committed `.wscontext/config.toml` also counts as set up, until you
run `ctx uninstall` in it.

In a repository that is not set up, the hooks record nothing. If you run a `ctx`
command there, it still keeps a search index and a log of your `ctx` calls, with
the words you searched for, in the repository's `.git/wscontext/` folder.

### Update to a newer version

**In a terminal:**

```bash
claude plugin marketplace update wscontext
claude plugin update wscontext@wscontext
```

Then restart Claude Code, or run `/reload-plugins` in the Claude Code prompt.
Your captured data and settings stay. See [CHANGELOG.md](CHANGELOG.md) for what
changed.

## Privacy

### What is captured

In a repository that is set up:

- The session transcript: your prompts, Claude's replies, tool calls and their
  results. This includes the content of files that Claude read, and the work of
  subagents (helper agents that Claude starts).
- If you run `ctx init` in the middle of a session and go on working, the whole
  session is copied, also the part before `ctx init`.
- Facts about the session: your Git email or name, branch, folder path, times,
  token counts, edited files.
- Which commits belong to which session.
- Logs of hook runs and of `ctx` calls, including search words.

### What is masked

Before wscontext writes to its store or logs, it replaces known secret shapes
with `[REDACTED:<name>]`:

- private keys;
- AWS, Google, GitHub, GitLab and Slack tokens, and JSON Web Tokens;
- passwords inside URLs, and `Bearer` tokens;
- values of variables named like a secret (for example `API_TOKEN=...`), and
  random-looking values written after words such as `password` or `token`;
- the account IDs of your Claude login.

You can add your own patterns in `[redaction] extra_patterns`.

**Masking finds known shapes only. It can miss a secret.** Treat the stored
sessions as sensitive.

The masking does not change Claude Code's own transcript files.

### Where it is stored

| Place | Content | In Git? |
|---|---|---|
| `.git/wscontext/` | sessions, commit links, search index, logs | no, local |
| Git ref `refs/wscontext/history` | sessions and commit links | local until you turn sharing on |
| `.wscontext/config.toml` | settings | you commit it |
| `.wscontext/decisions/` | decision records you accepted | you commit them |
| `CLAUDE.md` | the short wscontext block | you commit it |

### What leaves your machine, and when

- **Sharing history:** only after you turn it on ([below](#share-history-with-a-team)).
- **Commit messages:** the `AI-Session:` line goes out with your own `git push`.
  It is an ID only.
- **What Claude reads:** `ctx` answers and briefs become part of your Claude Code
  conversation, like any other text Claude reads. A brief is a short note about
  past work that Claude gets at the start of a session.
- **Decision records:** if you use them, session text is sent to Claude again
  ([Costs](#costs)).
- **Downloads:** uv downloads Python packages, and `ctx find` downloads a small
  search model once. Search by meaning then runs on your machine.

## Share history with a team

Sharing is off by default. Your history goes to a Git remote that you choose.

**In the Claude Code prompt:**

```
!ctx sync --setup --remote origin
```

`origin` is the name of a Git remote, not a URL. Commit the changed
`.wscontext/config.toml`, so your teammates use the same remote.

After this, history is pushed in the background with your own `git push`, and by
`ctx sync`. To look first, enter these one at a time:

```
!ctx sync --status
!ctx sync --dry-run
!ctx sync
```

`--status` shows how far you are ahead of or behind the remote. `--dry-run`
lists what a sync would fetch and push. The last command pushes now. A sync also
sends sessions that are still running.

**What teammates see:** your sessions with prompts, replies, tool calls and
results, and your Git email or name. They see them with `ctx why`, `ctx find`
and `ctx show`. A teammate installs the plugin, clones the repository and runs
`!ctx init`. The history ref is not a branch, so a plain `git clone` does not
download it; wscontext does.

**A shared session cannot be taken back with a `ctx` command.** If you shared a
secret by mistake, replace the secret (revoke it and create a new one).

Sharing was tested between several clones of one developer, not by a real team.

### Give the plugin to the team

Add this to the committed `.claude/settings.json` of your repository. If the
file already exists, add the two keys to it. wscontext never edits this file.

```json
{
  "extraKnownMarketplaces": {
    "wscontext": {
      "source": {
        "source": "github",
        "repo": "tdsgh/wscontext",
        "ref": "release"
      }
    }
  },
  "enabledPlugins": {
    "wscontext@wscontext": true
  }
}
```

A teammate who does not get the plugin from this runs the two install commands
above. Each teammate still runs `ctx init` in their clone, which adds the Git
hooks.

### Git credentials

wscontext fetches and pushes in background processes. They cannot ask you for a
password or passphrase. Use a credential that works without a question: an SSH
key loaded in the SSH agent, or a Git credential helper. Otherwise fetches and
pushes fail, and `ctx doctor` warns.

If your key has a passphrase and you do not want to load it, Claude Code can use
a read-only key and you push the history yourself:

1. Create a read-only deploy key with `ssh-keygen`, and add it to the
   repository's deploy keys with write access off.
2. Put this in the repository's `.claude/settings.local.json`. Keep that file
   out of Git.

   ```json
   {"env": {"GIT_SSH_COMMAND": "ssh -i ~/.ssh/<readonly-key> -o IdentitiesOnly=yes -o IdentityAgent=none"}}
   ```

3. After your `git push`, run this **in a terminal** outside Claude Code (on
   Windows: in Git Bash), in the repository:

   ```bash
   ~/.claude/plugins/data/wscontext-wscontext/bin/ctx sync
   ```

When a push failed, wscontext tells you: a line when you run `git push`, a note
in Claude Code at your next prompt, and a warning from `ctx doctor`.

The path in step 3 is created by `ctx init`. It works for every `ctx` command
outside Claude Code. It is a shell script, so PowerShell cannot run that file by
itself; open Git Bash (installed with Git for Windows).

## Costs

Capture, linking, search, `ctx why` and the code graph run on your machine and
make no Claude calls of their own.

- **Decision records are the only feature that spends Claude usage by itself.**
  They are **off by default** ([Decision records](#decision-records)).
- Briefs and `ctx` answers add some text to your conversation, so they use a
  little of your usage. Claude also replies to the output of a `!` command.

## Statistics

**In the Claude Code prompt:**

```
!ctx stats
```

It shows how many sessions were captured, how many commits are linked, and how
large the store is. Other views are `turns`, `queries`, `hooks`, `code`,
`decisions` and `session <id>`, for example `!ctx stats hooks`. Add
`--since 7d` for the last week, or `--json`.

## Remove a session, or uninstall

### Remove one session that is not shared

**In the Claude Code prompt.** Find the session ID, look at what would be
removed, then remove it:

```
!ctx sessions
!ctx forget <session-id> --dry-run
!ctx forget <session-id>
```

`ctx forget` refuses a session that is still running or already on a remote.
Commits keep their `AI-Session:` line. Claude Code still has its own copy of the
transcript, so `ctx import` can offer the session again; decline it there.

### Remove wscontext from a repository

First end every Claude Code session in the repository (`/exit`). Then **in a
terminal** (on Windows: Git Bash), in the repository:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall
```

This switches capture off for this clone, and removes the Git hooks and the
`CLAUDE.md` block. It **keeps the captured data**, and says how large it is and
where it is. It also keeps `.wscontext/config.toml`. Commit the changed
`CLAUDE.md`. `ctx init` switches capture on again.

### Delete the captured data too

**In the same terminal.** The first command only shows a preview and prints a
token. It changes nothing:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data
```

Read the preview. It says how many sessions are on no remote: **these are lost
for good**. To delete, replace `TOKEN` with the token from the preview:

```bash
~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data --offer TOKEN
```

- It deletes `.git/wscontext/` and the local wscontext Git refs.
- It does not contact any remote. **Shared history on a remote stays.**
- It deletes `.wscontext/config.toml` only if Git does not track it. A committed
  config and committed decision records stay.
- Git keeps the deleted objects until its own clean-up. The output shows the
  command to remove them now.
- It refuses while a session is active or a background task is running, and
  says which. Wait, or end the session, then run the preview again. A session
  that crashed stops counting after about two hours.
  After a failed download of the search model, the wait is up to 15 minutes.
- If a background history push was running, it can write files again. Run the
  command again.

### Remove the plugin

Run `ctx uninstall` in **each** repository first, because the plugin's `ctx`
command goes away with the plugin. Close all Claude Code sessions. Then **in a
terminal**:

```bash
claude plugin uninstall wscontext@wscontext
claude plugin marketplace remove wscontext
```

`claude plugin uninstall` deletes the plugin's data folder (its Python
environment and the `ctx` path used above). Add `--keep-data` to keep that
folder. Your repositories' captured data is not in it.

What stays behind:

- The search model (about 65 MB), in `.cache/huggingface/hub/` in your home
  folder: the folder `models--Qdrant--bge-small-en-v1.5-onnx-Q`, and usually a
  large file in the folder `blobs` next to it. Other programs keep models there
  too. If you use no other program with Hugging Face models, you can delete the
  whole `hub` folder.
- uv's package cache, and a Python that uv downloaded.
- A copy of the plugin's own files, in `.claude/plugins/cache/wscontext/` in your
  home folder.
- `.git/wscontext/` in repositories where you did not delete the data.
- Files that you committed, and the team block in `.claude/settings.json`.

## Known limits

- **Masking can miss a secret.**
- **A shared session cannot be removed** with a `ctx` command.
- Search by meaning can miss a result or return an unrelated one.
- Automatic replacement of one decision record by another is sometimes wrong.
  `ctx decisions restore ID` undoes it.
- A push with an SSH key that needs a passphrase does not work in the
  background.
- A session that did not end properly is saved fully only when wscontext next
  runs in the repository, at least two hours later (the default).
- Until the plugin's Python environment is built for the first time, hooks
  record nothing.
- Uninstalling the plugin does not stop the hooks of sessions that are already
  running.
- `ctx impact` finds callers by name. A call through a variable or a string is
  not found.
- `ctx why` fails when Git's `i18n.logOutputEncoding` setting is not UTF-8.
- On macOS and Linux, `ctx code` and `ctx impact` crash on an argument that is
  not valid UTF-8 text.
- If `CLAUDE.md` did not end with a line break, `ctx init` followed by
  `ctx uninstall` leaves one there.
- Only one developer has used wscontext so far.

### Does it help?

We tested four questions about past work, with search on and with search off. In
the latest run, Claude needed fewer tokens with search on. In an earlier run of
the same questions it needed slightly more. In the latest run, correct answers
were about the same, and decision records showed no proven benefit. The test is
too small to prove anything.

## Systems

| System | Tested | Missing |
|---|---|---|
| macOS 14 or later, Apple silicon | yes | nothing |
| Linux | yes, Debian in a container on an ARM processor | nothing |
| Windows 11, Intel or AMD processor | yes, on an Intel processor | nothing |
| Mac with an Intel processor | no | search by meaning |
| Windows on ARM | no | search by meaning |

The plugin does not install on macOS 13 with Apple silicon. Where search by
meaning is missing, `ctx find` matches words only and says `meaning-off`.

On Windows, Git for Windows is required. Use `ctx` inside Claude Code, or from
Git Bash.

**Large repositories.** Speed was measured on macOS on a public repository with
about 32,000 commits and about 1,500 files. There, the Git hooks made each commit
about half a second slower. Repositories with tens of thousands of files were not
tested.

---

## Reference

All commands below run in the Claude Code prompt with `!` in front, or ask
Claude in your own words. Each command has `--help`. Most also take `--json`,
`--limit N` and `--full` (more detail).

### Ask about code and past work

```
ctx why <file>[:<line>[-<end>]]    # the commits and sessions behind the code
ctx why <file>#<name>              # also #<name> and <file>#Class.method
ctx find <words>                   # [--branch B] [--author A] [--since 7d] [--file F]
                                   # [--kind session|commit|document|decision]
ctx sessions                       # list captured sessions
ctx show <session-id>              # one session; --turns, --page N, --subagent ID
ctx brief                          # the brief a session starting now would get
ctx rebuild [--index | --graph]    # delete and rebuild the search index, the code graph, or both
```

`ctx show` cuts long tool inputs and results, and says so. `ctx show --full`
prints everything whole, on one page. This can be very long.

### Search flags

`ctx find` can match by words and by meaning. Search by meaning is on by default
(`[search] semantic = true`) and uses a small model on your machine.

- `meaning-off`: results match words only. Either the model is not downloaded
  yet, or this system cannot use it. In the first case, the first `ctx find`
  starts the download; run the search again later. A message in the answer says
  which case it is.
- `meaning-partial`: search by meaning does not cover every entry yet. Run the
  same `ctx find` again to continue.

### Briefs

A new session gets a session brief: short notes about earlier work on the branch
and the files you changed. This also happens after `/clear` and after
compaction, not after a resume. The first prompt of a session also gets a prompt
brief: up to 3 past sessions that match its words. Later prompts get none. Keep
a session on the topic of its first prompt, and use `/clear` for a new topic.

Settings in `.wscontext/config.toml`:

- `[retrieval] brief = false` turns off the session brief.
- `[retrieval] prompt_brief = false` turns off the prompt brief.
- `[retrieval] enabled = false` turns off search and briefs: `ctx find`,
  `ctx code`, `ctx impact`, `ctx decisions` and both briefs. `ctx why`,
  `ctx show` and the stored files keep working, and capture goes on. Run
  `ctx init` again afterwards, to update the `CLAUDE.md` block.

### Import past work

`ctx import` shows Claude Code sessions of this repository that are still on
disk, and Markdown files that look like decisions or design.

```
ctx import                                  # preview; changes nothing, prints a token
ctx import --offer TOKEN --all              # import everything offered
ctx import --offer TOKEN --sessions         # only sessions (or --documents)
ctx import --offer TOKEN --take 1,3,5-7     # chosen item numbers
ctx import --offer TOKEN --decline 2,4      # never offer these again
ctx import --declined                       # preview that also lists declined items
```

- To import, you need the token of a fresh preview.
- Claude Code deletes old transcripts (`cleanupPeriodDays`, 30 by default). The
  preview says when the oldest one goes.
- A commit is linked to an imported session only if that session ran
  `git commit` and the output names the commit.
- Chosen documents are added to `[documents] paths` in the config. Commit that
  file.
- The import pushes nothing. With sharing on, imported sessions go out with the
  next push.

### Decision records

A decision record is one decision made in a session or a document, with its
reason and the rejected options. Claude writes it. This is **off by default**,
because it spends your Claude Code usage.

To turn it on, set this in `.wscontext/config.toml`:

```toml
[distill]
enabled = true
```

- After a session ends, a background task reads it and writes the records
  ("distills" it). It also distills your newest `backlog_sessions` finished
  sessions (30 by default) and the sections of the documents in
  `[documents] paths`. Older sessions only when you ask.
- It calls `claude -p` with the model in `[distill] model` (`sonnet` by
  default), without tools or hooks. `claude` must be on your `PATH`. The usage
  is billed to your Claude login.
- One item is capped at `max_item_usd` (0.5). There is no total cap; you get a
  notice when a day passes `daily_notice_usd` (1.0).
- `ctx distill` previews what waits and spends nothing.
  `ctx distill --offer TOKEN --all|--sessions|--documents|--take 1,3` starts it.
  `ctx distill --again ID` runs one source again.
- `ctx decisions` lists the records. `ctx decisions accept ID` writes a file in
  `.wscontext/decisions/` (commit it). `reject ID` hides a record.
  `supersede OLD --by NEW` and `restore ID` change a replacement.
- A record is flagged `code-changed` or `code-gone` when its code moved on.
- With sharing on, records are shared like sessions.
- `ctx find` shows up to 2 matching records above its results, and `ctx why`
  lists the records for the file.
- `ctx stats decisions` shows the usage spent.

### Code graph

The code graph knows where names are defined and what uses them. It reads
Python, TypeScript, JavaScript and Rust.

```
ctx code <name>      # where a name is defined; --kind function|class|method|type
ctx code <path>      # a file's definitions, imports and importers
ctx impact <target>  # callers, tests, importers, files changed together, sessions; --depth 1|2|3
```

`<target>` is a file, `FILE#NAME`, `FILE#Class.method`, `#NAME` or `NAME`. An
answer flagged `graph-busy` or `graph-incomplete` is not complete; run the
command again in a moment.

`[graph]` settings: `languages` (the languages that are on), `exclude` (path
patterns to leave out), `query_budget_ms` (the longest wait), `cochange_commits`
(how many recent commits count for files that change together). A repository set
up with an older version may need `"rust"` added to `languages`; `ctx doctor`
shows the line.

### Storage

Stored transcript copies older than `[retention] raw_days` (180 by default) are
removed from `.git/wscontext/`, but only after they are saved on the history ref
(and, with sharing on, on the remote). The history ref only grows.
`[store] session_warn_bytes` and `store_warn_bytes` set when you get a size
warning. Tool results are kept whole; `[capture] tool_result_max_chars` cuts
each result to that many characters. All defaults are in
`.wscontext/config.toml`.

## Developing wscontext

See [docs/developing.md](docs/developing.md). How the system works:
[docs/architecture.md](docs/architecture.md). License: [MIT](LICENSE).
