# wscontext — stage 5 feature description

Requirements for a person deciding whether these are the right ones. Technical
design is a later document, `build-plan-wscontext-phase-5.md`, kept local and
not in the repository.

## 1. Purpose

wscontext works for the person who built it, on one Mac. Someone else cannot
yet install a known version, see what changed between versions, or trust that
it runs on Windows or Linux.

This stage makes wscontext ready for people who have never seen it. It adds a
published release, documentation for a new user, a complete uninstall, and
checks on the systems and repository sizes that were never tried. It also
measures whether decision records and search by meaning help the agent.

## 2. What we are building

- **A published release.** A numbered version that anyone can install from
  GitHub with two commands, with a list of changes.
- **User documentation.** A README that takes a new user from install to the
  first useful answer, and back to a clean uninstall.
- **A complete uninstall.** A way to remove everything wscontext added,
  including the captured data.
- **Windows and Linux.** The first real runs on both.
- **Speed in a large repository.** A measurement, and fixes if it is too slow.
- **A benchmark of past-work questions.** The same questions with wscontext off
  and on.

## 3. Scope of stage 5

**In.**

- Release, versions and changelog (§ 4).
- README for new users (§ 5).
- Complete uninstall (§ 6).
- Windows and Linux (§ 7).
- Speed in a large repository (§ 8).
- The benchmark of past-work questions (§ 9).

**Out.**

- The VS Code extension that shows the session behind a line.
- Better matching in search by meaning, and fewer wrong replacements between
  decision records. Both are known limits, and the README states them.
- Pushing history with a key that needs a passphrase.
- Search by meaning on Intel Macs.
- Publishing in a plugin directory run by someone else.
- Removing or changing a session that is already shared. `ctx forget` keeps
  refusing it.

## 4. Release

**The operator can see:**

- This release is version 0.7.0.
- Each release has a version number, a date and a list of changes in plain
  words. A change that needs an action from the user says which action.
- `ctx doctor` shows the installed version, as today.
- The release is on GitHub, and the install commands use the GitHub address,
  not a local folder.

**A user can:**

- Install the release with two commands, with no clone of this repository.
- Update to a newer release and keep all captured data and settings.
- Give the plugin to a team through the repository's committed Claude Code
  settings. The README shows the exact text to add.

**Deliberately cannot:**

- Receive unreleased work by updating. An update gives the latest release.

## 5. User documentation

**A new user can read, in this order:**

- What wscontext does and what it stores, in a few sentences.
- What is needed first, and what works on which system.
- Install, set up one repository, and get a first answer from `ctx why` and
  `ctx find`.
- Privacy: what is captured, what is masked, where it is stored, and what
  leaves the machine and when. It says plainly that masking finds known
  secret shapes and can miss a secret.
- Sharing history with a team, and what teammates then see. It says plainly
  that a shared session cannot be taken back with a `ctx` command, and that a
  secret shared by mistake must be replaced. It also says that sharing was
  tested between clones, not by a real team.
- Costs: which features spend Claude usage, and that they are off by default.
- Statistics.
- Removing a session that is not shared yet, and uninstalling.
- Known limits.

Instructions for developing wscontext itself move out of the README into their
own file.

## 6. Complete uninstall

**The operator can see:**

- `ctx uninstall` works as today: it removes the Git hooks and the text block
  in `CLAUDE.md`, and keeps the captured data. It now also says how much data
  is left, where it is, and how to delete it.

**The operator can:**

- Ask for the captured data of this repository to be deleted as well. A
  preview comes first, and it says how many sessions exist only on this
  machine and would be lost.
- Remove the plugin from the machine by following the README. The README also
  names what stays behind, such as the downloaded search model.

**Deliberately cannot:**

- Delete the team's shared history or committed files by uninstalling.

## 7. Windows and Linux

**A user can:**

- On Windows 11 and on Linux: install, set up a repository, capture a session,
  commit, and get answers from every `ctx` command.
- See in the README which systems were tested, and which features are missing
  on which system.

**Deliberately cannot:**

- Lose the rest of wscontext because one feature is not available on a system.
  Where search by meaning cannot be installed, `ctx find` searches by words
  and says so, as on Intel Macs.

## 8. Speed in a large repository

**The operator can see:**

