"""The paraphrase set of eval/stage2 keeps its promise: each question shares at most one
distinctive word with the session it expects. Words are matched as word search sees them (porter
stems); a word is distinctive when fewer than half of the index rows hold it."""

import re
import tempfile
import tomllib
from pathlib import Path

from wscontext.cli.eval import BUNDLE, _temp_store, index_corpus
from wscontext.index.db import connect
from wscontext.index.search import _STOPWORDS

STAGE2 = Path(__file__).resolve().parents[2] / "eval" / "stage2"
MAX_DISTINCTIVE = 1


def distinctive_overlap(conn, text: str, session: str) -> list[str]:
    rows = conn.execute("SELECT count(*) FROM docs_fts").fetchone()[0]
    shared = []
    for word in dict.fromkeys(w.lower() for w in re.findall(r"\w+", text)):
        if word in _STOPWORDS:
            continue
        match = f'"{word}"'
        total = conn.execute("SELECT count(*) FROM docs_fts WHERE docs_fts MATCH ?", [match]).fetchone()[0]
        ours = conn.execute("SELECT count(*) FROM docs_fts WHERE docs_fts MATCH ? AND ref=?",
                            [match, session]).fetchone()[0]
        if ours and 2 * total < rows:
            shared.append(word)
    return shared


def test_each_paraphrase_shares_at_most_one_distinctive_word_with_its_session():
    tables = tomllib.loads((STAGE2 / "questions.toml").read_text(encoding="utf-8"))
    paraphrases = tables["paraphrase"]
    assert len(paraphrases) == 15
    with tempfile.TemporaryDirectory() as tmp:
        temp = _temp_store(Path(tmp))
        index_corpus(temp, STAGE2 / "corpus", STAGE2 / BUNDLE, decisions=False)
        conn = connect(temp, readonly=True)
        try:
            over = {q["text"]: distinctive_overlap(conn, q["text"], q["expect"]) for q in paraphrases}
        finally:
            conn.close()
    assert {t: w for t, w in over.items() if len(w) > MAX_DISTINCTIVE} == {}
    assert len({q["expect"] for q in paraphrases}) == 15
