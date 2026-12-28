import hashlib
import json
from pathlib import Path

import pytest

from cli_support import checkpoint, commit, run_json, spawned, world  # noqa: F401
from conftest import run_git

from wscontext.cli.output import (DEFAULT_BUDGET_TOKENS, FOOTER, HEADER,
                                  estimate_tokens)


def put(world, rel: str, text: str) -> None:
    path = world.repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def change(world, message: str, files: dict[str, str], day: int = 3, removed=()) -> str:
    for rel, text in files.items():
        put(world, rel, text)
    for rel in removed:
        run_git(world.repo, "rm", "-q", rel)
    run_git(world.repo, "add", "--", *files)
    return commit(world.repo, message, f"2026-01-{day:02d}T12:00:00+00:00")


def framed(command: str, *lines: str) -> str:
    return "\n".join([HEADER.format(command=command), "", *lines, "", FOOTER])


def ids(data: dict) -> list[tuple[str, str]]:
    return [(r["type"], r["id"]) for r in data["results"]]


@pytest.fixture
def base(world):
    """A commit with a function, an option and the documents that name them, on a clean folder."""
    run_git(world.repo, "checkout", "-q", "--", "src/app.py")
    change(world, "documents", {
        "src/tool.py": "def old_helper():\n    return 1\n",
        "docs/guide.md": "Call `old_helper` first.\n\nThe code is in `src/app.py`.\n",
        "docs/fixed.md": "See src/app.py and `old_helper`.\n",
        "CHANGELOG.md": "Added `old_helper` to src/app.py.\n"})
    return run_git(world.repo, "rev-parse", "HEAD").strip()


def finish(world) -> str:
    return change(world, "remove the helper\n\nAI-Session: sess-two",
                  {"src/tool.py": "def new_helper():\n    return 1\n",
                   "src/app.py": "def alpha():\n    return 2\n",
                   "docs/fixed.md": "See the code.\n"}, day=4)


def test_a_range_lists_both_groups_in_text_and_json(base, world, capsys):
    end = finish(world)
    checkpoint(world.store, end, ["sess-one"])
    code, text, _ = world.ctx(capsys, "after", f"{base}..{end}")
    assert code == 0
    assert text == framed(
        f"ctx after {base}..{end}",
        "Looked at: 1 commit, 3 files and 2 sessions.",
        "",
        "Documents that name something that is gone:",
        "[gone docs/guide.md:1] `old_helper`",
        "",
        "Documents that name a changed file:",
        "[changed docs/guide.md] `src/app.py`",
        "",
        "Left out: 1 document that records the past.")
    data = run_json(world, capsys, "after", f"{base}..{end}")
    assert data["looked_at"] == {"commits": 1, "files": 3, "sessions": 2,
                                 "before": base, "after": end}
    assert ids(data) == [("gone", "docs/guide.md:1"), ("changed", "docs/guide.md")]
    gone, changed = data["results"]
    assert (gone["document"], gone["line"], gone["name"]) == ("docs/guide.md", 1, "old_helper")
    assert changed["files"] == ["src/app.py"]
    assert data["past_documents"] == 1 and data["omitted"] == 0 and data["more"] is None
    # one commit and a range that ends at HEAD with its end left out say the same
    for spec in (end, f"{base}..", f"{base}...HEAD"):
        assert run_json(world, capsys, "after", spec)["results"] == data["results"]


def test_a_plan_is_in_neither_list_and_is_counted_as_left_out(base, world, capsys):
    before = change(world, "plans", {"docs/build-plan-api.md": "Remove `old_helper`.\n",
                                     "plans/app.md": "Change src/app.py.\n"})
    end = finish(world)
    data = run_json(world, capsys, "after", f"{before}..{end}")
    assert ids(data) == [("gone", "docs/guide.md:1"), ("changed", "docs/guide.md")]
    # the changelog and the two plans
    assert data["past_documents"] == 3
    _, text, _ = world.ctx(capsys, "after", f"{before}..{end}")
    assert "Left out: 3 documents that record the past." in text


