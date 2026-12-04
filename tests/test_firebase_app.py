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
    # 키가 없으면 오류 대신 AI 없이 조문 안내로 답함
    a = await chat.ask(cid, mid, "1번은 왜 불인정인가요?", "1.1.1.1")
    assert a["mode"] == "guide" and a["citations"]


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


# 실제 세부관리기준 PDF 조각(표가 줄 단위로 풀린 형태)
GUIDE_TABLE = """- 40 -
공공 요금
및 제세 ◦ 우편요금, 보험료 등 사업 운영과 관련 있는 공공요금 및 제세
특근
매식비
◦ 사업 수행을 위한 정규 근로시간 외에 근무자를 위한 식대 수당(참여인력에 한함)
금액 지급기준 비고
9,000원 1식 1인 시간외근무 1시간 이상 필수
※ 유흥시설(유흥주점, 단란주점, 주점으로 등록된 호프집 등)에서는 사용 불가
※ 평일 18시부터 23시까지 사용 가능(주말 사용 불가*)
* 단, 운영기관 내부결재 필수(공단 요청 시 제출), 본 사업의 행사 등의 사유일 경우
관련 문서 대체 가능
임차료 ◦ PC, 노트북 등 사무기기, 사업 운영에 필요한 차량 등 임차비용
유류비 ◦ 냉·난방시설, 차량 등 사업 운영에 필요한 유류비 - 사업 운영에 필요한 유류비는 전담기관의 사전 승인을 득한 차량에 대해서만 인정
복리
후생비
◦ 운영기관 임직원 맞춤형 복지제도 시행경비(기관부담분 4대 보험료 포함)
- 직원 개인별 자기계발비용은 복리후생비로 편성
일반
용역비
◦ 사업추진 과정에서 전문성이 필요한 행사 운영 등의 업무를 용역계약을 통해
수행하는 것에 대한 비용
- 수의계약 추진 시 ｢국가계약법 시행령｣ 제26조을 참고하며, 기준금액 이상일
경우 반드시 조달청(나라장터) 진행(동일과업 분리계약 금지)
- 수의계약 기준 금액(전자조달시스템 통해 견적서 제출X)
계약유형 금액 한도 (공급가액)
일반기업, 소기업, 소상공인 2천만원까지
여성기업, 장애인기업, 사회적기업, 사회적협동조합, 자활기업, 마을기업 5천만원까지
* 유형별 증빙 우선 확인(징구) 후 계약 진행 필수(소상공인 확인서, 여성기업 확인서 등)"""
GUIDE_EVIDENCE = """- 42 -
특근
매식비 운영인력
1) 지출결의서
2) 집행영수증(카드매출전표)
3) 시간외근무 대장 또는 초과근무 증빙자료
※ 일용근로자는 시간외근무 제외되어 특근매식비 사용불가
임차료
1) 내부기안문
2) 지출결의서
3) 집행영수증(세금계산서 또는 카드매출전표)
4) 거래처 사업자등록증 및 통장사본
5) 거래명세서(또는 견적서), 비교견적서(필요시)
6) 임차 계약서
유류비
1) 내부기안문
2) 지출결의서
3) 집행영수증(카드매출전표)
복리후생비
1) 내부기안문 *지급규정 명시
2) 법정부담금 납입 영수증(4대 보험료 등 관련)
3) 복리후생 관련 증빙서류
4) 이체확인증 또는 이체내역
※ 사업계획서에 등록되어 있는 인력에 대해서만 집행 가능
일반용역비
1) 내부기안문
2) 지출결의서"""
GUIDE_ARTICLE = """제17조(사업비의 사용) ① 주관기관은 사업비를 협약에서 정한 용도에 따라 사용하여야 한다.
② 다음 각 호의 경우에는 사업비를 사용할 수 없다.
1. 사업과 관련 없는 유흥업소 등에서의 사용
2. 자산성 물품(노트북, 태블릿 등)의 구입. 다만, 전담기관의 사전 승인을 받은 경우는 제외한다.
③ 제2항을 위반한 경우 해당 금액을 환수한다.
제18조(정산) ① 주관기관은 사업 종료 후 정산보고서를 제출하여야 한다."""


