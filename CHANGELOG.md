# Changelog

## 0.7.0 - not released yet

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
