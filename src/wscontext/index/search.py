"""Query the index: one bm25 ranking over exchanges and commit messages, fused with a ranking by
meaning when an embedder is given. numpy and the embedding runtime load only on that path."""

import math
import re
import sqlite3
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from wscontext.cli.output import CHARS_PER_TOKEN, estimate_tokens
from wscontext.index.db import EXCHANGE_KEYS, EXCHANGE_STATS, IndexUnavailable, connect
from wscontext.store.paths import StorePaths

if TYPE_CHECKING:
    from wscontext.index.embed import Embedder

# weights per FTS column, in table order; unindexed columns weigh 0
_WEIGHTS = "0, 0, 0, 0, 4.0, 2.0, 1.0, 3.0"
_FETCH_FACTOR = 50
# NLTK's English stopword list; `\w+` splits "doesn't" into "doesn" and "t", so both halves are here
_STOPWORDS = frozenset("""
a about above after again against ain all am an and any are aren as at be because been before
being below between both but by can couldn d did didn do does doesn doing don down during each
few for from further had hadn has hasn have haven having he her here hers herself him himself
his how i if in into is isn it its itself just ll m ma me mightn more most mustn my myself
needn no nor not now o of off on once only or other our ours ourselves out over own re s same
shan she should shouldn so some such t than that the their theirs them themselves then there
these they this those through to too under until up ve very was wasn we were weren what when
where which while who whom why will with won wouldn y you your yours yourself yourselves
""".split())
# words a request is phrased with that name no topic; dropped from a prompt on top of _STOPWORDS
_FILLER = frozenset("""
able actually already also anyway anything could everything get gets going goes got instead just
know let lets like look made make makes maybe might must need needs perhaps please really same see
shall something still sure tell thank thanks thing things think try use used using want wanted wants
way well would
""".split())
_PROMPT_TERMS = 32  # distinct words of a prompt looked up, in the order they appear
_COMMON_SHARE = 0.25  # a word in more of the exchanges than this names no topic
_CANDIDATE_ROWS = 100  # exchanges whose length is read to settle the floor
_SEARCH_DEPTH = 20
# the floor, in nats: a match as strong as a hit's is expected by chance fewer than e**-_FLOOR times
_FLOOR = 1.0
_SAID = "{prompt reply} : "  # what was said in a session: not tool output, not commit messages
_VECTOR_DEPTH = 50  # rows each ranking contributes to the fusion
_RRF_K = 60
_SNIPPET_WORDS = 24


@dataclass
class Hit:
    kind: str  # "session", "commit", "document" or "decision"
    ref: str  # session id, commit sha, `path:line` of a document section, or decision id
    session_id: str | None
    turn: int | None  # best exchange of a session; None for a commit or a subagent exchange
    snippet: str
    score: float | None  # bm25, lower is better; None for a hit found only by meaning
    date: str | None
    branch: str | None
    author: str | None
    title: str  # a document's heading
    active: bool  # session not finalized yet
    imported: bool = False  # session made by `ctx import`
    status: str | None = None  # decision: "active" or "superseded"
    origin: str | None = None  # decision: "machine-written" or "reviewed"
    superseded_by: str | None = None  # decision: the record that replaced it
    by_meaning: bool = False  # found by the vector ranking alone, not by words


def _match(tokens: list[str], op: str) -> str:
    return f" {op} ".join('"' + t + '"' for t in tokens)


