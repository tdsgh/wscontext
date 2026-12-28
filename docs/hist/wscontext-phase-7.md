# wscontext — stage 7 feature description

**Status:** Draft, in review.

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-7.md`, kept local and
not in the repository. The stage summary is in
[roadmap-0.11.0.md](roadmap-0.11.0.md#stage-7--change-map).

## 1. Purpose

A plan for a change names the files that will change. In practice it often
misses some. Those files are found later, during the build or in a fix after it.

The code graph already knows two things that point to such files: which files
usually change together, and which code depends on which. Today Claude reaches
that knowledge only through `ctx impact`, one name at a time, and rarely calls
it. Its list of callers also contains wrong ones, because a call is matched by
name only.

This stage gives the graph a new job: before a change is made, show what else
it touches.

## 2. What we are building

- **A change map.** One command takes the files that are expected to change
  and shows what else is likely to change with them, the tests that cover them
  and the past sessions about them.
- **More accurate links.** A call to a function of the standard library or of a
  package no longer counts as a call to the project's own function of the same
  name.
- **A short, ordered list.** Files that change together come first, then code
  that depends on the listed files. Each suggestion says why it is there.
- **A hint while planning.** When Claude finishes a plan that names code files,
  it gets the strong suggestions that the plan does not name. Nobody has to ask
  for it.
- **A graph that is always there.** The graph is built and kept current without
  anyone running a command.
- **Two commands fewer.** `ctx code` and `ctx impact` are removed.

## 3. Scope of stage 7

**In.**

- The change map command (§ 4).
- More accurate links between code (§ 5).
- The hint while planning (§ 6).
- A graph that exists without asking (§ 7).
- Removed commands (§ 8).
- What Claude is told, statistics and settings (§ 9).
- Update from 0.8.0 (§ 10).
- A replay script that measures the map on finished plans (§ 13).

**Out.**

- Documents that mention the changed files. Stage 9 lists them.
- Comparing a finished change with its plan. That is stage 9.
- Any change in claude-kit. Stage 10 makes the kit call the map.
- Changes to `ctx why`, `ctx find` and `ctx show`. `ctx why` on a name keeps
  working.
- A search for where a name is defined. Claude's own search does that.
- Following a file through a rename. Its history still starts again after a
  rename.
- New languages. The graph keeps Python, TypeScript, JavaScript and Rust.

## 4. The change map

**A user, or Claude, can:**

- Run `ctx map` with one or more files that are expected to change. Folders are
  not accepted.
- Name a file that does not exist yet. The map says that it is new and makes no
  suggestions from it.
- Ask for the full lists with `--full`, and for the same content as JSON with
  `--json`, as with the other commands.

**A user can see, in this order:**

1. **Files that are likely to change too.** One list. Files that changed
   together with the listed files in past commits come first. Then code that
   depends on the listed files. A file that has both signals is listed once,
   with both reasons. Each line says why, for example "changed together with
   `a.py` in 6 of its 9 commits" or "imports `a.py` and calls `load()`".
2. **Tests.** Test files that import or call the listed files, or that changed
   together with them.
3. **Past sessions.** The newest sessions whose commits changed the listed
   files, each with its date and first prompt, and the command that opens it.

The listed files themselves never appear as suggestions. Documents never appear
either: stage 9 lists them.

By default the map is short: at most 10 files, 5 tests and 5 sessions. When
more exist, the map says how many were left out.

**Required:**

- When the graph may be out of date or incomplete, the map says so, as the
  graph commands do today.
- A file the graph does not read, for example because of its language or the
  paths the graph leaves out, still gets "changed together" suggestions. The
  map says that it has no dependency information for that file.
- A repository with little Git history gets few "changed together" results. The
  map says how many commits it could use when that number is small.

**Deliberately cannot:**

- Take a plan document and find the files in it. The command takes a list of
  files. The hint (§ 6) is what reads plans.
- Show code that depends on the listed files through a chain of other files.
  The map lists direct links only.

## 5. More accurate links

**A user can see:**

- A call through a module or package that comes from outside the project is not
  listed as a call to the project's code. `re.search()` is not a call to the
  project's `search()`.
- A file is listed as depending on a listed file only when it imports that file
  or calls code it imported from that file. A file that only uses a function of
  the same name is not listed.

**Required:**

- `ctx why` on a name gives the same or fewer wrong results than in 0.8.0.

## 6. The hint while planning

A plan is the text Claude presents when it finishes plan mode in Claude Code,
and a Markdown file that Claude writes whose name contains `plan`.

**Claude can see:**

- When it finishes a plan that names code files, a short hint with the strong
  suggestions that the plan does not name: at most 5 files, each with its reason
  in one line, and the `ctx map` command that gives the full map.
- Nothing when there is no strong suggestion, when the plan names no code
  files, or when the graph does not exist yet.

A strong suggestion is one that is right much more often than the average
suggestion of the map. Section 13 fixes how often.

**Required:**

- The hint appears at most once for each plan in a session. A later change to
  the same plan gets no second hint.
- The hint says that it comes from past commits and links in the code, and that
  it is a suggestion, not a rule.
- The hint stays silent on other documents that name code files, such as an
  architecture document or a README.
- The hint does not change how Claude Code behaves. It does not block a plan,
  ask the user anything or change the plan.
- The hint does not slow down Claude: it stays inside the time budget of the
  other hooks. When the graph cannot answer in time, there is no hint.

**The operator can:**

- Turn the hint off with one setting (§ 9).

**Deliberately cannot:**

- Get a hint for a plan that only describes behaviour and names no files. The
  map needs file names.

## 7. A graph that exists without asking

Today the graph is built the first time someone runs a graph command. A hint
that depends on that would never appear in a repository where nobody does.

**Required:**

- After `ctx init`, the graph is built in the background. `ctx init` does not
  wait for it.
- The graph is kept current in the background after commits, branch switches
  and merges, as it is after branch switches and merges today.
- Building the graph never delays a session or a commit beyond today's time
  budgets.

**The operator can see:**

- `ctx doctor` says whether the graph exists and is current.

## 8. Removed commands

`ctx code` and `ctx impact` are removed. Each one says that it was removed, in
which version, and that `ctx map` takes its place.

`ctx why` on a name, `ctx rebuild --graph` and the developer statistics of the
graph stay.

## 9. What Claude is told, statistics and settings

**What Claude is told.** The skill that comes with the plugin describes
`ctx map`: use it when a change will touch several files, before writing the
plan. The block in `CLAUDE.md` does not change, so nobody has to run `ctx init`
again after the update.

**Statistics.** The `Used` line of `ctx stats` counts the hints given, next to
the first-prompt briefs. A `ctx map` run counts as a lookup.

**Settings.** One setting is added:

| Setting | Reason to change it |
|---|---|
| Change-map hint on or off | The user does not want text added automatically |

Every other new value is fixed.

## 10. Update from 0.8.0

This stage ends with a release, version 0.9.0.

**A user can see:**

- The list of changes names the new command, the hint, the setting that turns it
  off, and the two removed commands.

**Required:**

- The update deletes no captured session or commit link.
- The graph is rebuilt by itself when its format changes. Nobody has to run
  `ctx rebuild`.
- A teammate who still has 0.8.0 can share history with one who has 0.9.0, in
  both directions.

## 11. Cross-cutting requirements

- Everything works on macOS and Linux. Version 0.9.0 is not tested on Windows,
  and the README says so.
- Nothing slows down a session or a commit more than in 0.8.0.
- wscontext does not mention any other plugin or way of working. The rule for
  what counts as a plan names no plugin's files.
- The README and the documents that describe wscontext match the new commands.

## 12. Acceptance

- The offline tests pass, and so do the acceptance scenarios of the parts that
  remain. The scenarios of `ctx code` and `ctx impact` are removed or moved to
  `ctx map`, and the report names each one.
- The replay in § 13 meets both limits for the map and both limits for the
  hint.
- In a test repository where `re.search()` is called next to the project's own
  `search()`, the map and `ctx why` do not link the two.
- A plan finished in plan mode that names code files gets the hint once. A
  second change to it gets none. An architecture document and a README that
  name the same files get none.
- A plan that names no code files gets no hint. A repository with no graph yet
  gets no hint, and its graph is built in the background.
- After `ctx init` in a new repository, the graph exists without any graph
  command being run.
- `ctx code` and `ctx impact` say that they were removed and name `ctx map`.
- The hint and a commit stay inside their time budgets on the large repository
  used for the stage 6 speed check.
- A repository captured with 0.8.0 is updated. The number of sessions and links
  before and after is the same.
- One scenario with a real Claude Code session: Claude finishes a plan in plan
  mode and receives the hint. This scenario spends API usage.

## 13. How the map is measured

A replay script takes finished steps of this repository. For each step it has
the files the step's plan named and the commit that built it. It builds the
graph as it was before that commit, runs the map on the named files, and
compares the suggestions with the files the commit changed.

- **The replay set.** Every finished step whose plan names at least three files
  that existed before the step. The first check found 18 such steps in the
  stages before stage 6; stage 6 adds its own.
- **A missed file.** A file that the commit changed, that existed before, and
  that the plan did not name. Documents do not count.
- **What counts for one step.** At most as many missed files as the list can show:
  10 files and 5 tests for the map, 5 files for the hint. A step that removes a whole
  feature can miss far more files than a short list holds.
- **A right suggestion.** A suggested file that the commit changed.

**The limits:**

| | Missed files the list names, of those that count | Suggestions that are right |
|---|---|---|
| The map, default length | at least 40% | at least 20% |
| The hint, strong suggestions only | at least 20% | at least 30% |

The script is a developer tool, like `ctx eval`. It is not part of the
plugin.

## 14. Feasibility

- **Already proven.**
  - A first check on the 18 steps, using the code as it was before each step,
    found 172 changed files. The plans had not named 64 of them. "Changed
    together" pointed to 17 of the 64 with 70 suggestions, about 1 right in 4.
    "Imports" pointed to 26 with 307 suggestions, about 1 right in 12. Either
    one pointed to 32, half of the missed files. This was Python only, in one
    repository, and with no limit on the length of the list.
  - Claude Code gives a hook the text and the file path of a plan when Claude
    finishes plan mode, and a hook can add text that Claude reads.
  - The graph already stores "changed together" counts for every file, imports,
    calls and the sessions behind each change.
- **New but straightforward.** The `ctx map` command, the order of the list, the
  removed commands, the setting, the count in `ctx stats`, the background build
  after `ctx init`.
- **Known costs.**
  - Each language part has to tell calls into the project apart from calls into
    other code. This is new work in all four parts.
  - A short list misses some files that a long list would name. The limits in
    § 13 accept that.
  - Users of `ctx code` lose the command. Claude's own search finds definitions.
  - The real Claude Code scenario spends API usage.
- **Not checked.**
  - Whether the hint for plan mode reaches Claude before or after the user
    approves the plan. Both are useful; before is better.
  - Whether the limits in § 13 hold in other work. A trial ranking on 28 steps, stage 6
    included, meets all four: 46% and 23% for the map, 37% and 36% for the hint. It was
    chosen on the same steps. On the 23 steps before stage 6, only 16% of the map's
    suggestions were right.
  - Windows.

## 15. Open questions

None. All three were answered on 2026-12-26 with the recommended choice:

1. **What counts as a plan.** The plan Claude presents in plan mode, and
   Markdown files Claude writes whose name contains `plan` (§ 6).
2. **The limits.** The values in § 13. After the trial, the user also decided on
   2026-12-26 how many missed files count for one step.
3. **Languages.** The more accurate links in all four languages (§ 5).

## 16. Beyond stage 7

- A short reason for existing code, shown to Claude without asking (stage 8).
- Planned against changed files, and documents to check (stage 9).
- The kit's build-plan step uses the map, and each strong suggestion is added to
  the plan or marked as not affected (stage 10).
- Whether the automatic hints stay is decided by the proof (stage 11).

## 17. Notes for implementation planning

Working notes, not requirements.

The hint runs inside a hook, so it can use only the standard library and must
exit within the hook budget. The graph is a SQLite file and can be read that
way, but it cannot be refreshed inside the hook, because parsing needs
tree-sitter. The hint therefore reads the graph as it is, and when the graph is
stale it says nothing new or starts a background refresh. Today the hook for
finished tools runs in the background, and the output of a background hook
reaches Claude only on the next turn. The hint needs a hook that waits, limited
to the few tools that finish a plan or write a file.

Plan mode gives the hook the plan text and the path of the plan file. Planning
decides which hook moment to use, so that the hint reaches Claude before the
user approves the plan if possible, without blocking or changing the approval.
Finding file names in a plan's text means matching paths against the files the
graph knows, including short forms such as a file name without its folder.
"Once per plan" needs a small record of the plans already answered in each
session.

Calls are stored today as a short name with the definition they sit in. To
leave out calls into other code, each language part has to keep what the call
goes through, and the query has to resolve it through the file's imports. The
graph format changes, and a format change already rebuilds the graph by itself.

"Changed together" counts are already kept for all files. The map needs a rule
for which counts are strong: a share of the commits of the listed file and a
minimum number of commits, as the first check used. The replay script is the
place to choose those values, and they become fixed values in the code.

The replay set lives in build plans that are kept local. The script needs the
list of named files and the commit for each step in a form that can be
committed, without the plans themselves.

Today the graph worker starts only after a branch switch or a merge, and only
when a graph already exists. Starting it after `ctx init` and after a commit
must respect the commit hook's time budget and the rule of one pending worker.

A possible order: more accurate links and the replay script first, because the
limits depend on them; then the map command and its ranking; then the graph
built without asking; then the hint; then the removed commands, statistics,
setting, README and release.
