"""The stage-7 run: its selection, with no launcher, no plugin and no `claude`."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import stage7 as s7  # noqa: E402


def test_list_shows_every_scenario_and_none_is_paid(capsys):
    assert s7.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert all(s.name in out for s in s7.SCENARIOS)
    assert not any(s.claude for s in s7.SCENARIOS)
