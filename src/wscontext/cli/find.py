"""`ctx find <text>`: past sessions and commits that discuss a topic, best match first."""

import json
import logging
import sqlite3
import time

from wscontext.cli import decisions as decisions_cli
from wscontext.cli import freshness
from wscontext.cli.data import parse_since, repo_path
from wscontext.cli.output import Block, Reply, error, quote, render
from wscontext.config import Config
from wscontext.index import build, embed
from wscontext.index.db import IndexUnavailable, connect
from wscontext.index.search import prompt_decisions, search
from wscontext.store import decisions as store_decisions
from wscontext.store.paths import StorePaths

log = logging.getLogger(__name__)

DEFAULT_LIMIT = 10
DECISION_BLOCK = 2  # decisions shown above the list, when no `--kind` or filter is given
FULL_LIMIT = 50
COUNT_UP_TO = 100  # how many matches are counted so the answer can say how many were left out
OFF_MESSAGE = ("ctx find: search is switched off for this repository "
               "([retrieval] enabled = false in .wscontext/config.toml).")
MEANING_OFF = ("Search by meaning is off: the embedding model is not on this machine yet "
               "(it downloads in the background). These results match words only.")
MEANING_UNAVAILABLE = ("Search by meaning is not available on this machine (no embedding runtime "
                       "for this system). These results match words only.")
MEANING_BUSY = ("Search by meaning may miss the newest history: another process was updating the "
                "index. Words match all of it.")
FRESHNESS_NOTES = {
    "code-changed": "A decision record in these results lists a file that changed after the decision was made.",
    "code-gone": "A decision record in these results lists a file or name that no longer exists.",
}


def add_arguments(parser) -> None:
    parser.add_argument("text", nargs="+", help="what to look for, in plain words")
    parser.add_argument("--branch", help="only work done on this branch")
    parser.add_argument("--author", help="only work by this author")
    parser.add_argument("--since", help="only work since a date or a duration like 7d")
    parser.add_argument("--file", help="only work that touched this file")
    parser.add_argument("--kind", choices=["session", "commit", "document", "decision"],
                        help="only sessions, commits, documents or decision records")


