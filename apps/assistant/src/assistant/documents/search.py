"""Finding the pages of a document that speak about something: the words of a
query, matched inside the words of a page, ranked by how often and how rarely
they occur.

Inside words, because German joins them: "Einzelhandel" has to find
"Einzelhandelsbetriebe" and "Verkaufsfläche" "Verkaufsflächenobergrenze". No
embeddings: a document is searched while a conversation reads it, a 300-page
planning report in milliseconds, and the model asks again in other words when
a search finds nothing.
"""

import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

#: Words shorter than this, and these, say nothing about a page.
MIN_TERM_CHARS = 3
STOPWORDS = frozenset(
    "und oder der die das den dem des ein eine einer eines einem einen ist sind "
    "mit von für auf aus bei nach über unter nicht auch als wie zum zur im in an "
    "the and for with from that this are was were".split()
)
#: Characters of text shown around the first hit on a page.
SNIPPET_CHARS = 320


@dataclass(frozen=True)
class Hit:
    page: int
    score: float
    snippet: str


def _fold(text: str) -> str:
    """Lower case, umlauts and ß kept: they are letters in German, and folding
    them would let "Bauten" find "Bäuten"."""
    return unicodedata.normalize("NFC", text).lower()


def terms(query: str) -> list[str]:
    words = re.findall(r"[\wäöüß]+", _fold(query))
    seen: list[str] = []
    for word in words:
        if len(word) >= MIN_TERM_CHARS and word not in STOPWORDS and word not in seen:
            seen.append(word)
    return seen


def _snippet(text: str, at: int) -> str:
    start = max(0, at - SNIPPET_CHARS // 3)
    end = min(len(text), start + SNIPPET_CHARS)
    piece = " ".join(text[start:end].split())
    return ("…" if start else "") + piece + ("…" if end < len(text) else "")


def search(pages: Sequence[tuple[int, str]], query: str, limit: int = 5) -> list[Hit]:
    """The pages that hold the query's words, best first.

    A page's score sums, over the query's words, how often the word occurs on
    it (dampened, so one page repeating a word does not drown the others) times
    how rare the word is across the document; a page holding more of the words
    ranks above one that repeats a single word.
    """
    wanted = terms(query)
    if not wanted or not pages:
        return []
    folded = [(number, text, _fold(text)) for number, text in pages]
    counts = {term: [low.count(term) for _, _, low in folded] for term in wanted}
    total = len(folded)
    hits = []
    for index, (number, text, low) in enumerate(folded):
        score = 0.0
        matched = 0
        for term in wanted:
            n = counts[term][index]
            if n:
                matched += 1
                pages_with = sum(1 for c in counts[term] if c)
                score += (1 + math.log(n)) * math.log(1 + total / pages_with)
        if not matched:
            continue
        score *= matched / len(wanted)
        first = min(low.find(term) for term in wanted if counts[term][index])
        hits.append(
            Hit(page=number, score=round(score, 3), snippet=_snippet(text, first))
        )
    hits.sort(key=lambda h: (-h.score, h.page))
    return hits[:limit]
