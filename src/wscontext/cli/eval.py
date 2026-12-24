"""`ctx eval`: score search against a fixed corpus and question set.

The corpus is indexed into a temporary store; the repository's own store is never touched. A
`repo.bundle` beside the corpus is cloned into that store first, so linked commit messages are
indexed and questions whose answer is a commit can be scored. `[[prompt]]` tables, when present,
are scored against the prompt brief instead: the expected session must be among the sessions it
names, and a prompt without `expect` must get none. `[[paraphrase]]` tables are questions that
share at most one distinctive word with their answer; they are scored with meaning on and again
by words alone. `[[superseded]]` tables name a question, the record that is current and the one it
replaced: the current one must rank above the replaced one, which must be labelled superseded.
Search by meaning is on unless `--words-only`; without the model the command fails.
"""

import json
import shutil
import tempfile
import tomllib
from pathlib import Path

from wscontext.cli.output import Block, Reply, error, render
from wscontext.config import Config
from wscontext.gitutil import GitError, git
from wscontext.index import build, embed
from wscontext.index.db import connect
from wscontext.index.search import prompt_hits, search
from wscontext.store.paths import StorePaths

RANK_DEPTH = 20
TOP = 3
DEFAULT_DIR = Path("eval") / "stage2"
BUNDLE = "repo.bundle"


def add_arguments(parser) -> None:
    parser.add_argument("--corpus", help="directory holding raw/ and records/, with an optional "
                                         f"{BUNDLE} beside it for commit messages "
                                         f"(default: {(DEFAULT_DIR / 'corpus').as_posix()})")
    parser.add_argument("--questions", help="TOML file of [[question]] tables with `text` and "
                                            f"`expect` (default: {(DEFAULT_DIR / 'questions.toml').as_posix()})")
    parser.add_argument("--min", type=int, dest="minimum", help="exit 1 when fewer questions land in the top 3")
    parser.add_argument("--min-paraphrase", type=int, help="exit 1 when fewer paraphrase questions land "
                                                           "in the top 3 with meaning on")
    parser.add_argument("--min-paraphrase-gain", type=int,
                        help="exit 1 when meaning adds fewer paraphrase questions to the top 3 than "
                             "words alone find")
    parser.add_argument("--words-only", action="store_true",
                        help="score by words alone: no embedding model is loaded")


def _temp_store(root: Path) -> StorePaths:
    local = root / "wscontext"
    return StorePaths(root=root, committed=root / ".wscontext", local=local, raw=local / "raw",
                      records=local / "records", index=local / "index", state=local / "state",
                      logs=local / "logs")


def index_corpus(temp: StorePaths, corpus: Path, bundle: Path, decisions: bool = True) -> dict:
    """Clone the bundle (when there is one) into the temporary store, copy the corpus in and
    index it, leaving the decision records out when `decisions` is false. Raises GitError when the bundle cannot be cloned."""
    if bundle.is_file():
        git("clone", "--quiet", "--no-checkout", str(bundle.resolve()), ".", cwd=temp.root)
    for name in ("raw", "records"):
        if (corpus / name).is_dir():
            shutil.copytree(corpus / name, temp.local / name, ignore=None if decisions else
                            shutil.ignore_patterns("decisions", "decision-events"))
    return build.refresh(temp)


def _meaning_error(config: Config) -> str | None:
    """Why search by meaning cannot score this run, or None when the model is ready."""
    if not (config.retrieval.enabled and config.search.semantic):
        return ("search by meaning is switched off in .wscontext/config.toml "
                "([retrieval] enabled or [search] semantic); run with --words-only to score words alone")
    if not embed.runtime_installed():
        return ("search by meaning is not available on this machine (no embedding runtime for this "
                "system); run with --words-only to score words alone")
    return None


def _rank(hits, expect: str) -> int | None:
    return next((n for n, h in enumerate(hits, 1)
                 if h.ref == expect or (h.kind == "commit" and h.ref.startswith(expect))), None)


def _stored_share(records: Path) -> tuple[int, int]:
    """(stored, source) bytes summed over the session records that carry the accounting."""
    stored = source = 0
    for path in records.glob("sessions/*.json"):
        try:
            sizes = json.loads(path.read_text(encoding="utf-8")).get("transcript_bytes")
        except (OSError, ValueError):
            continue
        if isinstance(sizes, dict) and sizes.get("source"):
            stored += int(sizes.get("stored", 0))
            source += int(sizes["source"])
    return stored, source


