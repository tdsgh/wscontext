# wscontext — stage 4 feature description

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-4.md`, kept local and
not in the repository.

## 1. Purpose

wscontext finds past work by its words. A question asked in other words misses
it. A decision that was reversed still matches as well as the decision that
replaced it. Long sessions bury the few lines that matter under tool output.

This stage adds decision records: short statements of what was chosen, why,
and what was rejected, each with a status. They are made from finished
sessions and from chosen documents, and a person reviews them. Search also
learns to match by meaning. The stage also fixes the sync defects that the
Alpha sync test found, so that sharing works for the second developer at Beta.

## 2. What we are building

- **Decision records.** A record states one decision, where it came from, the
  code it concerns, and whether it is still current.
- **Distillation.** An LLM reads a finished session, or a section of a chosen
  document, and writes decision records. It runs after the session, never
  while the agent works. It is off until the operator turns it on.
- **Review.** The operator accepts, edits or rejects a machine-written record.
  An accepted record becomes a file in the repository. Review is optional:
  every record is used as soon as it is made, labelled machine-written.
- **Supersession.** A new decision can replace an older one. The older one is
  then marked superseded, and search never shows it as current.
- **Decisions in search.** `ctx find` and `ctx why` show decision records,
  ranked above raw session text.
- **Search by meaning.** A local embedding model lets `ctx find` match a
  question to past work that uses other words. Its ranking is merged with the
  word ranking.
- **Sync fixes.** Five defects from the Alpha sync test.

## 3. Scope of stage 4

**In.**

- Decision records and how they are shown (§ 4).
- Distillation from sessions and from chosen documents (§ 5).
- Review and supersession (§ 6).
- Decision records in `ctx find`, `ctx why` and the prompt brief (§ 7).
- Search by meaning in `ctx find` (§ 8).
- The five sync defects from the Alpha sync test (§ 9).
- New figures in `ctx stats` (§ 10).

**Out.**

- A way to push the history ref with a key that needs a passphrase, while the
  agent still cannot push. This stage reports the failure; it does not solve
  the credential.
- Search by meaning in the briefs. The briefs run inside hooks, which have no
  time for an embedding model.
- An embedding service or any model that runs outside the machine.
- Distillation by anything other than an LLM, such as fixed patterns.
- Decision records across repositories.
- Changing decisions already written in `docs/adr.md` or other documents. A
  record points at its section; it never edits the document.

## 4. Decision records

**The operator can see:**

- Each record holds:
  - the decision, in one sentence;
  - why it was taken;
  - the alternatives that were rejected, when the source names them;
  - the files and code names it concerns;
  - its source: a session and the exchange where it was decided, or a
    document section;
  - the date of the source and its Git author;
  - its status: **active** or **superseded**, with the record that replaced it;
  - its origin: **machine-written** or **reviewed**.
- `ctx decisions` lists records, newest first. It can filter by status, by
  origin, by file and by session.
- `ctx show` on a record shows all of it, with a link to its source.
- Every record shown says whether the files and code names it concerns still
  exist. A record whose code is gone, or has changed since its source, is
  flagged.

**The operator can change:** a record, only through review (§ 6).

**Deliberately cannot:**

- See a record without its source. Every record links back to the exchange or
  section it came from.
- Get a record for a decision that the source does not state. A record is not
  a summary of the session.

## 5. Distillation

**The operator can see:**

- Distillation is off until the operator turns it on.
- `ctx init` and `ctx import` end with one line on distillation: whether it is
  on, how many sessions and document sections are not distilled yet, how many
  of them fall within the backlog limit, and the command that shows the
  preview. When it is off, the line also names the
  setting that turns it on.
- Distillation uses headless Claude Code with the operator's own login. It
  spends the operator's Claude Code usage and needs no separate key.
- With distillation on, everything is distilled with no further step:
  - each session, after it ends or is finalized as idle;
  - each section of the chosen documents (from the import stage), and again
    whenever the section changes;
  - the backlog: sessions captured or imported before distillation was turned
    on, and sections not distilled yet. The backlog is worked through in the
    background, newest first, and only up to a limit: by default the last 30
    sessions. Older sessions are distilled only when the operator asks with
    `ctx distill`.
- Distillation runs in the background, never while the agent works, and never
  delays a commit.
- A section that already marks a decision as superseded, such as an ADR entry
  marked `Superseded by ADR-0NN`, gives a record with that status.
- `ctx distill` with no argument shows what is not distilled yet and an
  estimate of the LLM usage it would spend. It writes nothing and spends
  nothing. The operator can run it before turning distillation on, to see
  what the backlog would cost.
- Each run adds a line to a distillation log: what was distilled, how many
  records came out, and the usage spent.
- The operator is told about unusual spending: when distillation spends more
  in one day than a set amount, or when one session or section costs several
  times more than usual. The next Claude Code session in the repository says
  so in one line, with the amount and the command that shows the details.
  `ctx doctor` and `ctx stats` show it too. Distillation itself goes on.

**The operator can change:**

- Turn distillation on or off, in the repository's configuration.
- The backlog limit, as a number of sessions, in the same configuration.
- The model distillation uses, in the same configuration. The default model
  favours the quality of the records; a cheaper model is an option.
- The daily amount above which spending counts as unusual.
- Distill chosen sessions or sections at once, with `ctx distill`, instead of
  waiting for the background.
- Distill a session or section again.

**Deliberately cannot:**

- Distill a session that is still open.
- Distill the same session or section twice by accident. A session already
  distilled, here or on a teammate's machine and shared through sync, is not
  distilled again. Distilling it again is an explicit choice.
- Send text that has not passed through the redactor. Distillation sends only
  the stored, redacted copy of a session.
- Have the distiller's own LLM calls captured as Claude Code sessions of the
  repository.

## 6. Review and supersession

**The operator can see:**

- Review is optional. Every record is used in search and the briefs as soon
  as it is made. Nothing waits for a person.
- `ctx decisions --unreviewed` lists machine-written records, newest first,
  for an operator who wants to check them.
- When a new record replaces an active one, the distiller marks the old one
  superseded at once, whether it is machine-written or reviewed. The new
  record names the one it replaced. Search shows the newer record first and
  the older one labelled **superseded**, with the origin of the replacement.
- The file of a reviewed record is never edited by the distiller. When a
  machine-written record supersedes it, the new status is kept in wscontext's
  records and shown everywhere the record appears.

**The operator can change:**

- Accept a record. It becomes **reviewed** and is written as a file under
  `.wscontext/decisions/`, to commit with the code like any other change.
- Edit a record before accepting it.
- Reject a record. It is removed and not made again from the same source.
- Undo a replacement, which makes the old record active again.
- Mark any record superseded by another record, by hand.

**Deliberately cannot:**

- Delete a reviewed record by rejecting it. A reviewed record is a file in the
  repository and is removed like one.

## 7. Decisions in search and the briefs

**The operator can see:**

- `ctx find` lists matching sessions, commits and document sections as
  before. Above that list it can show up to two active decision records that
  match closely, in a block of their own, chosen as the brief on a first prompt
  chooses them. Records never mix into the list, so they do not push sessions
  down. The block is left out when `--kind` or a filter is given.
  `--kind decision` ranks records alone, superseded ones included and
  labelled.
- Machine-written and reviewed records are both listed, from the moment they
  are made. Each result shows its origin. A rejected record is never listed.
- In `--kind decision`, a superseded record is never listed above the record
  that replaced it, and is always labelled superseded.
- `ctx why <file>:<line>` lists the active records that concern that code,
  after the sessions behind the line.
- The brief on a session's first prompt can name up to two active records that
  match the prompt, within its current token budget. It never names a
  superseded record.

**Deliberately cannot:**

- See decision records in the brief at session start. It stays about recent
  sessions.
- Have a record shown when retrieval is switched off for the benchmark.

## 8. Search by meaning

**The operator can see:**

- `ctx find` matches a question to sessions, commits, document sections and
  decision records that mean the same thing in other words. Results found
  both ways and results found one way are merged into one ranking.
- The embedding model runs on this machine. The first use downloads it once.
  After that, search by meaning works offline.
- When the model is not installed, or the download fails, `ctx find` works by
  words alone and says that search by meaning is off.
- New sessions, documents and records get their embeddings before the next
  `ctx find` answers, as word search does today.

**The operator can change:**

- Turn search by meaning off, in the repository's configuration.
- Change the embedding model, in the same configuration. Existing sessions,
  commits and records are embedded again with the new model; nothing else is
  lost, and word search keeps working while it runs.

**Deliberately cannot:**

- Send text to an outside service for embedding.
- Use search by meaning in the briefs.
- Choose the model per query.

## 9. Sync fixes from Alpha

**The operator can see:**

- When a background history push fails, the next Claude Code session in the
  repository tells the operator in one line, with the command that finishes
  the push (`ctx sync`, from a terminal). A session that is already open tells
  the operator at the next prompt.
- The agent sees the same notice. It repeats the notice at the start of its
  next reply, because some editors do not show the one-line notice. It asks
  the operator to run `ctx sync` in a terminal outside Claude Code and does
  not run it itself.
- After a failed history push, the operator's next `git push` prints a
  one-line reminder to run `ctx sync` in that terminal.
- Any successful push clears the notice, whether the background push or
  `ctx sync` made it.
- `ctx doctor` reports a failed background push as a history push failure,
  with its time and Git's reason. It shows sync as failing until a push
  succeeds. It no longer counts it as a failed Claude Code hook.
- A push made while a session is still open shares the session as it stands,
  marked unfinished. The final copy goes out with a later push. In the other
  checkout, `ctx show` and `ctx sessions` show the session marked unfinished,
  instead of `no session '<id>'`.
- When two sessions were active at commit time, `ctx why` lists first the
  session that changed the file. Start time orders sessions only when that
  does not decide.
- `ctx sync --dry-run` shows what a sync would fetch and push: how many
  sessions and commit links each way. `ctx sync --status` keeps showing the
  state of the last fetch and push.

**Deliberately cannot:**

- Push the history ref from a hook with a key that needs a passphrase (§ 3).

## 10. Monitoring

**The operator can see, in `ctx stats`:**

- Decision records by status (active, superseded) and by origin
  (machine-written, reviewed), and how many wait for review.
- Distillation runs, sessions distilled, records made, and the LLM usage
  spent, per day, with the days of unusual spending marked.
- Sessions left out of the backlog by its limit.
- Embedding coverage: the share of sessions, commits, document sections and
  records that have embeddings.

## 11. Cross-cutting requirements

- Hooks stay within their time budget. Distillation and embedding never run
  inside a hook.
- Everything distillation writes passes through the redactor.
- Machine-written records are stored and shared like sessions: in wscontext's
  store, and with sync on, through the history ref. Reviewed records are files
  in the repository.
- Every derived part, including embeddings, can be rebuilt from the store and
  the repository. `ctx rebuild` rebuilds them.
- Search works with word search alone, as today, when the embedding model is
  missing or switched off.
- The setting that switches retrieval off for the benchmark also hides
  decision records and turns off search by meaning.
- Distillation never runs a command or edits a file. It reads redacted text
  and writes records.
- New dependencies install on macOS, Linux and Windows.

## 12. Feasibility

- **Already proven.** The search index already holds sessions, commits and
  document sections in one ranking. Background workers already run after a
  session ends and after Git hooks. The import stage's preview-then-choose
  flow is the model for `ctx distill`. Headless Claude Code runs drive the
  acceptance scripts and the benchmark.
- **New but straightforward.** A new kind of search result. A review command.
  Records as files in the working tree. The sync fixes for `ctx doctor`,
  `ctx why` and `ctx sync --dry-run`.
- **Known costs.**
  - Distillation spends LLM usage for every session and section, including
    the backlog of up to 30 sessions when it is first turned on. The cost per
    session is measured during the build on the eval corpus. That figure sets
    the default daily amount for the spending notice. `ctx distill` shows an
    estimate before distillation is turned on.
  - Machine-written records can be wrong or miss decisions, and they are used
    before anyone checks them. A wrong replacement can mark a valid decision
    superseded. The labels show the origin, and the operator can undo it.
  - The embedding model adds a one-time download and disk space, and the
    first build embeds every existing row.
  - Two machines that distill the same session at the same time can both make
    records for it.
  - Sharing an open session pushes it more than once.
  - The prompt brief stays word-based, so it misses paraphrases.
- **Blocked.** Nothing. The passphrase case is out of scope (§ 3).

## 13. Open questions

None. The stage gate is in
[roadmap-0.7.0.md § Stage 4](roadmap-0.7.0.md#stage-4--distillation-and-semantic-search).

## 14. Beyond stage 4

- Pushing the history ref with a key that needs a passphrase (the credential
  question from Alpha).
- Search by meaning in the briefs.
- Decision records in `ctx impact`.
- A record that follows its code through a rename.
- Turning reviewed records into ADR entries.

## 15. Notes for implementation planning

Working notes, not requirements.

The internal `hook`, `worker` and `git-hook` commands run on the standard
library only. Distillation and embedding need an LLM client and an embedding
runtime, so they need a home of their own, as the graph worker has. Planning
decides where that home is, how it is started after a session ends, and how
`ctx find` embeds what is missing within a time budget.

The design already names sqlite-vec for vectors and reciprocal rank fusion for
merging rankings. The embedding runtime and model are not chosen. They must
install on Windows, stay small enough for a first-use download, and run fast
enough on a laptop CPU to embed this repository's sessions in a few minutes.

Distillation runs headless Claude Code, so each run fires the plugin's own
hooks. Planning decides how such runs stay out of capture, and how the
distiller's prompt keeps it to reading text and writing records. Its output
must have a fixed shape that a test can check.

The search index has one table for sessions, commits and documents. Decision
records can be one more kind in it. Supersession needs a separate place that
a ranking query can read, so that a superseded record never ranks above its
replacement.

The eval corpus is fixed and recorded once. The gate needs decision records
for it, including some that supersede others, and questions phrased in other
words. Recording them spends API usage once. After that, the eval scores
search against the recorded records, so LLM output does not change between
runs.

The sync fixes are built first and can ship as their own release, before
distillation. They touch the history push worker, `ctx doctor`, the merge of a
session copy that grows between pushes, and the ordering in `ctx why`. Merge
already keeps the larger copy of a file. Planning checks that an unfinished
copy is always replaced by the final one, on both sides.
