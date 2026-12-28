# Changelog

## 0.13.0 - 2026-12-28

wscontext now adds the past to the build plans of claude-kit.

### No action needed

[Update the plugin](README.md#update-to-a-newer-version). You do not have to run
any command or change a setting. The update deletes no captured session or commit
link. The first session after the update may still run the old version. Close
the sessions that were open during the update.

### Added

These need claude-kit 0.5.0 or later, and a repository where wscontext is set up
([README](README.md#with-claude-kit)).

- **A search before a plan is written.** It looks in past sessions and commits
  for what the plan has to know.
- **A check of the finished plan** against the past, before you approve it.
- **A section "From the past"** in the plan, with the source and a quote for each
  entry. You can refuse an entry.
- **A hidden skill,** `kit-extension`, that claude-kit uses. It is not in the `/`
  menu. It adds one short description to every session, also without claude-kit.

For developers: `ctx dev ready` says whether wscontext is set up here, and
`ctx dev stats plans` shows what the checks said in your build plans.

### Changed

- **claude-kit's two checks now come from wscontext:** files that a plan may
  miss, and documents to check after a stage. claude-kit 0.5.0 or later needs
  wscontext 0.13.0 for them. With an older wscontext, it writes the plan without
  them. claude-kit 0.4.2 works as before.

### Systems

0.13.0 is not tested on Windows.

## 0.12.0 - 2026-12-28

A smaller wscontext: two parts that did not help enough are removed, and the
commit notice no longer names plans.

### No action needed

[Update the plugin](README.md#update-to-a-newer-version). You do not have to run
any command or change a file. The update deletes no captured session or commit
link. The first session after the update may still run the old version. Close
the sessions that were open during the update.

### Removed

- **The plan hint.** Claude no longer gets a list of files after it writes a
  plan. For the same files, use `ctx map <file>...`.
- **Search by meaning,** with `ctx meaning add` and `ctx meaning remove`.
  `ctx find` searches by words. If you find nothing, try other words. The update
  removes its packages.
- **The setting `[graph] plan_hint`.** A settings file that still has it causes
  no error. `ctx doctor` says that the line has no effect.
- **Three JSON keys:** `by_meaning` in `ctx find --json`, `plan_hints` in
  `ctx stats --json` and `meaning` in `ctx rebuild --json`.

### Changed

- **Plans are left out** of the commit notice and of both lists of `ctx after`,
  like changelogs. `ctx after` counts them in its "Left out" line. A document is
  a plan when its file name, or a folder in its path, has the word `plan` or
  `plans`: `build-plan-api.md`, `plans/api.md`. `explanation.md` and
  `planets.md` are not plans.

### Fixed

- On Linux, the first hook after an install or an update waited until the
  plugin's packages were built. Now it does not wait.

### The search model stays on your machine

This is only for you if you used search by meaning. The update does not delete
its model, 67 MB, because other programs can use the same folders. It is in
`~/.cache/huggingface/hub/models--Qdrant--bge-small-en-v1.5-onnx-Q`.

The large file of the model may be somewhere else: in the folder `blobs` next to
that folder, which other models share. To see this, run:

```bash
ls -l ~/.cache/huggingface/hub/models--Qdrant--bge-small-en-v1.5-onnx-Q/blobs
```

A line with `->` shows where the large file is. If no other program uses this
model, delete that one file first, and then the model folder. Do not delete the
whole `blobs` folder. If you are not sure, keep the files.

### Systems

0.12.0 is not tested on Windows.

## 0.11.0 - 2026-12-27

wscontext now shows which documents to check after a change.

### Action needed if you used 0.10.0

[Update the plugin](README.md#update-to-a-newer-version). Nothing else is needed:
you do not have to run any command. The update deletes no captured session or
commit link.

One exception: your repository keeps its Git hooks in its own folder, for
example with husky. wscontext does not change hooks there, so the commit notice
needs one changed line. Run `ctx doctor` in Claude Code. It shows what to do.

### Added

- **`ctx after`** ([README](README.md#check-documents-after-a-change)). It takes a
  commit or a range. With nothing, it takes the commits that are not pushed and
  the changes that are not committed. It lists documents that still name
  something the change removed, and documents that name a changed file. Each list
  shows at most 10 entries; `--limit`, `--full` and `--json` work as in the other
  commands. It changes no file.
- **A notice after a commit** ([README](README.md#the-commit-notice)). When a
  commit removes a name that documents still use, the output of `git commit`
  shows the document, the line and the name, at most 3 of them. It appears for
  your commits and for Claude's.
- A new setting, `[graph] commit_notice`, on by default. `false` turns the notice
  off. It is also off if your settings file still has
  `[retrieval] enabled = false`.
- Claude is told to run `ctx after` when a change is finished.
- `ctx stats` counts the commit notices, and counts `ctx after` as a lookup.
- `ctx doctor` warns about a `post-commit` hook that throws the notice away.

### Changed

- **The `post-commit` hook now lets messages through.** A new Claude
  Code session in a repository updates the hook file by itself. The first session
  after the plugin update may still run the old version, so it can take a second
  one. Until then, a commit there gives no notice.
- If the plugin is gone but its Git hooks are still there, a commit and a push
  print no error message. The README says
  [how to clean up](README.md#if-you-removed-the-plugin-first).

### Fixed

- A session that was resumed while wscontext was still saving its end could lose
  counts from that moment, such as tool calls and edited files, or have them
  counted twice. The stored conversation was not affected.

### Known limits

- Only Markdown documents are checked. Changelogs, decision logs, roadmaps and
  archives are left out, known by their file or folder name.
- A removed name is missed when it is an ordinary word, unless the removed line
  defines it, for example with `def` or `class`.
- A document that describes something without naming it is not found.
- There is no notice for a rebase, a merge or a cherry-pick, or when the check
  takes too long. After a revert, or a commit that follows `git merge --squash`,
  there can be one.

### Systems

0.11.0 is not tested on Windows.

## 0.10.0 - 2026-12-26

`ctx why` now starts with the reason behind a commit, in your own words.

### Action needed if you used 0.9.0

[Update the plugin](README.md#update-to-a-newer-version). Nothing else is needed:
you do not have to run any command. The update deletes no captured data.

### Added

- **A reason in `ctx why`** ([README](README.md#the-reason-in-ctx-why)). Each
  commit starts with a dated quote of what you said while it was prepared: a
  sentence you typed, or your answer to a question from Claude, with the
  question. There are at most two short quotes. When nothing matches the commit,
  `ctx why` says that no reason was found. No model is called.
- Reasons also come from sessions that you captured or imported before the
  update.
- `ctx why --json` has a new `reason` field for each commit: a list of quotes
  (`session_id`, `date`, `text`, `question`). It is `[]` when no words match, and
  `null` when the reason was not looked up, for example for a commit without a
  session.

### Changed

- **The prompts in `ctx why` leave out automatic messages**, such as the notice
  that a background task finished. The count of earlier prompts leaves them out
  too. Text that your editor adds around a prompt is removed.
- `ctx why` now updates the search index first, so it takes a little longer. If
  another process is updating the index, it waits up to 2 seconds. Then it shows
  the reason it already has, or says that it did not look one up. Run it again
  later.

### Known limits

- A reason belongs to a whole commit. It may be about another file or line, and
  you may have changed your mind later.
- Reasons are picked by words shared with the commit message and file names. A
  real reason can be missed, and a question or pasted output can be picked. If
  you write in another language than your commit messages, there is often no
  reason.
- A commit without a captured session has no reason.
- Search, `ctx map` and the first-prompt brief can still show or match automatic
  messages.

### Systems

0.10.0 is not tested on Windows.

## 0.9.0 - 2026-12-26

wscontext now shows what else a change may touch, before you make it.

### Action needed if you used 0.8.0

[Update the plugin](README.md#update-to-a-newer-version). Nothing else is needed:
you do not have to run `ctx init` or `ctx rebuild`. The update deletes no
captured session or commit link.

### Removed

- `ctx code` and `ctx impact`. `ctx map <file>...` takes their place. To find
  where a name is defined, Claude's own search works, and `ctx why <file>#<name>`
  still shows the sessions behind it.

### Added

- **`ctx map <file>...`** ([README](README.md#see-what-else-a-change-touches)):
  other files and tests that may need a change when these files change, each with
  its reason, and past sessions about them.
- **A plan hint.** When Claude writes a plan that names files,
  it may get a short hint with up to 5 files that the plan does not name. It is
  added to what Claude reads. To turn it off, set `plan_hint = false` in the
  `[graph]` section of `.wscontext/config.toml`. It is on by default, except if
  your settings file has `[retrieval] enabled = false`.

### Changed

- **The code graph is built and kept up to date by itself:** after `ctx init`,
  commits, branch switches, merges and rebases, in the background. If you update
  from 0.8.0, a missing or old graph is rebuilt when a session starts.
  `ctx doctor` says whether the graph is current.
- **More accurate links between code.** A call to the standard library or to a
  package no longer counts as a call to your own function with the same name. A
  file depends on another file only if it imports it.
- `ctx stats` counts the plan hints on its `Used` line.
- Claude waits for a short hook after it writes or edits a Markdown file: about
  0.2 seconds on a Mac.

### Known limits

- A plan that names no files gets no hint, and neither does a plan that is not
  written to a Markdown file.
- A new or renamed file has little history.

### Systems

0.9.0 is not tested on Windows.

## 0.8.0 - 2026-12-26

A smaller wscontext: fewer parts, commands and settings, and more exact commit
links.

### Action needed if you used 0.7.0

1. **Finish your open Claude Code sessions before you update**, and do not resume
   old shared sessions after it. A shared session that goes on after the update
   can keep an older copy in the shared history.
2. [Update the plugin](README.md#update-to-a-newer-version).
3. **Run `ctx init` again** in each repository. It replaces the `CLAUDE.md` block
   with the new one. `ctx doctor` says when the block is old.
4. **Add search by meaning again** with `ctx meaning add`, if you used it. It is
   no longer part of the normal install. Without it, `ctx find` matches words
   only.

The update deletes no captured session, commit link or decision record. An old
settings file or an old `CLAUDE.md` block causes no error.

### Removed

- **The session-start brief** and the `ctx brief` command. A new session no longer
  gets a list of recent work, also not after `/clear` or compaction. The
  first-prompt brief and the notices stay.
- **Search in Markdown documents.** `ctx find` searches sessions and commits, and
  `ctx import` offers sessions only. Your documents are not changed.
- **Decision records**, with the `ctx decisions` and `ctx distill` commands. No
  part of wscontext spends Claude usage by itself any more, also where this was
  switched on. Records that exist stay in the stored history, and accepted ones
  stay in `.wscontext/decisions/`. wscontext does not read them. With sharing on,
  records in the history are still shared. `ctx forget` and
  `ctx uninstall --data` still delete records made from the removed data.
- `ctx eval` and the detailed views of `ctx stats`. They are developer tools now:
  `ctx dev eval` and `ctx dev stats`.

### Settings that have no effect any more

wscontext now reads six settings: `[redaction] extra_patterns`, `[sync] remote`,
`[retention] raw_days`, `[capture] tool_result_max_chars`,
`[retrieval] prompt_brief` and `[graph] exclude`. Every other value is fixed. Your
settings file is not rewritten, and `ctx doctor` names the settings that it
ignores, changed ones first.

| Section | Ignored settings |
|---|---|
| `[capture]` | `precompact_snapshot`, `stale_session_minutes` |
| `[retrieval]` | `enabled`, `brief` |
| `[sync]` | `fetch_throttle_seconds` |
| `[hooks]` | `time_budget_ms` |
| `[logs]` | `max_bytes` |
| `[store]` | `session_warn_bytes`, `store_warn_bytes` |
| `[graph]` | `languages`, `query_budget_ms`, `cochange_commits` |
| `[documents]` | `paths` |
| `[distill]` | all |
| `[search]` | all |

`[retrieval] enabled = false` no longer switches search off. It only keeps the
first-prompt brief off.

### Changed

- **Commit links.** A commit is linked to the session that made it, and to each
  session that edited a file in it, if that edit was not committed yet. A session
  that is only open gets no link. This also works for a commit that you make outside Claude Code. Existing
  links do not change.
- `ctx init` asks whether to add earlier sessions of the repository.
- `ctx stats` is one screen: is it working, what was captured, was it used.
- `ctx --help` shows the everyday commands first.
- Sessions with no prompts are not listed, searched or counted. `ctx show` still
  opens them.
- Claude is no longer told to run `ctx` before it changes or searches code. It is
  told that `ctx` results are history, and that code and documents win.
- The normal install is much smaller: the plugin's Python environment takes 7 MB
  on a Mac, down from 164 MB.

### Added

- `ctx meaning add` and `ctx meaning remove`.
- `ctx doctor` and `ctx stats` warn when recent Claude Code transcripts hold
  entries that wscontext does not know.

### Fixed

- Tool calls made while Claude's shell was in a folder inside `.git/` are
  captured.
- `ctx forget` also removes the session's text from the search index.

### Systems

0.8.0 is not tested on Windows. 0.7.0 was.

## 0.7.0 - 2026-12-24

The first published release. It installs from GitHub
([README](README.md#install-and-get-a-first-answer)).

### Action needed if you used 0.6.0

- **A repository where you never ran `ctx init` is no longer captured.** Run
  `ctx init` in every repository that you want to keep capturing. A repository
  with a `.wscontext/config.toml` needs nothing. Data that was already captured
  stays, and you can still read it.

### Changed

- Capture happens only in repositories that are set up. `ctx uninstall` now also
  switches capture off for the clone, and `ctx init` switches it on again.
- `ctx uninstall` says how much captured data is left and how to delete it.
- `ctx show --full` prints tool inputs and results whole, on one page.
- One launcher is used on all systems. On Windows, Git for Windows is required.

### Added

- `ctx uninstall --data`: preview, then delete, this repository's captured data.
- Windows 11 and Linux were tested. On Windows on ARM, search by meaning is not
  available.
- `ctx find` says `meaning-partial` when search by meaning does not cover every
  entry yet.
- A user guide in the README, and [docs/developing.md](docs/developing.md).

### Fixed

- Passwords inside URLs are masked.
- Text outside the system code page no longer breaks `ctx` on Windows, and
  importing documents works with Windows line ends in the config file.
- `ctx init`, `ctx uninstall` and `ctx sync --setup` keep a file's line ends.
- `ctx sync --setup` accepts a comment after `[sync]` in the config file.
- A session that just got a prompt is no longer dropped as idle.
- `/clear` at the start of a session is no longer shown as its title or as a
  prompt in `ctx why`. Titles already indexed change after `ctx rebuild --index`.

## Before 0.7.0

Versions up to 0.6.0 were not published. They added session capture and commit
links, `ctx why`, shared history, search by words and by meaning, the session
brief, the code graph for Python, TypeScript, JavaScript and Rust, import of past
work, decision records and statistics.