def test_without_an_argument_it_takes_the_unpushed_and_the_uncommitted(base, world, capsys):
    run_git(world.repo, "branch", "pushed")
    run_git(world.repo, "branch", "-q", "--set-upstream-to=pushed")
    put(world, "notes.md", "`brand_new` lives in extra.py.\n")
    finish(world)
    # not committed: an edit, and a file that Git does not track
    put(world, "docs/more.md", "Run `new_helper` from `src/tool.py`, then extra.py.\n")
    put(world, "extra.py", "x = 1\n")
    before = run_git(world.repo, "status", "--porcelain")
    data = run_json(world, capsys, "after")
    assert data["looked_at"]["commits"] == 1 and data["looked_at"]["after"] is None
    assert data["looked_at"]["before"] == base
    assert data["looked_at"]["files"] == 6  # 3 committed, and 3 that are not tracked
    assert ids(data) == [("gone", "docs/guide.md:1"), ("changed", "docs/guide.md")]
    assert run_git(world.repo, "status", "--porcelain") == before
    _, text, _ = world.ctx(capsys, "after")
    assert "1 session, with the changes that are not committed." in text


def test_a_clean_folder_says_that_each_group_is_empty(world, capsys):
    run_git(world.repo, "checkout", "-q", "--", "src/app.py")
    run_git(world.repo, "branch", "pushed")
    run_git(world.repo, "branch", "-q", "--set-upstream-to=pushed")
    code, text, _ = world.ctx(capsys, "after")
    assert code == 0
    assert text == framed(
        "ctx after",
        "Looked at: 0 commits, 0 files and 0 sessions, with the changes that are not committed.",
        "",
        "No document names something that this change removed.",
        "",
        "No document to check names a changed file.")
    assert run_json(world, capsys, "after")["results"] == []


def test_without_an_upstream_it_asks_for_a_range(world, capsys):
    code, out, err = world.ctx(capsys, "after")
    assert code == 1 and out == ""
    assert err == ("ctx: this branch has no remote branch to compare with; give a commit or a "
                   "range, for example `ctx after HEAD~3..HEAD`")


@pytest.mark.parametrize("spec, unknown", [("nope", "nope"), ("HEAD..nope", "nope"),
                                           ("gone..HEAD", "gone")])
def test_a_name_that_git_does_not_know(world, capsys, spec, unknown):
    code, _, err = world.ctx(capsys, "after", spec)
    assert (code, err) == (1, f"ctx: `{unknown}` is not a commit that Git knows")


def test_two_commits_without_common_history(world, capsys):
    tree = run_git(world.repo, "rev-parse", "HEAD^{tree}").strip()
    other = run_git(world.repo, "commit-tree", tree, "-m", "other").strip()
    code, _, err = world.ctx(capsys, "after", f"{other}..HEAD")
    assert (code, err) == (1, "ctx: the two commits have no history in common")


def test_a_first_commit_removes_nothing(world, capsys):
    root = run_git(world.repo, "rev-list", "--max-parents=0", "HEAD").strip()
    data = run_json(world, capsys, "after", root)
    assert data["looked_at"] == {"commits": 1, "files": 1, "sessions": 0,
                                 "before": None, "after": root}


def test_a_merge_counts_what_it_brought_in(base, world, capsys):
    run_git(world.repo, "checkout", "-q", "-b", "side")
    finish(world)
    run_git(world.repo, "checkout", "-q", "main")
    change(world, "elsewhere", {"other.py": "y = 1\n"}, day=5)
    run_git(world.repo, "merge", "-q", "--no-ff", "side", "-m", "merge side")
    data = run_json(world, capsys, "after", "HEAD")
    assert data["looked_at"]["commits"] == 2 and data["looked_at"]["files"] == 3
    assert ids(data) == [("gone", "docs/guide.md:1"), ("changed", "docs/guide.md")]
    # a range between two branches starts where they parted
    assert run_json(world, capsys, "after", "side..HEAD^1")["looked_at"]["files"] == 1


