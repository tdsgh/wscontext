"""Record the decision records of the stage-2 eval corpus, with the real distiller.

    .venv/bin/python acceptance/record_decisions.py --dry-run
    .venv/bin/python acceptance/record_decisions.py [--limit N] [--copy-partial] [--force] [--keep]

Distills the 25 sessions of eval/stage2/corpus, oldest first so that a later session can replace
a record of an earlier one, into a temporary store in a throwaway repository, with the real
`claude`. The distiller's own settings apply (model `sonnet`, tools off, hooks off). Then it
copies the runs and events (`records/decisions/`, `records/decision-events/`) into
eval/stage2/corpus/records/.

Spends API usage once: about $1 at `sonnet`. Each call is capped at $0.50 (`--max-budget-usd 0.5`
through the distiller's `max_item_usd`), and the run stops once the running total reaches $3.
It prints each session's cost, the median cost per session and the `daily_notice_usd` that
median gives (10 times the median, rounded up). It stops after 3 failed sessions in a row.

`--dry-run` lists the sessions in the order they would be distilled with their input sizes, and
calls nothing. A finished session with no stored transcript cannot be distilled: it is listed and
left out. The copy is a separate phase: it runs only when every session that has a transcript was
distilled, or with `--copy-partial`; it refuses to replace records already in the corpus without
`--force`, writes to a side folder and renames it into place, and fails, writing nothing, when a
file holds the home directory path. A failed run leaves the corpus as it was.

`--limit N` distills only the first N sessions (a trial, a few cents); it copies nothing without
`--copy-partial`.
"""

import argparse
import dataclasses
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from wscontext.config import Config  # noqa: E402
from wscontext.distill import spend  # noqa: E402
from wscontext.distill.run import ClaudeMissing, distill  # noqa: E402
from wscontext.distill.sources import find, finished_sessions  # noqa: E402
from wscontext.store.paths import StorePaths  # noqa: E402

CORPUS = REPO / "eval" / "stage2" / "corpus"
FOLDERS = ("decisions", "decision-events")  # under records/
MAX_ITEM_USD = 0.5
TOTAL_USD = 3.0
STOP_AFTER_FAILURES = 3
IDENTITY = ("wscontext eval", "eval@example.invalid")


