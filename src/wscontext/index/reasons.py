"""The reason behind a commit: the user's own words from its sessions that best match the commit.

A word counts more the fewer earlier commits have it. A quote's score is the weight of the words it
shares with the commit's message and paths, divided by the square root of the weight of all its
words: a long quote needs more in common. No quote under the bar is used.
"""

import math
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from wscontext.adapters.base import UserWords

RULE_VERSION = 1  # raise it with every change of the rule or its values: old rows are made again

MAX_QUOTES = 2
MAX_WORDS = 60  # in all quotes together
QUOTE_WORDS = 45  # in one quote, its question included
LEAST_WORDS = 15  # room a second quote needs
LEAST_TYPED = 6  # words in a sentence the user typed
LEAST_QUESTION = 12  # words of a question kept beside a long answer

MIN_SHARED = 2.0  # weight of the words a quote shares with its commit
MIN_SCORE = 1.0
SECOND_SHARE = 0.6  # of the first quote's score, for the second one
SUBJECT_WEIGHT = 2.0  # of a word in the commit's first line
SHORT_QUOTE = 4.0  # weight under which a quote gets no more credit for being short
PRIOR_COMMITS = 50  # commits without the word that every count starts with
EARLIER_COMMITS = 100  # how many earlier commits say how common a word is


@dataclass(frozen=True)
class Commit:
    sha: str
    date: str  # author date, ISO
    message: str
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Quote:
    """The user's words, or their answer with Claude's question. A cut shows as "…"."""
    session_id: str
    date: str  # when it was said, ISO
    text: str
    question: str | None = None


_TRAILER = re.compile(r"^(?:AI-Session|Co-Authored-By|Signed-off-by):.*$", re.MULTILINE | re.IGNORECASE)
# names of stages, steps and decisions, and version numbers
_NAMES = re.compile(r"\b(?:WP|ADR|stage|step|phase|gate|part|item|task|option)s?[ -]?\d+"
                    r"(?:\s*(?:[-–,+&/]|and|to)\s*(?:WP|ADR-)?\d+)*\b|\bv?\d+(?:\.\d+)+\b", re.IGNORECASE)
_LETTERS = re.compile(r"[^\W\d_]+")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_ENDING = re.compile(r"(?<=\w{3})(?:ing|ed|es|e|s)$")
_SPOKEN = re.compile(r"[^\W_][\w'’]*")
_SENTENCE = re.compile(r"(?<=[.!?…])\s+|\s*\n\s*")

# words that say nothing about what a commit is about
_COMMON = frozenset("""
a about after again all also an and any are aren as at be because been before being both but by can
cannot could did didn do does doesn don each else even every few first five for four from get gets
give given gives go had has have having her here him his how if in into is isn it its just last let
like made make makes many may me might more most much must my need needs new no nor not now of off
on once one only or other our out over own per please put same see set should show shown shows so
some still such take takes than that the their them then there these they thing things this those
three through to together too two under until up us use used uses using very via want wants was
wasn way we well were what when where whether which while who whom whose why will with without won
would yes yet you your
add added adding adds change changed changes changing code commit commits committed file files fix
fixed fixes keep keeps kept remove removed removes run running runs update updated updates work
working works
answer approve approved done draft drafted fine good item items line lines message next ok okay old
option options part phase question questions recommended right stage stages start started starts
step steps wp
""".split())
# words of a reply that only says to go on, or that approves a step
_GO_ON = frozenset("""
a accept accepted ahead all already also am an and apply applied approve approved archive are as at
back be both built bump but by change changes commit commits committed continue described do doc docs does
done drafted everything file files fine first for from gate go goes going good great has have here i in
is it just later let lets let's like look looks make mark me message my next no not now of ok okay
on parallel passed perfect plan please proceed proposed push pushed ready record release rerun resume review reviewed
reviewing run shown so stage start started step still sure tag thank thanks that the them then these they this
those to together too us was we well what's with work write written yes yet you
""".split())
_STEP_VERBS = frozenset("""
accept apply approve commit continue go install merge proceed publish push rerun resume run start
""".split())
# a question that asks for a go-ahead: "Start it?", "May I delete the old copy?"
_ASKS_TO_GO_ON = re.compile(
    r"^(?:(?:so|now|ok|then),?\s+)?(?:(?:can|may|shall|should)\s+i\b"
    r"|(?:(?:shall|should|can)\s+we\s+|(?:do you want|want|ready|ok|okay)\s+(?:me\s+|us\s+)?to\s+)?"
    r"(?:now\s+|also\s+|then\s+)?(?:accept|apply|approve|commit|continue|go ahead|install|merge"
    r"|proceed|publish|push|rerun|resume|run|start)\b)"
    r"|\bcommit\s+(?:all|both|it|now|the|them|these|this|with|\d+)\b", re.IGNORECASE)
_SYMBOLS = re.compile(r"[\[\]{}$|=<>:\\]|^[\W\d_]+$")


def _terms(text: str) -> set[str]:
    """The words that say what a text is about, without their endings."""
    found = set()
    for word in _LETTERS.findall(_CAMEL.sub(" ", _NAMES.sub(" ", text)).lower()):
        if len(word) > 2 and word not in _COMMON:
            word = _ENDING.sub("", word)
            found.add(word[:-1] + "i" if len(word) > 3 and word.endswith("y") else word)
    return found


def _content(text: str) -> tuple[list[str], int]:
    """The spoken words of a text, and how many of them say more than "go on"."""
    words = _SPOKEN.findall(_NAMES.sub(" ", text).lower())
    return words, sum(w not in _GO_ON for w in words)