def search(conn: sqlite3.Connection, text: str, *, branch: str | None = None,
           author: str | None = None, since: str | None = None, file: str | None = None,
           kind: str | None = None, limit: int = 10, embedder: "Embedder | None" = None,
           vector_weight: float = 0.5, min_similarity: float = 0.0) -> list[Hit]:
    """Quoted terms joined by AND; OR when AND finds fewer than `limit`. Stopwords are dropped,
    and AND leaves out terms that bm25 gives no weight, unless that leaves nothing. One hit per
    session (its best exchange) and per commit; a matching commit linked to a session hit follows
    it. `since` is an ISO date or timestamp; `file` matches as a substring of a touched path.

    With `embedder`, the word ranking (at least 50 deep) is fused with the 50 rows nearest the
    query by cosine (a row whose best chunk's cosine is below `min_similarity` is left out),
    under the same filters and one per session or commit:
    1/(60 + word rank) + vector_weight/(60 + vector rank); kind, then ref, break ties. A hit only
    the vectors found has `by_meaning` set and no score. Linked commits are placed after that.

    Without `kind`, decision rows are left out: they rank only with `kind="decision"` (all
    statuses, a superseded record never above its replacement), and `ctx find` shows up to two of
    them in their own block (`prompt_decisions`)."""
    tokens = re.findall(r"\w+", text)
    tokens = [t for t in tokens if t.lower() not in _STOPWORDS] or tokens
    if not tokens or limit < 1:
        return []
    depth = max(limit, _VECTOR_DEPTH) if embedder is not None else limit
    # bm25 weighs a term found in half the rows or more as zero
    table = _table(kind)
    only = " AND kind=?" if kind else ""
    extra = [kind] if kind else []
    rows = conn.execute(f"SELECT count(*) FROM {table} WHERE 1{only}", extra).fetchone()[0]
    weighted = [t for t in tokens if 2 * conn.execute(
        f"SELECT count(*) FROM {table} WHERE {table} MATCH ?{only}",
        [_match([t], "OR"), *extra]).fetchone()[0] < rows] or tokens
    hits = _run(conn, _match(weighted, "AND"), branch, author, since, file, kind, depth)
    if len(hits) < depth and len(tokens) > 1:
        seen = {(h.kind, h.ref) for h in hits}
        more = _run(conn, _match(tokens, "OR"), branch, author, since, file, kind, depth)
        # AND matches rank first; OR adds the rest
        hits += [h for h in more if (h.kind, h.ref) not in seen][: depth - len(hits)]
    if embedder is not None:
        near = _nearest(conn, embedder.embed_query(text), branch, author, since, file, kind,
                        min_similarity)
        hits = _fuse(hits, near, vector_weight)
    if kind in ("session", "document", "decision"):
        return _order_decisions(hits)[:limit]
    # a commit matching a weighted term ranks no lower than right after its best-ranked session
    sessions = [h.ref for h in hits if h.kind == "session"]
    linked = {sid: [c for c in shas.split("\n") if c] for sid, shas in conn.execute(
        f"SELECT session_id, commits FROM sessions WHERE session_id IN "
        f"({','.join('?' * len(sessions))})", sessions)}
    wanted = [c for shas in linked.values() for c in shas]
    found = {h.ref: h for h in _run(conn, _match(weighted, "OR"), branch, author, since, file,
                                    "commit", len(wanted), refs=wanted)} if wanted else {}
    out: dict[tuple[str, str], Hit] = {}
    for h in hits:
        out.setdefault((h.kind, h.ref), h)
        for c in sorted((found[c] for c in linked.get(h.ref, ()) if c in found),
                        key=lambda c: c.score):
            out.setdefault(("commit", c.ref), c)
    return _order_decisions(list(out.values()))[:limit]


def _fuse(words: list[Hit], vectors: list[Hit], weight: float) -> list[Hit]:
    """Weighted reciprocal rank fusion of two deduplicated rankings."""
    score: dict[tuple[str, str], float] = {}
    hit: dict[tuple[str, str], Hit] = {}
    for rank, h in enumerate(words, 1):
        score[(h.kind, h.ref)] = 1 / (_RRF_K + rank)
        hit[(h.kind, h.ref)] = h
    for rank, h in enumerate(vectors, 1):
        key = (h.kind, h.ref)
        score[key] = score.get(key, 0.0) + weight / (_RRF_K + rank)
        hit.setdefault(key, replace(h, by_meaning=True))
    return sorted(hit.values(), key=lambda h: (-score[(h.kind, h.ref)], h.kind, h.ref))


def _nearest(conn, query, branch, author, since, file, kind, min_similarity) -> list[Hit]:
    """The rows nearest `query`, best first, that pass the filters: one per session, commit,
    section or record, at most `_VECTOR_DEPTH`. A hit's snippet opens its best chunk."""
    from wscontext.index import embed

    ranked = embed.nearest(conn, query, kind, min_similarity)
    size = embed.chunk_size(conn)
    out: list[Hit] = []
    seen: set[tuple[str, str]] = set()
    step = _VECTOR_DEPTH * 4
    for start in range(0, len(ranked), step):
        batch = ranked[start:start + step]
        rows = {r[0]: r for r in _rows(conn, [docid for docid, _ in batch], branch, author, since,
                                       file, kind)}
        for docid, chunk in batch:
            row = rows.get(docid)
            if row is None or (row[1], row[2]) in seen:
                continue
            seen.add((row[1], row[2]))
            pieces = embed.chunks(embed.row_text(*row[5:8]), size)
            words = pieces[min(chunk, len(pieces) - 1)].split() if pieces else []
            snippet = " ".join(words[:_SNIPPET_WORDS]) + ("..." if len(words) > _SNIPPET_WORDS else "")
            out.append(Hit(row[1], row[2], row[3] or None, row[4] if row[1] == "session" else None,
                           snippet, None, *row[8:12], bool(row[12]), bool(row[13]), *row[14:17]))
            if len(out) == _VECTOR_DEPTH:
                return out
    return out


