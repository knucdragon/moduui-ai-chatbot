"""아이디어 진단 — 관리자 키로만 동작, 건수 제한, 세부 정보 노출 방지."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import chat, idea, store, web

GOOD = {"ok": True, "summary": "문제가 분명해요.", "levels": {"문제": 3, "고객": 2, "차별": 2, "수익": 1, "실현": 2},
        "good": ["고객이 구체적이에요."], "fix": ["대여료를 정해야 해요."], "check": ["농가 3곳에 물어보세요."],
        "support": [{"program": "IR 지원", "text": "발표 내용을 보완해요."}, {"program": "비밀 프로그램", "text": "x"}]}
TEXT = "과수원 수확철 일손 부족을 돕는 소형 로봇을 농가에 빌려주는 사업이에요."


@pytest.fixture(autouse=True)
def clean():
    idea._hits.clear()


@pytest.fixture
def ai(monkeypatch):
    calls = []

    async def fake(body, key):
        calls.append((body, key))
        return httpx.Response(200, json={"output_text": json.dumps(GOOD, ensure_ascii=False)})

    monkeypatch.setattr(idea, "_post", fake)
    store.secrets_update({"idea_api_key": "sk-admin-idea-key"})
    return calls


def post(c, text=TEXT, **h):
    return c.post("/api/idea", json={"idea": text}, headers=h)


def test_uses_admin_key_without_login(ai):
    r = post(TestClient(web.app))
    assert r.status_code == 200
    d = r.json()
    assert d["levels"] == [3, 2, 2, 1, 2] and d["support"] == ["IR 지원: 발표 내용을 보완해요."]  # 목록에 없는 이름은 버림
    body, key = ai[0]
    assert key == "sk-admin-idea-key" and body["store"] is False and TEXT in body["input"]
    assert "sk-" not in r.text


def test_nothing_stored_but_count(ai):
    post(TestClient(web.app))
    day = store.store().get("idea_usage", store.today_kst())
    assert day["total"] == 1 and "과수원" not in json.dumps(store.store().d, ensure_ascii=False)


def test_no_key_and_chatbot_key_not_shared(monkeypatch):
    # conftest가 챗봇 키를 넣어 두었지만 진단은 자기 키가 없으면 동작하지 않음
    r = post(TestClient(web.app))
    assert r.status_code == 503 and r.json()["code"] == "no_key" and idea.used_today() == 0


def test_idea_key_does_not_change_chatbot():
    store.secrets_update({"openai_api_key": "", "idea_api_key": "sk-x"})
    assert chat.use_ai() is False


def test_limits(ai):
    c = TestClient(web.app)
    store.settings_update({"idea_daily_limit": 3})
    codes = [post(c, **{"x-forwarded-for": f"1.1.1.{i}"}).status_code for i in range(5)]
    assert codes == [200, 200, 200, 429, 429] and len(ai) == 3
    store.settings_update({"idea_daily_limit": 100})
    idea._hits.clear()
    codes = [post(c, **{"x-forwarded-for": "2.2.2.2"}).status_code for _ in range(12)]
    assert codes.count(200) == idea.PER_IP_10MIN


def test_closed_length_and_cross_site(ai):
    c = TestClient(web.app)
    assert post(c, "짧음").status_code == 400 and post(c, "가" * 601).status_code == 400
    assert post(c, **{"sec-fetch-site": "cross-site"}).status_code == 403
    store.settings_update({"idea_enabled": False})
    assert post(c).json()["code"] == "closed" and not ai


def test_error_hides_detail(monkeypatch):
    async def bad(body, key):
        return httpx.Response(401, json={"error": {"message": "Incorrect API key sk-admin"}})

    monkeypatch.setattr(idea, "_post", bad)
    store.secrets_update({"idea_api_key": "sk-admin"})
    r = post(TestClient(web.app))
    assert r.status_code == 502 and "sk-" not in r.text and r.json()["code"] == "ai_error"


def test_model_fallback(monkeypatch):
    seen = []

    async def f(body, key):
        seen.append(body["model"])
        if len(seen) == 1:
            return httpx.Response(404, json={"error": {"message": "The model does not exist"}})
        return httpx.Response(200, json={"output_text": json.dumps(GOOD, ensure_ascii=False)})

    monkeypatch.setattr(idea, "_post", f)
    store.secrets_update({"idea_api_key": "sk-a"})
    assert post(TestClient(web.app)).status_code == 200 and seen == ["gpt-6.1-terra", "gpt-6-luna"]


def test_rejected_idea_has_no_lists(monkeypatch):
    async def f(body, key):
        return httpx.Response(200, json={"output_text": json.dumps({**GOOD, "ok": False, "summary": "검토할 수 없어요."}, ensure_ascii=False)})

    monkeypatch.setattr(idea, "_post", f)
    store.secrets_update({"idea_api_key": "sk-a"})
    d = post(TestClient(web.app)).json()
    assert d["ok"] is False and d["good"] == [] and d["support"] == []


def test_admin_settings():
    c = TestClient(web.app)
    assert c.post("/api/admin/idea-key", json={"key": "sk-1"}).status_code == 401
    c.post("/api/admin/login", json={"password": "pw-initial"})
    assert c.post("/api/admin/idea-key", json={"key": "abc"}).status_code == 400
    c.post("/api/admin/settings", json={"idea_daily_limit": "50", "idea_enabled": True})
    s = c.get("/api/admin/settings").json()
    assert s["idea_daily_limit"] == 50 and s["idea_key_set"] is False
    c.post("/api/admin/settings", json={"idea_daily_limit": "abc"})
    assert c.get("/api/admin/settings").json()["idea_daily_limit"] == 50
