---
name: stats
description: Use when the user asks how wscontext is doing, whether it works, how much was captured, how large the stored history is, or how often `ctx` was used. Runs `ctx stats` and explains the screen.
---

# stats

Run `ctx stats` and explain the screen in plain terms. It works offline and
changes nothing.

- `Working`: whether capture is on in this clone, how many hook or worker runs
  failed in the last 7 days, and when the last session was captured.
- `Captured`: the sessions, the commits and how many of them have a linked
  session, and the size on disk of what wscontext holds for this repository.
- `Used`: over the last 30 days, the `ctx` lookups by Claude and by the user
  (`why`, `find`, `show`, `sessions`, `map`, `after`), the sessions that got a
  brief of related past work with their first prompt, the plan hints given
  (files a plan did not name), and the commit notices printed (a commit removed
  names that documents still use).
- `Problem`: present only when something is wrong. It names the command to run.
  - Capture off or not set up: `ctx init`, which changes the repository, so run
    it only when the user asks for it.
  - Failed hooks or workers, or a size limit exceeded: run `ctx doctor` and
    explain what it says. A failed run means data may be missing.
  - `unknown transcript entries`: recent Claude Code transcripts hold entries
    this version of wscontext does not know. The stored copy keeps them.
    Updating wscontext is the fix.
  - A failed push: ask the user to run `ctx sync` in a terminal outside Claude
    Code. Never run it yourself.

`--since 7d` (or a date) changes the period of the `Used` line only. `--json`
gives the same values.
