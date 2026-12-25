import logging
import tomllib

from wscontext.config import Config, load_config


def test_defaults_when_missing(tmp_path):
    cfg = load_config(tmp_path)
    assert cfg == Config()
    assert cfg.retention.raw_days == 180
    assert cfg.sync.remote is None


def test_overrides(tmp_path):
    d = tmp_path / ".wscontext"
    d.mkdir()
    (d / "config.toml").write_text(
        '[redaction]\nextra_patterns = ["acme-[0-9]+"]\n'
        '[retention]\nraw_days = 30\n'
        '[sync]\nremote = "origin"\nfetch_throttle_seconds = 10\n'
        '[hooks]\ntime_budget_ms = 500\n')
    cfg = load_config(tmp_path)
    assert cfg.redaction.extra_patterns == ("acme-[0-9]+",)
    assert cfg.retention.raw_days == 30
    assert cfg.sync.remote == "origin" and cfg.sync.fetch_throttle_seconds == 10
    assert cfg.hooks.time_budget_ms == 500


def test_unknown_keys_ignored_and_logged(tmp_path, caplog):
    d = tmp_path / ".wscontext"
    d.mkdir()
    (d / "config.toml").write_text('mystery = 1\n[retention]\nraw_days = 5\nbogus = true\n')
    with caplog.at_level(logging.WARNING):
        cfg = load_config(tmp_path)
    assert cfg.retention.raw_days == 5
    assert "mystery" in caplog.text and "retention.bogus" in caplog.text


def test_committed_config_matches_defaults():
    from pathlib import Path
    repo = Path(__file__).resolve().parent.parent
    assert load_config(repo) == Config()


def test_capture_and_log_settings(tmp_path):
    d = tmp_path / ".wscontext"
    d.mkdir()
    (d / "config.toml").write_text('[capture]\nprecompact_snapshot = false\n[logs]\nmax_bytes = 10\n')
    cfg = load_config(tmp_path)
    assert cfg.capture.precompact_snapshot is False and cfg.logs.max_bytes == 10


def test_stage2_defaults():
    cfg = Config()
    assert cfg.capture.precompact_snapshot is False and cfg.capture.tool_result_max_chars == 0
    assert cfg.retrieval.enabled is True and cfg.retrieval.prompt_brief is True
    assert cfg.store.session_warn_bytes == 10 * 1024 ** 2
    assert cfg.store.store_warn_bytes == 1024 ** 3


def test_retrieval_store_and_capture_overrides(tmp_path):
    d = tmp_path / ".wscontext"
    d.mkdir()
    (d / "config.toml").write_text(
        '[retrieval]\nenabled = false\nprompt_brief = false\n'
        '[store]\nsession_warn_bytes = 5\nstore_warn_bytes = 50\n'
        '[capture]\nprecompact_snapshot = true\ntool_result_max_chars = 8000\n')
    cfg = load_config(tmp_path)
    assert cfg.retrieval.enabled is False and cfg.retrieval.prompt_brief is False
    assert cfg.store.session_warn_bytes == 5 and cfg.store.store_warn_bytes == 50
    assert cfg.capture.precompact_snapshot is True and cfg.capture.tool_result_max_chars == 8000


def test_graph_defaults():
    g = Config().graph
    assert g.languages == ("python", "typescript", "javascript", "rust")
    assert g.exclude == () and g.query_budget_ms == 5000 and g.cochange_commits == 2000


def test_graph_overrides_and_unknown_language(tmp_path):
    d = tmp_path / ".wscontext"
    d.mkdir()
    (d / "config.toml").write_text(
        '[graph]\nlanguages = ["python", "cobol"]\nexclude = ["vendor/**"]\n'
        'query_budget_ms = 100\ncochange_commits = 10\n')
    g = load_config(tmp_path).graph
    assert g.languages == ("python", "cobol") and g.exclude == ("vendor/**",)
    assert g.query_budget_ms == 100 and g.cochange_commits == 10


def _cfg(tmp_path, text=None):
    path = tmp_path / ".wscontext" / "config.toml"
    if text is not None:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(text.encode())
    return path


def test_search_defaults_and_overrides(tmp_path):
    from wscontext.cli.init import default_config_toml

    cfg = load_config(tmp_path)
    assert cfg.search.semantic is True and cfg.search.model == "BAAI/bge-small-en-v1.5"
    assert (cfg.search.vector_weight, cfg.search.chunk_chars, cfg.search.embed_budget_ms) == (2.0, 1500, 2000)
    assert cfg.search.min_similarity == 0.60
    parsed = tomllib.loads(default_config_toml())
    assert parsed["search"]["chunk_chars"] == 1500
    (tmp_path / ".wscontext").mkdir()
    (tmp_path / ".wscontext" / "config.toml").write_text('[search]\nchunk_chars = 900\n')
    cfg = load_config(tmp_path)
    assert cfg.search.chunk_chars == 900 and cfg.search.semantic is True


def test_a_distill_table_from_an_earlier_version_changes_nothing_and_warns_of_nothing(tmp_path, caplog):
    _cfg(tmp_path, '[distill]\nenabled = true\nmodel = "haiku"\n')
    assert load_config(tmp_path) == Config()
    assert caplog.records == []
    _cfg(tmp_path, "[distil]\nenabled = true\n")
    load_config(tmp_path)
    assert "unknown config key ignored: distil" in caplog.text


def test_the_document_and_brief_settings_of_an_earlier_version_warn_of_nothing(tmp_path, caplog):
    _cfg(tmp_path, '[retrieval]\nbrief = false\nprompt_brief = true\n'
                   '[documents]\npaths = ["docs/a.md"]\nbogus = 1\n')
    assert load_config(tmp_path) == Config()
    assert caplog.records == []
    _cfg(tmp_path, "[retrieval]\nbriefs = true\n[document]\npaths = []\n[graph]\nbrief = true\n")
    load_config(tmp_path)
    assert [r.getMessage() for r in caplog.records] == [
        "unknown config key ignored: retrieval.briefs", "unknown config key ignored: document",
        "unknown config key ignored: graph.brief"]