def _goes_on(text: str) -> bool:
    words, content = _content(text)
    return not content or content < 3 and words[0] in _STEP_VERBS


def _approves(words: UserWords) -> bool:
    """A picked answer that only approves a step."""
    if _goes_on(words.text):
        return True
    return _content(words.text)[1] < 3 and any(
        s.endswith("?") and _ASKS_TO_GO_ON.search(s) for s in _SENTENCE.split(words.question))


def _says_something(sentence: str) -> bool:
    """A typed sentence that is no go-ahead, no fragment and no pasted output of a program."""
    words = sentence.split()
    symbols = sum(bool(_SYMBOLS.search(w)) for w in words)
    return len(words) >= LEAST_TYPED and symbols * 3 < len(words) and not _goes_on(sentence)


def _passages(text: str, limit: int) -> list[str]:
    """The parts of a text of at most `limit` words, one from each sentence that says something."""
    words: list[str] = []
    starts, stop = [], 0
    for sentence in _SENTENCE.split(text):
        if _says_something(sentence):
            starts.append(len(words))
            stop = len(words) + len(sentence.split())
        words += sentence.split()
    return [("… " if start else "") + " ".join(words[start:min(start + limit, stop)])
            + (" …" if min(start + limit, stop) < len(words) else "") for start in starts]


def _question_end(question: str, limit: int) -> str:
    """The last words of a question: what is asked stands at its end."""
    words = question.split()
    return " ".join(words) if len(words) <= limit else "… " + " ".join(words[-limit:])


class _Match:
    """Scores texts against one commit."""

    def __init__(self, commit: Commit, earlier: Iterable[frozenset[str]]):
        self.terms = commit_terms(commit)
        self.subject = _terms(commit.message.partition("\n")[0])
        self.seen: Counter[str] = Counter()
        self.commits = PRIOR_COMMITS
        for terms in earlier:
            self.seen.update(terms)
            self.commits += 1

    def _weight(self, term: str) -> float:
        """1 for a word no earlier commit has, near 0 for one that most of them have."""
        return math.log(self.commits / (1 + self.seen[term])) / math.log(self.commits)

    def score(self, text: str) -> float:
        """0 when too little is shared."""
        terms = _terms(text)
        shared = sum(self._weight(t) * (SUBJECT_WEIGHT if t in self.subject else 1)
                     for t in terms & self.terms)
        if shared < MIN_SHARED:
            return 0.0
        return shared / math.sqrt(max(sum(map(self._weight, terms)), SHORT_QUOTE))


def commit_terms(commit: Commit) -> frozenset[str]:
    """The words of a commit's message, without its trailers, and of its paths."""
    return frozenset(_terms(_TRAILER.sub("", commit.message)) | _terms(" ".join(commit.paths)))


def _best_quote(session_id: str, words: UserWords, match: _Match, limit: int
                ) -> tuple[float, Quote] | None:
    """The part of the user's words that matches best, and its score."""
    if words.question is not None and not words.typed:
        if _approves(words):
            return None
        answer = " ".join(words.text.split()[:limit]) + (" …" if len(words.text.split()) > limit else "")
        question = _question_end(words.question, max(limit - len(answer.split()), LEAST_QUESTION))
        return match.score(f"{question} {answer}"), Quote(session_id, words.timestamp, answer, question)
    room = limit if words.question is None else limit - LEAST_QUESTION
    found = [(match.score(p), p) for p in _passages(words.text, room)]
    if not found:
        return None
    score, passage = max(found, key=lambda f: f[0])  # the first of equals
    quote = Quote(session_id, words.timestamp, passage)
    if words.question is not None:
        quote = replace(quote, question=_question_end(words.question, limit - len(passage.split())))
    return score, quote


def choose(words: Sequence[tuple[str, UserWords]], commit: Commit,
           earlier: Iterable[frozenset[str]] = ()) -> list[Quote]:
    """At most `MAX_QUOTES` quotes that match `commit`, the best one first; [] when none does.

    words: what the user said while the commit was prepared, each with its session.
    earlier: the `commit_terms` of commits made before."""
    match = _Match(commit, earlier)
    quotes: list[Quote] = []
    bar, room = MIN_SCORE, MAX_WORDS
    left = list({(w.question, w.text): (sid, w) for sid, w in words}.values())
    while left and len(quotes) < MAX_QUOTES and (room == MAX_WORDS or room >= LEAST_WORDS):
        found = [(q[0], n, q[1]) for n, (sid, w) in enumerate(left)
                 if (q := _best_quote(sid, w, match, min(room, QUOTE_WORDS)))]
        if not found:
            break
        score, at, quote = max(found, key=lambda f: (f[0], f[1]))  # the later of equals
        if score < bar:
            break
        quotes.append(quote)
        del left[at]
        room -= len(quote.text.split()) + len((quote.question or "").split())
        bar = max(MIN_SCORE, SECOND_SHARE * score)
    return quotes


def reasons_for(conn: sqlite3.Connection, shas: Iterable[str]) -> dict[str, list[Quote]]:
    """The stored reason of each commit, best quote first. [] when the user said nothing that
    matches it; a commit the index has not looked at yet is left out, so all of them are in an index
    from before 0.10.0 that no refresh has updated."""
    found: dict[str, list[Quote]] = {}
    try:
        for sha in shas:
            if conn.execute("SELECT 1 FROM reason_basis WHERE sha=?", (sha,)).fetchone():
                found[sha] = [Quote(*row) for row in conn.execute(
                    "SELECT session_id, date, text, question FROM reasons WHERE sha=? "
                    "ORDER BY rank", (sha,))]
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
    return found
