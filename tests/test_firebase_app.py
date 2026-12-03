"""Firebase판 시험 — 본인 확인·조문 원문 대조·답변 흐름·관리 기능·Functions 연결(실제 OpenAI·Firestore 호출 없음)."""
import json

import pytest
from fastapi.testclient import TestClient

from app import chat, knowledge, mentees, openai_api, store, web
from app.citations import match_quote
from tests.conftest import SAMPLE_DISALLOW_CSV, SAMPLE_GUIDE_TXT


def test_authenticate_three_fields():
    r = mentees.import_disallowances("l.csv", SAMPLE_DISALLOW_CSV)
    assert r["people"] == 3 and r["items"] == 4 and r["missing_auth"] == []
    assert mentees.authenticate("홍길동", "길동이", "010-1234-5678")
    assert mentees.authenticate(" 홍 길동 ", "길동이", "+82 10 1234 5678")
    assert mentees.authenticate("홍길동", "길동", "010-1234-5678") is None
    assert mentees.authenticate("홍길동", "길동이", "010-1234-0000") is None
    assert mentees.authenticate("홍길순", "길동이", "010-1234-5678") is None
    a = mentees.authenticate("김영희", "영희", "01099998888")
    b = mentees.authenticate("김영희", "영희2", "01077776666")
    assert a and b and a["id"] != b["id"]
    assert mentees.authenticate("김영희", "영희", "01077776666") is None
    d = mentees.get_disallowance(mentees.authenticate("홍길동", "길동이", "01012345678")["id"])
    assert d["불인정_합계"] == "1,308,000원" and d["내역"][0]["번호"] == 1


def test_import_missing_auth():
    r = mentees.import_disallowances("m.csv", "성명,닉네임,전화번호,불인정금액\n이철수,,010-5555-6666,50000\n".encode())
    assert r["missing_auth"] == ["이철수"]
    assert mentees.stats()["missing_auth"] == 1


@pytest.mark.asyncio
async def test_guide_ids_and_search():
    out = await knowledge.ingest("가이드.txt", SAMPLE_GUIDE_TXT)
    assert out["doc_id"] == "1"
    hits = await knowledge.search("노트북 구입")
    assert hits[0]["id"] == "p1-1" and "제5조" in hits[0]["내용"]
    assert knowledge.get_passage("p1-1")["출처"] == "가이드"
    out2 = await knowledge.ingest("FAQ.txt", "질문 답변".encode())
    assert out2["doc_id"] == "2"
    knowledge.delete_doc("2")
    assert [d["id"] for d in knowledge.list_docs()] == ["1"]
    # 다른 인스턴스가 가이드를 바꾼 경우 → 버전이 달라지면 다시 읽음
    knowledge._index_version = -5
    assert (await knowledge.search("노트북"))[0]["id"] == "p1-1"


def test_match_quote_basic():
    p = "제5조(자산성 물품) ① 노트북 등\n자산성 물품은 구입할 수 없다.\n② 위반 금액은 환수한다."
    assert match_quote(p, "① 노트북 등 자산성 물품은 구입할 수 없다.")["exact"]
    assert match_quote(p, "모든 지출은 자유롭게 허용된다.") is None


