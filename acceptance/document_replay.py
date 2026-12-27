"""Replays "names that are gone" on every commit (docs/hist/wscontext-phase-9.md §12).

    .venv/bin/python acceptance/document_replay.py [--repo DIR]

Not part of the offline suite. No Claude Code session, no API usage, no network.

For each commit up to `HEAD` it asks the product (`documents.gone`) which documents still write a
name the commit removed. A find is right when a later commit took that name out of the document;
a renamed document is followed, and a deleted one no longer writes the name. It exits 1 when fewer
than 90% of all finds are right. With `--repo` it runs on another clone and prints without a limit.
"""

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from wscontext.gitutil import git, git_bytes  # noqa: E402
from wscontext.graph import documents  # noqa: E402

LIMIT = 0.90


def commits(repo: Path) -> list[tuple[str, str | None]]:
    """Each commit and its first parent, oldest first."""
    lines = git("rev-list", "--reverse", "--topo-order", "--parents", "HEAD", cwd=repo).splitlines()
    return [(sha, parents[0] if parents else None) for sha, *parents in map(str.split, lines)]


def fixed_in(repo: Path, sha: str, finding: documents.Finding) -> str | None:
    """The first later commit after which the document no longer writes the name."""
    document = finding.document
    deleted = finding.name if "/" in finding.name or "." in finding.name else None
    for later in git("rev-list", "--reverse", "--topo-order", f"{sha}..HEAD", cwd=repo).split():
        changed = git_bytes("diff-tree", "-r", "-z", "-M", "--no-commit-id", "--name-status",
                            f"{later}^", later, cwd=repo).decode("utf-8", "replace").split("\0")
        fields = iter(changed)
        for status in fields:
            if not status:
                continue
            old = next(fields)
            new = next(fields) if status[0] in "RC" else old
            if old != document or status[0] == "C":
                continue
            if status == "D":
                return later
            document = new
            text = git_bytes("show", f"{later}:{document}", cwd=repo).decode("utf-8", "replace")
            paths = {deleted} if deleted else set()
            if not documents.mentions(text, {finding.name} - paths, paths):
                return later
            break
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, help="another clone; no limit")
    args = parser.parse_args(argv)
    repo = (args.repo or ROOT).resolve()

    def replay(commit: tuple[str, str | None]) -> tuple[list[documents.Finding], float]:
        began = time.monotonic()
        found = documents.gone(repo, commit[1], commit[0]).found
        return found, time.monotonic() - began

    history = commits(repo)
    with ThreadPoolExecutor(4) as pool:
        replayed = list(pool.map(replay, history))
        finds = [(sha, finding) for (sha, _), (found, _) in zip(history, replayed)
                 for finding in found]
        fixes = list(pool.map(lambda find: fixed_in(repo, *find), finds))

    for (sha, finding), fix in zip(finds, fixes):
        print(f"{sha[:8]}  {finding.document}:{finding.line} `{finding.name}`: "
              + (f"taken out in {fix[:8]}" if fix else "still there"))
    times = sorted(taken for _, taken in replayed)
    right = sum(fix is not None for fix in fixes)
    share = f"{right / len(finds):.1%}" if finds else "-"
    print(f"\n{len(history)} commits, {sum(bool(found) for found, _ in replayed)} with a find, "
          f"{len(finds)} names, {share} later taken out ({right} of {len(finds)})"
          + ("" if args.repo else f", limit {LIMIT:.0%}"))
    if times:
        print(f"time per commit: middle {times[len(times) // 2] * 1000:.0f} ms, "
              f"longest {times[-1]:.2f} s, 4 at a time")
    if args.repo or right >= LIMIT * len(finds):
        return 0
    print("\nFAIL: under the limit", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
