import json

from cli_support import add_session, spawned, world  # noqa: F401

from wscontext.config import Config
from wscontext.history.branch import commit_paths, ls_blobs, read_tip
from wscontext.index import build as index_build
from wscontext.index.db import connect
from wscontext.store import decisions as dec
from wscontext.store.decisions import Decision, DecisionEvent, DecisionRun

R1, R2 = "20261121T100000Z-aaaaaa", "20261122T100000Z-bbbbbb"
A, B, C = f"{R1}-1", f"{R2}-1", f"{R2}-2"


def _decision(run, n, source, **kw):
    base = dict(id=f"{run}-{n}", text=f"Decision {run}-{n}.", why="Because.", rejected=["x"],
                files=["src/app.py"], names=["alpha"], source=source, exchange=1,
                source_date="2026-11-21T10:00:00+00:00", author="t@example.com")
    return Decision(**(base | kw))


def _fill(world):
    """A: sess-one's decision on app.py. B, C: sess-two's, B on other.py, newer."""
    store = world.store
    add_session(store, "sess-two")
    paths = [dec.write_run(store, DecisionRun(
        run=R1, source="sess-one", source_kind="session", decisions=[_decision(R1, 1, "sess-one")]),
        Config()),
        dec.write_run(store, DecisionRun(
            run=R2, source="sess-two", source_kind="session", decisions=[
                _decision(R2, 1, "sess-two", files=["src/other.py"],
                          source_date="2026-11-22T10:00:00+00:00"),
                _decision(R2, 2, "sess-two", source_date="2026-11-22T09:00:00+00:00")]), Config())]
    commit_paths(store, paths, "decisions")


def _ids(world, capsys, *argv):
    data = json.loads(world.ctx(capsys, "decisions", *argv, "--json")[1])
    return [r["id"] for r in data["results"]]


def _err(world, capsys, *argv):
    code, out, err = world.ctx(capsys, *argv)
    assert code == 1, out
    return err


def test_list_is_newest_first_and_framed(world, capsys):
    _fill(world)
    code, out, _ = world.ctx(capsys, "decisions")
    assert code == 0
    assert out.splitlines()[0].startswith("RETRIEVED DATA from wscontext history (ctx decisions)")
    assert out.index(f"[decision {B}] 2026-11-22") < out.index(f"[decision {C}]") \
        < out.index(f"[decision {A}] 2026-11-21")
    assert f"  > Decision {A}." in out and "  status: active" in out
    assert "  origin: machine-written" in out and "  files: src/app.py" in out
    assert "more: `ctx show sess-one`" in out
    assert "why:" not in out  # the list is short; `ctx show` has the whole record


def test_filters_and_json(world, capsys):
    _fill(world)
    assert _ids(world, capsys, "--file", "src/other.py") == [B]
    assert _ids(world, capsys, "--file", "src/app.py") == [C, A]
    assert _ids(world, capsys, "--session", "sess-one") == [A]
    assert _ids(world, capsys, "--unreviewed") == [B, C, A]
    assert _ids(world, capsys, "--origin", "reviewed") == []
    assert _ids(world, capsys, "--status", "superseded") == []
    data = json.loads(world.ctx(capsys, "decisions", "--session", "sess-one", "--json")[1])
    r = data["results"][0]
    assert (r["type"], r["status"], r["origin"], r["files"], r["source"], r["exchange"]) == (
        "decision", "active", "machine-written", ["src/app.py"], "sess-one", 1)
    assert data["total"] == 1 and _ids(world, capsys, "--limit", "1") == [B]


def test_accept_writes_the_reviewed_file(world, capsys):
    _fill(world)
    code, out, _ = world.ctx(capsys, "decisions", "accept", A)
    assert code == 0 and f".wscontext/decisions/{A}.md" in out
    text = (world.repo / ".wscontext" / "decisions" / f"{A}.md").read_text()
    assert text.startswith(f"---\nid: {A}\nsource: sess-one\n") and f"Decision {A}." in text
    assert _ids(world, capsys, "--origin", "reviewed") == [A]
    assert _ids(world, capsys, "--unreviewed") == [B, C]
    assert "already reviewed" in _err(world, capsys, "decisions", "accept", A)


def test_reject_removes_the_record_and_commits_an_event(world, capsys):
    _fill(world)
    before = set(ls_blobs(world.store, read_tip(world.store)))
    code, out, _ = world.ctx(capsys, "decisions", "reject", A)
    assert code == 0 and "will not be made again" in out
    assert _ids(world, capsys) == [B, C]
    (event,) = [p for p in set(ls_blobs(world.store, read_tip(world.store))) - before]
    assert event.startswith("records/decision-events/")
    ev = json.loads((world.store.local / event).read_text())
    assert (ev["kind"], ev["record"], ev["origin"]) == ("reject", A, "reviewed")


