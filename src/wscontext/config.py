"""Loads `.wscontext/config.toml` into frozen dataclasses."""

import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

# the settings a file can change, by section; every other value of `Config` is fixed
SETTINGS = {"redaction": ("extra_patterns",), "sync": ("remote",), "retention": ("raw_days",),
            "capture": ("tool_result_max_chars",), "retrieval": ("prompt_brief",),
            "graph": ("exclude", "plan_hint", "commit_notice")}

# the settings of 0.7.0 that are not read any more, with their defaults there
IGNORED = {
    "sync": {"fetch_throttle_seconds": 300},
    "hooks": {"time_budget_ms": 2000},
    "capture": {"precompact_snapshot": False, "stale_session_minutes": 120},
    "logs": {"max_bytes": 1_048_576},
    "retrieval": {"enabled": True, "brief": True},
    "store": {"session_warn_bytes": 10_485_760, "store_warn_bytes": 1_073_741_824},
    "graph": {"languages": ["python", "typescript", "javascript", "rust"], "query_budget_ms": 5000,
              "cochange_commits": 2000},
    "documents": {"paths": []},
    "distill": {"enabled": False, "model": "sonnet", "backlog_sessions": 30, "daily_notice_usd": 1.0,
                "item_notice_factor": 5, "max_item_usd": 0.5, "max_input_chars": 200_000,
                "timeout_s": 300},
    "search": {"semantic": True, "model": "BAAI/bge-small-en-v1.5", "vector_weight": 2.0,
               "min_similarity": 0.60, "chunk_chars": 1500, "embed_budget_ms": 2000},
}


@dataclass(frozen=True)
class RedactionConfig:
    extra_patterns: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetentionConfig:
    raw_days: int = 180


@dataclass(frozen=True)
class SyncConfig:
    remote: str | None = None
    fetch_throttle_seconds: int = 300


@dataclass(frozen=True)
class HookConfig:
    time_budget_ms: int = 2000


@dataclass(frozen=True)
class CaptureConfig:
    precompact_snapshot: bool = False
    # a session idle for longer counts as ended, and the sweep finalizes it
    stale_session_minutes: int = 120
    # cut each stored tool result at this many characters; 0 keeps it whole
    tool_result_max_chars: int = 0


@dataclass(frozen=True)
class LogsConfig:
    max_bytes: int = 1_048_576


@dataclass(frozen=True)
class RetrievalConfig:
    # the first prompt of a session gets a brief of related past sessions
    prompt_brief: bool = True


@dataclass(frozen=True)
class StoreConfig:
    # size warnings; the store limit counts the local store and shared history separately
    session_warn_bytes: int = 10_485_760
    store_warn_bytes: int = 1_073_741_824


@dataclass(frozen=True)
class GraphConfig:
    languages: tuple[str, ...] = ("python", "typescript", "javascript", "rust")
    # glob patterns on repository paths
    exclude: tuple[str, ...] = ()
    # a plan that Claude writes gets a hint with the files it may have missed
    plan_hint: bool = True
    # a commit that removes a name that documents still use gets a notice
    commit_notice: bool = True
    # the longest a command waits for the graph
    query_budget_ms: int = 5000
    # how many recent non-merge commits count toward co-change
    cochange_commits: int = 2000


@dataclass(frozen=True)
class SearchConfig:
    model: str = "BAAI/bge-small-en-v1.5"
    vector_weight: float = 2.0
    min_similarity: float = 0.60  # a row enters the ranking by meaning at this best-chunk cosine or above
    chunk_chars: int = 1500
    embed_budget_ms: int = 2000


@dataclass(frozen=True)
class Config:
    redaction: RedactionConfig = field(default_factory=RedactionConfig)
    retention: RetentionConfig = field(default_factory=RetentionConfig)
    sync: SyncConfig = field(default_factory=SyncConfig)
    hooks: HookConfig = field(default_factory=HookConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    logs: LogsConfig = field(default_factory=LogsConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    store: StoreConfig = field(default_factory=StoreConfig)
    graph: GraphConfig = field(default_factory=GraphConfig)
    search: SearchConfig = field(default_factory=SearchConfig)


def _read(repo_root: Path) -> dict:
    path = repo_root / ".wscontext" / "config.toml"
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def load_config(repo_root: Path) -> Config:
    """The defaults with the settings of `SETTINGS` from the file. Anything else in the file is
    ignored; `ignored_settings` names it."""
    data = _read(repo_root)
    config = Config()
    for section, keys in SETTINGS.items():
        table = data.get(section)
        if isinstance(table, dict):
            values = {key: tuple(table[key]) if isinstance(table[key], list) else table[key]
                      for key in keys if key in table}
            config = replace(config, **{section: replace(getattr(config, section), **values)})
    old = data.get("retrieval")
    if isinstance(old, dict) and not old.get("enabled", True):
        # switched everything off in 0.7.0: an update adds no text to this user's sessions and commits
        config = replace(config, retrieval=replace(config.retrieval, prompt_brief=False),
                         graph=replace(config.graph, plan_hint=False, commit_notice=False))
    return config


def ignored_settings(repo_root: Path) -> dict[str, str]:
    """The settings in the file that are not read, as `section.key`, each with "default" or
    "changed" against its 0.7.0 default, or "unknown" when 0.7.0 did not have it either."""
    found = {}
    for section, table in _read(repo_root).items():
        if not isinstance(table, dict) or section not in SETTINGS | IGNORED:
            found[section] = "unknown"
            continue
        known = IGNORED.get(section, {})
        for key, value in table.items():
            if key not in SETTINGS.get(section, ()):
                found[f"{section}.{key}"] = ("unknown" if key not in known else
                                             "default" if value == known[key] else "changed")
    return found