def test_more_than_ten_in_a_group(world, capsys):
    run_git(world.repo, "checkout", "-q", "--", "src/app.py")
    code = {f"src/m{i}.py": "x = 1\n" for i in range(6)}
    names = " ".join(code)
    docs = {f"docs/d{i:02}.md": f"`old_helper` with {names}\n" for i in range(12)}
    change(world, "add", {**code, **docs, "src/tool.py": "def old_helper():\n    pass\n"})
    end = change(world, "remove", {**{rel: "x = 2\n" for rel in code}, "src/tool.py": "\n"}, day=4)

    code_, text, _ = world.ctx(capsys, "after", end)
    assert code_ == 0
    assert text.count("[gone ") == 10 and text.count("[changed ") == 10
    assert text.count("... 2 more not shown. Rerun with --limit N or --full.") == 2
    assert "`src/m3.py` and 2 more" in text  # 4 of the 6 changed modules are listed
    data = run_json(world, capsys, "after", end)
    assert data["left_out"] == {"gone": 2, "changed": 2} and data["omitted"] == 4
    assert data["more"] == "Rerun with --limit N or --full."

    limited = run_json(world, capsys, "after", end, "--limit", "1")
    assert ids(limited) == [("gone", "docs/d00.md:1"), ("changed", "docs/d00.md")]
    assert limited["left_out"] == {"gone": 11, "changed": 11}

    full = run_json(world, capsys, "after", end, "--full")
    assert full["omitted"] == 0 and len(full["results"]) == 24
    assert full["results"][-1]["files"] == sorted(code)


def test_long_entries_stay_within_the_token_budget(world, capsys):
    run_git(world.repo, "checkout", "-q", "--", "src/app.py")
    folder = "a-long-folder-name/" * 14
    docs = {f"{folder}d{i:02}.md": "`old_helper` in src/tool.py\n" for i in range(10)}
    change(world, "add", {**docs, "src/tool.py": "def old_helper():\n    pass\n"})
    end = change(world, "remove", {"src/tool.py": "\n"}, day=4)
    _, text, _ = world.ctx(capsys, "after", end)
    assert estimate_tokens(text) <= DEFAULT_BUDGET_TOKENS
    data = run_json(world, capsys, "after", end)
    shown = [kind for kind, _ in ids(data)]
    assert 0 < shown.count("gone") < 10 and 0 < shown.count("changed") < 10
    assert data["left_out"] == {kind: 10 - shown.count(kind) for kind in ("gone", "changed")}


def short_hash(world, rel: str) -> str:
    return hashlib.sha256((world.repo / rel).read_bytes()).hexdigest()[:8]


def git_state(repo: Path) -> list[str]:
    return [run_git(repo, *args) for args in (("status", "--porcelain"), ("ls-files", "-s"),
                                             ("symbolic-ref", "HEAD"), ("for-each-ref",))]


def since(world, base: str, repo: Path) -> None:
    """A committed, a staged, an unstaged and a new file since `base`, and an ignored one."""
    change_in = lambda rel, text: (repo / rel).write_text(text)
    change_in(".gitignore", "ignored.txt\n")
    run_git(repo, "add", ".gitignore")
    change_in("src/tool.py", "def new_helper():\n    return 1\n")
    run_git(repo, "add", "src/tool.py")
    commit(repo, "remove the helper", "2026-01-04T12:00:00+00:00")
    change_in("src/staged.py", "x = 1\n")
    run_git(repo, "add", "src/staged.py")
    change_in("src/app.py", "def alpha():\n    return 3\n")
    change_in("new file.py", "y = 1\n")
    change_in("ignored.txt", "no\n")


