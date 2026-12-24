"""Search by meaning: the embedder, the vectors of index rows, and the model download.

One contract sits in front of the embedding runtime: `identity()`, `embed_rows(texts)` and
`embed_query(text)`. `load_model` gives the fastembed one, from the local model folder only.
Nothing here imports fastembed, onnxruntime or numpy at module level: the capture worker and the
hook path import the index package and stay on the standard library (→ ADR-016).

Run as `python -m wscontext.index.embed download <repo-root>` to fetch the model once; `ctx find`
starts it detached when the model is missing.
"""

import hashlib
import json
import logging
import sqlite3
import sys
import time
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from wscontext.config import Config
from wscontext.index.db import connect
from wscontext.store.locks import FileLock, LockTimeout
from wscontext.store.paths import StorePaths

if TYPE_CHECKING:
    import numpy as np

log = logging.getLogger(__name__)

WORKER = "wscontext.index.embed"
# a failed download leaves its claim, so the next try waits until the claim is this old
DOWNLOAD_RETRY_SECONDS = 900
LOCK_STALE_SECONDS = 600  # the index lock's, as in build.py
META_KEY = "embedder"
# the bge retrieval prefix; fastembed adds none for this model
BGE_QUERY = "Represent this sentence for searching relevant passages: "


@dataclass(frozen=True)
class ModelSpec:
    model: str  # the name in `[search] model`
    repo: str  # the Hugging Face repository fastembed loads it from
    revision: str | None  # pinned commit; None takes the repository's current one at download
    dim: int
    model_file: str
    extra_files: tuple[str, ...] = ()
    query_prefix: str = ""


# models whose revision and query prefix are pinned here; any other model fastembed lists is
# fetched at the repository's current revision, which the index records
PINNED = {
    "baai/bge-small-en-v1.5": ModelSpec(
        "BAAI/bge-small-en-v1.5", "Qdrant/bge-small-en-v1.5-onnx-Q",
        "aa8f8b060edb00e03bfdd08813a2949946c8ba55", 384, "model_optimized.onnx",
        query_prefix=BGE_QUERY),
}
# besides the model's own files: what fastembed reads to build its tokenizer
TOKENIZER_FILES = ("config.json", "tokenizer.json", "tokenizer_config.json",
                   "special_tokens_map.json", "preprocessor_config.json")


class Embedder(Protocol):
    def identity(self) -> dict: ...

    def embed_rows(self, texts: list[str]) -> "np.ndarray": ...

    def embed_query(self, text: str) -> "np.ndarray": ...


def model_cache() -> Path:
    """The Hugging Face hub cache in the home folder, named explicitly: fastembed's own default
    is the system temp folder, which does not keep the model."""
    return Path.home() / ".cache" / "huggingface" / "hub"


def spec_for(model: str) -> ModelSpec | None:
    pinned = PINNED.get(model.lower())
    if pinned is not None:
        return pinned
    try:
        from fastembed import TextEmbedding
    except ImportError:
        return None
    for d in TextEmbedding.list_supported_models():
        if d["model"].lower() == model.lower() and (d.get("sources") or {}).get("hf"):
            return ModelSpec(d["model"], d["sources"]["hf"], None, d["dim"], d["model_file"],
                             tuple(d.get("additional_files") or ()))
    return None


def snapshot(spec: ModelSpec) -> Path | None:
    """The local folder of the model at its revision, when its files are all there."""
    repo = model_cache() / f"models--{spec.repo.replace('/', '--')}"
    revision = spec.revision
    if revision is None:
        try:
            revision = (repo / "refs" / "main").read_text(encoding="utf-8").strip()
        except OSError:
            return None
    folder = repo / "snapshots" / revision
    needed = (spec.model_file, *spec.extra_files, "config.json", "tokenizer.json")
    return folder if all((folder / f).is_file() for f in needed) else None


class FastembedEmbedder:
    """A model fastembed runs, loaded from its local folder. Every text is embedded alone (batch
    size 1): bge's vectors differ slightly between batch sizes."""

    def __init__(self, spec: ModelSpec, folder: Path):
        self.spec = spec
        self.folder = folder
        self._model = None

    def identity(self) -> dict:
        return {"runtime": f"fastembed {metadata.version('fastembed')}, "
                           f"onnxruntime {metadata.version('onnxruntime')}",
                "model": self.spec.model, "revision": self.folder.name, "dim": self.spec.dim}

    def _embed(self, texts: list[str]) -> "np.ndarray":
        import numpy as np
        if self._model is None:
            from fastembed import TextEmbedding
            self._model = TextEmbedding(self.spec.model, cache_dir=str(model_cache()),
                                        specific_model_path=str(self.folder))
        vecs = np.vstack(list(self._model.embed(texts, batch_size=1))).astype(np.float32)
        return vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12)

    def embed_rows(self, texts: list[str]) -> "np.ndarray":
        return self._embed(texts)

    def embed_query(self, text: str) -> "np.ndarray":
        return self._embed([self.spec.query_prefix + text])[0]


