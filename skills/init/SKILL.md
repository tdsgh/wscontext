---
name: init
description: Use when the user asks to set up, enable, initialize or check wscontext in a repository, or when `ctx why` reports that nothing is captured because the repository is not set up. Runs `ctx init` and `ctx doctor` and explains the result.
---

# init

`ctx init` changes the repository, so run it only when the user asked for it in
this repository.

1. Run `ctx init`. It creates `.wscontext/config.toml`, chains the Git hooks
   after any existing ones, adds a short wscontext block to `CLAUDE.md`, and
   switches capture on for this clone. Running it again
   replaces the block in place, which is how an older block is upgraded.
2. Run `ctx doctor` and explain each line. Every failure comes with its fix.
3. Tell the user to commit `.wscontext/config.toml` and the `CLAUDE.md` block,
   and to start a new session (`/clear`) so that it is captured from its first
   message.
4. If the user wants the whole team to get the plugin, tell them to add it to
   the repository's committed `.claude/settings.json` themselves:
   `"enabledPlugins": {"wscontext@wscontext": true}`, plus
   `"extraKnownMarketplaces": {"wscontext": {"source": {"source": "github",
   "repo": "tdsgh/wscontext", "ref": "release"}}}`. wscontext never edits that
   file. Each teammate still runs `ctx init` in their clone.

Reading the output:
- `existing hooks kept and chained`: the user's own hooks still run first.
- `not managed by wscontext` with lines to copy: the repository's hooks live in
  a shared directory; the user adds each line by hand.
- `not installed, an original is already parked`: resolve the old
  `<hook>.pre-wscontext` file by hand, then rerun.

Related commands:
- `ctx sync --setup [--remote NAME]` turns on sharing through a Git remote
  name, not a URL. Nothing is shared before this.
- `[retrieval] enabled = false` in `.wscontext/config.toml` turns the briefs,
  `ctx find`, `ctx code`, `ctx impact` and `ctx decisions` off; run `ctx init`
  again so the block drops their lines.
- `ctx uninstall` switches capture off for this clone, removes the hooks and the
  block, and keeps captured data. `ctx init` switches it on again.
- `ctx uninstall --data` previews also deleting this repository's captured data,
  and a `config.toml` that Git does not track. It changes nothing. Show the
  preview to the user; run `ctx uninstall --data --offer TOKEN` only when they
  confirm. Sessions on no remote are lost for good. The deletion is refused
  while a session is active, this one included: ask the user to end every
  session in the repository and run both commands in a terminal, as
  `~/.claude/plugins/data/wscontext-wscontext/bin/ctx uninstall --data`.
