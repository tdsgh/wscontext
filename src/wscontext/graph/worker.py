"""The detached graph worker: a full graph refresh in its own process.

Run as `python -m wscontext.graph.worker refresh <repo-root>`, always through
`wscontext.graph.start`. It does nothing where capture is off. It never waits for the graph lock:
when another writer holds it, the worker logs `skipped` and leaves the graph to that writer. When a
commit came in during its refresh, it refreshes again.
"""

import sys
import time
from pathlib import Path

from wscontext.capture.state import setup_state
from wscontext.config import load_config
from wscontext.graph import build, start
from wscontext.graph.languages import load_parts
from wscontext.logs import HOOKS_LOG, append_log, now_iso
from wscontext.redact.account import with_account_ids
from wscontext.store.paths import StorePaths


def run(action: str, root: str) -> None:
    store = StorePaths.resolve(Path(root))
    if setup_state(store) != "on":
        start.release(store)
        return
    config = with_account_ids(load_config(store.root), store)
    started = time.monotonic()
    entry: dict = {"ts": now_iso(), "event": "worker:graph", "ok": True}
    try:
        if action != "refresh":
            raise ValueError(f"unknown worker action {action!r}")
        parts, unavailable = load_parts(config.graph.languages)
        if unavailable:
            entry["unavailable"] = unavailable
        if not parts:
            entry["skipped"] = "no language part available"
            start.release(store)
        while parts:
            at = start.head(store)
            result = build.refresh(store, config)
            if not result.busy:
                entry.update(parsed=entry.get("parsed", 0) + result.parsed,
                             parse_errors=len(result.parse_errors),
                             pending_files=result.pending_files,
                             pending_history=result.pending_history)
            elif "parsed" not in entry:
                entry["skipped"] = "another writer holds the graph lock"
            # The claim first, then the look at HEAD: a commit that found the claim is seen here,
            # and a later one starts a worker of its own.
            start.release(store)
            if result.busy or start.head(store) == at or not start.claim(store):
                break
    except Exception as e:
        entry["ok"] = False
        entry["error"] = f"{type(e).__name__}: {e}"
        start.release(store)
    entry["ms"] = round((time.monotonic() - started) * 1000)
    try:
        append_log(store, config, HOOKS_LOG, entry)
    except Exception:
        pass


def main(argv: list[str]) -> int:
    try:
        run(*argv[:2])
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
