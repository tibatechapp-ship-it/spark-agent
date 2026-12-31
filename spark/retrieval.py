"""Lightweight relevance ranking over indexed project file text.

Projects in PLE average ~61 files; the planner cannot read everything, so
the pipeline indexes the text previews it has already fetched and ranks
which files to open next. The baseline scores by simple token overlap; the
integration stage replaces it with a BM25-style ranker adapted from the
SPARK retrieval engine's scoring approach, keeping these signatures. Pure
Python, no dependencies: this runs inside the serve container, which has no
network and only the pinned requirements.
"""

import math
import re

_TOKEN = re.compile(r"[a-z0-9.]+")


def _tokens(text):
  return [t for t in _TOKEN.findall(text.lower()) if len(t) > 1]


class ProjectIndex:
  """Accumulates file text and ranks files against a query."""

  def __init__(self):
    self._docs = {}  # path -> token list
    self._lengths = {}
    self._avg_len = 0.0

  def add_doc(self, path, text):
    """Indexes one document's text (replacing any previous text for `path`).

    Args:
      path: File path (used as the key and returned in results).
      text: The document's text (a preview is fine).
    """
    tokens = _tokens(text)
    self._docs[path] = tokens
    self._lengths[path] = len(tokens)
    if self._docs:
      self._avg_len = sum(self._lengths.values()) / len(self._lengths)

  def __contains__(self, path):
    return path in self._docs

  def __len__(self):
    return len(self._docs)

  def search(self, query, k=8):
    """Ranks indexed files against `query`.

    Uses term-frequency overlap normalized by document length (a BM25
    placeholder without IDF until the integration stage lands).

    Args:
      query: Free-text query (task instruction, deliverable name, ...).
      k: Maximum number of results.

    Returns:
      A list of ``(score, path)`` tuples, best first.
    """
    q = set(_tokens(query))
    if not q or not self._docs:
      return []
    scores = []
    for path, tokens in self._docs.items():
      hits = [t for t in tokens if t in q]
      if not hits:
        continue
      length = self._lengths[path] or 1
      score = len(hits) / math.sqrt(length)
      scores.append((score, path))
    scores.sort(reverse=True)
    return scores[:k]
