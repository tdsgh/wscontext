import json
from dataclasses import replace

import pytest

from wscontext.config import Config
from wscontext.store import decisions as dec
from wscontext.store.decisions import (Decision, DecisionEvent, DecisionRun, current, read_event,
                                       read_reviewed, read_run, write_event, write_reviewed, write_run)
from wscontext.store.paths import StorePaths
from wscontext.store.records import RecordError


@pytest.fixture
def store(git_repo):
    return StorePaths.resolve(git_repo)


def _decision(run, n=1, source="s-1", **kw):
    base = dict(id=f"{run}-{n}", text="Use a file lock.", why="Two writers race.",
                rejected=["a database"], files=["a.py"], names=["lock"], source=source,
                exchange=2, source_date="2026-11-20", author="T <t@example.com>")
    return Decision(**(base | kw))


def _run(run, source="s-1", decisions=None, **kw):
    return DecisionRun(run=run, source=source, source_kind="session", model="sonnet",
                       input_hash="h", usage={"input_tokens": 5}, cost_usd=0.01,
                       created_at="2026-11-21T10:00:00Z",
                       decisions=decisions if decisions is not None else [_decision(run)], **kw)


def _event(event, kind, record, by=None, at="2026-11-22T10:00:00Z", origin="machine-written"):
    return DecisionEvent(event=event, kind=kind, record=record, by=by, origin=origin, at=at,
                         author="T <t@example.com>")


def _ids(store):
    return {c.decision.id: c for c in current(store)}


def test_run_and_event_round_trip(store):
    run = _run("20261121T100000Z-aaaaaa")
    path = write_run(store, run, Config())
    assert path == store.records / "decisions" / "s-1" / "20261121T100000Z-aaaaaa.json"
    assert read_run(path) == run
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1 and data["decisions"][0]["author"] == "T <t@example.com>"
    ev = _event("20261122T100000Z-bbbbbb", "reject", "x-1")
    epath = write_event(store, ev, Config())
    assert epath == store.records / "decision-events" / "20261122T100000Z-bbbbbb.json"
    assert read_event(epath) == ev
    assert json.loads(epath.read_text())["schema_version"] == 1


def test_ids_sort_by_time_and_are_unique():
    a, b = dec.new_run_id(), dec.new_run_id()
    assert a != b and len(a.split("-")[-1]) == 6
    assert dec.new_event_id() != dec.new_event_id()
    assert dec.source_key("docs/a.md", "Intro") == dec.source_key("docs/a.md", "Intro")
    assert dec.source_key("docs/a.md", "Intro") != dec.source_key("docs/a.md", "Other")
    assert dec.source_key("docs/a.md", "Intro").startswith("doc-")


def test_a_path_is_never_overwritten(store):
    write_run(store, _run("r1"), Config())
    with pytest.raises(FileExistsError):
        write_run(store, _run("r1", decisions=[]), Config())
    write_event(store, _event("e1", "reject", "r1-1"), Config())
    with pytest.raises(FileExistsError):
        write_event(store, _event("e1", "restore", "r1-1"), Config())
    assert len(read_run(dec.run_path(store, "s-1", "r1")).decisions) == 1


def test_unsafe_names_are_refused(store):
    with pytest.raises(RecordError):
        write_run(store, _run("../x"), Config())


def test_a_secret_in_a_decision_is_redacted(store):
    secret = "AKIAIOSFODNN7EXAMPLE"
    path = write_run(store, _run("r1", decisions=[_decision("r1", why=f"key {secret} was used")]), Config())
    assert secret not in path.read_text(encoding="utf-8")
    d = Decision(**{**_decision("r2").__dict__, "text": f"use {secret}"})
    assert secret not in write_reviewed(store, d, Config()).read_text(encoding="utf-8")


def test_a_newer_run_hides_an_older_one(store):
    write_run(store, _run("20261121T100000Z-aaaaaa"), Config())
    write_run(store, _run("20261122T100000Z-bbbbbb"), Config())
    write_run(store, _run("20261121T100000Z-cccccc", source="s-2"), Config())
    assert set(_ids(store)) == {"20261122T100000Z-bbbbbb-1", "20261121T100000Z-cccccc-1"}


def test_two_runs_of_one_source_written_at_once_give_one_set(store):
    write_run(store, _run("20261121T100000Z-aaaaaa"), Config())
    write_run(store, _run("20261121T100000Z-ffffff"), Config())
    assert list(_ids(store)) == ["20261121T100000Z-ffffff-1"]


