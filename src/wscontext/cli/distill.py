"""`ctx distill`: preview what is not distilled yet, then start the worker for a choice.

The preview writes nothing and spends nothing. Every form that starts a run needs `--offer TOKEN`
from a preview, as in `ctx import`, so the numbers cannot shift between looking and choosing.
`--again ID` distills one source again and needs no token.
"""

import hashlib
import json
from statistics import median

from wscontext.cli.import_ import numbers
from wscontext.cli.output import Block, Reply, error, render
from wscontext.config import Config
from wscontext.distill import sources, spend, start
from wscontext.store.paths import StorePaths

STALE = "the list changed; run `ctx distill` again"
TURN_ON = "set `[distill] enabled = true` in .wscontext/config.toml"


def add_arguments(parser) -> None:
    parser.add_argument("--offer", metavar="TOKEN", help="the token a preview printed")
    chosen = parser.add_mutually_exclusive_group()
    chosen.add_argument("--all", action="store_true", help="distill everything listed")
    chosen.add_argument("--sessions", action="store_true", help="distill every listed session")
    chosen.add_argument("--documents", action="store_true", help="distill every listed section")
    chosen.add_argument("--take", metavar="N,N-N", help="distill these item numbers")
    chosen.add_argument("--again", metavar="ID", help="distill this session or section again")


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


def status_line(store: StorePaths, config: Config) -> str:
    """The closing line of `ctx init` and `ctx import`: whether distillation is on, and what waits."""
    found = sources.pending(store, config)
    auto = [s for s in found if s.automatic]
    if config.distill.enabled:
        return f"Distillation is on: {len(auto)} waiting."
    sessions = [s for s in found if s.kind == "session"]
    near = [s for s in sessions if s.automatic]
    return (f"Distillation is off: {_count(len(sessions), 'session')} ({len(near)} in the last "
            f"{config.distill.backlog_sessions}) and "
            f"{_count(len(found) - len(sessions), 'document section')} not distilled. "
            f"`ctx distill` shows them; {TURN_ON} to turn it on.")


def _rate(store: StorePaths) -> float | None:
    """The median USD per input character over the logged runs that cost something."""
    rates = [e["cost_usd"] / e["input_chars"] for e in spend.entries(store)
             if e.get("ok") and isinstance(e.get("cost_usd"), (int, float))
             and not isinstance(e.get("cost_usd"), bool) and e["cost_usd"] > 0
             and isinstance(e.get("input_chars"), int) and e["input_chars"] > 0]
    return median(rates) if rates else None


def _token(found: list[sources.Source]) -> str:
    return hashlib.sha256("\n".join(s.id for s in found).encode()).hexdigest()[:8]


def _listing(store: StorePaths, config: Config) -> list[sources.Source]:
    """The numbered list: the automatic set first, then older sessions, newest first in each."""
    found = sources.pending(store, config)
    return [s for s in found if s.automatic] + [s for s in found if not s.automatic]


def _preview(store: StorePaths, config: Config, found: list[sources.Source], as_json: bool) -> Reply:
    rate = _rate(store)
    blocks = []
    for n, s in enumerate(found, 1):
        group = "automatic set" if s.automatic else "older session"
        usd = None if rate is None else round(rate * s.chars, 4)
        body = [group, f"{s.chars} characters" + ("" if usd is None else f", about ${usd:.2f}")]
        blocks.append(Block(s.kind, str(n), s.title or s.id, (s.date or "")[:10] or None,
                            [f"id {s.id}", *body],
                            extra={"number": n, "source_id": s.id, "chars": s.chars,
                                   "automatic": s.automatic, "estimate_usd": usd,
                                   "path": s.path or None}))
    total = None if rate is None else round(rate * sum(s.chars for s in found), 2)
    lines = [f"Distillation is {'on' if config.distill.enabled else 'off'}"
             + ("." if config.distill.enabled else f"; {TURN_ON} to turn it on."),
             f"Waiting: {len(found)}; {sum(s.chars for s in found)} characters"
             + (", no estimate yet (no past runs)." if total is None
                else f", an estimate of ${total:.2f} from the median cost of past runs.")]
    if found:
        t = _token(found)
        lines += ["To distill:", f"  ctx distill --offer {t} --all",
                  f"  ctx distill --offer {t} --sessions   (or --documents)",
                  f"  ctx distill --offer {t} --take 1,3,5-7",
                  "Again: `ctx distill --again ID`"]
    meta = {"enabled": config.distill.enabled, "token": _token(found) if found else None,
            "total_chars": sum(s.chars for s in found), "estimate_usd": total}
    return Reply(render("ctx distill", blocks, full=True, as_json=as_json,
                        note="\n".join(lines), meta=meta), results=len(found))


def run(args, store: StorePaths, config: Config) -> Reply:
    if not (store.root / ".wscontext" / "config.toml").is_file():
        return error("wscontext is not set up here; run `ctx init` first", args.json)
    starts = args.all or args.sessions or args.documents or args.take
    if args.offer and not starts:
        return error("--offer needs --all, --sessions, --documents or --take", args.json)
    if starts and not args.offer:
        return error("choosing items needs --offer TOKEN from a preview", args.json)
    if args.again:
        try:
            source = sources.find(store, config, args.again)
        except LookupError as e:
            return error(str(e), args.json)
        ids = [source.id]
    else:
        found = _listing(store, config)
        if not starts:
            return _preview(store, config, found, args.json)
        if args.offer != _token(found):
            return error(STALE, args.json)
        try:
            if args.take:
                ids = [found[n - 1].id for n in numbers(args.take, len(found), "--take")]
            else:
                ids = [s.id for s in found if args.all or (s.kind == "session") == bool(args.sessions)]
        except ValueError as e:
            return error(str(e), args.json)
    if not ids:
        return Reply(json.dumps({"command": "ctx distill", "started": []}, indent=2)
                     if args.json else "Nothing to distill in that choice.", report=True)
    start(store, config, ids)
    text = (f"Started distilling {_count(len(ids), 'source')} in the background; it spends "
            "Claude Code usage. `ctx decisions` lists the records as they appear.")
    if args.json:
        return Reply(json.dumps({"command": "ctx distill", "started": ids}, indent=2), report=True)
    return Reply(text, report=True)