def _table(kind: str | None) -> str:
    """Decision rows live in their own table, so the bm25 statistics of every other ranking
    never count them."""
    return "decisions_fts" if kind == "decision" else "docs_fts"


# what every hit shows besides its snippet and score, and where it comes from
_HIT_COLUMNS = """
               COALESCE(s.started_at, c.created_at, NULLIF(dec.created_at, ''), ds.started_at),
               COALESCE(s.branch, c.branch, ds.branch), COALESCE(s.author, c.author, ds.author),
               CASE WHEN d.kind IN ('document', 'decision') THEN d.prompt
                    ELSE COALESCE(s.title, '') END,
               s.session_id IS NOT NULL AND s.ended_at IS NULL, COALESCE(s.imported, 0),
               dec.status, dec.origin, dec.superseded_by
        FROM {table} d
        LEFT JOIN sessions s ON d.kind = 'session' AND s.session_id = d.ref
        LEFT JOIN commits c ON d.kind = 'commit' AND c.sha = d.ref
        LEFT JOIN decisions dec ON d.kind = 'decision' AND dec.id = d.ref
        LEFT JOIN sessions ds ON d.kind = 'decision' AND ds.session_id = d.session_id"""


def _filters(branch, author, since, file, kind) -> tuple[list[str], list]:
    where: list[str] = []
    params: list = []
    if kind:
        where.append("d.kind = ?")
        params.append(kind)
    if branch or author or since:  # a section has no branch, author or date
        where.append("d.kind != 'document'")
    if branch:  # a decision has the branch of its source session
        where.append("COALESCE(s.branch, c.branch, ds.branch) = ?")
        params.append(branch)
    if author:
        where.append("COALESCE(s.author, c.author, ds.author) = ?")
        params.append(author)
    if since:
        where.append("COALESCE(s.ended_at, s.started_at, c.created_at, "
                     "NULLIF(dec.created_at, ''), ds.started_at) >= ?")
        params.append(since)
    if file:
        where.append("(instr(COALESCE(s.files, c.files, dec.files), ?) > 0 "
                     "OR (d.kind = 'document' AND instr(d.ref, ?) > 0))")
        params.extend([file, file])
    return where, params


def _rows(conn, docids, branch, author, since, file, kind) -> list[tuple]:
    """The rows `docids` that pass the filters: rowid, kind, ref, session_id, turn, prompt, reply,
    message, then the hit columns."""
    where, params = _filters(branch, author, since, file, kind)
    where.insert(0, f"d.rowid IN ({','.join('?' * len(docids))})")
    sql = (f"SELECT d.rowid, d.kind, d.ref, d.session_id, d.turn, d.prompt, d.reply, d.message,"
           f"{_HIT_COLUMNS.format(table=_table(kind))}\n        WHERE {' AND '.join(where)}")
    return conn.execute(sql, [*docids, *params]).fetchall()


def _order_decisions(hits: list[Hit]) -> list[Hit]:
    """A superseded decision moves after the record that replaced it, when both are listed."""
    out = list(hits)
    for _ in range(len(out)):  # a chain of replacements settles in at most one pass per link
        moved = False
        for h in [h for h in out if h.kind == "decision" and h.superseded_by]:
            i = out.index(h)
            at = next((n for n, o in enumerate(out) if o.kind == "decision"
                       and o.ref == h.superseded_by), None)
            if at is not None and at > i:
                out.insert(at, out.pop(i))
                moved = True
        if not moved:
            break
    return out