def prepare(root: Path, corpus: Path) -> tuple[StorePaths, Config]:
    """A throwaway repository whose store holds the corpus sessions and nothing else."""
    root.mkdir(parents=True, exist_ok=True)
    for args in (["init", "-q", "."], ["config", "user.name", IDENTITY[0]],
                 ["config", "user.email", IDENTITY[1]]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    store = StorePaths.resolve(root)
    shutil.copytree(corpus / "raw", store.raw)
    shutil.copytree(corpus / "records" / "sessions", store.records / "sessions")
    config = Config()
    config = dataclasses.replace(config, distill=dataclasses.replace(
        config.distill, enabled=True, max_item_usd=MAX_ITEM_USD))
    return store, config


def plan(store: StorePaths, config: Config) -> tuple[list, list[str]]:
    """The sessions to distill, oldest first, and the IDs of those with no stored transcript."""
    sources, bare = [], []
    for record in reversed(finished_sessions(store)):
        try:
            sources.append(find(store, config, record.session_id))
        except LookupError:  # a listed session is finished, so only its stored copy is missing
            bare.append(record.session_id)
    return sources, bare


def run_distiller(store: StorePaths, config: Config, sources: list, total_usd: float,
                  out=print) -> dict:
    """Distill each source; stop at `total_usd` or after STOP_AFTER_FAILURES failures in a row.
    Returns the costs per session, the sessions that failed or were not reached, and the total."""
    costs: dict[str, float] = {}
    done: list[str] = []
    failed: list[str] = []
    spent = 0.0
    in_a_row = 0
    stopped = ""
    for n, source in enumerate(sources, 1):
        if spent >= total_usd:
            stopped = f"stopped: ${spent:.2f} reached the ${total_usd:.2f} limit"
            break
        if in_a_row >= STOP_AFTER_FAILURES:
            stopped = f"stopped: {STOP_AFTER_FAILURES} sessions failed in a row"
            break
        before = len(spend.entries(store))
        run = distill(store, config, source)
        entry = spend.entries(store)[before:][-1:] or [{}]
        cost = float(entry[0].get("cost_usd") or 0.0)
        costs[source.id] = cost
        spent += cost
        if run is None:
            failed.append(source.id)
            in_a_row += 1
            out(f"{n:>2}/{len(sources)} {source.id[:8]}  ${cost:.4f}  FAILED: "
                f"{entry[0].get('error', 'no log line')}")
        else:
            in_a_row = 0
            done.append(source.id)
            out(f"{n:>2}/{len(sources)} {source.id[:8]}  ${cost:.4f}  "
                f"{len(run.decisions)} records, {entry[0].get('superseded', 0)} superseded")
    missed = [s.id for s in sources if s.id not in done and s.id not in failed]
    return {"costs": costs, "done": done, "failed": failed, "missed": missed, "spent": spent,
            "stopped": stopped}


def report(result: dict, out=print) -> float | None:
    """Print the total and the median cost per session; return the median, or None."""
    paid = [c for c in result["costs"].values() if c > 0]
    out(f"total: ${result['spent']:.4f} over {len(result['costs'])} sessions "
        f"({len(result['done'])} distilled, {len(result['failed'])} failed, "
        f"{len(result['missed'])} not reached)")
    if result["stopped"]:
        out(result["stopped"])
    if not paid:
        out("median cost per session: none measured")
        return None
    median = statistics.median(paid)
    out(f"median cost per session: ${median:.4f}")
    out(f"daily_notice_usd by D15 (10 x median, rounded up): {math.ceil(10 * median)}")
    return median


def copy_records(store: StorePaths, corpus: Path, force: bool, home: Path | None = None) -> list[str]:
    """Copy the runs and events into the corpus. Raises SystemExit, writing nothing, when the
    corpus already holds records and `force` is not set, when there are no records, or when a
    file holds the home directory path."""
    home = home or Path.home()
    target = corpus / "records"
    present = [f for f in FOLDERS if (target / f).exists()]
    if present and not force:
        raise SystemExit(f"{target} already holds {', '.join(present)}; pass --force to replace")
    files = [p for f in FOLDERS if (store.records / f).is_dir()
             for p in sorted((store.records / f).rglob("*.json"))]
    if not (store.records / "decisions").is_dir():
        raise SystemExit("the temporary store holds no decision runs; nothing to copy")
    for p in files:
        if str(home) in p.read_text(encoding="utf-8", errors="replace"):
            raise SystemExit(f"{p.relative_to(store.records)} holds the home directory path; "
                             "nothing copied")
    staging = target / ".decisions-incoming"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        for f in FOLDERS:
            if (store.records / f).is_dir():
                shutil.copytree(store.records / f, staging / f)
        for f in FOLDERS:
            if (target / f).exists():
                shutil.rmtree(target / f)
            if (staging / f).is_dir():
                os.replace(staging / f, target / f)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return [p.relative_to(store.records).as_posix() for p in files]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Distill the eval corpus sessions with the real claude")
    parser.add_argument("--dry-run", action="store_true",
                        help="list what would be distilled and the input sizes; call nothing")
    parser.add_argument("--limit", type=int, help="distill only the first N sessions (a trial)")
    parser.add_argument("--max-total-usd", type=float, default=TOTAL_USD,
                        help=f"stop once the running total reaches this (default {TOTAL_USD})")
    parser.add_argument("--copy-partial", action="store_true",
                        help="copy the records even when some session failed or was not reached")
    parser.add_argument("--force", action="store_true", help="replace records already in the corpus")
    parser.add_argument("--keep", action="store_true", help="keep the temporary store")
    parser.add_argument("--corpus", default=str(CORPUS), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    corpus = Path(args.corpus)
    os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-decisions-"))
    try:
        store, config = prepare(tmp / "repo", corpus)
        found, bare = plan(store, config)
        sources = found[:args.limit] if args.limit else found
        if bare:
            print(f"left out, no stored transcript: {len(bare)} session(s)")
            for sid in bare:
                print(f"    {sid}")
        if args.dry_run:
            print(f"model {config.distill.model}; at most ${MAX_ITEM_USD} per session, "
                  f"${args.max_total_usd:.2f} in total; nothing is called")
            for n, s in enumerate(sources, 1):
                print(f"{n:>2}. {s.id}  {s.date[:10]}  {s.chars:>7} chars  {s.title[:60]!r}")
            print(f"{len(sources)} sessions, {sum(s.chars for s in sources)} input characters "
                  f"(limit {config.distill.max_input_chars} each)")
            return 0
        try:
            result = run_distiller(store, config, sources, args.max_total_usd)
        except ClaudeMissing:
            print("the `claude` command is not on PATH", file=sys.stderr)
            return 1
        report(result)
        complete = (not result["failed"] and not result["missed"]
                    and len(result["done"]) == len(found))
        if not (complete or args.copy_partial):
            print("not copied: not every session was distilled (--copy-partial copies anyway); "
                  f"the corpus is unchanged. Temporary store: {tmp if args.keep else 'removed'}")
            return 1
        try:
            copied = copy_records(store, corpus, args.force)
        except SystemExit as e:
            print(f"not copied: {e}", file=sys.stderr)
            return 1
        print(f"copied {len(copied)} files into {corpus / 'records'}")
        return 0 if complete else 1
    finally:
        if args.keep:
            print(f"kept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
