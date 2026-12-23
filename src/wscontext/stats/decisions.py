"""Decision records and distillation: records by status and origin, runs, spending per day, and
the sessions the backlog limit leaves out (→ docs/hist/wscontext-phase-4.md § 10)."""

from datetime import datetime

from wscontext.config import Config
from wscontext.distill import sources
from wscontext.stats.data import read_log
from wscontext.store import decisions
from wscontext.store.paths import StorePaths

LOG = "distill.jsonl"


def _usd(entry: dict) -> float:
    cost = entry.get("cost_usd")
    return float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else 0.0


def collect(store: StorePaths, config: Config, since: datetime | None) -> dict:
    """Records now, and the distillation log inside the window. A day is unusual when its spending
    passes `[distill] daily_notice_usd`, the figure that posts the notice."""
    records = decisions.current(store)
    runs = read_log(store, LOG, since)
    ok = [r for r in runs if r.get("ok")]
    days: dict[str, dict] = {}
    for r in runs:
        day = days.setdefault(str(r.get("ts", ""))[:10], {"day": str(r.get("ts", ""))[:10],
                                                         "runs": 0, "failures": 0, "usd": 0.0})
        day["runs"] += 1
        day["failures"] += not r.get("ok")
        day["usd"] += _usd(r)
    limit = config.distill.daily_notice_usd
    per_day = [{**d, "usd": round(d["usd"], 4), "unusual": d["usd"] > limit}
               for _, d in sorted(days.items())]
    return {
        "enabled": config.distill.enabled and config.retrieval.enabled,
        "records": len(records),
        "by_status": {s: sum(c.status == s for c in records) for s in ("active", "superseded")},
        "by_origin": {o: sum(c.origin == o for c in records) for o in ("machine-written", "reviewed")},
        "unreviewed": sum(c.origin == "machine-written" for c in records),
        "runs": len(runs), "failures": len(runs) - len(ok),
        "sessions_distilled": len({r.get("source") for r in ok if r.get("kind") == "session"}),
        "records_made": sum(int(r.get("records") or 0) for r in ok),
        "usd": round(sum(_usd(r) for r in runs), 4),
        "daily_notice_usd": limit,
        "per_day": per_day,
        "outside_backlog": sum(s.kind == "session" and not s.automatic
                               for s in sources.pending(store, config)),
    }