def _answer(**kw):
    base = {"kind": "불인정_설명", "intro": "", "citations": [], "steps": [], "conclusion": "", "next_action": "", "needs_staff": False}
    base.update(kw)
    return {"id": "resp_x", "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(base, ensure_ascii=False)}]}]}


async def _setup():
    mentees.import_disallowances("l.csv", SAMPLE_DISALLOW_CSV)
    await knowledge.ingest("모두의창업 가이드.txt", SAMPLE_GUIDE_TXT)
    m = mentees.authenticate("홍길동", "길동이", "01012345678")
    return m["id"], chat.start_conversation(m["id"], "1.1.1.1")


@pytest.mark.asyncio
async def test_ask_flow(monkeypatch):
    mid, cid = await _setup()
    calls = []

    async def fake(payload):
        calls.append(payload)
        if len(calls) == 1:
            return {"id": "r1", "output": [{"type": "function_call", "call_id": "f1", "name": "search_guide", "arguments": json.dumps({"query": "소명"})}]}
        return _answer(
            kind="규정_안내",
            intro="7일 안에 소명할 수 있습니다.",
            citations=[{"passage_id": "[p1-1]", "quote": "제9조(소명) 불인정 통보를 받은 도전자는 통보일로부터 7일 이내에 소명서와 증빙자료를 멘토기관에 제출하여 재검토를 요청할 수 있다."},
                       {"passage_id": "p1-1", "quote": "모든 비용은 언제나 인정된다."}],
            steps=["① 기한", "② 준비물"],
        )

    monkeypatch.setattr(openai_api, "create_response", fake)
    a = await chat.ask(cid, mid, "소명은 어떻게 하나요?", "1.1.1.1")
    assert len(a["citations"]) == 1 and a["citations"][0]["exact"]  # 지어낸 인용은 빠짐
    assert "[p1-1] 출처: 모두의창업 가이드" in calls[0]["instructions"]
    assert calls[1]["previous_response_id"] == "r1"
    row = chat.conversation(cid)
    assert row["turns"] == 1 and row["prev_id"] == "resp_x" and len(chat.history(cid)) == 2
    # 다른 인스턴스(메모리 상태 없음)에서 이어지는 질문 → 저장된 prev_id로 이어감
    chat._states.clear()

    async def fake2(payload):
        assert payload["previous_response_id"] == "resp_x"
        return _answer(kind="일반", intro="네")

    monkeypatch.setattr(openai_api, "create_response", fake2)
    assert (await chat.ask(cid, mid, "감사합니다", "1.1.1.1"))["intro"] == "네"


@pytest.mark.asyncio
async def test_fabricated_blocked(monkeypatch):
    mid, cid = await _setup()

    async def fake(payload):
        return _answer(intro="x", citations=[{"passage_id": "p9-9", "quote": "없는 조문"}], steps=["설명"])

    monkeypatch.setattr(openai_api, "create_response", fake)
    a = await chat.ask(cid, mid, "왜요?", "1.1.1.1")
    assert a["kind"] == "답변_불가" and a["needs_staff"] and a["steps"] == []
    assert chat.conversation(cid)["unanswered"] == 1


@pytest.mark.asyncio
async def test_no_key_message(monkeypatch):
    mid, cid = await _setup()
    store.secrets_update({"openai_api_key": ""})
    with pytest.raises(chat.ChatError) as e:
        await chat.ask(cid, mid, "질문", "1.1.1.1")
    assert e.value.status == 503


def test_http_flow(monkeypatch):
    async def fake(payload):
        return _answer(kind="일반", intro="안녕하세요!")

    monkeypatch.setattr(openai_api, "create_response", fake)

    async def fake_check():
        return {"ok": True, "detail": "gpt-test"}

    monkeypatch.setattr(openai_api, "check_key", fake_check)
    mentees.import_disallowances("l.csv", SAMPLE_DISALLOW_CSV)
    c = TestClient(web.app)
    # 도전자
    assert c.get("/api/me").status_code == 401
    for _ in range(5):
        assert c.post("/api/auth", json={"name": "홍길동", "nickname": "x", "phone": "01012345678"}).status_code == 401
    assert c.post("/api/auth", json={"name": "홍길동", "nickname": "길동이", "phone": "01012345678"}).status_code == 429
    store.store().delete_all("auth_fail")
    r = c.post("/api/auth", json={"name": "홍길동", "nickname": "길동이", "phone": "010-1234-5678"})
    assert r.status_code == 200 and "__session" in r.headers["set-cookie"]
    assert r.headers.get("cache-control") == "private, no-store"
    assert c.get("/api/me").json()["count"] == 2
    assert c.post("/api/chat", json={"message": "안녕"}).json()["answer"]["intro"] == "안녕하세요!"
    # 같은 쿠키로 관리자 로그인해도 도전자 세션 유지
    assert c.get("/api/admin/overview").status_code == 401
    assert c.post("/api/admin/login", json={"password": "x"}).status_code == 401
    assert c.post("/api/admin/login", json={"password": "pw-initial"}).status_code == 200
    assert c.get("/api/me").status_code == 200
    ov = c.get("/api/admin/overview").json()
    assert ov["logins_today"] == 1 and ov["questions_today"] == 1 and ov["auth_fail_today"] == 5
    # 비밀번호 바꾸기 → 처음 비밀번호는 더 못 씀
    assert c.post("/api/admin/password", json={"current": "pw-initial", "new": "new-password-1"}).json()["ok"]
    c.post("/api/admin/logout")
    assert c.post("/api/admin/login", json={"password": "pw-initial"}).status_code == 401
    assert c.post("/api/admin/login", json={"password": "new-password-1"}).status_code == 200
    # 자료·명단·설정
    r = c.post("/api/admin/kb/upload", files=[("files", ("가이드.txt", SAMPLE_GUIDE_TXT, "text/plain"))]).json()
    assert r[0]["ok"]
    assert c.post("/api/admin/kb/search", json={"query": "노트북"}).json()[0]["id"] == "p1-1"
    assert c.get("/api/admin/mentees").json()[0]["phone"].count("*") == 4
    assert c.get("/api/admin/templates/disallowance.xlsx").status_code == 200
    c.post("/api/admin/settings", json={"notice": "기한 12월 20일", "bogus": 1})
    s = c.get("/api/admin/settings").json()
    assert s["notice"] == "기한 12월 20일" and "bogus" not in store.settings_all()
    assert s["openai_key_set"] and s["openai_key_hint"].startswith("sk-test")
    assert c.post("/api/admin/openai-key", json={"key": "abc"}).status_code == 400
    assert c.post("/api/admin/openai-key", json={"key": "sk-new-key-abcdef123"}).json()["ok"]
    assert openai_api.api_key() == "sk-new-key-abcdef123"
    conv = c.get("/api/admin/conversations").json()
    assert conv[0]["first_question"] == "안녕"
    assert c.get(f"/api/admin/conversations/{conv[0]['id']}").json()["messages"][0]["text"] == "안녕"
    assert c.get("/api/admin/doctor").status_code == 200
    # 로컬 실행용 화면
    assert c.get("/").status_code == 200 and c.get("/admin").status_code == 200


def test_functions_entry_wraps_fastapi():
    """Firebase Functions 진입점이 FastAPI 앱을 그대로 돌리는지(쿠키·본문 포함) 확인."""
    from werkzeug.test import EnvironBuilder

    import main

    mentees.import_disallowances("l.csv", SAMPLE_DISALLOW_CSV)
    env = EnvironBuilder(
        path="/api/auth", method="POST", json={"name": "홍길동", "nickname": "길동이", "phone": "01012345678"},
        headers={"X-Forwarded-For": "9.9.9.9", "X-Forwarded-Proto": "https"},
    ).get_environ()
    from flask import Request

    resp = main.api(Request(env))
    assert resp.status_code == 200
    cookie = resp.headers["Set-Cookie"]
    assert cookie.startswith("__session=") and "Secure" in cookie
    env2 = EnvironBuilder(path="/api/me", headers={"Cookie": cookie.split(";")[0]}).get_environ()
    resp2 = main.api(Request(env2))
    assert resp2.status_code == 200 and json.loads(resp2.get_data())["nickname"] == "길동이"


def test_bridge_survives_fork():
    """서버가 프로세스를 복제(fork)한 뒤에도 요청이 멈추지 않는지 확인."""
    import os

    import main

    main._bridge()  # 부모 프로세스에서 먼저 만들어 둠
    pid = os.fork()
    if pid == 0:  # 자식 프로세스
        import signal

        signal.alarm(10)  # 멈추면 실패로 끝남
        from flask import Request
        from werkzeug.test import EnvironBuilder

        resp = main.api(Request(EnvironBuilder(path="/api/health").get_environ()))
        os._exit(0 if resp.status_code == 200 else 1)
    _, status = os.waitpid(pid, 0)
    assert os.WEXITSTATUS(status) == 0 and not os.WIFSIGNALED(status)


def test_test_account(monkeypatch):
    async def fake(payload):
        return _answer(kind="일반", intro="안녕하세요!")

    monkeypatch.setattr(openai_api, "create_response", fake)
    c = TestClient(web.app)
    assert c.post("/api/admin/login", json={"password": "pw-initial"}).status_code == 200
    assert c.get("/api/admin/test-account").json()["exists"] is False
    t = c.post("/api/admin/test-account").json()
    assert t["exists"] and t["items"] == 3 and t["total"] == "2,360,000원"
    # 실제 명단을 새로 올려도 시험용 계정은 남고, 통계에는 세지 않음
    mentees.import_disallowances("l.csv", SAMPLE_DISALLOW_CSV)
    assert mentees.stats()["people"] == 3
    rows = c.get("/api/admin/mentees").json()
    assert rows[0]["test"] and rows[0]["name"] == "홍길동" and len(rows) == 4
    # 도전자 화면에서 접속·질문
    r = c.post("/api/auth", json={"name": "홍길동", "nickname": "테스트", "phone": "010-0000-0000"})
    assert r.status_code == 200
    me = c.get("/api/me").json()
    assert me["test"] and me["count"] == 3 and me["total"] == "2,360,000원"
    assert c.post("/api/chat", json={"message": "안녕"}).json()["answer"]["intro"] == "안녕하세요!"
    ov = c.get("/api/admin/overview").json()
    assert ov["logins_today"] == 0 and ov["questions_today"] == 0 and ov["mentees"]["people"] == 3
    assert c.get("/api/admin/conversations").json()[0]["test"] is True
    # 지우면 접속 중이던 세션도 끊김
    assert c.delete("/api/admin/test-account").json()["ok"]
    assert c.get("/api/me").status_code == 401
    assert mentees.stats()["people"] == 3
