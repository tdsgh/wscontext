import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "cli"))

from cli_support import add_session, run_json, spawned, world  # noqa: F401
from test_stats import log, stamp

from wscontext.config import Config
from wscontext.index import build
from wscontext.store import decisions as dec
from wscontext.store.decisions import Decision, DecisionEvent, DecisionRun

R1, R2 = "20261121T100000Z-aaaaaa", "20261122T100000Z-bbbbbb"


def _decision(run, n, source, **kw):
    base = dict(id=f"{run}-{n}", text=f"Decision {run}-{n}.", why="", rejected=[], files=["src/app.py"],
                names=[], source=source, exchange=1, source_date="2026-11-21T10:00:00+00:00",
                author="t@example.com")
    return Decision(**(base | kw))


def _fill(world):
    store = world.store
    add_session(store, "sess-two")
    dec.write_run(store, DecisionRun(run=R1, source="sess-one", source_kind="session",
                                     decisions=[_decision(R1, 1, "sess-one")]), Config())
    dec.write_run(store, DecisionRun(run=R2, source="sess-two", source_kind="session",
                                     decisions=[_decision(R2, 1, "sess-two"),
                                                _decision(R2, 2, "sess-two")]), Config())
    dec.write_event(store, DecisionEvent(
        event="20261123T100000Z-dddddd", kind="supersede", record=f"{R1}-1", by=f"{R2}-1",
        origin="machine-written", at="2026-11-23T10:00:00+00:00", author="t@example.com"), Config())
    dec.write_reviewed(store, _decision(R2, 2, "sess-two"), Config())


def test_decisions_view_counts_records_runs_and_spending(world, capsys):
    _fill(world)
    log(world.store, "distill.jsonl",
        {"ts": stamp(60 * 48), "kind": "session", "source": "sess-one", "ok": True, "records": 1, "cost_usd": 0.4},
        {"ts": stamp(60 * 48), "kind": "session", "source": "sess-two", "ok": False, "records": 0, "cost_usd": 0.2},
        {"ts": stamp(60), "kind": "session", "source": "sess-two", "ok": True, "records": 2, "cost_usd": 6.0})
    d = run_json(world, capsys, "stats", "decisions")["results"][0]
    assert d["records"] == 3 and d["by_status"] == {"active": 2, "superseded": 1}
    assert d["by_origin"] == {"machine-written": 2, "reviewed": 1} and d["unreviewed"] == 2
    assert (d["runs"], d["failures"], d["sessions_distilled"], d["records_made"]) == (3, 1, 2, 3)
    assert d["usd"] == 6.6 and d["outside_backlog"] == 0
    days = run_json(world, capsys, "stats", "decisions")["results"][1]["per_day"]
    assert [(x["runs"], x["failures"], x["unusual"]) for x in days] == [(2, 1, False), (1, 0, True)]
    _, out, _ = world.ctx(capsys, "stats", "decisions")
    assert "records: 3; active: 2, superseded: 1; machine-written: 2, reviewed: 1; waiting for review: 2" in out
    assert "runs: 3 (1 failed); sessions distilled: 2; records made: 3; usage spent: $6.60" in out
    assert f"above ${Config().distill.daily_notice_usd:.2f}" in out


def test_decisions_view_window_and_empty_store(world, capsys):
    log(world.store, "distill.jsonl", {"ts": stamp(60 * 24 * 10), "kind": "session", "source": "s",
                                       "ok": True, "records": 1, "cost_usd": 1.0})
    d = run_json(world, capsys, "stats", "decisions", "--since", "2d")["results"][0]
    assert d["runs"] == 0 and d["records"] == 0 and d["usd"] == 0
    _, out, _ = world.ctx(capsys, "stats", "decisions", "--since", "2d")
    assert "no distillation runs in the window" in out


def test_index_block_reports_embeddings_per_kind_and_counts_documents_only(world, capsys):
    build.refresh(world.store)
    ix = run_json(world, capsys, "stats", "data")["results"]
    block = next(b for b in ix if b["id"] == "data-index")
    assert block["index"]["documents"] == 0
    assert block["embeddings"]["session"]["rows"] >= 1 and block["embeddings"]["session"]["embedded"] == 0
    assert block["embeddings"]["decision"] == {"rows": 0, "embedded": 0}
    _, out, _ = world.ctx(capsys, "stats", "data", "--full")
    assert "embeddings: session 0 of" in out and "(0%)" in out
