"""The distillation log and the spending notices (build plan D15).

Every run, failed or not, is one line of `logs/distill.jsonl`. A notice is posted when today's
spending passes `[distill] daily_notice_usd` (once a day), or when one item costs more than
`item_notice_factor` times the median of the last 30 runs. Distillation goes on either way.
"""

import json
from statistics import median

from wscontext.capture.state import read_json, update_json
from wscontext.config import Config
from wscontext.logs import append_log
from wscontext.store import notices
from wscontext.store.paths import StorePaths

LOG = "distill.jsonl"
NOTICE = "distill-spend"
MEDIAN_RUNS = 30


def entries(store: StorePaths) -> list[dict]:
    """Every line of the log, oldest first, the rotated generation included."""
    out = []
    for name in (LOG + ".1", LOG):
        try:
            text = (store.logs / name).read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                out.append(entry)
    return out


def _cost(entry: dict) -> float:
    cost = entry.get("cost_usd")
    return float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else 0.0


def log_run(store: StorePaths, config: Config, entry: dict) -> None:
    """Append one run's line, then post a spending notice when a rule of D15 is met."""
    past = entries(store)
    append_log(store, config, LOG, entry)
    cost = _cost(entry)
    if cost <= 0:
        return
    day = str(entry.get("ts", ""))[:10]
    today = cost + sum(_cost(e) for e in past if str(e.get("ts", ""))[:10] == day)
    texts = []
    limit = config.distill.daily_notice_usd
    state_file = store.state / "distill-spend.json"
    if today > limit and read_json(state_file).get("daily") != day:
        update_json(state_file, lambda d: d.update(daily=day), config)
        texts.append(f"wscontext: distillation spent ${today:.2f} today, more than the "
                     f"${limit:.2f} set in `[distill] daily_notice_usd`.")
    recent = [c for c in map(_cost, past) if c > 0][-MEDIAN_RUNS:]
    factor = config.distill.item_notice_factor
    if recent and cost > factor * median(recent):
        texts.append(f"wscontext: distilling {entry.get('kind', 'source')} {entry.get('source')} "
                     f"cost ${cost:.2f}, more than {factor} times the usual "
                     f"${median(recent):.2f}.")
    if texts:
        notices.post(store, config, NOTICE, " ".join(texts) + " `ctx stats` shows the details.")