def test_focus_shows_only_related_item():
    f = knowledge.focus
    assert f(GUIDE_TABLE, "유류비") == (
        "유류비 ◦ 냉·난방시설, 차량 등 사업 운영에 필요한 유류비 - 사업 운영에 필요한 유류비는 전담기관의 사전 승인을 득한 차량에 대해서만 인정"
    )
    assert f(GUIDE_EVIDENCE, "유류비").splitlines() == ["유류비", "1) 내부기안문", "2) 지출결의서", "3) 집행영수증(카드매출전표)"]
    # 세부 줄(※)에서 찾으면 항목 이름·첫 줄부터, 다음 항목 전까지
    m = f(GUIDE_TABLE, "특근매식비 주말 사용").splitlines()
    assert m[:3] == ["특근", "매식비", "◦ 사업 수행을 위한 정규 근로시간 외에 근무자를 위한 식대 수당(참여인력에 한함)"]
    assert m[-1] == "관련 문서 대체 가능" and not any("임차료" in x for x in m)
    # 목록 항목이면 머리 문장('② 다음 각 호…')을 함께 보임
    assert f(GUIDE_ARTICLE, "노트북 구입 자산성 물품").splitlines() == [
        "② 다음 각 호의 경우에는 사업비를 사용할 수 없다.", "…",
        "2. 자산성 물품(노트북, 태블릿 등)의 구입. 다만, 전담기관의 사전 승인을 받은 경우는 제외한다.",
    ]
    # 보인 부분은 원문 대조(인용 검증)에 그대로 통과해야 함
    for q in ("유류비", "특근매식비 주말 사용", "복리후생비"):
        for part in f(GUIDE_TABLE, q).split("\n…\n"):
            assert match_quote(GUIDE_TABLE, part)["exact"]


@pytest.mark.asyncio
async def test_search_returns_focused_excerpt():
    await knowledge.ingest("세부관리기준.txt", (GUIDE_TABLE + "\n\n" + GUIDE_EVIDENCE).encode())
    hits = await knowledge.search("유류비")
    assert all(len(h["내용"]) < 200 for h in hits)
    assert hits[0]["내용"].startswith("유류비")


def test_roster_columns_checked_by_values():
    # 안내 메일 본문 열이 이름 열보다 앞에 있고, 전화번호 머리글이 'HP'인 명단
    csv_text = (
        "번호,도전자 안내 메일,도전자명,닉네임,HP,불인정금액\n"
        '1,"제목: [모두의 창업] 안내\n강경연 도전자님, 안녕하세요.",강경연,경연,010-1111-2222,448000\n'
        '2,"제목: [모두의 창업] 안내\n강경우 도전자님, 안녕하세요.",강경우,경우,010-3333-4444,90000\n'
    )
    r = mentees.import_disallowances("m.csv", csv_text.encode())
    assert r["columns"]["성명"] == "도전자명" and r["columns"]["전화번호"] == "HP"
    assert r["missing_auth"] == [] and r["not_found"] == []
    assert mentees.authenticate("강경연", "경연", "01011112222")
    assert mentees.last_import()["people"] == 2
    # 이름만 든 열이 없으면 엉뚱한 열을 성명으로 쓰지 않고 멈춤
    with pytest.raises(ValueError):
        mentees.import_disallowances("x.csv", '도전자 안내 메일,닉네임,불인정금액\n"제목: 안내\n본문",a,1000\n'.encode())


# ---------------------------------------------------------------- AI 없이 조문 안내
async def _setup_guide_mode(c):
    store.secrets_update({"openai_api_key": ""})
    store.settings_update({"notice": "소명서 제출 기한: 12월 20일까지, 메일로 제출"})
    await knowledge.ingest("가이드.txt", SAMPLE_GUIDE_TXT)
    mentees.import_disallowances("l.csv", SAMPLE_DISALLOW_CSV)
    assert c.post("/api/auth", json={"name": "홍길동", "nickname": "길동이", "phone": "010-1234-5678"}).status_code == 200