def test_supersede_then_restore(store):
    write_run(store, _run("r1", decisions=[_decision("r1"), _decision("r1", 2, text="Other")]), Config())
    write_event(store, _event("e1", "supersede", "r1-1", by="r1-2", origin="reviewed"), Config())
    got = _ids(store)
    assert got["r1-1"].status == "superseded" and got["r1-1"].superseded_by == "r1-2"
    assert got["r1-1"].superseded_origin == "reviewed" and got["r1-2"].status == "active"
    write_event(store, _event("e2", "restore", "r1-1", at="2026-11-23T10:00:00Z"), Config())
    got = _ids(store)
    assert got["r1-1"].status == "active" and got["r1-1"].superseded_by is None


def test_events_apply_in_time_order_not_file_order(store):
    write_run(store, _run("r1"), Config())
    # the restore sorts first by name but is later in time
    write_event(store, _event("a-restore", "restore", "r1-1", at="2026-11-23T10:00:00Z"), Config())
    write_event(store, _event("z-super", "supersede", "r1-1", by="x", at="2026-11-22T10:00:00Z"), Config())
    assert _ids(store)["r1-1"].status == "active"


def test_reject_leaves_the_record_out(store):
    write_run(store, _run("r1"), Config())
    write_event(store, _event("e1", "reject", "r1-1"), Config())
    assert current(store) == []


def test_a_reviewed_file_makes_it_reviewed_and_its_text_wins(store):
    write_run(store, _run("r1"), Config())
    assert _ids(store)["r1-1"].origin == "machine-written"
    edited = replace(_decision("r1"), text="Use an OS lock.", why="Windows too.", rejected=["x", "y"],
                     files=["b.py"], names=["Lock"])
    path = write_reviewed(store, edited, Config())
    assert path == store.committed / "decisions" / "r1-1.md"
    got = _ids(store)["r1-1"]
    assert got.origin == "reviewed"
    d = got.decision
    assert (d.text, d.why, d.rejected, d.files, d.names) == ("Use an OS lock.", "Windows too.",
                                                              ["x", "y"], ["b.py"], ["Lock"])
    # what the file does not carry comes from the run
    assert d.exchange == 2 and d.source_date == "2026-11-20" and d.author == "T <t@example.com>"
    # the distiller never touches the file; a machine supersession is an event
    before = path.read_bytes()
    write_event(store, _event("e1", "supersede", "r1-1", by="r2-1"), Config())
    assert _ids(store)["r1-1"].status == "superseded" and path.read_bytes() == before
    # rejecting a reviewed record does not remove it
    write_event(store, _event("e2", "reject", "r1-1", at="2026-11-23T10:00:00Z"), Config())
    assert "r1-1" in _ids(store)


def test_an_older_runs_reviewed_record_stays(store):
    write_run(store, _run("20261121T100000Z-aaaaaa"), Config())
    write_run(store, _run("20261122T100000Z-bbbbbb"), Config())
    write_reviewed(store, _decision("20261121T100000Z-aaaaaa"), Config())
    got = _ids(store)
    assert set(got) == {"20261121T100000Z-aaaaaa-1", "20261122T100000Z-bbbbbb-1"}
    assert got["20261121T100000Z-aaaaaa-1"].origin == "reviewed"
    assert got["20261122T100000Z-bbbbbb-1"].origin == "machine-written"


def test_a_reviewed_file_without_a_run_still_counts(store):
    write_reviewed(store, _decision("r9", source="doc-abc"), Config())
    d = _ids(store)["r9-1"].decision
    assert d.source_kind == "document" and d.text == "Use a file lock."


def test_reviewed_file_round_trip_and_bad_file(store):
    d = _decision("r1", why="", rejected=[], files=['we"ird.py'])
    path = write_reviewed(store, d, Config())
    back = read_reviewed(path)
    assert (back.id, back.text, back.why, back.rejected, back.files, back.names, back.source) == (
        d.id, d.text, "", [], ['we"ird.py'], ["lock"], "s-1")
    (store.committed / "decisions" / "bad-1.md").write_text("no front matter")
    with pytest.raises(RecordError):
        read_reviewed(store.committed / "decisions" / "bad-1.md")
    assert "r1-1" in _ids(store)  # a damaged file hides only itself


def test_newest_source_date_first(store):
    write_run(store, _run("r1", decisions=[_decision("r1", source_date="2026-11-01")]), Config())
    write_run(store, _run("r2", source="s-2", decisions=[_decision("r2", source_date="2026-11-09")]), Config())
    assert [c.decision.id for c in current(store)] == ["r2-1", "r1-1"]
