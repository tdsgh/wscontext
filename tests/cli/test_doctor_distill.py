import json
import re
from datetime import datetime, timezone

import pytest
from cli_support import isolated_git, spawned  # noqa: F401
from test_init import ctx, opts, plugin, repo  # noqa: F401

from wscontext.config import load_config
from wscontext.distill import spend
from wscontext.store.paths import StorePaths


def _doctor_line(capsys, *opts) -> tuple[str, str]:
    _, out, _ = ctx(capsys, *opts, "doctor")
    lines = out.splitlines()
    i = next(n for n, line in enumerate(lines) if "distillation:" in line)
    return lines[i], lines[i + 1] if i + 1 < len(lines) and "fix:" in lines[i + 1] else ""


def _turn_on(repo):
    path = repo / ".wscontext" / "config.toml"
    path.write_text(re.sub(r"(\[distill\]\n(?:#.*\n)*enabled = )false", r"\1true", path.read_text()))


def _log(repo, *costs, error=None):
    store = StorePaths.resolve(repo)
    cfg = load_config(repo)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for n, cost in enumerate(costs):
        spend.log_run(store, cfg, {"ts": now, "kind": "session", "source": f"s-{n}", "ok": error is None,
                                   "records": 1, "cost_usd": cost, **({"error": error} if error else {})})


def test_doctor_says_distillation_is_off(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    line, fix = _doctor_line(capsys, *opts)
    assert line == "[  OK] distillation: off (optional): set `[distill] enabled = true` to turn it on"
    assert fix == ""


def test_doctor_distillation_under_the_limit(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    _turn_on(repo)
    _log(repo, 0.2, 0.3)
    line, fix = _doctor_line(capsys, *opts)
    assert line == "[  OK] distillation: on; spent $0.50 today, notice limit $1.00 (`[distill] daily_notice_usd`)"
    assert fix == ""


def test_doctor_warns_when_today_is_over_the_limit(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    _turn_on(repo)
    _log(repo, 0.6, 0.6)
    line, fix = _doctor_line(capsys, *opts)
    assert line == ("[WARN] distillation: on; spent $1.20 today, notice limit $1.00 "
                    "(`[distill] daily_notice_usd`); today's spending is over the limit")
    assert fix == "       fix: see `ctx stats decisions`"


def test_doctor_warns_about_an_unusually_costly_run(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    _turn_on(repo)
    _log(repo, *[0.01] * 5, 0.2)
    line, _ = _doctor_line(capsys, *opts)
    assert line.startswith("[WARN] distillation: on; spent $0.25 today")
    assert "1 run today cost more than 5 times the usual" in line


def test_doctor_warns_when_claude_is_missing(repo, opts, capsys):
    ctx(capsys, *opts, "init")
    _turn_on(repo)
    _log(repo, 0.0, error=spend.CLAUDE_MISSING_ERROR)
    line, fix = _doctor_line(capsys, *opts)
    assert "[WARN] distillation: on; spent $0.00 today" in line and "not found on PATH" in line
    assert "set `[distill] enabled = false`" in fix
