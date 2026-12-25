"""The first-prompt brief: past sessions related to what a session starts with. Stdlib only (hook path)."""

from wscontext.adapters.claude_code import prompt_without_wrappers
from wscontext.cli.output import FOOTER, HEADER, Block, estimate_tokens, fit, quote
from wscontext.config import Config
from wscontext.index.search import prompt_hits
from wscontext.store.paths import StorePaths

PROMPT_COMMAND = "prompt brief"
PROMPT_BUDGET_TOKENS = 300
PROMPT_HIT_OVERHEAD = 30  # tokens per hit outside its title and snippet: id line, `more:` line
TITLE_CHARS = 120


def build_prompt(store: StorePaths, config: Config, session_id: str,
                 prompt: str) -> tuple[str, list[str]] | None:
    """The prompt brief for a session's first prompt: its text and the session IDs it names, or
    None: retrieval or the prompt brief is off, no past session clears the relevance floor, or
    the index is missing or busy. The prompt is only searched with; nothing of it is kept."""
    if not (config.retrieval.enabled and config.retrieval.prompt_brief):
        return None
    frame = estimate_tokens(HEADER.format(command=PROMPT_COMMAND) + FOOTER) + 4
    hits = [h for h in prompt_hits(
        store, prompt_without_wrappers(prompt), session_id,
        budget=PROMPT_BUDGET_TOKENS - frame - 3 * PROMPT_HIT_OVERHEAD) if h.kind == "session"]
    blocks = []
    for h in hits:
        title = " ".join((h.title or "(untitled)").split())
        if len(title) > TITLE_CHARS:
            title = title[:TITLE_CHARS - 3] + "..."
        blocks.append(Block("session", h.ref[:8], title, (h.date or "")[:10] or None,
                            quote(" ".join(h.snippet.split())).split("\n"), [f"ctx show {h.ref[:8]}"],
                            {"session_id": h.ref}))
    kept, _ = fit(blocks, PROMPT_BUDGET_TOKENS - frame)
    if not kept:
        return None
    lines = [HEADER.format(command=PROMPT_COMMAND), *("\n" + b.text() for b in kept),
             "", FOOTER]
    return "\n".join(lines), [b.extra["session_id"] for b in kept]
