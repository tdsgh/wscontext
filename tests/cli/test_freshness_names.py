from cli_support import run_json, spawned, world  # noqa: F401

from wscontext.cli import freshness
from wscontext.store.decisions import CurrentDecision, Decision


def _current(rid, names):
    d = Decision(id=rid, text="t", why="", rejected=[], files=["src/app.py"], names=names,
                 source="sess-one", exchange=1, source_date="2026-06-01T10:00:00+00:00", author="")
    return CurrentDecision(d, "active", None, "machine-written")


def test_a_name_missing_from_the_graph_is_code_gone(world, capsys):
    run_json(world, capsys, "code", "alpha")  # builds graph.db
    flags = freshness.flags(world.store, [_current("present", ["alpha", "Cls.beta"]),
                                          _current("missing", ["alpha", "vanished"])])
    assert flags == {"present": [], "missing": ["code-gone"]}


def test_without_a_graph_the_name_check_is_skipped(world):
    assert not (world.store.index / "graph.db").exists()
    assert freshness.flags(world.store, [_current("r", ["vanished"])]) == {"r": []}