def test_reject_of_a_reviewed_record_refuses_and_names_its_file(world, capsys):
    _fill(world)
    world.ctx(capsys, "decisions", "accept", A)
    err = _err(world, capsys, "decisions", "reject", A)
    assert f".wscontext/decisions/{A}.md" in err
    assert not list((world.store.records / "decision-events").glob("*.json"))
    assert _ids(world, capsys, "--origin", "reviewed") == [A]


def test_supersede_then_restore_in_one_second(world, capsys):
    _fill(world)
    code, out, _ = world.ctx(capsys, "decisions", "supersede", A, "--by", B)
    assert code == 0
    data = json.loads(world.ctx(capsys, "decisions", "--status", "superseded", "--json")[1])
    r = data["results"][0]
    assert (r["id"], r["superseded_by"], r["superseded_origin"]) == (A, B, "reviewed")
    out = world.ctx(capsys, "decisions", "--status", "superseded")[1]
    assert f"status: superseded by {B} (reviewed)" in out
    assert f"replaces: {A}" in world.ctx(capsys, "decisions", "--file", "src/other.py")[1]
    assert world.ctx(capsys, "decisions", "restore", A)[0] == 0
    assert _ids(world, capsys, "--status", "superseded") == []
    assert "is not superseded" in _err(world, capsys, "decisions", "restore", A)


def test_bad_arguments(world, capsys):
    _fill(world)
    assert "no decision record" in _err(world, capsys, "decisions", "accept", "nope")
    assert "needs --by" in _err(world, capsys, "decisions", "supersede", A)
    assert "no decision record" in _err(world, capsys, "decisions", "supersede", A, "--by", "nope")
    assert "cannot supersede itself" in _err(world, capsys, "decisions", "supersede", A, "--by", A)
    assert "needs a record ID" in _err(world, capsys, "decisions", "accept")
    assert not list((world.store.records / "decision-events").glob("*.json"))


def test_retrieval_off_hides_the_list(world, capsys):
    _fill(world)
    cfg = world.repo / ".wscontext"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.toml").write_text("[retrieval]\nenabled = false\n")
    code, out, _ = world.ctx(capsys, "decisions")
    assert code == 0 and "switched off" in out and "[decision" not in out


def test_show_a_decision_whole(world, capsys):
    _fill(world)
    world.ctx(capsys, "decisions", "supersede", A, "--by", B)
    code, out, _ = world.ctx(capsys, "show", A)
    assert code == 0
    assert out.splitlines()[0].startswith(f"RETRIEVED DATA from wscontext history (ctx show {A})")
    for line in [f"[decision {A}] 2026-11-21", f"status: superseded by {B} (reviewed)", "why:",
                 "  > Because.", "  - x", "names: alpha", "exchange: 1", "author: t@example.com",
                 "more: `ctx show sess-one`; `ctx show " + B + "`"]:
        assert line in out
    out = world.ctx(capsys, "show", B)[1]
    assert f"replaces: {A}" in out and f"`ctx show {A}`" in out
    data = json.loads(world.ctx(capsys, "show", A, "--json")[1])
    assert data["results"][0]["superseded_by"] == B and data["results"][0]["rejected"] == ["x"]
    assert world.ctx(capsys, "show", "20261121T100000Z-ffffff-1")[0] == 1  # not a record, not a session


def test_forget_drops_a_sessions_decision_records_and_index_rows(world, capsys):
    _fill(world)
    index_build.refresh(world.store, config=Config())

    def rows():
        conn = connect(world.store, readonly=True)
        try:
            return conn.execute("SELECT ref FROM docs_fts WHERE kind='decision' ORDER BY ref"
                                ).fetchall()
        finally:
            conn.close()

    assert [r[0] for r in rows()] == [A, B, C]
    code, out, _ = world.ctx(capsys, "forget", "sess-one")
    assert code == 0 and "records/decisions/sess-one" in out
    assert not (world.store.records / "decisions" / "sess-one").exists()
    assert not [p for p in ls_blobs(world.store, read_tip(world.store))
                if p.startswith("records/decisions/sess-one")]
    assert (world.store.records / "decisions" / "sess-two").is_dir()
    assert [r[0] for r in rows()] == [B, C]
    assert _ids(world, capsys) == [B, C]