def load_model(config: Config) -> Embedder | None:
    """The embedder `[search]` names, or None when search by meaning is off, the runtime is not
    installed or the model is not downloaded. Never touches the network."""
    if not (config.retrieval.enabled and config.search.semantic):
        return None
    spec = spec_for(config.search.model)
    folder = snapshot(spec) if spec else None
    if folder is None or not runtime_installed():
        return None
    return FastembedEmbedder(spec, folder)


def runtime_installed() -> bool:
    """The embedding runtime is installed; some systems have no wheels for it (see pyproject.toml)."""
    try:
        metadata.version("fastembed")
        metadata.version("onnxruntime")
    except metadata.PackageNotFoundError:
        return False
    return True


def row_text(prompt: str | None, reply: str | None, message: str | None) -> str:
    """What is embedded of an index row: what was said, a commit message, a section, a record."""
    return "\n".join(p for p in (prompt, reply, message) if p)


def chunks(text: str, size: int) -> list[str]:
    """`text` in pieces of at most `size` characters, each cut at the last whitespace past its
    middle when there is one."""
    out: list[str] = []
    text = text.strip()
    while len(text) > size > 0:
        cut = max(text.rfind(c, 0, size + 1) for c in " \n\t")
        cut = cut if cut > size // 2 else size
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        out.append(text)
    return out


def chunk_size(conn: sqlite3.Connection) -> int:
    """The chunk size the stored vectors were cut with."""
    row = conn.execute("SELECT value FROM meta WHERE key=?", (META_KEY,)).fetchone()
    return int(json.loads(row[0])["chunk_chars"]) if row else 0


def nearest(conn: sqlite3.Connection, query: "np.ndarray", kind: str | None = None,
            min_similarity: float = 0.0) -> list[tuple[int, int]]:
    """Every row with a vector whose best chunk's cosine is at least `min_similarity`, nearest
    `query` first, as (docid, chunk). Equal scores are ordered by kind, then ref, then docid."""
    import numpy as np
    sql = "SELECT docid, chunk, kind, ref, vec FROM vectors WHERE docid IS NOT NULL AND vec IS NOT NULL"
    # decision vectors point into `decisions_fts`: only `kind='decision'` asks for them
    rows = conn.execute(sql + (" AND kind = ?" if kind else " AND kind != 'decision'"),
                        (kind,) if kind else ()).fetchall()
    if not rows:
        return []
    matrix = np.frombuffer(b"".join(r[4] for r in rows), dtype="<f4").reshape(len(rows), -1)
    scores = matrix @ np.asarray(query, dtype=np.float32)
    best: dict[int, int] = {}  # docid -> index of its best chunk's row
    for i in np.argsort(-scores, kind="stable"):
        best.setdefault(rows[i][0], int(i))
    order = sorted((i for i in best.values() if scores[i] >= min_similarity), key=lambda i: (-float(scores[i]), rows[i][2], rows[i][3], rows[i][0]))
    return [(rows[i][0], rows[i][1]) for i in order]


def _pack(vec) -> bytes:
    import numpy as np
    return np.asarray(vec, dtype="<f4").tobytes()


def embed_missing(store: StorePaths, config: Config, budget_ms: int | None,
                  embedder: Embedder | None = None, lock_timeout: float = 5) -> dict:
    """Give every index row its vectors: one per chunk of `config.search.chunk_chars`. A row
    whose text already has vectors (a deleted row's, or an identical row's) reuses them. Stops
    once `budget_ms` is spent, after at least one row; None embeds everything. When the
    embedder's identity or the chunk size differs from the one recorded, all vectors are dropped
    first. Returns `state` (off, no-model, busy, done, partial) and counts."""
    result = {"state": "off", "embedded": 0, "reused": 0, "left": 0}
    if not (config.retrieval.enabled and config.search.semantic):
        return result
    embedder = embedder or load_model(config)
    if embedder is None:
        return {**result, "state": "no-model"}
    deadline = None if budget_ms is None else time.monotonic() + budget_ms / 1000
    identity = json.dumps({**embedder.identity(), "chunk_chars": config.search.chunk_chars},
                          sort_keys=True)
    try:
        with FileLock(store.index / "index.lock", stale_after=LOCK_STALE_SECONDS,
                      timeout=lock_timeout):
            _embed(store, config, embedder, identity, deadline, result)
    except LockTimeout:
        result["state"] = "busy"
    return result


