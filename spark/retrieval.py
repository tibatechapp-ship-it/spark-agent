"""Relevance ranking over indexed project file text.

Projects in PLE average ~61 files; the planner cannot read everything, so
the pipeline indexes the text previews it has already fetched and ranks
which files to open next. Scoring is Okapi BM25 adapted from the SPARK
retrieval engine: length-normalized term frequency, Robertson IDF with a
small floor so terms common to more than half the corpus still match, and
a deterministic path-ascending tie-break. Multiple queries (task text,
deliverable names) fuse with reciprocal-rank fusion — each query
contributes ``1 / (60 + rank)`` to every document it ranks, so a document
relevant to several queries outranks one that tops a single query. Pure
Python, no dependencies: this runs inside the serve container, which has
no network and only the pinned requirements.
"""

import math
import re
from collections import Counter

_AR_DIACRITICS = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_AR_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه"})
_TOKEN = re.compile(r"[a-z0-9\u0621-\u064A][a-z0-9\u0621-\u064A._]*")

# Okapi BM25 parameters (the SPARK engine's arithmetic with k1 tuned to the
# classic 1.5; b = 0.75 length-normalizes as there).
BM25_K1 = 1.5
BM25_B = 0.75
# IDF floor: a term present in over half the corpus would otherwise score
# negative and stop matching; floored it still matches, just barely.
IDF_FLOOR = 1e-6
# Reciprocal-rank fusion constant (the SPARK engine's default): rank 1 in
# one query contributes 1 / (RRF_K + 1); deeper ranks ever less.
RRF_K = 60


def _normalize_text(text):
    cleaned = _AR_DIACRITICS.sub("", (text or "").lower())
    return cleaned.translate(_AR_FOLD)


def _tokens(text):
    out = []
    for raw in _TOKEN.findall(_normalize_text(text)):
        tok = raw.rstrip("._")  # "gearbox." ends a sentence
        if len(tok) > 1:
            out.append(tok)
        if "." in tok or "_" in tok:
            out += [p for p in re.split(r"[._]+", tok) if len(p) > 1 and p != tok]
    return out


_STOP = frozenset(
    "the and for with from that this these those are was were will shall must "
    "should can your you all any each into onto per use using based following "
    "provided file files task please have has not but its their them then "
    "than which what when where how also only such".split())


def name_words(path):
    """Searchable words of a file path, without its extension."""
    return re.sub(r"[_\-/.]+", " ", re.sub(r"\.[A-Za-z0-9]{1,5}$", "", path))


def split_sheet_sections(text):
    """Splits extracted spreadsheet text into ``(sheet_name, body)`` pairs.

    Recognizes ``## sheet: <name>`` headers emitted by :mod:`spark.discovery`.
    Returns an empty list when no sheet headers are present.
    """
    sections = []
    current_name = None
    buf = []
    for line in (text or "").splitlines():
        if line.startswith("## sheet:"):
            if current_name is not None:
                sections.append((current_name, "\n".join(buf).strip()))
            current_name = line[len("## sheet:"):].strip() or "sheet"
            buf = [current_name]
        elif current_name is not None:
            buf.append(line)
    if current_name is not None:
        sections.append((current_name, "\n".join(buf).strip()))
    return [(name, body) for name, body in sections if body]


class ProjectIndex:
    """Accumulates file text and ranks files against a query."""

    def __init__(self):
        self._docs = {}  # path -> Counter(term -> frequency)
        self._lengths = {}  # path -> token count
        self._df = {}  # term -> number of documents containing it
        self._avg_len = 0.0

    def add_doc(self, path, text):
        """Indexes one document's text (replacing any previous text for `path`).

    Args:
      path: File path (used as the key and returned in results).
      text: The document's text (a preview is fine).
    """
        counts = Counter(_tokens(text))
        old = self._docs.get(path)
        if old is not None:  # re-indexing: retire the previous terms first
            for term in old:
                remaining = self._df.get(term, 0) - 1
                if remaining > 0:
                    self._df[term] = remaining
                else:
                    self._df.pop(term, None)
        self._docs[path] = counts
        for term in counts:
            self._df[term] = self._df.get(term, 0) + 1
        self._lengths[path] = sum(counts.values())
        if self._lengths:
            self._avg_len = sum(self._lengths.values()) / len(self._lengths)

    def add_sheet_docs(self, path, text):
        """Indexes each ``## sheet:`` section of a workbook independently.

        Falls back to :meth:`add_doc` when no sheet markers are present.
        Returns the number of indexed chunks.
        """
        sections = split_sheet_sections(text)
        if not sections:
            self.add_doc(path, text)
            return 1
        for sheet_name, body in sections:
            self.add_doc(f"{path}::sheet:{sheet_name}", f"{path} {sheet_name}\n{body}")
        return len(sections)

    def __contains__(self, path):
        return path in self._docs

    def __len__(self):
        return len(self._docs)

    def _idf(self, term):
        """Robertson IDF for a term; 0.0 when absent from the corpus."""
        df = self._df.get(term, 0)
        if not df:
            return 0.0
        idf = math.log((len(self._docs) - df + 0.5) / (df + 0.5))
        return idf if idf > 0.0 else IDF_FLOOR

    def _rank(self, query):
        """Full BM25 ranking of every document matching a query term.

    Args:
      query: Free-text query.

    Returns:
      A list of ``(score, path)`` tuples, best first, ties broken by path.
    """
        terms = set(_tokens(query))
        terms = (terms - _STOP) or terms
        if not terms or not self._docs:
            return []
        scores = {}
        for term in terms:
            idf = self._idf(term)
            if idf <= 0.0:
                continue
            for path, counts in self._docs.items():
                freq = counts.get(term, 0)
                if not freq:
                    continue
                # freq > 0 implies a positive length, so avg_len is positive too.
                norm = BM25_K1 * (
                    1.0 - BM25_B + BM25_B * self._lengths[path] / self._avg_len)
                scores[path] = scores.get(path, 0.0) + idf * (
                    freq * (BM25_K1 + 1.0)) / (freq + norm)
        return sorted(
            ((score, path) for path, score in scores.items()),
            key=lambda hit: (-hit[0], hit[1]),
        )

    def search(self, query, k=8):
        """Ranks indexed files against `query` with Okapi BM25.

    Args:
      query: Free-text query (task instruction, deliverable name, ...).
      k: Maximum number of results.

    Returns:
      A list of ``(score, path)`` tuples, best first (ties broken by
      path); only documents containing at least one query term appear.
    """
        if not k or k <= 0:
            return []
        return self._rank(query)[:k]

    def search_many(self, queries, k=8):
        """Fuses the BM25 rankings of several queries (reciprocal-rank fusion).

    Each query contributes ``1 / (RRF_K + rank)`` to every document it
    ranks (rank 1 is its best match), so documents relevant to several
    queries outrank documents that top only one.

    Args:
      queries: A list of query strings; a single string is treated as one
        query, and empty queries simply contribute nothing.
      k: Maximum number of results.

    Returns:
      A list of ``(fused_score, path)`` tuples, best first, ties broken
      by path.
    """
        if isinstance(queries, str):
            queries = [queries]
        fused = {}
        for query in queries or []:
            for rank, hit in enumerate(self._rank(query), start=1):
                path = hit[1]
                fused[path] = fused.get(path, 0.0) + 1.0 / (RRF_K + rank)
        if not k or k <= 0:
            return []
        ranked = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
        return [(score, path) for path, score in ranked[:k]]
