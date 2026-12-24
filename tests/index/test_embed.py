import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

from conftest import FakeEmbedder, run_git
from index_support import add_commit, add_session, store, transcript  # noqa: F401
from wscontext.cli.eval import BUNDLE, _temp_store
from wscontext.config import Config, RetrievalConfig
from wscontext.gitutil import git
from wscontext.index import embed
from wscontext.index.build import refresh
from wscontext.index.db import connect
from wscontext.index.search import Hit, _fuse, search
from wscontext.store.records import CheckpointRecord, write_checkpoint

CONFIG = Config()


def config(**search) -> Config:
    return dataclasses.replace(CONFIG, search=dataclasses.replace(CONFIG.search, **search))


def table(store, sql, *args):
    conn = connect(store, readonly=True)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def find(store, text, embedder=None, **kw):
    conn = connect(store, readonly=True)
    try:
        return search(conn, text, embedder=embedder, **kw)
    finally:
        conn.close()


def unembedded(store) -> list[int]:
    return [r for r, in table(store, "SELECT rowid FROM docs_fts WHERE rowid NOT IN "
                                     "(SELECT docid FROM vectors WHERE docid IS NOT NULL)")]


def stale(store) -> list[int]:
    """Rows whose vectors were made from other text than the row holds now."""
    out = []
    for docid, digest, prompt, reply, message in table(
            store, "SELECT v.docid, v.digest, d.prompt, d.reply, d.message FROM vectors v "
                   "JOIN docs_fts d ON d.rowid = v.docid"):
        if hashlib.sha256(embed.row_text(prompt, reply, message).encode()).hexdigest() != digest:
            out.append(docid)
    return out


def topics(store):
    add_session(store, "s1", [("we filter expenses by tags", "tags are combined with OR", "")],
                files=["src/tags.py"], date="2026-01-10")
    add_session(store, "s2", [("rename the colour", "labels everywhere now", "")],
                branch="other", date="2026-01-11")
    add_session(store, "s3", [("rotate the signing keys", "done with the script", "")],
                date="2026-01-12")
    add_commit(store, "Combine tags with OR", ["s1"])
    refresh(store)


# chunks


def test_a_short_row_is_one_chunk_and_a_long_one_is_cut_at_whitespace():
    assert embed.chunks("  short text ", 50) == ["short text"]
    text = " ".join(f"word{n:03d}" for n in range(100))  # 799 characters
    pieces = embed.chunks(text, 100)
    assert all(len(p) <= 100 for p in pieces) and len(pieces) == 9
    assert " ".join(pieces) == text  # every cut fell on a space
    assert embed.chunks("x" * 250, 100) == ["x" * 100, "x" * 100, "x" * 50]
    assert embed.chunks("", 100) == []


# embed_missing


def test_embed_missing_gives_every_row_its_chunk_vectors(store):
    topics(store)
    add_session(store, "long", [("a long exchange", " ".join(["paragraph"] * 40), "")])
    refresh(store)
    fake = FakeEmbedder()
    result = embed.embed_missing(store, config(chunk_chars=100), None, fake)
    rows = table(store, "SELECT count(*) FROM docs_fts")[0][0]
    assert result == {"state": "done", "embedded": rows, "reused": 0, "left": 0}
    assert unembedded(store) == [] and stale(store) == []
    [(chunks,)] = table(store, "SELECT count(*) FROM vectors WHERE kind='session' AND ref='long'")
    assert chunks == len(embed.chunks(embed.row_text("a long exchange", " ".join(["paragraph"] * 40),
                                                     ""), 100)) > 1
    meta = json.loads(table(store, "SELECT value FROM meta WHERE key='embedder'")[0][0])
    assert meta == {**fake.identity(), "chunk_chars": 100}
    # a second call has nothing to do
    assert embed.embed_missing(store, config(chunk_chars=100), None, fake)["embedded"] == 0
    assert len(fake.embedded) == len(table(store, "SELECT * FROM vectors"))


def test_embed_missing_does_nothing_when_meaning_is_off_or_the_model_missing(store):
    topics(store)
    off = config(semantic=False)
    assert embed.embed_missing(store, off, None, FakeEmbedder())["state"] == "off"
    no_retrieval = dataclasses.replace(CONFIG, retrieval=RetrievalConfig(enabled=False))
    assert embed.embed_missing(store, no_retrieval, None, FakeEmbedder())["state"] == "off"
    assert embed.embed_missing(store, CONFIG, None)["state"] == "no-model"  # empty model cache
    assert table(store, "SELECT count(*) FROM vectors") == [(0,)]


