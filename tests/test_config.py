from dataclasses import replace
from pathlib import Path

import pytest

from wscontext.config import Config, ignored_settings, load_config

OLD_FILE = Path(__file__).resolve().parent / "fixtures" / "config_0_7_0.toml"


def _cfg(tmp_path, text: str) -> None:
    path = tmp_path / ".wscontext" / "config.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(text.encode())


def test_defaults_when_missing(tmp_path):
    cfg = load_config(tmp_path)
    assert cfg == Config()
    assert cfg.retention.raw_days == 180
    assert cfg.sync.remote is None
    assert ignored_settings(tmp_path) == {}


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("section, line, value", [
    ("redaction", 'extra_patterns = ["acme-[0-9]+"]', ("acme-[0-9]+",)),
    ("sync", 'remote = "origin"', "origin"),
    ("retention", "raw_days = 30", 30),
    ("capture", "tool_result_max_chars = 8000", 8000),
    ("retrieval", "prompt_brief = false", False),
    ("graph", 'exclude = ["vendor/**"]', ("vendor/**",)),
    ("graph", "commit_notice = false", False),
])
def test_each_setting_is_read_and_changes_only_itself(tmp_path, section, line, value, eol):
    _cfg(tmp_path, f"[{section}]{eol}# a comment{eol}{line}{eol}")
    key = line.split(" ")[0]
    expected = replace(getattr(Config(), section), **{key: value})
    assert load_config(tmp_path) == replace(Config(), **{section: expected}) != Config()
    assert ignored_settings(tmp_path) == {}


def test_two_settings_of_one_section_are_both_read(tmp_path):
    _cfg(tmp_path, '[graph]\ncommit_notice = false\nexclude = ["vendor/**"]\n')
    assert load_config(tmp_path) == replace(Config(), graph=replace(
        Config().graph, commit_notice=False, exclude=("vendor/**",)))


def test_committed_config_matches_defaults():
    repo = Path(__file__).resolve().parent.parent
    assert load_config(repo) == Config()
    assert ignored_settings(repo) == {}


def test_the_fixed_values():
    cfg = Config()
    assert cfg.sync.fetch_throttle_seconds == 300 and cfg.hooks.time_budget_ms == 2000
    assert cfg.capture.precompact_snapshot is False and cfg.capture.stale_session_minutes == 120
    assert cfg.logs.max_bytes == 1024 ** 2
    assert cfg.store.session_warn_bytes == 10 * 1024 ** 2 and cfg.store.store_warn_bytes == 1024 ** 3
    assert cfg.graph.languages == ("python", "typescript", "javascript", "rust")
    assert cfg.graph.query_budget_ms == 5000 and cfg.graph.cochange_commits == 2000
    s = cfg.search
    assert s.model == "BAAI/bge-small-en-v1.5" and s.min_similarity == 0.60
    assert (s.vector_weight, s.chunk_chars, s.embed_budget_ms) == (2.0, 1500, 2000)


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_settings_file_of_0_7_0_loads_as_the_defaults_with_no_output(tmp_path, caplog, capfd, eol):
    _cfg(tmp_path, OLD_FILE.read_text().replace("\n", eol))
    assert load_config(tmp_path) == Config()
    found = ignored_settings(tmp_path)
    # 0.7.0 had 33 settings; `remote` is unset in the file, and five more are still read
    assert len(found) == 27 and set(found.values()) == {"default"}
    assert caplog.records == [] and capfd.readouterr() == ("", "")


def test_a_changed_fixed_value_has_no_effect_and_is_reported_as_changed(tmp_path, caplog):
    text = OLD_FILE.read_text()
    for old, new in (("time_budget_ms = 2000", "time_budget_ms = 9"), ("vector_weight = 2.0", "vector_weight = 1"),
                     ('"javascript", "rust"]', '"javascript"]'), ("semantic = true", "semantic = false"),
                     ("[documents]\npaths = []", '[documents]\npaths = ["docs/a.md"]')):
        assert text.count(old) == 1
        text = text.replace(old, new)
    _cfg(tmp_path, text)
    assert load_config(tmp_path) == Config()
    assert {name for name, state in ignored_settings(tmp_path).items() if state == "changed"} == {
        "hooks.time_budget_ms", "search.vector_weight", "graph.languages", "search.semantic",
        "documents.paths"}
    assert caplog.records == []


def test_retrieval_switched_off_in_an_old_file_keeps_the_brief_and_the_notice_off(tmp_path):
    _cfg(tmp_path, OLD_FILE.read_text().replace("[retrieval]\nenabled = true", "[retrieval]\nenabled = false"))
    cfg = load_config(tmp_path)
    assert cfg.retrieval.prompt_brief is False
    assert cfg.graph.commit_notice is False
    assert replace(cfg, retrieval=Config().retrieval, graph=Config().graph) == Config()
    assert ignored_settings(tmp_path)["retrieval.enabled"] == "changed"


@pytest.mark.parametrize("value, state", [("false", "changed"), ("true", "default")])
def test_the_plan_hint_line_of_0_11_0_is_ignored_with_no_output(tmp_path, caplog, capfd, value, state):
    _cfg(tmp_path, f"[graph]\nplan_hint = {value}\n")
    assert load_config(tmp_path) == Config()
    assert ignored_settings(tmp_path) == {"graph.plan_hint": state}
    assert caplog.records == [] and capfd.readouterr() == ("", "")


def test_what_never_was_a_setting_is_ignored_and_reported_as_unknown(tmp_path, caplog):
    _cfg(tmp_path, 'mystery = 1\nhooks = 3\n[retention]\nraw_days = 5\nbogus = true\n[distil]\nenabled = true\n')
    assert load_config(tmp_path).retention.raw_days == 5
    assert ignored_settings(tmp_path) == {"mystery": "unknown", "hooks": "unknown",
                                          "retention.bogus": "unknown", "distil": "unknown"}
    assert caplog.records == []
