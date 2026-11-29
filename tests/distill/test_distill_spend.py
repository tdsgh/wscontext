import json

from distill_support import config, fake_claude, store  # noqa: F401

from wscontext.distill import spend
from wscontext.store import notices


def _run(store, cfg, cost, ts="2026-11-29T10:00:00+00:00", source="s-x"):
    spend.log_run(store, cfg, {"ts": ts, "kind": "session", "source": source, "ok": True,
                               "records": 1, "cost_usd": cost})


def _history(store, cfg, costs, ts="2026-11-28T10:00:00+00:00"):
    for n, cost in enumerate(costs):
        _run(store, cfg, cost, ts=ts, source=f"s-{n}")
    notices.take(store, cfg)


def test_usual_spending_posts_nothing(store):
    cfg = config(daily_notice_usd=1.0)
    _history(store, cfg, [0.10, 0.12, 0.08])
    _run(store, cfg, 0.11)
    _run(store, cfg, 0.30)  # under 5 times the median of 0.105
    assert notices.take(store, cfg) == []
    assert len(spend.entries(store)) == 5


def test_daily_sum_over_the_amount_posts_once_a_day(store):
    cfg = config(daily_notice_usd=1.0)
    _history(store, cfg, [0.4, 0.4, 0.4])
    for n in range(3):
        _run(store, cfg, 0.4, source=f"s-today-{n}")
    [text] = notices.take(store, cfg)
    assert "$1.20 today" in text and "$1.00" in text and "`ctx stats`" in text
    _run(store, cfg, 0.4)
    assert notices.take(store, cfg) == []  # already told today
    _run(store, cfg, 0.4, ts="2026-11-30T09:00:00+00:00")
    _run(store, cfg, 0.4, ts="2026-11-30T09:10:00+00:00")
    _run(store, cfg, 0.4, ts="2026-11-30T09:20:00+00:00")
    assert len(notices.take(store, cfg)) == 1  # a new day


def test_costly_item_posts_one_notice(store):
    cfg = config(daily_notice_usd=100.0)
    _history(store, cfg, [0.10, 0.10, 0.20, 0.10])
    _run(store, cfg, 0.51, source="s-big")
    [text] = notices.take(store, cfg)
    assert "s-big" in text and "$0.51" in text and "5 times the usual $0.10" in text


def test_only_the_last_30_runs_set_the_median(store):
    cfg = config(daily_notice_usd=100.0)
    _history(store, cfg, [0.01] * 5 + [1.0] * 30)
    _run(store, cfg, 4.0)
    assert notices.take(store, cfg) == []


def test_failed_runs_count_toward_the_day(store):
    cfg = config(daily_notice_usd=0.5)
    spend.log_run(store, cfg, {"ts": "2026-11-29T10:00:00+00:00", "source": "s-1", "ok": False,
                               "error": "budget", "cost_usd": 0.52})
    assert len(notices.take(store, cfg)) == 1
    line = json.loads((store.logs / "distill.jsonl").read_text())
    assert line["ok"] is False and line["error"] == "budget"