def _run(conn, match, branch, author, since, file, kind, limit, refs=None) -> list[Hit]:
    where, params = _filters(branch, author, since, file, kind)
    if refs is not None:
        where.insert(0, f"d.ref IN ({','.join('?' * len(refs))})")
        params[:0] = refs
    table = _table(kind)
    where.insert(0, f"{table} MATCH ?")
    params.insert(0, match)
    sql = f"""
        SELECT d.kind, d.ref, d.session_id, d.turn, snippet({table}, -1, '', '', '...', 24),
               bm25({table}, {_WEIGHTS}) AS score,{_HIT_COLUMNS.format(table=table)}
        WHERE {' AND '.join(where)}
        ORDER BY score LIMIT ?"""
    params.append(limit * _FETCH_FACTOR)
    out: list[Hit] = []
    seen: set[tuple[str, str]] = set()
    for row in conn.execute(sql, params):
        key = (row[0], row[1])
        if key in seen:
            continue
        seen.add(key)
        turn = row[3] if row[0] == "session" else None
        out.append(Hit(row[0], row[1], row[2] or None, turn, row[4], row[5], row[6], row[7],
                       row[8], row[9], bool(row[10]), bool(row[11]), row[12], row[13],
                       row[14]))
        if len(out) == limit:
            break
    return out


def brief_rows(conn: sqlite3.Connection, branch: str | None, files: list[str],
               exclude: list[str] | str = ()) -> dict:
    """Up to three recent sessions on `branch` and up to three, not among those, that touched
    `files` (most overlap first). `exclude` is session ids to leave out, such as the current one.
    Each row: session_id, title, started_at, ended_at, commits (list of SHAs), files."""
    skip = {exclude} if isinstance(exclude, str) else set(exclude)

    def row(r) -> dict:
        return {"session_id": r[0], "title": r[1], "started_at": r[2], "ended_at": r[3],
                "commits": [c for c in r[4].split("\n") if c],
                "files": [f for f in r[5].split("\n") if f]}

    cols = "session_id, title, started_at, ended_at, commits, files"
    recent: list[dict] = []
    if branch:
        for r in conn.execute(
                f"SELECT {cols} FROM sessions WHERE branch = ? "
                "ORDER BY COALESCE(ended_at, started_at) DESC", (branch,)):
            if r[0] not in skip and len(recent) < 3:
                recent.append(row(r))
    taken = skip | {r["session_id"] for r in recent}
    wanted = set(files)
    scored = []
    if wanted:
        for r in conn.execute(
                f"SELECT {cols} FROM sessions WHERE files != '' "
                "ORDER BY COALESCE(ended_at, started_at) DESC"):
            if r[0] in taken:
                continue
            overlap = len(wanted & set(r[5].split("\n")))
            if overlap:
                scored.append((overlap, row(r)))
    scored.sort(key=lambda p: -p[0])  # stable: recency breaks ties
    return {"recent": recent, "files": [r for _, r in scored[:3]]}


def prompt_hits(store: StorePaths, text: str, exclude: str | None = None, *, limit: int = 3,
                budget: int = 300) -> list[Hit]:
    """Sessions for a prompt brief: up to `limit` session hits for a prompt's distinctive words,
    in `search` order, leaving out session `exclude`; or none when no exchange clears the floor.
    `budget` caps the tokens of the hits' titles and snippets together: later hits are dropped and
    the first one's snippet is cut to fit. Reads the index read-only and never refreshes it; a
    missing, busy or unreadable index gives no hits.

    Distinctive words: not a stopword, not request filler, at least 3 characters, and said in at
    most a quarter of the indexed exchanges. The floor: one exchange of the session must share at
    least two of them, and that match must be unlikely by chance. A word said in `df` of `n`
    exchanges is in a given one with chance df/n, raised for an exchange longer than average; the
    chance that some `m` of the prompt's `k` words meet in any one exchange is then about
    n * C(k, m) * product(df/n). The hit clears the floor when that is below 1/e."""
    words = _distinctive(text)
    if len(words) < 2 or limit < 1:
        return []
    try:
        conn = connect(store, readonly=True)
    except (IndexUnavailable, sqlite3.Error, OSError):
        return []
    try:
        conn.execute("PRAGMA busy_timeout=0")  # the hook cannot wait on a writer
        return _prompt_hits(conn, words, exclude, limit, budget)
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _distinctive(text: str) -> list[str]:
    words: list[str] = []
    for w in re.findall(r"\w+", text.lower()):
        if len(w) >= 3 and w not in _STOPWORDS and w not in _FILLER and w not in words:
            words.append(w)
            if len(words) == _PROMPT_TERMS:
                break
    return words


