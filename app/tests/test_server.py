import pytest
from fastapi.testclient import TestClient

from fim_search import server, userdata
from fim_search.editions import active_db_path

pytestmark = pytest.mark.skipif(active_db_path() is None or not active_db_path().exists(), reason="run fim_search.build_db first")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("userdata")
    # Keep the real user files untouched.
    userdata.TITLES_PATH = tmp / "titles.csv"
    userdata.FEEDBACK_PATH = tmp / "feedback.csv"
    userdata.USER_GLOSSARY = tmp / "user_glossary.csv"
    return TestClient(server.app)


def test_search_fault_code(client):
    hits = client.get("/api/search", params={"q": "212 090 00"}).json()["hits"]
    assert hits[0]["ref"] == "21-27 TASK 806"


def test_unknown_aircraft_is_400(client):
    assert client.get("/api/search", params={"q": "pack", "aircraft": "B-0000"}).status_code == 400


def test_task_detail(client):
    t = client.get("/api/tasks/21-27 TASK 805").json()
    assert t["circuit_breakers"][0]["number"] == "C01433"


def test_save_title_roundtrip(client):
    client.put("/api/tasks/21-27 TASK 805/title_zh", json={"title_zh": "设备冷却排气OFF灯亮（备用位）"})
    assert client.get("/api/tasks/21-27 TASK 805").json()["title_zh_proofread"] is True


def test_glossary_rejects_commas(client):
    assert client.post("/api/glossary", json={"zh": "a,b", "en": "x", "category": "component"}).status_code == 400


def test_feedback_written(client):
    client.post("/api/feedback", json={"query": "测试", "ref": "21-27 TASK 805"})
    assert "21-27 TASK 805" in userdata.FEEDBACK_PATH.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("name", ["../readme.txt", "index.html", "nope.PDF"])
def test_pdf_only_serves_fim_pdfs(client, name):
    assert client.get("/pdf/" + name).status_code == 404


def test_feedback_boosts_repeat_query(client):
    """A confirmed answer is boosted when the same query comes in again."""
    base = client.get("/api/search", params={"q": "空调组件跳开"}).json()["hits"]
    ref = base[-1]["ref"]  # deliberately pick a low-ranked correct-ish task
    client.post("/api/feedback", json={"query": "空调组件跳开", "ref": ref})
    hits = client.get("/api/search", params={"q": "空调组件跳开"}).json()["hits"]
    boosted = next(h for h in hits if h["ref"] == ref)
    assert hits.index(boosted) < len(base) - 1 or hits[0]["ref"] == ref
    assert any(m["kind"] == "feedback" for m in boosted["matches"])


def test_suggest_term_returns_candidates(client):
    data = client.get("/api/suggest_term", params={"zh": "雨刮器", "q": "雨刮器停不下来"}).json()
    assert data["candidates"], "should mine candidates from vector hits"
    assert any("wiper" in c["en"].lower() for c in data["candidates"])


def test_feedback_stats(client):
    data = client.get("/api/feedback_stats").json()
    assert data["total"] >= 1
    assert data["top1"] is not None
    assert data["entries"][0]["query"]


def test_delete_feedback(client):
    client.post("/api/feedback", json={"query": "待删除的查询", "ref": "21-27 TASK 805"})
    assert client.delete("/api/feedback", params={"query": "待删除的查询"}).json()["removed"] == 1
    assert client.delete("/api/feedback", params={"query": "待删除的查询"}).status_code == 404


def test_edition_candidates_scan(client):
    data = client.get("/api/editions/candidates").json()
    assert "candidates" in data  # empty is fine; must not error
