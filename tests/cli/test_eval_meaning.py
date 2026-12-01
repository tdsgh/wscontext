import shutil
from pathlib import Path

import pytest
from cli_support import FIXTURES, run_json, spawned, world  # noqa: F401

from wscontext.cli.eval import _temp_store
from wscontext.config import Config
from wscontext.index import embed
from wscontext.store.decisions import (Decision, DecisionEvent, DecisionRun, write_event,
                                       write_run)

EVAL = FIXTURES / "eval"
QUESTIONS = '[[question]]\ntext = "which sqlite journal mode did we choose"\nexpect = "eval-sess-c"\n\n'
# no word of the question is in the session; the fake model reads "stall" as "timeout"
PARAPHRASE = '[[paraphrase]]\ntext = "stall"\nexpect = "eval-sess-a"\n\n'


@pytest.fixture
def meaning(fake_model, monkeypatch, world):
    """Search by meaning is available, with a model that reads `stall` as `timeout`. The fake's
    cosines are not bge's, so the similarity floor is off here."""
    (world.repo / ".wscontext").mkdir(exist_ok=True)
    (world.repo / ".wscontext" / "config.toml").write_text("[search]\nmin_similarity = 0.0\n")
    monkeypatch.setattr(embed, "runtime_installed", lambda: True)
    fake_model.same = {"stall": "timeout"}
    return fake_model


def _args(tmp_path, tables: str, corpus: Path = EVAL / "corpus") -> list[str]:
    questions = tmp_path / "q.toml"
    questions.write_text(tables)
    return ["eval", "--corpus", str(corpus), "--questions", str(questions)]


def test_eval_without_the_model_fails_and_says_how_to_go_on(world, capsys, tmp_path):
    code, out, err = world.ctx(capsys, *_args(tmp_path, QUESTIONS))
    assert code == 1 and out == ""
    assert "cannot score with meaning" in err and "not on this machine" in err
    assert "--words-only" in err
    assert world.ctx(capsys, *_args(tmp_path, QUESTIONS), "--words-only")[0] == 0


def test_eval_with_meaning_scores_the_paraphrase_set_both_ways(world, capsys, tmp_path, meaning):
    args = _args(tmp_path, QUESTIONS + PARAPHRASE)
    summary, question, paraphrase = run_json(world, capsys, *args)["results"]
    assert summary["meaning"] is True and summary["top3"] == 1
    assert (summary["paraphrases"], summary["paraphrase_top3"]) == (1, 1)
    assert (summary["paraphrase_words_top3"], summary["paraphrase_gain"]) == (0, 1)
    assert paraphrase["type"] == "paraphrase" and paraphrase["rank"] == 1
    assert paraphrase["words_rank"] is None
    _, out, _ = world.ctx(capsys, *args)
    assert "search: by meaning and words (BAAI/bge-small-en-v1.5)" in out
    assert "paraphrase set: 1 of 1 in the top 3; words only 0; gain 1" in out
    assert "words only: not in the top 20" in out


def test_eval_words_only_leaves_the_model_alone(world, capsys, tmp_path, meaning):
    args = _args(tmp_path, QUESTIONS + PARAPHRASE) + ["--words-only"]
    summary, _, paraphrase = run_json(world, capsys, *args)["results"]
    assert summary["meaning"] is False and summary["paraphrase_top3"] == 0
    assert summary["paraphrase_gain"] is None and paraphrase["rank"] is None
    assert meaning.embedded == [] and meaning.queries == []
    code, _, err = world.ctx(capsys, *args, "--min-paraphrase-gain", "1")
    assert code == 1 and "cannot be used with --words-only" in err


def test_eval_gates_on_the_paraphrase_score_and_the_gain(world, capsys, tmp_path, meaning):
    args = _args(tmp_path, QUESTIONS + PARAPHRASE)
    assert world.ctx(capsys, *args, "--min", "1", "--min-paraphrase", "1",
                     "--min-paraphrase-gain", "1")[0] == 0
    code, out, _ = world.ctx(capsys, *args, "--min-paraphrase-gain", "2")
    assert code == 1 and "meaning adds 1 paraphrase questions over words alone, need 2" in out
    code, out, _ = world.ctx(capsys, *args, "--min-paraphrase", "2")
    assert code == 1 and "1 of 1 paraphrase questions in the top 3, need 2" in out
    code, out, _ = world.ctx(capsys, *args, "--min", "2")
    assert code == 1 and "1 of 1 questions in the top 3, need 2" in out


def test_eval_paraphrase_gates_need_paraphrase_questions(world, capsys, tmp_path, meaning):
    code, _, err = world.ctx(capsys, *_args(tmp_path, QUESTIONS), "--min-paraphrase", "1")
    assert code == 1 and "no [[paraphrase]] questions" in err


def _decision_corpus(tmp_path: Path) -> tuple[Path, list[str]]:
    """The fixture corpus plus two journal-mode decisions from two sessions, the later one replacing
    the earlier."""
    temp = _temp_store(tmp_path / "c")
    shutil.copytree(EVAL / "corpus" / "raw", temp.local / "raw")
    shutil.copytree(EVAL / "corpus" / "records", temp.local / "records")
    old = Decision(id="20261121T100000Z-aaaaaa-1", text="Use the rollback journal for the index.",
                   why="Simplest journal mode.", source="eval-sess-a", exchange=1)
    new = Decision(id="20261122T100000Z-aaaaaa-1", text="Use WAL journal mode for the index.",
                   why="Readers must not wait on the writer.", source="eval-sess-c", exchange=1)
    for rec in (old, new):
        run, _, _ = rec.id.rpartition("-")
        write_run(temp, DecisionRun(run=run, source=rec.source, source_kind="session",
                                    decisions=[rec]), Config())
    write_event(temp, DecisionEvent(event="20261122T110000Z-bbbbbb", kind="supersede",
                                    record=old.id, by=new.id, at="2026-11-22T11:00:00Z"), Config())
    return temp.local, [new.id, old.id]


def test_eval_checks_the_current_record_ranks_above_the_replaced_and_is_labelled(
        world, capsys, tmp_path, meaning):
    corpus, (new, old) = _decision_corpus(tmp_path)
    entry = (f'[[superseded]]\ntext = "journal mode for the index"\ncurrent = "{{}}"\n'
             f'replaced = "{{}}"\n')
    args = _args(tmp_path, QUESTIONS + entry.format(new, old), corpus)
    summary, _, check = run_json(world, capsys, *args)["results"]
    assert (summary["superseded"], summary["superseded_passed"]) == (1, 1)
    assert check["ok"] is True and check["labelled"] is True
    assert check["current"] < check["replaced"]
    assert "superseded checks: 1 of 1 pass" in world.ctx(capsys, *args)[1]


def test_eval_fails_when_the_pair_is_the_wrong_way_round(world, capsys, tmp_path, meaning):
    corpus, (new, old) = _decision_corpus(tmp_path)
    entry = (f'[[superseded]]\ntext = "journal mode for the index"\ncurrent = "{old}"\n'
             f'replaced = "{new}"\n')
    args = _args(tmp_path, QUESTIONS + entry, corpus)
    code, out, _ = world.ctx(capsys, *args)
    assert code == 1 and "1 superseded checks fail" in out
    assert "not labelled superseded" in out