def _embed(store, config, embedder, identity, deadline, result) -> None:
    conn = connect(store)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (META_KEY,)).fetchone()
        if row is None or row[0] != identity:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM vectors")
            conn.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (META_KEY, identity))
            conn.execute("COMMIT")
        missing = []  # (table, rowid): the rows of `docs_fts`, then the decision rows, newest first
        for table, same in (("docs_fts", "!="), ("decisions_fts", "=")):
            # decision vectors share the `docid` column with the rows of `docs_fts`; `kind` tells them apart
            have = {r for r, in conn.execute("SELECT DISTINCT docid FROM vectors WHERE docid IS NOT NULL "
                                             f"AND kind {same} 'decision'")}
            missing += [(table, r) for r in sorted((r for r, in conn.execute(f"SELECT rowid FROM {table}")
                                                    if r not in have), reverse=True)]
        for n, (table, docid) in enumerate(missing):
            if n and deadline is not None and time.monotonic() >= deadline:
                result.update(state="partial", left=len(missing) - n)
                return
            kind, ref, prompt, reply, message = conn.execute(
                f"SELECT kind, ref, prompt, reply, message FROM {table} WHERE rowid=?",
                (docid,)).fetchone()
            text = row_text(prompt, reply, message)
            digest = hashlib.sha256(text.encode()).hexdigest()
            known = conn.execute("SELECT chunk, vec FROM vectors WHERE digest=? GROUP BY chunk "
                                 "ORDER BY chunk", (digest,)).fetchall()
            if known:
                result["reused"] += 1
            else:
                pieces = chunks(text, config.search.chunk_chars)
                vecs = embedder.embed_rows(pieces) if pieces else []
                known = [(i, _pack(v)) for i, v in enumerate(vecs)] or [(0, None)]
                result["embedded"] += 1
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("INSERT INTO vectors VALUES(?, ?, ?, ?, ?, ?)",
                             [(docid, chunk, kind, ref, digest, vec) for chunk, vec in known])
            conn.execute("COMMIT")
        conn.execute("DELETE FROM vectors WHERE docid IS NULL")
        result["state"] = "done"
    finally:
        conn.close()


def claim_path(store: StorePaths) -> Path:
    """Present while a download runs, and after one failed until it is old enough to retry."""
    return store.index / "embed.worker"


def start_download(store: StorePaths) -> bool:
    """Start the detached download unless one is running or failed recently. True when started."""
    from wscontext.capture import worker  # loads the capture modules only when a worker starts

    claim = FileLock(claim_path(store), stale_after=DOWNLOAD_RETRY_SECONDS, timeout=0)
    try:
        claim.__enter__()
    except LockTimeout:
        return False
    try:
        worker.spawn_worker(["download", str(store.root)], store.root, module=WORKER)
    except Exception as e:  # words still answer; a later call tries again
        claim.__exit__(None, None, None)
        log.warning("embed: starting the model download failed: %s", e)
        return False
    return True


def download(config: Config) -> Path:
    """Fetch the model `[search]` names into the model cache, at its pinned revision."""
    from huggingface_hub import snapshot_download

    spec = spec_for(config.search.model)
    if spec is None:
        raise ValueError(f"no embedding model {config.search.model!r} that fastembed runs")
    folder = snapshot_download(repo_id=spec.repo, revision=spec.revision,
                               cache_dir=str(model_cache()),
                               allow_patterns=[spec.model_file, *spec.extra_files, *TOKENIZER_FILES])
    return Path(folder)


def run(action: str, root: str) -> None:
    from wscontext.config import load_config
    from wscontext.logs import HOOKS_LOG, append_log, now_iso
    from wscontext.redact.account import with_account_ids

    store = StorePaths.resolve(Path(root))
    config = with_account_ids(load_config(store.root), store)
    started = time.monotonic()
    entry: dict = {"ts": now_iso(), "event": "worker:embed-download", "ok": True}
    try:
        if action != "download":
            raise ValueError(f"unknown worker action {action!r}")
        entry["model"] = config.search.model
        download(config)
        # only a success frees the claim; a failure's claim makes the next try wait
        claim_path(store).unlink(missing_ok=True)
    except Exception as e:
        entry["ok"] = False
        entry["error"] = f"{type(e).__name__}: {e}"
    entry["ms"] = round((time.monotonic() - started) * 1000)
    try:
        append_log(store, config, HOOKS_LOG, entry)
    except Exception:
        pass


def main(argv: list[str]) -> int:
    try:
        run(*argv[:2])
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