def prompt_decisions(conn: sqlite3.Connection, prompt: str, limit: int = 2) -> list[Hit]:
    """Up to `limit` active decision rows for a prompt, in `search` order. The same floor as
    `prompt_hits`, computed over the decision rows: a prompt must share at least two distinctive
    words with one record, unlikely by chance. A superseded record is never returned. The caller
    gives a read-only connection that does not wait."""
    words = _distinctive(prompt)
    if len(words) < 2 or limit < 1:
        return []
    found = _floor(conn, words, "decision", None)
    if found is None:
        return []
    rows, passed = found
    return [h for h in search(conn, " ".join(rows), kind="decision", limit=_SEARCH_DEPTH)
            if h.ref in passed and h.status == "active"][:limit]


def _prompt_hits(conn, words, exclude, limit, budget) -> list[Hit]:
    found = _floor(conn, words, "session", exclude)
    if found is None:
        return []
    rows, passed = found
    out: list[Hit] = []
    used = 0
    for hit in search(conn, " ".join(rows), kind="session", limit=_SEARCH_DEPTH):
        if hit.ref not in passed:
            continue
        cost = estimate_tokens(hit.title) + estimate_tokens(hit.snippet)
        if used + cost > budget:
            room = (budget - estimate_tokens(hit.title)) * CHARS_PER_TOKEN
            if not out and room >= 0:
                out.append(replace(hit, snippet=hit.snippet[:room - 3].rstrip() + "..."
                                   if room > 3 else ""))
            break
        out.append(hit)
        used += cost
        if len(out) == limit:
            break
    return out


def _floor(conn, words, kind, exclude) -> tuple[dict[str, set[int]], set[str]] | None:
    """The distinctive words among `words` (each with the rows of `kind` that say it) and the
    refs of the rows that clear the floor; None when there are none."""
    if kind == "session":
        stats = dict(conn.execute(f"SELECT key, value FROM meta WHERE key IN "
                                  f"({','.join('?' * len(EXCHANGE_KEYS))})", EXCHANGE_KEYS))
        if len(stats) == len(EXCHANGE_KEYS):
            n, chars = (int(stats[k]) for k in EXCHANGE_KEYS)
        else:  # an index built before refresh kept them
            n, chars = conn.execute(EXCHANGE_STATS).fetchone()
    else:
        n, chars = conn.execute("SELECT count(*), COALESCE(sum(length(prompt) + length(reply)), 0) "
                                f"FROM {_table(kind)} WHERE kind=?", (kind,)).fetchone()
    if n < 2 or not chars:
        return None
    average = chars / n
    table = _table(kind)
    rows: dict[str, set[int]] = {}  # distinctive word -> the rows that said it
    for w in words:
        match = _SAID + _match([w], "OR")
        df = conn.execute(f"SELECT count(*) FROM {table} WHERE {table} MATCH ? AND kind=?",
                          (match, kind)).fetchone()[0]
        if not 0 < df <= _COMMON_SHARE * n:
            continue
        said = {r for r, in conn.execute(
            f"SELECT rowid FROM {table} WHERE {table} MATCH ? AND kind=?", (match, kind))}
        # the index stems words: "warn" and "warning" are one term, counted once
        if not any(said == seen and (w.startswith(o) or o.startswith(w))
                   for o, seen in rows.items()):
            rows[w] = said
    k = len(rows)
    if k < 2:
        return None
    idf = {w: math.log(n / len(said)) for w, said in rows.items()}
    shared: dict[int, list[str]] = {}
    for w, said in rows.items():
        for r in said:
            shared.setdefault(r, []).append(w)

    def evidence(ws: list[str], cut: float = 0.0) -> float:
        return (sum(max(0.0, idf[w] - cut) for w in ws) - math.log(n)
                - math.log(math.comb(k, len(ws))))

    # without the length correction, which only lowers it, evidence is an upper bound
    bound = {r: evidence(ws) for r, ws in shared.items() if len(ws) >= 2}
    candidates = sorted((r for r in bound if bound[r] >= _FLOOR), key=bound.get,
                        reverse=True)[:_CANDIDATE_ROWS]
    if not candidates:
        return None
    passed: set[str] = set()
    for r, ref, length in conn.execute(
            f"SELECT rowid, ref, length(prompt) + length(reply) FROM {table} "
            f"WHERE rowid IN ({','.join('?' * len(candidates))})", candidates):
        if ref != exclude and evidence(shared[r], max(0.0, math.log(length / average))) >= _FLOOR:
            passed.add(ref)
    return (rows, passed) if passed else None