def run(args, store: StorePaths, config: Config) -> Reply:
    corpus = Path(args.corpus) if args.corpus else store.root / DEFAULT_DIR / "corpus"
    questions_file = Path(args.questions) if args.questions else store.root / DEFAULT_DIR / "questions.toml"
    if not (corpus / "records").is_dir():
        return error(f"no corpus at {corpus} (expected raw/ and records/ inside)", args.json)
    try:
        tables = tomllib.loads(questions_file.read_text(encoding="utf-8"))
        pairs = [(str(q["text"]), str(q["expect"])) for q in tables.get("question", [])]
        paraphrases = [(str(q["text"]), str(q["expect"])) for q in tables.get("paraphrase", [])]
        prompts = [(str(p["text"]), str(p["expect"]) if "expect" in p else None)
                   for p in tables.get("prompt", [])]
        superseded = [(str(q["text"]), str(q["current"]), str(q["replaced"]))
                      for q in tables.get("superseded", [])]
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError) as e:
        return error(f"cannot read questions from {questions_file}: {e}", args.json)
    if not pairs:
        return error(f"{questions_file} holds no questions", args.json)
    if args.words_only and args.min_paraphrase_gain is not None:
        return error("--min-paraphrase-gain compares meaning with words, so it cannot be used "
                     "with --words-only", args.json)
    if (args.min_paraphrase is not None or args.min_paraphrase_gain is not None) and not paraphrases:
        return error(f"{questions_file} holds no [[paraphrase]] questions to score", args.json)
    embedder = None
    if not args.words_only:
        why = _meaning_error(config)
        if why is None:
            embedder = embed.load_model(config)
            if embedder is None:
                why = ("the embedding model is not on this machine yet; `ctx find` starts its "
                       "download, or run with --words-only to score words alone")
        if why:
            return error(f"cannot score with meaning: {why}", args.json)

    bundle = corpus.parent / BUNDLE
    weight = config.search.vector_weight
    floor = config.search.min_similarity

    def ranked(conn, items, by_meaning: bool) -> list[int | None]:
        return [_rank(search(conn, text, limit=RANK_DEPTH, **(
            {"embedder": embedder, "vector_weight": weight, "min_similarity": floor} if by_meaning else {})), expect)
                for text, expect in items]

    with tempfile.TemporaryDirectory(prefix="wscontext-eval-") as tmp:
        temp = _temp_store(Path(tmp))
        try:
            counts = index_corpus(temp, corpus, bundle)
        except GitError as e:
            return error(f"cannot clone {bundle}: {e}", args.json)
        if embedder is not None:
            done = embed.embed_missing(temp, config, None, embedder)
            if done["state"] != "done":
                return error(f"cannot embed the corpus: {done['state']}", args.json)
        conn = connect(temp, readonly=True)
        try:
            ranks = ranked(conn, pairs, embedder is not None)
            para_ranks = ranked(conn, paraphrases, embedder is not None)
            para_words = ranked(conn, paraphrases, False) if embedder is not None else para_ranks
            checks = []
            for text, current, replaced in superseded:
                hits = search(conn, text, kind="decision", limit=50, embedder=embedder,
                              vector_weight=weight, min_similarity=floor) if embedder is not None else \
                    search(conn, text, kind="decision", limit=50)
                at = {h.ref: n for n, h in enumerate(hits, 1)}
                old = next((h for h in hits if h.ref == replaced), None)
                checks.append({"current": at.get(current), "replaced": at.get(replaced),
                               "labelled": old is not None and old.status == "superseded",
                               "ok": current in at and old is not None and old.status == "superseded"
                               and at[current] < at[replaced]})
        finally:
            conn.close()
        briefs = [[h.ref for h in prompt_hits(temp, text)] for text, _ in prompts]
        stored, source = _stored_share(temp.records)

    def top3(values) -> int:
        return sum(1 for r in values if r is not None and r <= TOP)

    top, para, para_base = top3(ranks), top3(para_ranks), top3(para_words)
    gain = para - para_base
    share = round(100 * stored / source, 1) if source else None
    body = ["search: words only" if embedder is None
            else f"search: by meaning and words ({config.search.model})",
            f"stored-to-source share: {share}%" if share is not None
            else "stored-to-source share: not recorded in this corpus"]
    if bundle.is_file():
        body.append(f"commits indexed from {BUNDLE}: {counts['commits_indexed']}")
    if paraphrases:
        body.append(f"paraphrase set: {para} of {len(paraphrases)} in the top {TOP}"
                    + (f"; words only {para_base}; gain {gain}" if embedder is not None else ""))
    if superseded:
        body.append(f"superseded checks: {sum(c['ok'] for c in checks)} of {len(checks)} pass")
    related = [(expect, named) for (_, expect), named in zip(prompts, briefs) if expect]
    found = sum(1 for expect, named in related if expect in named)
    unrelated = [named for (_, expect), named in zip(prompts, briefs) if not expect]
    quiet = sum(1 for named in unrelated if not named)
    if prompts:
        body.append(f"prompt brief: {found} of {len(related)} prompts name the expected session; "
                    f"{quiet} of {len(unrelated)} unrelated prompts name none")
    summary = Block("eval", "summary", f"{top} of {len(pairs)} expected answers in the top {TOP}",
                    body=body,
                    extra={"top3": top, "questions": len(pairs), "min": args.minimum,
                           "meaning": embedder is not None,
                           "paraphrase_top3": para, "paraphrases": len(paraphrases),
                           "paraphrase_words_top3": para_base if embedder is not None else None,
                           "paraphrase_gain": gain if embedder is not None else None,
                           "min_paraphrase": args.min_paraphrase,
                           "min_paraphrase_gain": args.min_paraphrase_gain,
                           "superseded_passed": sum(c["ok"] for c in checks),
                           "superseded": len(checks),
                           "stored_bytes": stored, "source_bytes": source, "share_percent": share,
                           "commits_indexed": counts["commits_indexed"],
                           "prompts_found": found, "prompts_related": len(related),
                           "prompts_quiet": quiet, "prompts_unrelated": len(unrelated),
                           "bundle": str(bundle) if bundle.is_file() else None})
    blocks = [summary]
    for n, ((text, expect), rank) in enumerate(zip(pairs, ranks), 1):
        blocks.append(Block("question", f"q{n}", text,
                            body=[f"expected: {expect}",
                                  f"rank: {rank}" if rank else f"rank: not in the top {RANK_DEPTH}"],
                            extra={"expected": expect, "rank": rank}))
    for n, ((text, expect), rank, words) in enumerate(zip(paraphrases, para_ranks, para_words), 1):
        body = [f"expected: {expect}",
                f"rank: {rank}" if rank else f"rank: not in the top {RANK_DEPTH}"]
        if embedder is not None:
            body.append(f"words only: {words}" if words else f"words only: not in the top {RANK_DEPTH}")
        blocks.append(Block("paraphrase", f"x{n}", text, body=body,
                            extra={"expected": expect, "rank": rank,
                                   "words_rank": words if embedder is not None else None}))
    for n, ((text, current, replaced), check) in enumerate(zip(superseded, checks), 1):
        blocks.append(Block("superseded", f"s{n}", text,
                            body=[f"current: {current} at {check['current'] or 'no rank'}",
                                  f"replaced: {replaced} at {check['replaced'] or 'no rank'}"
                                  + ("" if check["labelled"] else ", not labelled superseded"),
                                  "pass" if check["ok"] else "fail"],
                            extra={"current": current, "replaced": replaced, **check}))
    for n, ((text, expect), named) in enumerate(zip(prompts, briefs), 1):
        rank = named.index(expect) + 1 if expect in named else None
        body = [f"expected: {expect or 'none'}",
                f"named: {', '.join(r[:8] for r in named) or 'none'}"]
        if expect:
            body.append(f"rank: {rank}" if rank else "rank: not in the brief")
        blocks.append(Block("prompt", f"p{n}", text, body=body,
                            extra={"expected": expect, "rank": rank, "named": named}))
    failed = []
    if args.minimum is not None and top < args.minimum:
        failed.append(f"{top} of {len(pairs)} questions in the top {TOP}, need {args.minimum}")
    if args.min_paraphrase is not None and para < args.min_paraphrase:
        failed.append(f"{para} of {len(paraphrases)} paraphrase questions in the top {TOP}, "
                      f"need {args.min_paraphrase}")
    if args.min_paraphrase_gain is not None and gain < args.min_paraphrase_gain:
        failed.append(f"meaning adds {gain} paraphrase questions over words alone, "
                      f"need {args.min_paraphrase_gain}")
    if not all(c["ok"] for c in checks):
        failed.append(f"{sum(not c['ok'] for c in checks)} superseded checks fail")
    note = "Below the minimum: " + "; ".join(failed) + "." if failed else ""
    text = render("ctx eval", blocks, full=True, as_json=args.json, note=note,
                  meta={"corpus": str(corpus), "questions_file": str(questions_file)})
    return Reply(text, 1 if failed else 0, results=len(pairs), report=True)