@pytest.mark.asyncio
async def test_guide_mode_without_api(monkeypatch):
    async def boom(payload):
        raise AssertionError("AI를 부르면 안 됨")

    monkeypatch.setattr(openai_api, "create_response", boom)
    c = TestClient(web.app)
    await _setup_guide_mode(c)
    assert c.get("/api/public-config").json()["mode"] == "guide"

    a = c.post("/api/chat", json={"message": "1번 노트북 구입 항목은 왜 불인정인가요?"}).json()["answer"]
    assert a["kind"] == "불인정_설명" and a["mode"] == "guide"
    assert "자산성 물품" in a["citations"][0]["text"] and a["citations"][0]["text"].startswith("제5조")
    assert any("1,290,000원" in s for s in a["steps"]) and any("자산성 물품 구입" in s for s in a["steps"])
    assert "12월 20일" in a["next_action"]

    a = c.post("/api/chat", json={"message": "카페 음료는 왜 안 되나요?"}).json()["answer"]
    assert a["citations"] and "제6조" in a["citations"][0]["text"] and "2번" in a["intro"]

    a = c.post("/api/chat", json={"message": "불인정된 이유를 항목별로 차근차근 설명해 주세요"}).json()["answer"]
    assert len(a["steps"]) == 2 and len(a["citations"]) == 2 and "1,308,000원" in a["intro"]

    a = c.post("/api/chat", json={"message": "소명(이의 제기)은 어떻게 하나요?"}).json()["answer"]
    assert [x["source"] for x in a["citations"]] == ["담당자 공지"] and a["contact"]

    a = c.post("/api/chat", json={"message": "교통비는 어떤 경우에 인정되나요"}).json()["answer"]
    assert a["kind"] == "규정_안내" and "제7조" in a["citations"][0]["text"]

    a = c.post("/api/chat", json={"message": "주식 투자 방법 알려줘"}).json()["answer"]
    assert a["kind"] == "답변_불가" and a["needs_staff"] and a["contact"]

    hist = c.get("/api/me").json()["history"]
    assert len(hist) == 12


@pytest.mark.asyncio
async def test_ai_failure_falls_back_to_guide(monkeypatch):
    async def quota(payload):
        raise openai_api.ModelUnavailable("429 insufficient_quota")

    monkeypatch.setattr(openai_api, "create_response", quota)
    c = TestClient(web.app)
    await _setup_guide_mode(c)
    store.secrets_update({"openai_api_key": "sk-expired-key-123456"})
    assert chat.use_ai()
    a = c.post("/api/chat", json={"message": "1번은 왜 불인정인가요?"}).json()["answer"]
    assert a["mode"] == "guide" and a["citations"]
    # 관리자가 '조문 안내만'으로 정하면 키가 있어도 AI를 부르지 않음
    store.settings_update({"answer_mode": "guide"})
    assert not chat.use_ai()


@pytest.mark.asyncio
async def test_find_by_reference_article():
    await knowledge.ingest("세부관리기준.txt", (GUIDE_ARTICLE + "\n\n" + GUIDE_TABLE).encode())
    hits = knowledge.find_by_reference("세부관리기준 제17조", "자산성 물품")
    assert hits and hits[0]["내용"].startswith("제17조(사업비의 사용)") and "제18조" not in hits[0]["내용"]
    assert knowledge.find_by_reference("세부관리기준 제99조") == []


def test_page_headers_dropped_from_excerpt():
    head = "2차 모두의 창업 1라운드 진출자 지원 안내"
    rows = [{"doc_id": "3", "text": f"{n}\n{head}\n본문 {n}쪽 내용입니다"} for n in (10, 11, 12)]
    noise = knowledge._header_lines(rows)["3"]
    assert head in noise and "본문 10쪽 내용입니다" not in noise
    text = f"14\n{head}\n자산성 물품은 50만원 이하만 구입할 수 있습니다."
    assert knowledge.focus(text, "자산성 물품", noise=noise) == "자산성 물품은 50만원 이하만 구입할 수 있습니다."


@pytest.mark.asyncio
async def test_find_by_reference_printed_page():
    head = "2차 모두의 창업 1라운드 진출자 지원 안내"
    pages = [
        f"13\n{head}\n여비·회의비 세부 기준은 아래와 같습니다.",
        f"14\n{head}\n1건 10만원 이상 결제는 (붙임 2) 건별 증빙 제출이 필수입니다.\n10만원 미만이면서 가맹점명으로 사용처가 확인되면 증빙 제출을 면제합니다.",
        f"15\n{head}\n증빙 서류 예시는 아래와 같습니다.",
    ]
    await knowledge.ingest("안내책자.txt", "\f".join(pages).encode())
    await knowledge.ingest("세부관리기준.txt", "- 14 -\n② 전문기관은 진출자의 사업비를 실시간으로 확인할 수 있다. 10만원 이상 증빙".encode())
    hits = knowledge.find_by_reference("지원 안내 책자 14쪽(증빙 제출 기준)", "10만원 이상 결제인데 건별 증빙 미제출")
    assert len(hits) == 1 and "10만원 이상 결제" in hits[0]["내용"]
