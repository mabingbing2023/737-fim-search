import pytest

from fim_search.editions import active_db_path
from fim_search.search import Searcher, applicability, detect_codes


@pytest.mark.parametrize("query, expected", [
    ("212 090 00", [("fault_code", "212 090 00")]),
    ("21209000", [("fault_code", "212 090 00")]),
    ("故障代码212 090 00", [("fault_code", "212 090 00")]),
    ("21-51018", [("maint_msg", "21-51018")]),
    ("21-27 TASK 806", [("fim_task", "21-27 TASK 806")]),
    ("21-27 task 806", [("fim_task", "21-27 TASK 806")]),
    ("21-27-00-810-806", [("fim_task", "21-27 TASK 806")]),
    ("AMM TASK 21-25-02-000-801", [("amm_ref", "21-25-02-000-801")]),
    ("C01433", [("circuit_breaker", "C01433")]),
    ("D24 29", [("cabin_fault_code", "D24 29")]),
    ("recirculation fan does not operate", []),
])
def test_detect_codes(query, expected):
    assert detect_codes(query) == expected


@pytest.mark.parametrize("effectivity, code, expected", [
    (["JOY ALL"], "001", "applicable"),
    (["JOY 001"], "004", "not_applicable"),
    (["JOY 001, 005-999"], "005", "applicable"),
    (["JOY 005-999 PRE SB 737-46-1050"], "005", "conditional"),
    (["JOY 005-999 PRE SB 737-46-1050"], "001", "not_applicable"),
    (["JOY 001", "JOY 004"], "004", "applicable"),
    (["JOY 001"], None, "applicable"),
])
def test_applicability(effectivity, code, expected):
    assert applicability(effectivity, code) == expected


needs_db = pytest.mark.skipif(active_db_path() is None or not active_db_path().exists(), reason="run fim_search.build_db first")


@pytest.fixture(scope="module")
def searcher():
    return Searcher()


@needs_db
@pytest.mark.parametrize("query, top_ref", [
    ("212 090 00", "21-27 TASK 806"),
    ("21-51018", "21-62 TASK 858"),
    ("21-27-00-810-805", "21-27 TASK 805"),
    ("D24 29", "25-21 TASK 804"),
    ("recirculation fan does not operate", "21-25 TASK 802"),
    ("STAB OUT OF TRIM light", "22-11 TASK 851"),
    ("EQUIP COOLING EXHAUST OFF light NORMAL", "21-27 TASK 806"),
    ("PFTC CNTRL INOP", "21-62 TASK 858"),
])
def test_top_hit(searcher, query, top_ref):
    assert searcher.search(query).hits[0].ref == top_ref


@needs_db
def test_circuit_breaker_lookup(searcher):
    refs = {h.ref for h in searcher.search("C01433").hits}
    assert {"21-27 TASK 805", "21-27 TASK 807"} <= refs


@needs_db
def test_airline_method_reported(searcher):
    assert searcher.search("D11 15").airline_method


@needs_db
def test_aircraft_filter(searcher):
    only_001 = [r for (r,) in searcher.db.execute(
        "SELECT ref FROM tasks WHERE effectivity = '[\"JOY 001\"]' LIMIT 1")][0]
    assert all(h.ref != only_001 for h in searcher.search(only_001, aircraft="B-221C").hits)


@needs_db
def test_unknown_aircraft(searcher):
    with pytest.raises(ValueError):
        searcher.search("pack", aircraft="B-0000")


@needs_db
@pytest.mark.parametrize("query", ["landing gear will not retract", "landing gear won't retract",
                                   "landing gear fails to retract"])
def test_colloquial_negation(searcher, query):
    assert searcher.search(query).hits[0].ref == "32-30 TASK 815"
