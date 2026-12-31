"""ProjectIndex tests: BM25 ranking, tie-breaking, RRF fusion."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark.retrieval import (  # pylint: disable=wrong-import-position
    ProjectIndex,
)


def _paths(hits):
    return [path for _score, path in hits]


def test_empty_corpus_and_empty_query():
    index = ProjectIndex()
    assert index.search("anything") == []
    assert index.search_many(["anything"]) == []
    assert len(index) == 0
    index.add_doc("empty.md", "")
    assert "empty.md" in index
    assert index.search("") == []
    assert index.search("a b") == []  # single-character tokens are dropped


def test_ranks_relevant_file_first():
    index = ProjectIndex()
    index.add_doc("a.md", "cable ampacity and voltage drop for feeders")
    index.add_doc("b.md", "site grading and storm drainage notes")
    hits = index.search("feeder voltage drop", k=2)
    assert hits and hits[0][1] == "a.md"
    assert all(isinstance(score, float) for score, _ in hits)


def test_idf_floor_keeps_common_terms_matching():
    index = ProjectIndex()
    index.add_doc("a.md", "voltage drop calc")
    index.add_doc("b.md", "voltage notes")
    index.add_doc("c.md", "voltage list")
    hits = index.search("voltage drop")
    # "voltage" is in every document (IDF floor); "drop" only in a.md, so a.md
    # wins while b.md and c.md still match the common term (OR semantics).
    assert _paths(hits)[0] == "a.md"
    assert len(hits) == 3


def test_length_normalization_prefers_short_documents():
    index = ProjectIndex()
    index.add_doc("short.md", "feeder cable")
    index.add_doc("long.md", "feeder " + "notes " * 40)
    assert _paths(index.search("feeder"))[0] == "short.md"


def test_term_frequency_prefers_more_hits():
    index = ProjectIndex()
    index.add_doc("once.md", "feeder cable schedule")
    index.add_doc("many.md", "feeder feeder feeder cable schedule")
    assert _paths(index.search("feeder"))[0] == "many.md"


def test_ties_break_by_path_ascending():
    index = ProjectIndex()
    index.add_doc("z.md", "cable schedule")
    index.add_doc("a.md", "cable schedule")
    hits = index.search("cable")
    assert _paths(hits) == ["a.md", "z.md"]
    assert hits[0][0] == hits[1][0]


def test_k_bounds_and_contains():
    index = ProjectIndex()
    index.add_doc("a.md", "cable ampacity")
    assert index.search("cable", k=0) == []
    assert len(index.search("cable", k=10)) == 1
    assert "a.md" in index and "nope.md" not in index
    assert len(index) == 1


def test_add_doc_replaces_previous_text():
    index = ProjectIndex()
    index.add_doc("a.md", "cable ampacity")
    index.add_doc("b.md", "drainage notes")
    index.add_doc("a.md", "seismic bracing")
    assert index.search("cable") == []  # old terms must not match anymore
    assert _paths(index.search("seismic")) == ["a.md"]
    assert len(index) == 2


def test_search_many_fuses_queries():
    index = ProjectIndex()
    index.add_doc("spec.md", "cable ampacity table")
    index.add_doc("calc.md", "voltage drop worksheet")
    index.add_doc("both.md", "cable ampacity and voltage drop summary")
    hits = index.search_many(["cable ampacity", "voltage drop"])
    # The only document both queries rank must fuse above any single winner.
    assert _paths(hits)[0] == "both.md"
    assert set(_paths(hits)) == {"spec.md", "calc.md", "both.md"}


def test_search_many_single_query_matches_search_order():
    index = ProjectIndex()
    index.add_doc("spec.md", "cable ampacity table")
    index.add_doc("both.md", "cable ampacity and voltage drop summary")
    index.add_doc("calc.md", "voltage drop worksheet")
    fused = index.search_many(["cable ampacity"], k=3)
    plain = index.search("cable ampacity", k=3)
    assert _paths(fused) == _paths(plain)


def test_search_many_edge_inputs():
    index = ProjectIndex()
    index.add_doc("a.md", "cable ampacity")
    assert index.search_many([], k=3) == []
    assert index.search_many(["", "zzz unmatched"], k=3) == []
    # A bare string is one query; fused scores differ in scale from BM25, so
    # compare the ranking (paths), not the numbers.
    assert _paths(index.search_many("cable", k=3)) == \
            _paths(index.search("cable", k=3))
    assert index.search_many(["cable"], k=0) == []


def test_results_are_deterministic():
    index = ProjectIndex()
    index.add_doc("a.md", "cable ampacity and voltage drop for feeders")
    index.add_doc("b.md", "site grading and storm drainage notes")
    index.add_doc("c.md", "feeder cable schedule voltage")
    first = index.search("feeder voltage cable", k=3)
    second = index.search("feeder voltage cable", k=3)
    assert first == second
    assert index.search_many(["feeder cable", "voltage drop"], k=3) == \
            index.search_many(["feeder cable", "voltage drop"], k=3)