- A measured result for a large repository, with a long commit history and
  many files: how long the hooks take, how long a commit is delayed, how long
  the first code graph takes to build, and how long `ctx find`, `ctx why` and
  `ctx impact` take.
- The README states the size that was tested.

**Required:**

- Hooks finish within their existing time budget, and none is stopped by it.
- A command that needs more time says what it is still doing, and gives the
  answer it has.

## 9. Benchmark of past-work questions

**The operator can see:**

- The four questions about past work from the Alpha benchmark, each run three
  times with wscontext off and three times with it on. The test data now also
  holds decision records.
- For each side: questions answered correctly, searches, tokens, time and cost.
- A summary in the roadmap, without cost figures. It compares off and on within this run. It is not
  compared with Alpha when the Claude model is different.

**Deliberately cannot:**

- Expect more correct answers than at Alpha, where wscontext already answered
  all of them. This run looks for fewer searches and tokens.
- Have the release depend on the result. The result decides what the README
  says about decision records.

## 10. Cross-cutting requirements

- An update from 0.6.0 keeps every captured session, record and setting.
- Nothing in the published release contains private session data, or names a
  private repository.

## 11. Acceptance

- On a clean system with no earlier wscontext setup, following only the README
  leads to a correct answer from `ctx why`. The clean Windows and Linux systems
  of § 7 can serve for this.
- A repository captured with 0.6.0 is updated to the release. All its sessions
  and settings are still there.
- Uninstall with data removal leaves no wscontext files in the repository
  except the committed ones, and does not change the shared history.
- On Windows 11 and on Linux, the offline tests pass, and so does the path
  from install to `ctx stats`.
- In the large repository, no hook is stopped by its time budget.
- The benchmark runs to the end, and its result is recorded.
- The acceptance runs of the earlier stages still pass.

## 12. Feasibility

- **Already proven.** Installing from a Git address, updating, and removing an
  unshared session all work. Hooks are far under their budget in this
  repository.
- **New but straightforward.** The release and changelog, the README, the
  complete uninstall, and the speed measurement.
- **Known costs.**
  - Windows has never been tried, so the amount of repair work is unknown.
  - Only one developer has used wscontext. Sharing is tested between several
    clones, never by a real team. The README says so.
  - The benchmark, its decision records and the acceptance runs that use Claude
    spend API usage.
- **Blocked.**
  - The Windows check needs a Windows 11 virtual machine.
  - Windows on ARM, which is what a virtual machine on an Apple silicon Mac
    runs, has no ready-made package for one part of search by meaning. As
    things stand, the install there needs a compiler or fails. § 7 requires it
    to work without search by meaning.

## 13. Open questions

1. **Should decision records improve before the release?** In this repository,
   1 of 4 automatic replacements was wrong. Recommended: no. The feature is
   off by default, a wrong replacement can be undone, and four cases are too
   few to tune against.
2. **Which large repository?** Recommended: a well-known public one, so that
   others can repeat the measurement.

## 14. Beyond stage 5

- Removing a session from the shared history. Sync only adds sessions, so any
  clone that still has the session brings it back. It is built when a team needs
  it.
- The VS Code extension.
- A trial by a real team, when there is one.
- A better search model, or a filter that compares results with each other.
- More careful replacement of decision records.
- Pushing history with a key that needs a passphrase.
- Automatic tests on every system for each change.

## 15. Notes for implementation planning

Working notes, not requirements.

The Windows launcher was written but never run. The Git hooks on Windows run
through the shell that comes with Git. Planning should try the launcher early,
because its repair work is the largest unknown. An Intel version of Python on
Windows on ARM may be another way to get search by meaning there; this is not
tested.

The repository has no version tags and no changelog. The history has version
numbers from 0.1.0 to 0.6.0, and planning decides how far back the changelog
goes. An installed plugin updates only when its version number changes, so the
release step must change the number and the tag together. Planning also decides
how the marketplace points at a release and not at the newest commit.

The benchmark's test data holds sessions but no decision records, so they have to
be made once, and checked, before the paid run. Its snapshot was set up with an
older version, and planning checks that the new features are switched on in it.

The parts are independent enough to build in this order: a first try on
Windows, uninstall, speed, the benchmark, then the README and the release.
