import dataclasses
import sqlite3

from conftest import FakeEmbedder
from index_support import add_session, store  # noqa: F401
from test_prompt_hits import PROMPT, TOPICS, build as build_sessions
from wscontext.capture.brief import build_prompt
from wscontext.cli.output import estimate_tokens
from wscontext.config import Config, RetrievalConfig
from wscontext.index import embed
from wscontext.index.build import refresh
from wscontext.index.db import SCHEMA_VERSION, connect, db_path
from wscontext.index.search import Hit, _order_decisions, prompt_decisions, search
from wscontext.store.decisions import (Decision, DecisionEvent, DecisionRun, write_event,
                                       write_reviewed, write_run)

CONFIG = Config()
OFF = dataclasses.replace(CONFIG, retrieval=RetrievalConfig(enabled=False))

# decisions on topics unrelated to each other, so the floor over decision rows has material
DECISIONS = {
    "keys": ("Rotate the signing keys with the rotation script before each staging cluster deploy.",
             "Stale keys broke the cluster.", ["Rotate by hand"]),
    "invoice": ("Rename InvoiceExporter to BillingExport.", "Billing owns the export.", []),
    "sqlite": ("Use WAL journal mode for the index.", "Readers must not wait on the writer.", []),
    "backoff": ("The fetcher backs off exponentially after a timeout.", "Servers throttled us.", []),
    "logo": ("Keep the svg logo in the header partial.", "One place to change it.", []),
    "locale": ("Ship a french catalog for the error messages.", "Support asked for it.", []),
    "cache": ("Cache rendered templates in memory.", "Rendering dominated latency.", []),
    "metrics": ("Export request latency to prometheus.", "Operations wanted dashboards.", []),
    "auth": ("Expire idle login sessions after thirty minutes.", "Audit finding.", []),
    "deps": ("Pin the http client dependency.", "A release broke timeouts.", []),
    "docs": ("Write the onboarding guide for contributors.", "New hires stalled.", []),
    "theme": ("Offer a night palette switch.", "Accessibility request.", []),
}


def put(store, source, n=1, run="20261121T100000Z-aaaaaa", config=CONFIG, as_source=None):
    text, why, rejected = DECISIONS[source]
    as_source = as_source or source
    d = Decision(id=f"{run}-{source}{n}", text=text, why=why, rejected=rejected, files=["a.py"],
                 names=["x"], source=as_source, exchange=1, source_date="2026-02-01", author="ann")
    write_run(store, DecisionRun(run=run, source=as_source, source_kind="session", decisions=[d]),
              config)
    return d.id


def put_all(store):
    return {s: put(store, s, run=f"20261121T10000{i}Z-aaaaaa") for i, s in enumerate(DECISIONS)}


def event(store, kind, record, by=None, n=0, at="2026-11-22T10:00:00Z"):
    write_event(store, DecisionEvent(event=f"20261122T10000{n}Z-bbbbbb", kind=kind, record=record,
                                     by=by, at=at), CONFIG)


def find(store, text, **kw):
    conn = connect(store, readonly=True)
    try:
        return search(conn, text, **kw)
    finally:
        conn.close()


def table(store, sql):
    conn = sqlite3.connect(db_path(store))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def hit(kind, ref, session_id=None, **kw):
    return Hit(kind, ref, session_id, None, "", 0.0, None, None, None, "", False, **kw)


def test_current_records_become_rows_and_idempotent(store):
    build_sessions(store)
    ids = put_all(store)
    refresh(store)
    rows = table(store, "SELECT id, source, origin, status, superseded_by, files, names, "
                        "created_at FROM decisions ORDER BY id")
    assert len(rows) == len(DECISIONS)
    assert (ids["keys"], "keys", "machine-written", "active", None, "a.py", "x",
            "2026-02-01") in rows
    fts = table(store, "SELECT ref, session_id, prompt, reply FROM decisions_fts")
    assert len(fts) == len(DECISIONS)
    keys = next(r for r in fts if r[0] == ids["keys"])
    assert keys[1] == "keys" and keys[2].startswith("Rotate the signing keys")
    assert "Stale keys broke the cluster." in keys[3] and "Rotate by hand" in keys[3]
    before = table(store, "SELECT rowid, ref FROM decisions_fts ORDER BY rowid")
    refresh(store)
    assert table(store, "SELECT rowid, ref FROM decisions_fts ORDER BY rowid") \
        == before


def test_a_new_event_and_a_reviewed_file_reach_the_rows(store):
    ids = put_all(store)
    refresh(store)
    event(store, "supersede", ids["sqlite"], by=ids["backoff"])
    refresh(store)
    assert table(store, f"SELECT status, superseded_by FROM decisions WHERE id='{ids['sqlite']}'") \
        == [("superseded", ids["backoff"])]
    d = Decision(id=ids["logo"], text="Keep the svg logo in the header, reviewed.", source="logo")
    write_reviewed(store, d, CONFIG)
    refresh(store)
    assert table(store, f"SELECT origin FROM decisions WHERE id='{ids['logo']}'") == [("reviewed",)]
    assert find(store, "reviewed header logo", kind="decision")[0].origin == "reviewed"


