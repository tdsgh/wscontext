"""The decision-record recorder: dry run, the spending stop, and a copy that never half-writes,
with the distiller faked (no `claude`, no API usage)."""

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "acceptance"))
import record_decisions as rd  # noqa: E402

from wscontext.distill import spend  # noqa: E402
from wscontext.logs import now_iso  # noqa: E402
from wscontext.store.decisions import Decision, DecisionRun, new_run_id, write_run  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "eval" / "corpus"


@pytest.fixture(autouse=True)
def isolated_git(tmp_path_factory, monkeypatch):
    empty = tmp_path_factory.mktemp("gitconfig") / "config"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def corpus(tmp_path) -> Path:
    shutil.copytree(FIXTURE, tmp_path / "corpus")
    return tmp_path / "corpus"


class FakeDistiller:
    """Stands in for `distill`: a cost per call, a failure for chosen sessions, one record each
    (a run written under the temporary store and a line in its spending log)."""

    def __init__(self, cost: float = 0.04, fail: tuple[str, ...] = ()):
        self.cost, self.fail, self.calls = cost, fail, []

    def __call__(self, store, config, source):
        self.calls.append(source.id)
        ok = source.id not in self.fail
        spend.log_run(store, config, {"ts": now_iso(), "source": source.id, "ok": ok,
                                      "cost_usd": self.cost, "records": 1 if ok else 0,
                                      "superseded": 0, **({} if ok else {"error": "boom"})})
        if not ok:
            return None
        run = new_run_id() + f"-{len(self.calls)}"
        d = Decision(id=f"{run}-1", text=f"Decision of {source.id}.", source=source.id)
        write_run(store, DecisionRun(run=run, source=source.id, source_kind="session",
                                     decisions=[d]), config)
        return DecisionRun(run=run, source=source.id, source_kind="session", decisions=[d])


def recorded(corpus: Path) -> list[str]:
    return sorted(p.parent.name for p in (corpus / "records" / "decisions").glob("*/*.json")) \
        if (corpus / "records" / "decisions").exists() else []


def test_dry_run_lists_sessions_oldest_first_and_calls_nothing(corpus, monkeypatch, capsys):
    monkeypatch.setattr(rd, "distill", pytest.fail)
    assert rd.main(["--dry-run", "--corpus", str(corpus)]) == 0
    out = capsys.readouterr().out
    assert "nothing is called" in out and "$0.5 per session" in out and "$3.00 in total" in out
    assert out.count("eval-sess-") == 3 and "input characters" in out
    assert recorded(corpus) == []


def test_a_complete_run_copies_runs_and_prints_costs_and_the_median(corpus, monkeypatch, capsys):
    fake = FakeDistiller()
    monkeypatch.setattr(rd, "distill", fake)
    assert rd.main(["--corpus", str(corpus)]) == 0
    out = capsys.readouterr().out
    assert "median cost per session: $0.0400" in out and "daily_notice_usd by D15" in out
    assert out.count("$0.0400") >= 3 and "copied 3 files" in out
    assert sorted(recorded(corpus)) == sorted(fake.calls)


def test_a_session_without_a_transcript_is_listed_and_left_out(corpus, monkeypatch, capsys):
    records = corpus / "records" / "sessions"
    text = (records / "eval-sess-a.json").read_text(encoding="utf-8")
    (records / "eval-sess-d.json").write_text(text.replace("eval-sess-a", "eval-sess-d"), encoding="utf-8")
    left_out = "left out, no stored transcript: 1 session(s)\n    eval-sess-d\n"
    monkeypatch.setattr(rd, "distill", pytest.fail)
    assert rd.main(["--dry-run", "--corpus", str(corpus)]) == 0
    out = capsys.readouterr().out
    assert left_out in out and "3 sessions," in out and out.count("eval-sess-d") == 1
    fake = FakeDistiller()
    monkeypatch.setattr(rd, "distill", fake)
    assert rd.main(["--corpus", str(corpus)]) == 0  # complete: every session that has one
    out = capsys.readouterr().out
    assert left_out in out and "copied 3 files" in out and "not copied" not in out
    assert "eval-sess-d" not in fake.calls and sorted(recorded(corpus)) == sorted(fake.calls)


def test_a_failed_session_leaves_the_corpus_alone_unless_asked(corpus, monkeypatch, capsys):
    monkeypatch.setattr(rd, "distill", FakeDistiller(fail=("eval-sess-b",)))
    assert rd.main(["--corpus", str(corpus)]) == 1
    out = capsys.readouterr().out
    assert "FAILED: boom" in out and "not copied" in out
    assert not (corpus / "records" / "decisions").exists()
    assert rd.main(["--corpus", str(corpus), "--copy-partial"]) == 1  # copied, still not complete
    assert len(recorded(corpus)) == 2


def test_the_run_stops_when_the_total_reaches_the_limit(corpus, monkeypatch, capsys):
    fake = FakeDistiller(cost=0.4)
    monkeypatch.setattr(rd, "distill", fake)
    assert rd.main(["--corpus", str(corpus), "--max-total-usd", "0.8"]) == 1
    out = capsys.readouterr().out
    assert len(fake.calls) == 2 and "reached the $0.80 limit" in out and "1 not reached" in out
    assert not (corpus / "records" / "decisions").exists()


def test_it_stops_after_three_failures_in_a_row(corpus, monkeypatch, capsys):
    shutil.copy(corpus / "records" / "sessions" / "eval-sess-a.json",
                corpus / "records" / "sessions" / "eval-sess-d.json")
    shutil.copy(corpus / "raw" / "sessions" / "2026-02-01-eval-sess-a.jsonl",
                corpus / "raw" / "sessions" / "2026-02-01-eval-sess-d.jsonl")
    fake = FakeDistiller(fail=("eval-sess-a", "eval-sess-b", "eval-sess-c", "eval-sess-d"))
    monkeypatch.setattr(rd, "distill", fake)
    assert rd.main(["--corpus", str(corpus)]) == 1
    assert len(fake.calls) == 3 and "3 sessions failed in a row" in capsys.readouterr().out


def test_the_copy_refuses_to_replace_records_without_force(corpus, monkeypatch, capsys):
    monkeypatch.setattr(rd, "distill", FakeDistiller())
    assert rd.main(["--corpus", str(corpus)]) == 0
    before = recorded(corpus)
    assert rd.main(["--corpus", str(corpus)]) == 1
    assert "pass --force" in capsys.readouterr().err
    assert recorded(corpus) == before
    assert rd.main(["--corpus", str(corpus), "--force"]) == 0
    assert len(recorded(corpus)) == 3 and not (corpus / "records" / ".decisions-incoming").exists()


def test_the_copy_refuses_a_record_that_holds_the_home_directory(corpus, monkeypatch, capsys):
    class Leaky(FakeDistiller):
        def __call__(self, store, config, source):
            run = super().__call__(store, config, source)
            path = store.records / "decisions" / source.id / f"{run.run}.json"
            path.write_text(path.read_text() + f"\n{Path.home()}/x\n")
            return run

    monkeypatch.setattr(rd, "distill", Leaky())
    assert rd.main(["--corpus", str(corpus)]) == 1
    assert "home directory" in capsys.readouterr().err
    assert not (corpus / "records" / "decisions").exists()