def test_embed_missing_stops_within_its_budget_and_finishes_on_the_next_call(store):
    for n in range(12):
        add_session(store, f"s{n:02d}", [(f"topic number {n}", f"reply {n}", "")])
    refresh(store)
    fake = FakeEmbedder(delay=0.05)
    started = time.monotonic()
    first = embed.embed_missing(store, CONFIG, 120, fake)
    spent = time.monotonic() - started
    assert first["state"] == "partial" and first["left"] > 0
    assert 1 <= first["embedded"] < 12 and spent < 0.12 + 0.05 + 0.5
    second = embed.embed_missing(store, CONFIG, None, fake)
    assert second["state"] == "done" and first["embedded"] + second["embedded"] == 12
    assert len(fake.embedded) == 12 and unembedded(store) == []


def test_at_least_one_row_is_embedded_on_a_spent_budget(store):
    topics(store)
    result = embed.embed_missing(store, CONFIG, 0, FakeEmbedder())
    assert result["embedded"] == 1 and result["state"] == "partial"


@pytest.mark.parametrize("change", [{"model": "BAAI/bge-base-en-v1.5"}, {"chunk_chars": 900}])
def test_a_changed_model_or_chunk_size_embeds_again_and_leaves_the_rest(store, change):
    topics(store)
    fake = FakeEmbedder(delay=0.02)
    embed.embed_missing(store, CONFIG, None, fake)
    before = {name: table(store, f"SELECT * FROM {name} ORDER BY 1")
              for name in ("sessions", "commits", "decisions", "sources")}
    docs = table(store, "SELECT rowid, kind, ref, prompt, reply, message FROM docs_fts ORDER BY rowid")
    words = [(h.kind, h.ref, h.snippet, h.score) for h in find(store, "tags rotate")]
    fake.embedded.clear()
    changed = config(**change)
    fake.model = changed.search.model
    partial = embed.embed_missing(store, changed, 0, fake)
    assert partial["state"] == "partial" and len(fake.embedded) == 1
    # every old vector is gone, word search answers as before
    assert table(store, "SELECT count(DISTINCT docid) FROM vectors") == [(1,)]
    assert [(h.kind, h.ref, h.snippet, h.score) for h in find(store, "tags rotate")] == words
    assert embed.embed_missing(store, changed, None, fake)["state"] == "done"
    assert unembedded(store) == [] and len(fake.embedded) == len(docs)
    meta = json.loads(table(store, "SELECT value FROM meta WHERE key='embedder'")[0][0])
    assert meta["model"] == changed.search.model and meta["chunk_chars"] == changed.search.chunk_chars
    assert {name: table(store, f"SELECT * FROM {name} ORDER BY 1") for name in before} == before
    assert table(store, "SELECT rowid, kind, ref, prompt, reply, message FROM docs_fts "
                        "ORDER BY rowid") == docs


