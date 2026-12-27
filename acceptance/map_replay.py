"""Replays the change map on finished steps of this repository (docs/hist/wscontext-phase-7.md §13).

    .venv/bin/python acceptance/map_replay.py [--work DIR] [--repo DIR --steps FILE]

Not part of the offline suite. No Claude Code session, no API usage, no network.

For each step in `eval/map/steps.toml` it clones this repository, checks out the parent of the
step's commit, builds the graph there and asks the product's own ranking (`rank.suggest`) for the
files the step's plan named. A suggestion is right when the commit changed the file.

- A missed file: the commit changed it, it existed before, the plan did not name it, and it is no
  document.
- A step counts at most as many missed files as the list can show: 10 files and 5 tests for the
  map, 5 files for the hint.

It prints one line for each step, then the four results for all steps, the steps the ranking was
chosen on, the older steps and the steps of stage 6. Only the results for all steps have limits; it
exits 1 when one is not met. The clones stay under `--work` (default `~/.cache/wscontext-map-replay`)
for the next run; each graph is built again.

With `--repo` and `--steps` it replays the steps of another repository, cloned from `DIR`, and prints
the four results for all of them without a limit. `FILE` is written like `eval/map/steps.toml`,
without `trial`.
"""

import argparse
import sys
import tomllib
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from wscontext.config import Config  # noqa: E402
from wscontext.gitutil import git  # noqa: E402
from wscontext.graph import build, db, rank  # noqa: E402
from wscontext.store.paths import StorePaths  # noqa: E402

STEPS = ROOT / "eval" / "map" / "steps.toml"
MAP_FILES, MAP_TESTS, HINT_FILES = 10, 5, 5
# in the order of `results`
LIMITS = (("map: missed files it names", 0.40), ("map: suggestions that are right", 0.20),
          ("hint: missed files it names", 0.20), ("hint: suggestions that are right", 0.30))


@dataclass(frozen=True)
class Score:
    # right suggestions, suggestions, missed files that count
    right: int
    shown: int
    counted: int


@dataclass(frozen=True)
class Replayed:
    missed: int
    map: Score
    hint: Score


def prepare(step: dict, work: Path, repo: Path | None = None) -> StorePaths:
    """A clone at the parent of the step's commit, with a new graph."""
    clone = work / step["commit"]
    if not (clone / ".git").is_dir():
        git("clone", "-q", "--no-checkout", str(repo or ROOT), str(clone), cwd=work)
    git("checkout", "-q", "--force", "--detach", step["commit"] + "^", cwd=clone)
    store = StorePaths.resolve(clone)
    build.rebuild(store, Config())
    return store


def score(suggested: Iterable[str], missed: set[str], counted: int) -> Score:
    paths = set(suggested)
    return Score(len(paths & missed), len(paths), counted)


def measure(step: dict, store: StorePaths) -> Replayed:
    changed = git("-c", "core.quotepath=off", "diff", "--name-only", "--no-renames",
                  "--diff-filter=a", "HEAD", step["commit"], cwd=store.root).splitlines()
    missed = {p for p in changed if not rank.is_document(p)} - set(step["named"])
    conn = db.connect(store, readonly=True)
    try:
        found = rank.suggest(conn, store.root, step["named"])
        tests = missed & {p for (p,) in conn.execute("SELECT path FROM files WHERE test")}
    finally:
        conn.close()
    shown = found.files[:MAP_FILES] + found.tests[:MAP_TESTS]
    room = min(len(missed - tests), MAP_FILES) + min(len(tests), MAP_TESTS)
    return Replayed(len(missed), score((s.path for s in shown), missed, room),
                    score((s.path for s in found.strong), missed, min(len(missed), HINT_FILES)))


def replay(step: dict, work: Path, repo: Path | None = None) -> Replayed:
    return measure(step, prepare(step, work, repo))


def results(replayed: list[Replayed]) -> list[tuple[int, int]]:
    """The four results in the order of `LIMITS`, as (right, of)."""
    out = []
    for scores in ([r.map for r in replayed], [r.hint for r in replayed]):
        right = sum(s.right for s in scores)
        out += [(right, sum(s.counted for s in scores)), (right, sum(s.shown for s in scores))]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--work", type=Path, default=Path.home() / ".cache" / "wscontext-map-replay",
                        help="where the clones are kept")
    parser.add_argument("--repo", type=Path, help="another repository, with --steps; no limit")
    parser.add_argument("--steps", type=Path, help="its finished steps, with --repo")
    args = parser.parse_args(argv)
    if (args.repo is None) != (args.steps is None):
        parser.error("--repo and --steps go together")
    repo = args.repo.resolve() if args.repo else None
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    steps = tomllib.loads((args.steps or STEPS).read_text(encoding="utf-8"))["step"]
    with ProcessPoolExecutor() as pool:
        replayed = list(pool.map(replay, steps, [work] * len(steps), [repo] * len(steps)))
    for step, r in zip(steps, replayed):
        print(f"{step['commit'][:8]}  {step['plan']} {step['step']}: named {len(step['named'])}, "
              f"missed {r.missed}; map {r.map.right} right of {r.map.shown}, counts {r.map.counted}; "
              f"hint {r.hint.right} right of {r.hint.shown}, counts {r.hint.counted}")

    groups = [("all", lambda s: True)]
    if repo is None:
        groups += [("trial", lambda s: s["trial"]), ("older", lambda s: s["plan"] != "stage 6"),
                   ("stage 6", lambda s: s["plan"] == "stage 6")]
    for name, belongs in groups:
        part = [r for step, r in zip(steps, replayed) if belongs(step)]
        print(f"\n{name}: {len(part)} steps")
        for (label, limit), (right, of) in zip(LIMITS, results(part)):
            share = f"{right / of:.1%}" if of else "-"
            print(f"  {label:33} {share:>6} ({right} of {of})"
                  + (f", limit {limit:.0%}" if name == "all" and repo is None else ""))
    if repo is not None:
        return 0
    low = [label for (label, limit), (right, of) in zip(LIMITS, results(replayed))
           if right < limit * of]
    if low:
        print(f"\nFAIL: under the limit: {'; '.join(low)}", file=sys.stderr)
    return 1 if low else 0


if __name__ == "__main__":
    sys.exit(main())
