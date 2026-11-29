"""The detached distill worker.

Run as `python -m wscontext.distill.worker <repo-root> [--ids ID ...]`. The capture worker
starts it after a session's final step; `ctx distill` and `ctx import` start it through
`wscontext.distill.start`. One runs at a time: it holds `index/distill.worker` while it works
and exits at once when another worker holds it. Requested IDs wait in
`state/distill-requests.json`, so a running worker picks up a request made meanwhile.
It works through the requests, then, with `[distill] enabled`, the automatic set newest
first, and looks again before it exits.
"""

import os
import sys
import time
from pathlib import Path

from wscontext.capture.state import read_json, update_json
from wscontext.config import Config, load_config
from wscontext.distill import spend
from wscontext.distill.run import MAX_FAILURES, ClaudeMissing, distill, failures_path
from wscontext.distill.sources import find, pending
from wscontext.index import build as index_build
from wscontext.logs import HOOKS_LOG, append_log, now_iso
from wscontext.redact.account import with_account_ids
from wscontext.store.locks import FileLock, LockTimeout
from wscontext.store.paths import StorePaths

CLAIM_SLACK_SECONDS = 120  # beyond one call's timeout before a claim counts as stale
STOP_AFTER_FAILURES = 3  # failed runs in a row end a pass: something is wrong for every source


def claim_path(store: StorePaths) -> Path:
    return store.index / "distill.worker"


def _requests_path(store: StorePaths) -> Path:
    return store.state / "distill-requests.json"


def request(store: StorePaths, config: Config, ids: list[str]) -> None:
    """Ask for these sources to be distilled, again if they were before."""
    update_json(_requests_path(store), lambda d: d.update({i: d.get(i, now_iso()) for i in ids}),
                config)


def _automatic(store: StorePaths, config: Config, tried: set[str]) -> list:
    if not config.distill.enabled:
        return []
    failures = read_json(failures_path(store))
    return [s for s in pending(store, config, automatic_only=True)
            if s.id not in tried and int(failures.get(s.id, 0)) < MAX_FAILURES]


def _pass(store: StorePaths, config: Config, claim: Path, tried: set[str], entry: dict) -> None:
    """Distill every requested source, then the automatic set newest first."""

    def keep_claim() -> None:
        try:
            os.utime(claim)
        except OSError:
            pass

    requests = read_json(_requests_path(store))
    for source_id in sorted(requests, key=lambda i: (str(requests[i]), i)):
        keep_claim()
        try:
            source = find(store, config, source_id)
        except LookupError as e:
            spend.log_run(store, config, {"ts": now_iso(), "source": source_id, "ok": False,
                                          "records": 0, "error": str(e)})
        else:
            entry["runs"] += 1
            if distill(store, config, source) is not None:
                entry["written"] += 1
        finally:
            update_json(_requests_path(store), lambda d: d.pop(source_id, None), config)
        tried.add(source_id)
    failed = 0
    for source in _automatic(store, config, tried):
        keep_claim()
        tried.add(source.id)
        entry["runs"] += 1
        if distill(store, config, source) is None:
            failed += 1
            if failed >= STOP_AFTER_FAILURES:
                entry["stopped"] = f"{failed} failed runs in a row"
                return
        else:
            entry["written"] += 1
            failed = 0


def run(root: str, ids: list[str]) -> None:
    store = StorePaths.resolve(Path(root))
    config = with_account_ids(load_config(store.root), store)
    if ids:
        request(store, config, ids)
    if not config.distill.enabled and not read_json(_requests_path(store)):
        return
    started = time.monotonic()
    entry: dict = {"ts": now_iso(), "event": "worker:distill", "ok": True, "runs": 0,
                   "written": 0}
    tried: set[str] = set()
    try:
        while True:
            claim = FileLock(claim_path(store), timeout=0,
                             stale_after=config.distill.timeout_s + CLAIM_SLACK_SECONDS)
            try:
                claim.__enter__()
            except LockTimeout:
                entry["skipped"] = "another distill worker is running"
                break
            try:
                _pass(store, config, claim.path, tried, entry)
            finally:
                claim.__exit__(None, None, None)
            # after the claim is released: a worker turned away meanwhile left its work here
            if entry.get("stopped") or not (read_json(_requests_path(store))
                                            or _automatic(store, config, tried)):
                break
    except ClaudeMissing:
        entry.update(ok=False, error="claude not found on PATH")
    except Exception as e:
        entry.update(ok=False, error=f"{type(e).__name__}: {e}")
    if entry["written"]:
        try:
            index_build.refresh(store, config=config)
        except Exception as e:
            entry.update(ok=False, error=entry.get("error") or f"index: {type(e).__name__}: {e}")
    entry["ms"] = round((time.monotonic() - started) * 1000)
    try:
        append_log(store, config, HOOKS_LOG, entry)
    except Exception:
        pass


def main(argv: list[str]) -> int:
    try:
        root, rest = argv[0], argv[1:]
        run(root, rest[1:] if rest[:1] == ["--ids"] else [])
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