def test_a_reindexed_session_reuses_vectors_and_never_keeps_a_stale_one(store):
    """The newest session's rows are deleted and inserted again on each refresh, so SQLite hands
    out their rowids again; a vector must follow its text, not the rowid."""
    topics(store)
    path = add_session(store, "s9", [("first question", "first answer", ""),
                                     ("second question", "second answer", "")], date="2026-01-20")
    refresh(store)
    fake = FakeEmbedder()
    embed.embed_missing(store, CONFIG, None, fake)
    fake.embedded.clear()
    # the session grows by an exchange at the front: every old rowid now holds other text
    path.write_bytes(transcript(("zeroth question", "zeroth answer", ""),
                                ("first question", "first answer", ""),
                                ("second question", "second answer", "")))
    os.utime(path, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
    refresh(store)
    assert stale(store) == []  # the refresh unlinked the old vectors from the reused rowids
    result = embed.embed_missing(store, CONFIG, None, fake)
    assert result["reused"] == 2 and fake.embedded == ["zeroth question\nzeroth answer"]
    assert stale(store) == [] and unembedded(store) == []
    assert table(store, "SELECT count(*) FROM vectors WHERE docid IS NULL") == [(0,)]


def test_vectors_of_a_removed_session_are_dropped(store):
    topics(store)
    embed.embed_missing(store, CONFIG, None, FakeEmbedder())
    (store.records / "sessions" / "s3.json").unlink()
    refresh(store)
    embed.embed_missing(store, CONFIG, None, FakeEmbedder())
    assert table(store, "SELECT count(*) FROM vectors WHERE ref='s3' OR docid IS NULL") == [(0,)]


def test_a_busy_index_is_left_alone(store):
    topics(store)
    from wscontext.store.locks import FileLock
    with FileLock(store.index / "index.lock", stale_after=600, timeout=0):
        result = embed.embed_missing(store, CONFIG, None, FakeEmbedder(), lock_timeout=0)
    assert result["state"] == "busy" and table(store, "SELECT count(*) FROM vectors") == [(0,)]


# search with vectors


def test_a_row_found_only_by_meaning_enters_and_ranks_below_one_found_both_ways(store):
    topics(store)
    fake = FakeEmbedder(same={"labels": "tags"})
    embed.embed_missing(store, CONFIG, None, fake)
    # word search knows "tags" only from s1 and its commit; the vectors rank s2 ("labels") first
    hits = find(store, "tags", fake)
    by = {h.ref: h for h in hits}
    assert by["s2"].by_meaning and by["s2"].score is None and "labels" in by["s2"].snippet
    assert not by["s1"].by_meaning and by["s1"].score is not None
    refs = [h.ref for h in hits]
    assert refs.index("s1") < refs.index("s2")
    # a word-only search never sees s2
    assert "s2" not in [h.ref for h in find(store, "tags")]


def test_a_row_below_the_similarity_floor_is_never_found_by_meaning(store):
    topics(store)
    fake = FakeEmbedder(same={"labels": "tags"})
    embed.embed_missing(store, CONFIG, None, fake)
    conn = connect(store, readonly=True)
    try:
        cos = {conn.execute("SELECT ref FROM docs_fts WHERE rowid=?", (d,)).fetchone()[0]: None
               for d, _ in embed.nearest(conn, fake.embed_query("tags"), "session")}
        rows = conn.execute("SELECT ref, prompt, reply FROM docs_fts WHERE kind='session'").fetchall()
        q = fake.embed_query("tags")
        for ref, prompt, reply in rows:
            cos[ref] = float(fake.embed_rows([embed.row_text(prompt, reply, None)])[0] @ q)
    finally:
        conn.close()
    s2 = cos["s2"]
    assert 0 < s2 < 1
    # a floor just above the row's cosine leaves it out of the meaning ranking; just below keeps it
    assert "s2" not in [h.ref for h in find(store, "tags", fake, min_similarity=s2 + 0.01)]
    assert "s2" in [h.ref for h in find(store, "tags", fake, min_similarity=s2 - 0.01) if h.by_meaning]
    # a floor above every row leaves nothing found by meaning; `kind` (sessions, decisions) only picks the rows the floor applies to
    assert [h for h in find(store, "tags", fake, min_similarity=0.99) if h.by_meaning] == []
    conn = connect(store, readonly=True)
    try:
        assert embed.nearest(conn, q, "session", 0.99) == []
        assert embed.nearest(conn, q, "session", 0.0)
    finally:
        conn.close()


def test_filters_apply_to_rows_found_by_meaning(store):
    topics(store)
    fake = FakeEmbedder(same={"labels": "tags"})
    embed.embed_missing(store, CONFIG, None, fake)
    assert "s2" not in [h.ref for h in find(store, "tags", fake, branch="main")]
    assert {h.kind for h in find(store, "tags", fake, kind="commit")} == {"commit"}
    assert [h.ref for h in find(store, "tags", fake, file="src/tags.py", kind="session")] == ["s1"]
    assert {h.ref for h in find(store, "tags", fake, kind="session",
                                since="2026-01-12T00:00:00Z")} == {"s3"}


def test_a_linked_commit_follows_its_session_in_the_fused_list(store):
    topics(store)
    fake = FakeEmbedder(same={"labels": "tags"})
    embed.embed_missing(store, CONFIG, None, fake)
    hits = find(store, "filter expenses by tags", fake)
    kinds = [(h.kind, h.ref) for h in hits]
    s1 = kinds.index(("session", "s1"))
    assert kinds[s1 + 1][0] == "commit"


def test_rrf_weights_and_ties():
    def hit(kind, ref):
        return Hit(kind, ref, None, None, "", 0.0, None, None, None, "", False)

    words = [hit("session", "a"), hit("session", "b")]
    vectors = [hit("session", "c"), hit("session", "b")]
    fused = _fuse(words, vectors, 0.5)
    # b: 1/62 + 0.5/62; a: 1/61; c: 0.5/61
    assert [h.ref for h in fused] == ["b", "a", "c"] and fused[2].by_meaning
    # equal scores: kind, then ref
    tie = _fuse([hit("session", "z")], [hit("commit", "y")], 1.0)
    assert [(h.kind, h.ref) for h in tie] == [("commit", "y"), ("session", "z")]
    tie = _fuse([hit("session", "z")], [hit("session", "y")], 1.0)
    assert [h.ref for h in tie] == ["y", "z"]


def test_identical_rows_score_equal_and_come_out_by_ref(store):
    topics(store)
    first = add_commit(store, "Same message twice", ["s3"])
    run_git(store.root, "commit", "-q", "--allow-empty", "-m", "Same message twice")
    second = run_git(store.root, "rev-parse", "HEAD").strip()
    write_checkpoint(store, CheckpointRecord(sha=second, author="ann", session_ids=["s3"]), CONFIG)
    refresh(store)
    fake = FakeEmbedder()
    embed.embed_missing(store, CONFIG, None, fake)
    conn = connect(store, readonly=True)
    try:
        order = [r for r, _ in embed.nearest(conn, fake.embed_query("same message twice"), "commit")]
        refs = [conn.execute("SELECT ref FROM docs_fts WHERE rowid=?", (r,)).fetchone()[0]
                for r in order[:2]]
    finally:
        conn.close()
    assert refs == sorted([first, second])


def test_word_search_is_what_the_code_before_vectors_returned(tmp_path):
    """The golden file holds the committed pre-WP9 code's results for every question and prompt
    of eval/stage2 (all kinds, sessions, commits; 20 deep): refs and a digest of the full hits,
    scores rounded."""
    repo = Path(__file__).resolve().parents[2]
    root = repo / "eval" / "stage2"
    golden = json.loads((repo / "tests" / "fixtures" / "find_stage2_pre_wp9.json")
                        .read_text(encoding="utf-8"))
    temp = _temp_store(tmp_path)
    git("clone", "--quiet", "--no-checkout", str(root / BUNDLE), ".", cwd=temp.root)
    for name in ("raw", "records"):
        shutil.copytree(root / "corpus" / name, temp.local / name,
                        ignore=shutil.ignore_patterns("decisions", "decision-events"))
    refresh(temp)
    embed.embed_missing(temp, CONFIG, None, FakeEmbedder())  # vectors present, not asked for
    conn = connect(temp, readonly=True)
    try:
        got = []
        for g in golden:
            hits = search(conn, g["text"], kind=g["kind"], limit=20)
            # 12 digits: the last one of a bm25 score differs between macOS and Linux
            full = json.dumps([[h.kind, h.ref, h.turn, h.snippet, f"{h.score:.12g}"] for h in hits],
                              ensure_ascii=False)
            got.append({"text": g["text"], "kind": g["kind"], "refs": [h.ref[:12] for h in hits],
                        "sha256": hashlib.sha256(full.encode()).hexdigest()})
    finally:
        conn.close()
    assert got == golden
    questions = tomllib.loads((root / "questions.toml").read_text(encoding="utf-8"))["question"]
    assert len(golden) == 3 * (len(questions) + 11)


# the model


def _model_files(folder: Path) -> None:
    folder.mkdir(parents=True)
    for name in ("model_optimized.onnx", "config.json", "tokenizer.json"):
        (folder / name).write_text("x")


def test_load_model_needs_the_pinned_snapshot_and_never_loads_it_early(tmp_path):
    assert embed.load_model(CONFIG) is None  # empty cache
    spec = embed.PINNED["baai/bge-small-en-v1.5"]
    repo = embed.model_cache() / "models--Qdrant--bge-small-en-v1.5-onnx-Q"
    _model_files(repo / "snapshots" / "0123456789")  # another revision
    assert embed.load_model(CONFIG) is None
    _model_files(repo / "snapshots" / spec.revision)
    model = embed.load_model(CONFIG)
    assert isinstance(model, embed.FastembedEmbedder) and model._model is None
    ident = model.identity()
    assert (ident["model"], ident["revision"], ident["dim"]) == (spec.model, spec.revision, 384)
    assert ident["runtime"].startswith("fastembed 0.9.1, onnxruntime ")
    assert embed.load_model(config(semantic=False)) is None
    assert embed.load_model(dataclasses.replace(CONFIG, retrieval=RetrievalConfig(enabled=False))) is None


def test_an_unpinned_model_is_found_at_the_revision_its_download_recorded():
    spec = embed.spec_for("sentence-transformers/all-MiniLM-L6-v2")
    assert spec.revision is None and spec.repo == "Qdrant/all-MiniLM-L6-v2-onnx" and spec.dim == 384
    repo = embed.model_cache() / "models--Qdrant--all-MiniLM-L6-v2-onnx"
    assert embed.snapshot(spec) is None
    folder = repo / "snapshots" / "abc"
    folder.mkdir(parents=True)
    for name in (spec.model_file, "config.json", "tokenizer.json"):
        (folder / name).write_text("x")
    (repo / "refs").mkdir()
    (repo / "refs" / "main").write_text("abc\n")
    assert embed.snapshot(spec) == folder
    assert embed.spec_for("no/such-model") is None


def test_download_fetches_the_pinned_revision_into_the_named_cache(monkeypatch):
    import huggingface_hub
    calls = []
    monkeypatch.setattr(huggingface_hub, "snapshot_download",
                        lambda **kw: calls.append(kw) or str(embed.model_cache() / "x"))
    embed.download(CONFIG)
    [kw] = calls
    spec = embed.PINNED["baai/bge-small-en-v1.5"]
    assert (kw["repo_id"], kw["revision"], kw["cache_dir"]) == (
        spec.repo, spec.revision, str(embed.model_cache()))
    assert "model_optimized.onnx" in kw["allow_patterns"] and "tokenizer.json" in kw["allow_patterns"]


def test_one_download_at_a_time_and_a_retry_after_a_failure_waits(store, no_real_embedding_model):
    store.index.mkdir(parents=True, exist_ok=True)
    assert embed.start_download(store) is True
    assert no_real_embedding_model == [["download", str(store.root)]]
    assert embed.start_download(store) is False and len(no_real_embedding_model) == 1
    old = time.time() - embed.DOWNLOAD_RETRY_SECONDS - 5
    os.utime(embed.claim_path(store), (old, old))
    assert embed.start_download(store) is True and len(no_real_embedding_model) == 2


def test_the_download_worker_logs_and_frees_the_claim_only_on_success(store, monkeypatch):
    from wscontext.logs import HOOKS_LOG
    from wscontext.stats.data import read_log
    store.index.mkdir(parents=True, exist_ok=True)
    embed.claim_path(store).write_text("1")

    def offline(config):
        raise OSError("network is unreachable")

    monkeypatch.setattr(embed, "download", offline)
    assert embed.main(["download", str(store.root)]) == 0
    [entry] = read_log(store, HOOKS_LOG, None)
    assert entry["event"] == "worker:embed-download" and entry["ok"] is False
    assert "unreachable" in entry["error"] and embed.claim_path(store).exists()
    monkeypatch.setattr(embed, "download", lambda config: Path("x"))
    embed.main(["download", str(store.root)])
    assert read_log(store, HOOKS_LOG, None)[-1]["ok"] is True and not embed.claim_path(store).exists()


def test_the_index_modules_and_the_hook_path_load_no_embedding_runtime():
    code = ("import sys\n"
            "import wscontext.capture.dispatch, wscontext.capture.worker, wscontext.capture.brief, "
            "wscontext.index.build, wscontext.index.search, wscontext.index.embed, "
            "wscontext.cli.find, wscontext.cli.main\n"
            "print(sorted(m for m in ('fastembed', 'onnxruntime', 'numpy', 'huggingface_hub', "
            "'tokenizers') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]", out.stdout
