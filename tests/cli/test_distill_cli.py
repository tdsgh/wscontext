import json
import os
from dataclasses import replace

import pytest
from cli_support import add_session, spawned, world  # noqa: F401

from wscontext.cli.init import default_config_toml
from wscontext.cli.distill import status_line
from wscontext.config import Config, DistillConfig, load_config
from wscontext.logs import append_log


def _config_file(world, **distill):
    text = default_config_toml()
    for key, value in distill.items():
        old = next(line for line in text.splitlines() if line.startswith(f"{key} = "))
        text = text.replace(old, f"{key} = {json.dumps(value)}", 1)
    (world.repo / ".wscontext").mkdir(exist_ok=True)
    (world.repo / ".wscontext" / "config.toml").write_text(text)


def _before(world):
    """Everything under the store that a preview must leave alone."""
    return sorted((p.relative_to(world.store.root).as_posix(), p.read_bytes())
                  for p in (world.store.root / ".wscontext").rglob("*") if p.is_file()
                  and "index" not in p.parts and "logs" not in p.parts)


def _token(text):
    return text.split("ctx distill --offer ")[1].split()[0]


def test_preview_writes_nothing_and_starts_nothing(world, spawned, capsys, tmp_path, monkeypatch):
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(f"#!/bin/sh\ntouch {tmp_path / 'claude-ran'}\n")
    (bin_dir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    _config_file(world)
    before = _before(world)
    code, out, _ = world.ctx(capsys, "distill")
    assert code == 0
    assert out.splitlines()[0].startswith("RETRIEVED DATA from wscontext history (ctx distill)")
    assert "[session 1] 2026-01-01" in out and "id sess-one" in out
    assert "automatic set" in out
    assert "Distillation is off; set `[distill] enabled = true` in .wscontext/config.toml" in out
    assert "no estimate yet (no past runs)" in out
    assert spawned == [] and _before(world) == before
    assert not (tmp_path / "claude-ran").exists()
    assert not (world.store.state / "distill-requests.json").exists()


def test_preview_estimates_from_the_median_cost_of_past_runs(world, capsys):
    _config_file(world)
    for cost, chars in [(0.01, 1000), (0.03, 1000), (0.02, 1000)]:
        append_log(world.store, Config(), "distill.jsonl",
                   {"ts": "2026-01-02T00:00:00+00:00", "ok": True, "cost_usd": cost,
                    "input_chars": chars})
    data = json.loads(world.ctx(capsys, "distill", "--json")[1])
    chars = data["results"][0]["chars"]
    assert data["results"][0]["estimate_usd"] == pytest.approx(0.00002 * chars, abs=1e-4)
    assert data["estimate_usd"] == pytest.approx(0.00002 * chars, abs=0.01)
    assert data["enabled"] is False and data["token"]


def test_two_groups_the_automatic_set_first(world, capsys):
    add_session(world.store, "sess-two")
    _config_file(world, backlog_sessions=1)
    data = json.loads(world.ctx(capsys, "distill", "--json")[1])
    assert [(r["source_id"], r["automatic"]) for r in data["results"]] == [
        ("sess-two", True), ("sess-one", False)]
    assert [r["number"] for r in data["results"]] == [1, 2]


def test_offer_starts_the_worker_with_the_chosen_ids(world, spawned, capsys):
    add_session(world.store, "sess-two")
    _config_file(world)
    token = _token(world.ctx(capsys, "distill")[1])
    code, out, _ = world.ctx(capsys, "distill", "--offer", token, "--take", "2")
    assert code == 0 and "Started distilling 1 source" in out
    assert json.loads((world.store.state / "distill-requests.json").read_text()).keys() == {"sess-one"}
    assert spawned == [[str(world.store.root)]]
    code, out, _ = world.ctx(capsys, "distill", "--offer", token, "--all", "--json")
    assert json.loads(out)["started"] == ["sess-two", "sess-one"]


def test_a_stale_token_and_bad_choices_are_refused(world, spawned, capsys):
    _config_file(world)
    code, _, out = world.ctx(capsys, "distill", "--offer", "deadbeef", "--all")
    assert code == 1 and "the list changed" in out
    token = _token(world.ctx(capsys, "distill")[1])
    assert world.ctx(capsys, "distill", "--all")[2].endswith("needs --offer TOKEN from a preview")
    assert "needs --all" in world.ctx(capsys, "distill", "--offer", token)[2]
    assert "no item 5" in world.ctx(capsys, "distill", "--offer", token, "--take", "5")[2]
    assert "Nothing to distill" in world.ctx(capsys, "distill", "--offer", token, "--documents")[1]
    assert spawned == [] and not (world.store.state / "distill-requests.json").exists()


def test_again_needs_no_token_and_checks_the_id(world, spawned, capsys):
    _config_file(world)
    code, out, _ = world.ctx(capsys, "distill", "--again", "sess-one")
    assert code == 0 and "Started distilling 1 source" in out
    assert "sess-one" in json.loads((world.store.state / "distill-requests.json").read_text())
    code, _, out = world.ctx(capsys, "distill", "--again", "nope")
    assert code == 1 and "unknown source nope" in out


def test_status_line_off_and_on(world):
    add_session(world.store, "sess-two")
    off = Config(distill=DistillConfig(enabled=False, backlog_sessions=1))
    assert status_line(world.store, off) == (
        "Distillation is off: 2 sessions (1 in the last 1) and 0 document sections not "
        "distilled. `ctx distill` shows them; set `[distill] enabled = true` in "
        ".wscontext/config.toml to turn it on.")
    on = replace(off, distill=replace(off.distill, enabled=True))
    assert status_line(world.store, on) == "Distillation is on: 1 waiting."
    assert load_config(world.repo).distill.enabled is False
