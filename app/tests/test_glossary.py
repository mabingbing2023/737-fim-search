import csv
from collections import Counter
from pathlib import Path

import pytest

from fim_search.editions import active_db_path
from fim_search.evaluate import evaluate
from fim_search.glossary import BASE_GLOSSARY, Glossary

TESTS_DIR = Path(__file__).parent


@pytest.fixture(scope="module")
def glossary():
    return Glossary([BASE_GLOSSARY])


def test_glossary_has_no_duplicate_chinese_terms():
    rows = list(csv.DictReader(BASE_GLOSSARY.open(encoding="utf-8-sig")))
    counts = Counter(z.strip() for r in rows for z in r["zh"].split("|"))
    assert [k for k, v in counts.items() if v > 1] == []


@pytest.mark.parametrize("query, expected", [
    ("再循环风扇不工作", ["再循环风扇", "不工作"]),
    ("APU启动不了", ["APU", "启动不了"]),
    ("落地后前货舱有烟味", ["落地", "前货舱", "有烟味"]),
    ("1号发电机DRIVE灯亮", ["1号发电机", "灯亮"]),
])
def test_segment(glossary, query, expected):
    assert [s.text for s in glossary.segment(query) if s.term] == expected


def test_ascii_keys_respect_word_boundaries(glossary):
    # "AP" (autopilot) must not match inside "APU".
    assert [s.term.en[0] for s in glossary.segment("APU电瓶")] == ["apu", "battery"]


def test_unknown_chinese_is_reported(glossary):
    assert [s.text for s in glossary.segment("再循环风扇咕噜咕噜") if s.term is None] == ["咕噜咕噜"]


needs_db = pytest.mark.skipif(active_db_path() is None or not active_db_path().exists(), reason="run fim_search.build_db first")


@needs_db
def test_eval_set_regression():
    assert evaluate(TESTS_DIR / "eval_queries.csv", verbose=False)[3] >= 0.95


@needs_db
def test_holdout_set_regression():
    assert evaluate(TESTS_DIR / "eval_holdout.csv", verbose=False)[10] >= 0.9