@pytest.mark.parametrize("where", ["top", "subfolder", "worktree"])
def test_from_takes_everything_since_the_commit(base, world, capsys, monkeypatch, tmp_path, where):
    repo = world.repo
    if where == "worktree":
        repo = tmp_path / "second"
        run_git(world.repo, "worktree", "add", "-q", "-b", "other", str(repo))
    since(world, base, repo)
    monkeypatch.chdir(repo / "src" if where == "subfolder" else repo)
    before = git_state(repo)
    hashes = {name: hashlib.sha256((repo / name).read_bytes()).hexdigest()[:8]
              for name in ("docs/guide.md", "docs/fixed.md")}

    code, text, _ = world.ctx(capsys, "after", "--from", base)
    assert code == 0
    assert text == framed(
        f"ctx after --from {base}",
        "Looked at: 1 commit, 5 files and 0 sessions, with the changes that are not committed.",
        "",
        "Documents that name something that is gone:",
        "[gone docs/fixed.md:1] `old_helper`",
        "[gone docs/guide.md:1] `old_helper`",
        "",
        "Documents that name a changed file:",
        "[changed docs/fixed.md] `src/app.py`",
        "[changed docs/guide.md] `src/app.py`",
        "",
        "Left out: 1 document that records the past.",
        "",
        "Content of the listed documents: "
        + json.dumps({d: hashes[d] for d in ("docs/fixed.md", "docs/guide.md")}))
    data = run_json(world, capsys, "after", "--from", base)
    assert data["command"] == f"ctx after --from {base}"
    assert data["looked_at"] == {"commits": 1, "files": 5, "sessions": 0,
                                 "before": base, "after": None}
    assert data["content"] == hashes
    assert git_state(repo) == before


def test_from_drops_a_corrected_document(base, world, capsys):
    since(world, base, world.repo)
    first = run_json(world, capsys, "after", "--from", base)
    put(world, "docs/guide.md", "Call `new_helper` first. The code is in `src/app.py`.\n")
    second = run_json(world, capsys, "after", "--from", base)
    assert "docs/guide.md" in first["content"]
    assert [i for i in ids(second) if "guide" in i[1]] == []
    assert second["content"] == {"docs/fixed.md": short_hash(world, "docs/fixed.md")}


def test_from_does_not_report_a_function_moved_to_a_new_file(base, world, capsys):
    put(world, "src/tool.py", "\n")
    put(world, "src/moved.py", "def old_helper():\n    return 1\n")
    data = run_json(world, capsys, "after", "--from", base)
    assert [i for i in ids(data) if i[0] == "gone"] == []


def test_from_with_nothing_to_list_has_no_hash_line(world, capsys):
    run_git(world.repo, "checkout", "-q", "--", "src/app.py")
    code, text, _ = world.ctx(capsys, "after", "--from", "HEAD")
    assert code == 0 and "Content of" not in text
    assert run_json(world, capsys, "after", "--from", "HEAD")["content"] == {}
    assert "content" not in run_json(world, capsys, "after", "HEAD")


def test_the_hashes_count_against_the_token_budget(world, capsys):
    run_git(world.repo, "checkout", "-q", "--", "src/app.py")
    docs = {f"{'a-long-folder-name/' * 14}d{i:02}.md": "`old_helper` in src/tool.py\n"
            for i in range(10)}
    start = change(world, "add", {**docs, "src/tool.py": "def old_helper():\n    pass\n"})
    change(world, "remove", {"src/tool.py": "\n"}, day=4)
    _, text, _ = world.ctx(capsys, "after", "--from", start)
    assert estimate_tokens(text) <= DEFAULT_BUDGET_TOKENS
    data = run_json(world, capsys, "after", "--from", start)
    assert set(data["content"]) == {r["document"] for r in data["results"]}


@pytest.mark.parametrize("argv, said", [
    (["--from", "unknown"], "`unknown` is not a commit that Git knows"),
    (["--from", "HEAD", "HEAD~1..HEAD"],
     "give `--from <commit>` or a commit or a range, not both"),
    (["--from", "HEAD", "HEAD"], "give `--from <commit>` or a commit or a range, not both"),
])
def test_from_that_cannot_be_answered(world, capsys, argv, said):
    code, out, err = world.ctx(capsys, "after", *argv)
    assert (code, out, err) == (1, "", f"ctx: {said}")


def test_a_call_with_from_counts_as_after(world, capsys):
    world.ctx(capsys, "after", "--from", "HEAD")
    line = (world.store.logs / "ctx-calls.jsonl").read_text().splitlines()[-1]
    assert json.loads(line)["argv"] == ["after", "--from", "HEAD"]
