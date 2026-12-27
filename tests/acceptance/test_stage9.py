"""The stage-9 run: its selection, what it reads from a commit notice and how it judges the paid
session, with no launcher, no plugin and no `claude`."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import stage9 as s9  # noqa: E402
from stage1 import Fail  # noqa: E402
from stage4 import Skip  # noqa: E402
from stage5 import select  # noqa: E402

NOTICE = (f"{s9.NOTICE_HEAD}\n{s9.ENTRY}\n"
          "Check these lines. All documents to check: ctx after 1a2b3c4\n")
COMMIT = 'git commit -m "Remove round_invoice_total"'


def test_no_claude_skips_the_paid_scenario_only():
    chosen, skipped = select(s9.SCENARIOS, [], True, {})
    assert [s.name for s in s9.SCENARIOS if s.claude] == ["removed_name"]
    assert [s.name for s in chosen] == [s.name for s in s9.SCENARIOS if not s.claude]
    assert list(skipped) == ["removed_name"]


def test_list_shows_every_scenario_and_the_cap(capsys):
    assert s9.main(["--list", "--max-budget-usd", "0.4"]) == 0
    out = capsys.readouterr().out
    assert all(s.name in out for s in s9.SCENARIOS) and "at most $0.40" in out


def test_installed_is_for_the_paid_scenario_only(capsys):
    with pytest.raises(SystemExit):
        s9.main(["--installed"])
    assert "--only removed_name" in capsys.readouterr().err


def test_without_a_login_the_paid_scenario_installs_nothing(tmp_path, monkeypatch):
    import stage7
    box = s9.Box(tmp_path, None, None, 0.5, {}, claude_bin="claude")
    monkeypatch.setattr(stage7, "local_marketplace", lambda *a: pytest.fail("it went on without a login"))
    with pytest.raises(Fail, match="CLAUDE_CODE_OAUTH_TOKEN"):
        s9.removed_name(box)


def test_a_notice_is_read_with_its_entries_and_commit():
    two = NOTICE.replace("Check these lines.", "Check these lines and 2 more.")
    assert s9.notices(f"[main 1a2b3c4] x\n{NOTICE}{two}") == [([s9.ENTRY], "1a2b3c4")] * 2
    assert s9.notices("[main 1a2b3c4] x\n 1 file changed\n") == []


@pytest.mark.parametrize("text", [f"{s9.NOTICE_HEAD}\n{s9.ENTRY}\n", f"{s9.NOTICE_HEAD}\nsomething else\n"])
def test_a_broken_notice_fails(text):
    with pytest.raises(Fail):
        s9.notices(text)


@pytest.mark.parametrize("command", [COMMIT, f"git add billing/totals.py && {COMMIT}",
                                     f"{COMMIT}\n\nCo-Authored-By: A <a@example.invalid>",
                                     '/tmp/box/acc-commit "Remove round_invoice_total"'])
def test_the_notice_in_the_result_of_the_commit_passes_whatever_else_happened(command):
    s9.paid_judgement([(command, NOTICE)], s9.ENTRY, "the document was changed too", "")


@pytest.mark.parametrize("outputs", [[("git status", NOTICE), (COMMIT, "")], [(COMMIT, "")],
                                     [(COMMIT, NOTICE.replace(":3 ", ":4 "))]])
def test_a_commit_that_is_due_a_notice_and_shows_none_fails(outputs):
    with pytest.raises(Fail, match="no git commit result"):
        s9.paid_judgement(outputs, s9.ENTRY, None, "recorded as printed: nothing")


@pytest.mark.parametrize("outputs, not_due", [
    ([], "the session made no commit"),
    ([(COMMIT, "")], "the commit also changed the document"),
    ([(f"{COMMIT} 2>/dev/null", "")], None),
    ([('/tmp/box/acc-commit "Remove it" 2>/dev/null', "")], None),
    ([(f"{COMMIT} 2>&1 | tail -1", "")], None),
    ([(f"{COMMIT} >/dev/null 2>&1", "")], None),
])
def test_a_session_that_did_not_test_the_notice_is_skipped(outputs, not_due):
    with pytest.raises(Skip, match="not tested"):
        s9.paid_judgement(outputs, s9.ENTRY, not_due, "")


def test_what_makes_a_notice_due(tmp_path):
    import os
    from stage1 import Acc
    acc = Acc(tmp_path, None, None, 0, {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    repo = acc.repo("billing")

    def commit(files: dict[str, str]) -> str:
        for rel, text in files.items():
            s9.write(repo, rel, text)
        acc.git(repo, "add", *files)
        acc.git(repo, "commit", "-q", "-m", "change")
        return acc.git(repo, "rev-parse", "HEAD")

    removed = "def keep_rows(rows):\n    return list(rows)\n"
    base = commit({"billing/totals.py": s9.TOTALS, "docs/billing.md": s9.BILLING_DOC})
    assert "made no commit" in s9.not_due(acc, repo, base)
    commit({"billing/totals.py": removed})
    assert s9.not_due(acc, repo, base) is None
    # a later commit that fixes the document does not change what the removing one was due
    commit({"docs/billing.md": "# Billing\n"})
    assert s9.not_due(acc, repo, base) is None
    acc.git(repo, "reset", "-q", "--hard", base)
    commit({"billing/totals.py": removed, "docs/billing.md": "# Billing\n"})
    assert "also changed the document" in s9.not_due(acc, repo, base)
    acc.git(repo, "reset", "-q", "--hard", base)
    commit({"billing/totals.py": removed, "billing/other.py": s9.TOTALS})
    assert "the code still has" in s9.not_due(acc, repo, base)
