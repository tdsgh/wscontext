import json

from cli_support import add_session, run_json, spawned, world  # noqa: F401

from wscontext.config import Config
from wscontext.history.branch import commit_paths
from wscontext.store import decisions as dec
from wscontext.store.decisions import Decision, DecisionEvent, DecisionRun

R1, R2, R3 = "20261121T100000Z-aaaaaa", "20261122T100000Z-bbbbbb", "20261123T100000Z-cccccc"
FRESH, CHANGED, GONE, OTHER = f"{R1}-1", f"{R2}-1", f"{R3}-1", f"{R3}-2"
LATE, EARLY = "2026-06-01T10:00:00+00:00", "2025-12-01T10:00:00+00:00"  # after and before the commits


def _decision(run, n, source, text, **kw):
    base = dict(id=f"{run}-{n}", text=text, why="Because.", rejected=[], files=["src/app.py"],
                names=[], source=source, exchange=1, source_date=LATE, author="t@example.com")
    return Decision(**(base | kw))


def _fill(world):
    """Four records on three sources. FRESH: app.py, after the last commit. CHANGED: app.py,
    before the commits. GONE: a file that does not exist. OTHER: another file."""
    store = world.store
    add_session(store, "sess-two")
    add_session(store, "sess-three")
    runs = [
        DecisionRun(run=R1, source="sess-one", source_kind="session", decisions=[
            _decision(R1, 1, "sess-one", "Retry the fetcher with backoff.")]),
        DecisionRun(run=R2, source="sess-two", source_kind="session", decisions=[
            _decision(R2, 1, "sess-two", "Cache the fetcher results.", source_date=EARLY)]),
        DecisionRun(run=R3, source="sess-three", source_kind="session", decisions=[
            _decision(R3, 1, "sess-three", "Drop the fetcher helper.", files=["src/gone.py"]),
            _decision(R3, 2, "sess-three", "Fetcher timeouts stay short.", files=["src/other.py"])])]
    commit_paths(store, [dec.write_run(store, r, Config()) for r in runs], "decisions")


def test_find_kind_decision_shows_status_origin_flags_and_links(world, capsys):
    _fill(world)
    data = run_json(world, capsys, "find", "fetcher", "--kind", "decision")
    by_id = {r["id"]: r for r in data["results"]}
    assert set(by_id) == {FRESH, CHANGED, GONE, OTHER} and {r["type"] for r in data["results"]} == {"decision"}
    assert by_id[FRESH]["flags"] == [] and by_id[FRESH]["status"] == "active"
    assert by_id[FRESH]["origin"] == "machine-written" and by_id[FRESH]["superseded_by"] is None
    assert by_id[CHANGED]["flags"] == ["code-changed"]
    assert by_id[GONE]["flags"] == ["code-gone"]
    assert by_id[OTHER]["flags"] == ["code-gone"]  # src/other.py is not in the repository either
    assert by_id[FRESH]["links"] == [f"ctx show {FRESH}", "ctx show sess-one"]
    assert {"code-changed", "code-gone"} <= set(data["flags"])
    _, out, _ = world.ctx(capsys, "find", "fetcher", "--kind", "decision")
    assert f"[decision {CHANGED}] 2025-12-01" in out
    assert "  > Cache the fetcher results.\n  status: active\n  origin: machine-written" in out
    assert "  flags: code-changed" in out and f"more: `ctx show {CHANGED}`; `ctx show sess-two`" in out


def test_find_decision_names_its_replacement(world, capsys):
    _fill(world)
    path = dec.write_event(world.store, DecisionEvent(
        event="20261124T100000Z-dddddd", kind="supersede", record=FRESH, by=CHANGED,
        origin="reviewed", at="2026-11-24T10:00:00+00:00", author="t@example.com"), Config())
    commit_paths(world.store, [path], "event")
    data = run_json(world, capsys, "find", "retry", "fetcher", "--kind", "decision")
    row = next(r for r in data["results"] if r["id"] == FRESH)
    assert row["status"] == "superseded" and row["superseded_by"] == CHANGED
    assert f"  status: superseded by {CHANGED} (reviewed)" in world.ctx(capsys, "find", "retry", "fetcher",
                                                                       "--kind", "decision")[1]


def test_find_with_retrieval_off_hides_decisions(world, capsys):
    _fill(world)
    (world.repo / ".wscontext").mkdir(exist_ok=True)
    (world.repo / ".wscontext" / "config.toml").write_text("[retrieval]\nenabled = false\n")
    code, out, _ = world.ctx(capsys, "find", "fetcher", "--kind", "decision")
    assert code == 0 and "switched off" in out and CHANGED not in out