def _fetch_pending(store: StorePaths, config: Config) -> bool:
    """A sync remote is set and its history was not fetched within the throttle window."""
    if config.sync.remote is None:
        return False
    try:
        age = time.time() - float((store.state / "last_fetch").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return age > config.sync.fetch_throttle_seconds


def _meaning(store: StorePaths, config: Config) -> tuple[embed.Embedder | None, str | None]:
    """The embedder for this search, after embedding what the budget allows, and the note when
    search by meaning is off although the settings ask for it, or misses rows. A missing model starts its
    download, unless this machine has no runtime to use it."""
    if not config.search.semantic:
        return None, None
    if not embed.runtime_installed():
        return None, MEANING_UNAVAILABLE
    embedder = embed.load_model(config)
    if embedder is None:
        embed.start_download(store)
        return None, MEANING_OFF
    try:
        done = embed.embed_missing(store, config, config.search.embed_budget_ms, embedder)
    except Exception as e:  # a broken model or runtime: words still answer
        log.warning("find: embedding failed: %s", e)
        return None, MEANING_OFF
    if done["state"] == "partial":
        return embedder, (f"Search by meaning does not cover {done['left']} entries yet: preparing them "
                          "takes longer than one search may. They match by words; run `ctx find` again "
                          "to go on.")
    return embedder, MEANING_BUSY if done["state"] == "busy" else None


def _decision_block(store: StorePaths, config: Config, hit, rank: int, current, stale) -> Block | None:
    """A decision hit as the whole-record view `ctx decisions` lists, with its freshness flags and
    the two ways on. None when the record is no longer current (the index is behind)."""
    c = current.get(hit.ref)
    if c is None:
        return None
    block = decisions_cli.block(c, [f"ctx show {hit.ref}", *decisions_cli.source_links(store, config, c)],
                                whole=False, flags=stale.get(hit.ref, []))
    block.extra.update(score=hit.score, rank=rank, by_meaning=hit.by_meaning)
    if hit.by_meaning:
        block.body.append("by meaning")
    return block


def _block(hit, rank: int) -> Block:
    if hit.kind == "document":
        path, _, line = hit.ref.rpartition(":")
        body = quote(hit.snippet).split("\n") + (["by meaning"] if hit.by_meaning else [])
        return Block("document", hit.ref, hit.title, None, body, [hit.ref],
                     {"path": path, "line": int(line), "snippet": hit.snippet, "score": hit.score,
                      "rank": rank, "by_meaning": hit.by_meaning})
    commit = hit.kind == "commit"
    who = f"{hit.branch or 'unknown branch'} by {hit.author or 'unknown'}"
    body = [who, *quote(hit.snippet).split("\n")]
    if hit.by_meaning:
        body.append("by meaning")
    if hit.imported:
        body.append("imported session")
    if hit.active:
        body.append("session still running: not final")
    links = [f"git show {hit.ref[:12]}"] if commit else [f"ctx show {hit.ref}"]
    if hit.session_id:
        links.append(f"ctx show {hit.session_id}")
    return Block(hit.kind, hit.ref[:12] if commit else hit.ref, hit.title, (hit.date or "")[:10] or None,
                 body, list(dict.fromkeys(links)),
                 {"session_id": hit.session_id, "turn": hit.turn, "branch": hit.branch,
                  "author": hit.author, "snippet": hit.snippet, "score": hit.score,
                  "active": hit.active, "imported": hit.imported, "sha": hit.ref if commit else None,
                  "rank": rank, "by_meaning": hit.by_meaning})


def run(args, store: StorePaths, config: Config) -> Reply:
    if not config.retrieval.enabled:
        if args.json:
            return Reply(json.dumps({"command": "ctx find", "enabled": False,
                                     "message": OFF_MESSAGE}, indent=2), results=0)
        return Reply(OFF_MESSAGE, results=0)
    since = None
    if args.since:
        try:
            since = parse_since(args.since).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError as e:
            return error(str(e), args.json)
    gap = build.refresh(store, config=config)
    docs = build.index_docs(store, config)
    gap["locked"] = gap["locked"] or docs["locked"]
    embedder, meaning_note = _meaning(store, config)
    try:
        conn = connect(store, readonly=True)
    except (IndexUnavailable, sqlite3.Error):
        return error("no search index yet; run `ctx rebuild`", args.json)
    limit = args.limit or (FULL_LIMIT if args.full else DEFAULT_LIMIT)
    query = dict(branch=args.branch, author=args.author, since=since,
                 file=repo_path(store, args.file) if args.file else None, kind=args.kind,
                 limit=max(limit + 1, COUNT_UP_TO))
    hits = None
    block_hits = []
    try:
        if embedder is not None:
            try:
                hits = search(conn, " ".join(args.text), embedder=embedder,
                              vector_weight=config.search.vector_weight,
                              min_similarity=config.search.min_similarity, **query)
            except Exception as e:  # words still answer; a database error shows there too
                log.warning("find: search by meaning failed: %s", e)
                meaning_note = MEANING_OFF
        if hits is None:
            hits = search(conn, " ".join(args.text), **query)
        if not (args.kind or args.branch or args.author or args.since or args.file):
            # picked by words alone, as the prompt brief picks them; meaning does not
            block_hits = prompt_decisions(conn, " ".join(args.text), DECISION_BLOCK)
    except sqlite3.Error as e:
        return error(f"search failed: {e}", args.json)
    finally:
        conn.close()
    shown = hits[:limit]
    flags, notes = [], []
    if _fetch_pending(store, config):
        flags.append("pending-fetch")
        notes.append("History from the sync remote may not be fetched yet; this answer may be incomplete.")
    if any(h.active for h in shown):
        flags.append("active-session")
        notes.append("A session in these results is still running; it may hold more than shown.")
    if gap["locked"]:
        flags.append("index-busy")
        notes.append("The index was being updated by another process; the newest history may be missing.")
    elif gap["lag"] > 0:
        flags.append("index-behind")
        notes.append(f"{gap['lag']} commits are not indexed yet (not in this clone); they cannot match.")
    if meaning_note:
        flags.append("meaning-off" if meaning_note in (MEANING_OFF, MEANING_UNAVAILABLE)
                     else "meaning-partial")
        notes.append(meaning_note)
    current = {}
    if block_hits or any(h.kind == "decision" for h in shown):
        current = {c.decision.id: c for c in store_decisions.current(store)}
    stale = freshness.flags(store, [current[h.ref] for h in [*block_hits, *shown] if h.ref in current])
    for flag, note in FRESHNESS_NOTES.items():
        if any(flag in f for f in stale.values()):
            flags.append(flag)
            notes.append(note)
    blocks = []
    for n, h in enumerate(block_hits, 1):  # decisions in their own block, above the list
        found = _decision_block(store, config, h, n, current, stale)
        if found:
            found.extra["block"] = True
            blocks.append(found)
    decision_ids = [b.id for b in blocks]
    for n, h in enumerate(shown, 1):
        found = _decision_block(store, config, h, n, current, stale) if h.kind == "decision" else None
        blocks.append(found or _block(h, n))
    reply = render("ctx find", blocks, full=args.full,
                   as_json=args.json, omitted=len(hits) - len(shown), hint="Rerun with --limit N or --full.",
                   note=" ".join(notes), meta={"query": " ".join(args.text), "flags": flags,
                                                           "decisions": decision_ids})
    return Reply(reply, results=len(shown) + len(decision_ids), flags=flags)
