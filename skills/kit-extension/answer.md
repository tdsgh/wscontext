# The form of the answer

The answer goes to a command of claude-kit, which writes it into the plan. Give it as your final message, with nothing before or after it.

| Form | When |
|---|---|
| `nothing to say` | Nothing is left to check |
| `failed: <reason>`, and below it the parts | A check that you had to do failed. The reason names the check. **Sections** has `## From the past`, and what the other check found is there as usual |
| The parts below | Else, also when nothing was found |

Leave out a part that is empty.

- **Sections:** `## From the past`, and `## Files not affected` when the files were checked. Each in its own block.
- **Changes:** one for each entry with **For:** `a step`, and one for each file to add. Name the entry, the step, and what to put there.
- **Questions:** one for each entry with **For:** `the user`, and one for each file that the user has to decide about. Say what was
  decided before and when, and what the plan says now. Then 2 to 4 answers, each with what it changes in the plan. The recommended one
  comes first.

## The section "From the past"

First the version from your prompt and the date of today. Then one line for each check, then the entries.

| Line | Values |
|---|---|
| **Search before writing** | `1 entry`, `2 entries` and so on, `nothing found`, `failed: <reason>`, `not done: <reason>` |
| **Check of the plan** | The same |
| **Check of the files** | `N added, M not affected`, `failed: <reason>`, `not done: <reason>`. A file in a question is in neither number |
| **Kind** | `conflict`, `rejected`, `fact`, `question` |
| **For** | `a step`, or `the user`. Always `the user` when the entry contradicts the plan or the description, or changes what the stage builds |
| **Found** | What was decided or found, in one or two sentences |
| **Source** | The date, and the full ID of the session or commit: ``2026-11-17, session `<id>` `` or ``2026-11-17, commit `<id>` `` |
| **Quote** | A few words from that session or commit, copied exactly, from one line |
| **Changes** | What changes in the plan, and in which step. For the user: what the answer decides |
| **In a document** | The document that already says it, or `none` |
| **Outcome** | Always `open`. The command changes it later |

- Give only the lines of the checks of this moment. When a finished plan has no line "Search before writing", add it with
  `not done: the plan was written without it`.
- The files cannot be checked without `**Files:**` lines: `not done: the plan lists no files`. When `## Files not affected` was there
  before the first line "Check of the files": `not done: the plan already has the answers`.
- **When the plan already has the section,** give only what is new, under the same title. Write above the block: "The section is there
  already. Put the lines of the checks under its lines, and the entries after its last entry." Leave out the line with the version when
  the same one is there. Go on with the next free number: after P2 comes P3. A new line for a check that failed before goes under the old
  one, and the last one counts.

## Example

A finished plan that had no section yet:

````markdown
**Sections**

```markdown
## From the past

wscontext 0.13.0, 2026-12-29

- **Search before writing:** not done: the plan was written without it
- **Check of the plan:** 2 entries
- **Check of the files:** 1 added, 1 not affected

### P1. Retrying on the server was rejected

- **Kind:** rejected
- **For:** a step
- **Found:** The server must not retry a payment, because the gateway blocks the account after six tries.
- **Source:** 2026-11-17, session `cda28b49-d601-4e6a-8730-01f3d2a2dbb2`
- **Quote:** "no retries on the server, ever"
- **Changes:** WP3 says that only the client retries.
- **In a document:** none
- **Outcome:** open

### P2. Amounts are stored in cents

- **Kind:** conflict
- **For:** the user
- **Found:** Amounts were changed from decimals to whole cents, after rounding errors in the monthly report.
- **Source:** 2026-10-02, commit `4f1c2ab90d3e`
- **Quote:** "store amounts as integer cents"
- **Changes:** The answer decides the type of the new column in WP2.
- **In a document:** `docs/data-model.md`
- **Outcome:** open
```

```markdown
## Files not affected

These files often changed together with files of the plan. Checked 2026-12-29.

- `src/pay/report.py`: reads only the totals, and their form stays the same.
```

**Changes**

- P1, WP3: "Only the client retries. The server gives the error back at once."
- WP2, `**Files:**` line: `src/pay/export.py` (suggested by the check). It writes the columns of the table by name, so the new column has
  to be added there.

**Questions**

- P2: On 2026-10-02 it was decided to store amounts as whole cents. WP2 now adds the column `fee` as a decimal.
  1. Whole cents (recommended). WP2 adds `fee_cents` as an integer.
  2. A decimal, as the plan says. WP2 stays as it is.
````
