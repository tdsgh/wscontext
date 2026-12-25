"""Pending notices for the operator, in `state/notices.json`, keyed by kind.

Stdlib and store modules only: the SessionStart hook reads this.
"""

import json

from wscontext.config import Config
from wscontext.store.locks import FileLock
from wscontext.store.paths import StorePaths
from wscontext.store.records import write_json

RETIRED = {"distill-spend", "distill-failed"}  # posted by 0.7.0; dropped, never shown


def _read(store: StorePaths) -> dict[str, str]:
    try:
        data = json.loads((store.state / "notices.json").read_bytes())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}


def post(store: StorePaths, config: Config, kind: str, text: str) -> None:
    """Make `text` the pending notice of `kind`, replacing an earlier one."""
    with FileLock(store.state / "notices.json.lock", stale_after=10, timeout=1.0):
        notices = _read(store)
        notices[kind] = text
        write_json(store.state / "notices.json", notices, config)


def take(store: StorePaths, config: Config) -> list[str]:
    """Every pending notice, in kind order; they are removed."""
    return list(take_by_kind(store, config).values())


def take_by_kind(store: StorePaths, config: Config) -> dict[str, str]:
    """Every pending notice by kind, in kind order, but for the `RETIRED` ones; all are removed."""
    if not (store.state / "notices.json").exists():
        return {}
    with FileLock(store.state / "notices.json.lock", stale_after=10, timeout=1.0):
        notices = _read(store)
        if notices:
            write_json(store.state / "notices.json", {}, config)
    return {k: notices[k] for k in sorted(notices) if k not in RETIRED}


def clear(store: StorePaths, config: Config, kind: str) -> None:
    """Remove the pending notice of `kind`, if any."""
    if not (store.state / "notices.json").exists():
        return
    with FileLock(store.state / "notices.json.lock", stale_after=10, timeout=1.0):
        notices = _read(store)
        if notices.pop(kind, None) is not None:
            write_json(store.state / "notices.json", notices, config)