def test_why_lists_active_records_on_the_file_only(world, capsys):
    _fill(world)
    data = run_json(world, capsys, "why", "src/app.py:1-5")
    block = data["results"][-1]
    assert block["type"] == "decisions" and block["id"] == "src/app.py"
    assert {d["id"]: d["flags"] for d in block["decisions"]} == {FRESH: [], CHANGED: ["code-changed"]}
    assert sorted(block["links"]) == [f"ctx show {FRESH}", f"ctx show {CHANGED}"]
    _, out, _ = world.ctx(capsys, "why", "src/app.py:1-5")
    assert "[decisions src/app.py] decisions recorded for this file" in out
    assert f"  {CHANGED} (machine-written, code-changed)\n  > Cache the fetcher results." in out
    assert "Drop the fetcher helper" not in out and "Fetcher timeouts" not in out


def test_why_leaves_out_a_superseded_record_and_has_no_block_without_records(world, capsys):
    assert "decisions" not in [r["type"] for r in run_json(world, capsys, "why", "src/app.py:1-5")["results"]]
    _fill(world)
    path = dec.write_event(world.store, DecisionEvent(
        event="20261124T100000Z-dddddd", kind="supersede", record=FRESH, by=CHANGED,
        origin="machine-written", at="2026-11-24T10:00:00+00:00", author="t@example.com"), Config())
    commit_paths(world.store, [path], "event")
    block = run_json(world, capsys, "why", "src/app.py:1-5")["results"][-1]
    assert [d["id"] for d in block["decisions"]] == [CHANGED]


def test_show_carries_the_flags(world, capsys):
    _fill(world)
    data = json.loads(world.ctx(capsys, "show", CHANGED, "--json")[1])
    assert data["results"][0]["flags"] == ["code-changed"]
    assert "  flags: code-changed" in world.ctx(capsys, "show", CHANGED)[1]


def test_find_shows_at_most_two_active_decisions_in_their_own_block(world, capsys):
    store = world.store
    topics = ["quokka rainbow sprinkles", "walrus pickle cabinet", "heron lantern marble",
              "ferret anchor velvet"]
    ids = []
    for n, words in enumerate(topics):
        run = f"20261121T10000{n}Z-aaaaaa"
        ids.append(f"{run}-1")  # one source each: a newer run of a source replaces its older one
        dec.write_run(store, DecisionRun(run=run, source=f"topic-{n}", source_kind="session", decisions=[
            _decision(run, 1, f"topic-{n}", f"Settle {words} for good.")]), Config())
    for n in range(30):  # unrelated records, so that three shared words are unlikely by chance
        run = f"20261122T1000{n:02d}Z-bbbbbb"
        dec.write_run(store, DecisionRun(run=run, source=f"filler-{n}", source_kind="session", decisions=[
            _decision(run, 1, f"filler-{n}", f"Filler topic zq{n}a zq{n}b zq{n}c.")]), Config())
    dec.write_event(store, DecisionEvent(
        event="20261124T100000Z-dddddd", kind="supersede", record=ids[0], by=ids[3],
        origin="machine-written", at="2026-11-24T10:00:00+00:00", author="t@example.com"), Config())
    data = run_json(world, capsys, "find", " ".join(topics))
    kinds = [r["type"] for r in data["results"]]
    decisions = [r for r in data["results"] if r["type"] == "decision"]
    assert len(decisions) == 2 and kinds[:2] == ["decision", "decision"]  # three are active
    assert all(r["status"] == "active" and r["block"] is True for r in decisions)
    assert ids[0] not in [r["id"] for r in decisions]  # superseded: never in the block
    assert data["decisions"] == [r["id"] for r in decisions]
    assert all(r["type"] != "decision" for r in data["results"][2:])
    _, out, _ = world.ctx(capsys, "find", " ".join(topics))
    assert out.index("[decision ") < out.index("[session ") if "[session " in out else True


def test_find_decision_block_carries_freshness_flags_and_goes_with_kind_or_filters(world, capsys):
    _fill(world)
    data = run_json(world, capsys, "find", "cache", "fetcher", "results")
    block = [r for r in data["results"] if r["type"] == "decision"]
    assert [r["id"] for r in block] == [CHANGED] and block[0]["flags"] == ["code-changed"]
    assert "code-changed" in data["flags"]
    assert run_json(world, capsys, "find", "cache", "fetcher", "results", "--since", "2020-01-01").get(
        "decisions") == []
    only = run_json(world, capsys, "find", "cache", "fetcher", "results", "--kind", "session")
    assert only["decisions"] == [] and all(r["type"] != "decision" for r in only["results"])
