"""The replay of the change map: what counts for a step, and when the script fails."""

import sys
import tomllib
from pathlib import Path

import pytest

from conftest import run_git

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import map_replay as mr  # noqa: E402


def commit(repo: Path, *paths: str) -> str:
    for path in paths:
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text((file.read_text() if file.exists() else "") + "#\n")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "change")
    return run_git(repo, "rev-parse", "HEAD").strip()


def test_a_step_is_measured_at_the_parent_of_its_commit(git_repo, tmp_path, monkeypatch):
    monkeypatch.setattr(mr, "ROOT", git_repo)
    many = [f"m{n}.py" for n in range(12)]
    commit(git_repo, "README.md", *many)
    for _ in range(3):
        commit(git_repo, "a.py", "b.py", "wrong.py", "tests/test_a.py")
    # a new file and a document are not missed; the named file does not count either
    sha = commit(git_repo, "a.py", "b.py", "tests/test_a.py", "new.py", "README.md", *many)
    commit(git_repo, "a.py", "later.py")
    work = tmp_path / "work"
    work.mkdir()

    step = {"commit": sha, "named": ["a.py"]}
    done = mr.replay(step, work)

    # missed: 12 + b.py and one test; a list shows 10 files and 5 tests, the hint 5 files
    assert done == mr.Replayed(14, mr.Score(2, 3, 11), mr.Score(2, 3, 5))
    # the clone is used again
    assert mr.replay(step, work) == done


def fake_run(monkeypatch, tmp_path, *replayed: mr.Replayed) -> int:
    """`main` on made-up steps, with the results given instead of measured."""
    class Pool:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def map(self, *_):
            return replayed

    monkeypatch.setattr(mr, "ProcessPoolExecutor", Pool)
    steps = tmp_path / "steps.toml"
    steps.write_text("".join(
        f'[[step]]\nplan = "stage {6 - n}"\nstep = "WP1"\ncommit = "{n}"\ntrial = {str(not n).lower()}\n'
        "named = []\n" for n in range(len(replayed))))
    monkeypatch.setattr(mr, "STEPS", steps)
    return mr.main(["--work", str(tmp_path / "work")])


def test_the_limits_apply_to_all_steps_together(monkeypatch, tmp_path, capsys):
    good = mr.Replayed(10, mr.Score(8, 20, 10), mr.Score(4, 10, 10))
    none = mr.Replayed(10, mr.Score(0, 20, 10), mr.Score(0, 0, 10))
    assert fake_run(monkeypatch, tmp_path, good, none) == 0
    out = capsys.readouterr().out
    assert [line for line in out.splitlines() if line.endswith("steps")] == [
        "all: 2 steps", "trial: 1 steps", "older: 1 steps", "stage 6: 1 steps"]
    assert "40.0% (8 of 20), limit 40%" in out


@pytest.mark.parametrize("map_score, hint_score, label", [
    (mr.Score(39, 100, 100), mr.Score(30, 100, 100), "map: missed files it names"),
    (mr.Score(40, 201, 100), mr.Score(30, 100, 100), "map: suggestions that are right"),
    (mr.Score(40, 200, 100), mr.Score(19, 50, 100), "hint: missed files it names"),
    (mr.Score(40, 200, 100), mr.Score(29, 100, 100), "hint: suggestions that are right")])
def test_one_result_under_its_limit_fails(monkeypatch, tmp_path, capsys, map_score, hint_score,
                                          label):
    assert fake_run(monkeypatch, tmp_path, mr.Replayed(100, map_score, hint_score)) == 1
    assert capsys.readouterr().err == f"\nFAIL: under the limit: {label}\n"


def test_another_repository_with_its_own_steps_is_printed_without_a_limit(git_repo, tmp_path,
                                                                          capsys):
    for _ in range(3):
        commit(git_repo, "a.py", "b.py")
    sha = commit(git_repo, "a.py", "b.py", "c.py")
    steps = tmp_path / "steps.toml"
    steps.write_text(f'[[step]]\nplan = "p"\nstep = "WP1"\ncommit = "{sha}"\nnamed = ["a.py"]\n')

    assert mr.main(["--repo", str(git_repo), "--steps", str(steps),
                    "--work", str(tmp_path / "work")]) == 0

    out = capsys.readouterr()
    assert "p WP1: named 1, missed 1; map 1 right of 1" in out.out
    assert [line for line in out.out.splitlines() if line.endswith("steps")] == ["all: 1 steps"]
    assert "limit" not in out.out and out.err == ""


@pytest.mark.parametrize("alone", ["--repo", "--steps"])
def test_a_repository_and_its_steps_go_together(tmp_path, capsys, alone):
    with pytest.raises(SystemExit) as refused:
        mr.main([alone, str(tmp_path), "--work", str(tmp_path / "work")])
    assert refused.value.code == 2
    assert "--repo and --steps go together" in capsys.readouterr().err


def test_every_step_of_the_set_names_three_files_and_a_full_commit_id():
    steps = tomllib.loads(mr.STEPS.read_text(encoding="utf-8"))["step"]
    assert len({s["commit"] for s in steps}) == len(steps)
    assert all(len(s["commit"]) == 40 and len(set(s["named"])) >= 3 for s in steps)