def test_the_main_ranking_holds_no_decision_row(store):
    # changed 2026-12-01 (operator): a decision no longer ranks before its session; decision
    # rows are left out of every ranking without `kind="decision"`
    build_sessions(store)
    put_all(store)
    refresh(store)
    fake = FakeEmbedder()
    embed.embed_missing(store, CONFIG, None, fake)
    for embedder in (None, fake):
        hits = find(store, "signing keys rotation staging cluster", limit=50, embedder=embedder)
        assert ("session", "keys") in [(h.kind, h.ref) for h in hits]
        assert all(h.kind != "decision" for h in hits)
    assert all(h.kind != "decision" for h in find(store, "signing keys", kind="session"))


def test_ordering_rules_on_listed_hits():
    session = hit("session", "s1")
    new = hit("decision", "n", "s1", status="active")
    old = hit("decision", "o", "s1", status="superseded", superseded_by="n")
    out = [h.ref for h in _order_decisions([session, old, new])]
    assert out.index("n") < out.index("o") and out == ["s1", "n", "o"]  # the session stays where it was
    # the replacement unlisted: the order is left alone
    assert [h.ref for h in _order_decisions([old, session])] == ["o", "s1"]
    out = [h.ref for h in _order_decisions([old, session, new])]
    assert out == ["s1", "n", "o"]


def test_a_superseded_record_never_ranks_above_its_replacement(store):
    ids = put_all(store)
    old = Decision(id="20261120T100000Z-cccccc-1", source="keys", exchange=1,
                   text="Rotate the signing keys with the rotation script on the staging cluster "
                        "staging cluster", files=["a.py"], source_date="2026-02-01")
    write_run(store, DecisionRun(run="20261120T100000Z-cccccc", source="old", source_kind="session",
                                 decisions=[old]), CONFIG)
    event(store, "supersede", old.id, by=ids["keys"])
    refresh(store)
    hits = find(store, "signing keys rotation staging cluster", kind="decision")
    refs = [h.ref for h in hits]
    assert refs.index(ids["keys"]) < refs.index(old.id)
    assert hits[refs.index(old.id)].status == "superseded"
    assert hits[refs.index(old.id)].superseded_by == ids["keys"]


def test_a_rejected_record_is_never_found(store):
    ids = put_all(store)
    event(store, "reject", ids["keys"])
    refresh(store)
    assert find(store, "signing keys rotation", kind="decision") == []
    assert table(store, f"SELECT 1 FROM decisions WHERE id='{ids['keys']}'") == []


def test_kind_decision_finds_only_records(store):
    build_sessions(store)
    put_all(store)
    refresh(store)
    hits = find(store, "signing keys rotation staging cluster", kind="decision")
    assert hits and {h.kind for h in hits} == {"decision"}
    assert hits[0].status == "active" and hits[0].origin == "machine-written"
    assert hits[0].session_id == "keys" and hits[0].date == "2026-02-01"
    assert {h.kind for h in find(store, "signing keys rotation staging cluster")} == {"session"}


def test_retrieval_off_leaves_decision_rows_out(store):
    build_sessions(store)
    put_all(store)
    refresh(store, config=OFF)
    assert table(store, "SELECT count(*) FROM decisions") == [(0,)]
    assert all(h.kind != "decision" for h in find(store, "signing keys rotation"))
    refresh(store, config=CONFIG)
    assert table(store, "SELECT count(*) FROM decisions") == [(len(DECISIONS),)]
    refresh(store, config=OFF)
    assert table(store, "SELECT count(*) FROM decisions_fts") == [(0,)]


def test_ctx_rebuild_with_retrieval_off_indexes_no_decisions(store):
    import argparse

    from wscontext.cli import rebuild as cli_rebuild
    build_sessions(store)
    put_all(store)
    cli_rebuild.run(argparse.Namespace(graph=False, index=True, json=False), store, OFF)
    assert table(store, "SELECT count(*) FROM decisions") == [(0,)]


def test_a_schema_5_file_is_rebuilt_as_6(store):
    build_sessions(store)
    refresh(store)
    conn = sqlite3.connect(db_path(store))
    conn.execute("DROP TABLE decisions_fts")  # schema 5 kept decision rows in docs_fts
    conn.execute("INSERT INTO docs_fts(kind, ref, session_id, turn, prompt, reply, tools, message) "
                 "VALUES('decision', 'old', 'keys', NULL, 'Old row.', '', '', '')")
    conn.execute("UPDATE meta SET value='5' WHERE key='schema_version'")
    conn.commit()
    conn.close()
    put_all(store)
    refresh(store)
    assert SCHEMA_VERSION == 6
    assert table(store, "SELECT value FROM meta WHERE key='schema_version'") == [("6",)]
    assert table(store, "SELECT count(*) FROM docs_fts WHERE kind='decision'") == [(0,)]
    assert table(store, "SELECT count(*) FROM decisions_fts") == [(len(DECISIONS),)]
    assert table(store, "SELECT count(*) FROM decisions") == [(len(DECISIONS),)]


def test_word_scores_of_the_main_ranking_do_not_depend_on_decision_records(store):
    build_sessions(store)
    refresh(store)
    text = "signing keys rotation staging cluster"
    alone = [(h.kind, h.ref, h.score, h.snippet) for h in find(store, text, limit=20)]
    assert alone
    put_all(store)
    refresh(store)
    assert table(store, "SELECT count(*) FROM decisions_fts") == [(len(DECISIONS),)]
    assert [(h.kind, h.ref, h.score, h.snippet) for h in find(store, text, limit=20)] == alone
    assert table(store, "SELECT count(*) FROM docs_fts WHERE kind='decision'") == [(0,)]


def test_decision_rows_are_embedded_and_found_by_meaning_with_kind_decision(store):
    build_sessions(store)
    ids = put_all(store)
    refresh(store)
    fake = FakeEmbedder(same={"hammer": "svg"})
    embed.embed_missing(store, CONFIG, None, fake)
    assert table(store, "SELECT count(DISTINCT docid) FROM vectors WHERE kind='decision'") \
        == [(len(DECISIONS),)]
    hits = find(store, "hammer", kind="decision", embedder=fake, limit=3)
    assert hits[0].ref == ids["logo"] and hits[0].by_meaning
    # a session whose docs_fts rowid equals a decision's decisions_fts rowid keeps its own vectors
    sessions = find(store, "hammer", kind="session", embedder=fake, limit=30)
    assert sessions and all(h.kind == "session" for h in sessions)


def test_prompt_decisions_pass_the_floor_and_skip_superseded(store):
    ids = put_all(store)
    refresh(store)
    conn = connect(store, readonly=True)
    try:
        assert [h.ref for h in prompt_decisions(conn, PROMPT)] == [ids["keys"]]
        assert prompt_decisions(conn, "Add pagination to the audit export screen with a cursor") == []
        assert prompt_decisions(conn, "") == []
    finally:
        conn.close()
    event(store, "supersede", ids["keys"], by=ids["logo"])
    refresh(store)
    conn = connect(store, readonly=True)
    try:
        assert prompt_decisions(conn, PROMPT) == []
    finally:
        conn.close()


def test_prompt_brief_names_at_most_two_active_decisions(store):
    build_sessions(store)
    ids = put_all(store)
    for n in (2, 3):
        put(store, "keys", n=n, run=f"2026112{n}T100000Z-aaaaaa", as_source=f"other{n}")
    refresh(store)
    text, sessions = build_prompt(store, CONFIG, "cur", PROMPT)
    assert text.count("[decision ") == 2
    assert text.index("[session keys]") < text.index("[decision ")
    assert "ctx show 2026" in text and sessions[0] == "keys"
    assert estimate_tokens(text) <= 300
    for n, (rid,) in enumerate(table(store, "SELECT id FROM decisions WHERE id LIKE '%keys%'")):
        event(store, "supersede", rid, by=ids["logo"], n=n)
    refresh(store)
    text, _ = build_prompt(store, CONFIG, "cur", PROMPT)
    assert "[decision " not in text


def test_prompt_brief_without_decision_rows_is_the_session_brief(store, monkeypatch):
    from wscontext.capture import brief
    build_sessions(store)
    refresh(store)
    with_none = build_prompt(store, CONFIG, "cur", PROMPT)
    monkeypatch.setattr(brief, "_decision_blocks", lambda *a: [])
    assert build_prompt(store, CONFIG, "cur", PROMPT) == with_none
    assert "[decision " not in with_none[0]


def test_prompt_brief_on_the_eval_corpus_is_what_the_code_before_decisions_made(tmp_path):
    """The golden file holds the output of the committed pre-decision code (briefs for every
    [[prompt]] of eval/stage2, and the session IDs each names); with no decision rows, today's
    code must give the same bytes."""
    import json
    import shutil
    import tomllib
    from pathlib import Path

    from wscontext.cli.eval import BUNDLE, _temp_store
    from wscontext.gitutil import git

    repo = Path(__file__).resolve().parents[2]
    root = repo / "eval" / "stage2"
    golden = json.loads((repo / "tests" / "fixtures" / "prompt_brief_stage2_pre_wp8.json")
                        .read_text(encoding="utf-8"))
    prompts = tomllib.loads((root / "questions.toml").read_text(encoding="utf-8"))["prompt"]
    temp = _temp_store(tmp_path)
    git("clone", "--quiet", "--no-checkout", str(root / BUNDLE), ".", cwd=temp.root)
    for name in ("raw", "records"):
        shutil.copytree(root / "corpus" / name, temp.local / name,
                        ignore=shutil.ignore_patterns("decisions", "decision-events"))
    refresh(temp)
    assert table(temp, "SELECT count(*) FROM decisions") == [(0,)]
    got = [build_prompt(temp, CONFIG, "none", p["text"]) for p in prompts]
    assert [list(g) if g else None for g in got] == golden
    assert any(golden)
