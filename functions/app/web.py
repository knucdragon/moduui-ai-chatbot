"""불인정 안내 AI 챗봇 API — 도전자 상담과 관리자 기능.

Firebase Hosting은 함수로 넘기는 요청에 '__session' 쿠키 하나만 전달하므로,
도전자·관리자 로그인 정보를 모두 이 쿠키 하나에 서명해서 담음.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import os
import secrets as pysecrets
import time

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from . import chat, idea, knowledge, mentees, openai_api, store
from .config import ROOT_DIR, settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("web")

COOKIE = "__session"
ADMIN_HOURS = 14 * 24
app = FastAPI(title="불인정 안내 AI 챗봇")


@app.middleware("http")
async def no_cache(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "private, no-store"
    return resp


# ====================================================================== 세션
def _signer() -> URLSafeTimedSerializer:
    sec = store.secrets_all().get("session_secret")
    if not sec:
        sec = pysecrets.token_urlsafe(32)
        store.secrets_update({"session_secret": sec})
    return URLSafeTimedSerializer(sec, salt="session")


def read_session(request: Request) -> dict:
    try:
        data = _signer().loads(request.cookies.get(COOKIE, ""), max_age=ADMIN_HOURS * 3600)
        return data if isinstance(data, dict) else {}
    except (BadSignature, SignatureExpired):
        return {}


def write_session(resp: Response, data: dict, request: Request) -> None:
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"
    if not data:
        resp.delete_cookie(COOKIE, path="/")
        return
    resp.set_cookie(COOKIE, _signer().dumps(data), max_age=ADMIN_HOURS * 3600, httponly=True, samesite="lax", secure=secure, path="/")


def _ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() if fwd else "") or (request.client.host if request.client else "")


# ====================================================================== 도전자
def _ip_key(ip: str) -> str:
    return hashlib.sha256(ip.encode()).hexdigest()[:32]


@app.post("/api/auth")
async def auth(payload: dict, request: Request):
    if not store.setting("chatbot_enabled"):
        raise HTTPException(503, "지금은 AI 상담을 운영하지 않습니다.")
    ip = _ip(request)
    key = _ip_key(ip)
    now = time.time()
    rec = store.store().get("auth_fail", key) or {}
    recent = [t for t in rec.get("times", []) if now - t < 600]
    if len(recent) >= settings.auth_fail_limit:
        raise HTTPException(429, "입력이 여러 번 맞지 않아 10분 동안 확인을 멈춥니다. 잠시 후 다시 시도해 주세요.")

    name, nick, phone = (str(payload.get(k, "")) for k in ("name", "nickname", "phone"))
    m = mentees.authenticate(name, nick, phone)
    today = store.today_kst()
    if not m:
        store.store().set("auth_fail", key, {"times": (recent + [now])[-20:]})
        store.store().increment("stats", today, "auth_fail")
        await asyncio.sleep(0.8)
        raise HTTPException(401, "입력하신 성명·닉네임·전화번호가 명단과 일치하지 않습니다. 세 가지를 다시 확인해 주세요.")

    if mentees.is_test(m["id"]):
        mentees.create_test_account()  # 시험용 계정은 접속할 때마다 최신 가상 내역으로 맞춤
    if not mentees.is_test(m["id"]):  # 시험용 계정 접속은 운영 통계에서 뺌
        store.store().increment("stats", today, "logins")
    conv_id = chat.start_conversation(m["id"], ip)
    sess = read_session(request)
    sess.update({"m": m["id"], "c": conv_id, "ut": int(now)})
    resp = JSONResponse({"ok": True})
    write_session(resp, sess, request)
    return resp


def current_user(request: Request) -> dict:
    s = read_session(request)
    if not s.get("m") or time.time() - float(s.get("ut", 0)) > settings.session_hours * 3600:
        raise HTTPException(401, "본인 확인이 필요합니다.")
    if not mentees.get_mentee(s["m"]):
        raise HTTPException(401, "본인 확인이 필요합니다.")  # 명단이 바뀐 경우
    return s


@app.post("/api/logout")
async def user_logout(request: Request):
    s = read_session(request)
    for k in ("m", "c", "ut"):
        s.pop(k, None)
    resp = JSONResponse({"ok": True})
    write_session(resp, s, request)
    return resp


@app.get("/api/me")
async def me(user: dict = Depends(current_user)):
    d = mentees.get_disallowance(user["m"])
    s = store.settings_all()
    return {
        "test": mentees.is_test(user["m"]),
        "name": d["성함"],
        "nickname": d["닉네임"],
        "count": d["불인정_건수"],
        "total": d["불인정_합계"],
        "items": d["내역"],
        "welcome": s["welcome"],
        "contact": s["contact"],
        "history": chat.history(user["c"]),
    }


@app.post("/api/chat")
async def chat_api(payload: dict, request: Request, user: dict = Depends(current_user)):
    try:
        answer = await chat.ask(user["c"], user["m"], str(payload.get("message", "")), _ip(request))
    except chat.ChatError as e:
        raise HTTPException(e.status, str(e))
    return {"answer": answer}


@app.get("/api/public-config")
async def public_config():
    s = store.settings_all()
    return {"org_name": s["org_name"], "program_name": s["program_name"], "enabled": s["chatbot_enabled"], "contact": s["contact"],
            "mode": "ai" if chat.use_ai() else "guide"}


# ====================================================================== AI 심층진단(공개 페이지 /idea)
def _same_site(request: Request) -> None:
    # 다른 웹사이트가 이 주소를 몰래 부르지 못하게 함
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        raise HTTPException(403, "허용되지 않은 요청입니다.")


@app.exception_handler(idea.IdeaError)
async def _idea_error(_: Request, e: idea.IdeaError):
    return JSONResponse({"message": str(e), "detail": str(e)}, status_code=e.status)


# 비밀번호 계산이 다른 요청을 막지 않도록 아래 주소는 별도 스레드에서 처리함(async를 쓰지 않음)
@app.get("/api/idea/info")
def idea_info():
    return idea.info()


@app.post("/api/idea/submit", dependencies=[Depends(_same_site)])
def idea_submit(payload: dict, request: Request):
    return idea.submit(payload.get("nickname"), payload.get("password"), payload.get("idea"), payload.get("agree"), _ip(request))


@app.post("/api/idea/results", dependencies=[Depends(_same_site)])
def idea_results(payload: dict, request: Request):
    return idea.results(payload.get("nickname"), payload.get("password"), _ip(request))


@app.post("/api/idea/remove", dependencies=[Depends(_same_site)])
def idea_remove(payload: dict, request: Request):
    return idea.remove_mine(payload.get("nickname"), payload.get("password"), payload.get("id"), _ip(request))


# ====================================================================== 관리자 인증
def _hash_pw(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()


def _check_admin_password(pw: str) -> bool:
    sec = store.secrets_all()
    if sec.get("admin_pw_hash") and sec.get("admin_pw_salt"):
        return hmac.compare_digest(_hash_pw(pw, sec["admin_pw_salt"]), sec["admin_pw_hash"])
    init = settings.initial_admin_password
    return bool(init) and hmac.compare_digest(pw, init)


def require_admin(request: Request) -> bool:
    s = read_session(request)
    if not s.get("a") or time.time() - float(s.get("at", 0)) > ADMIN_HOURS * 3600:
        raise HTTPException(401, "로그인 필요")
    return True


@app.post("/api/admin/login")
async def admin_login(payload: dict, request: Request):
    if not _check_admin_password(str(payload.get("password", ""))):
        await asyncio.sleep(1)
        raise HTTPException(401, "비밀번호가 맞지 않음")
    s = read_session(request)
    s.update({"a": 1, "at": int(time.time())})
    resp = JSONResponse({"ok": True})
    write_session(resp, s, request)
    return resp


@app.post("/api/admin/logout")
async def admin_logout(request: Request):
    s = read_session(request)
    s.pop("a", None)
    s.pop("at", None)
    resp = JSONResponse({"ok": True})
    write_session(resp, s, request)
    return resp


# ====================================================================== 관리 — 현황
def _unanswered(limit: int = 300) -> list[dict]:
    out = []
    names = {}
    for cid, r in store.store().where_gt("conversations", "unanswered", 0):
        mid = r.get("mentee_id")
        if mid not in names:
            m = mentees.get_mentee(mid) or {}
            names[mid] = (m.get("name", ""), m.get("nickname", ""))
        msgs = _loads(r.get("messages_json", "[]"))
        for i, msg in enumerate(msgs):
            if msg.get("role") == "ai" and msg.get("answer", {}).get("needs_staff") and i > 0:
                out.append({"conv_id": cid, "name": names[mid][0], "nickname": names[mid][1], "test": mentees.is_test(mid), "question": msgs[i - 1].get("text", ""), "at": msg.get("at", "")})
    out.sort(key=lambda x: x["at"], reverse=True)
    return out[:limit]


def _loads(s: str) -> list:
    try:
        return json.loads(s or "[]")
    except ValueError:
        return []


@app.get("/api/admin/overview", dependencies=[Depends(require_admin)])
async def overview():
    st = store.store().get("stats", store.today_kst()) or {}
    return {
        "today": store.today_kst(),
        "logins_today": st.get("logins", 0),
        "auth_fail_today": st.get("auth_fail", 0),
        "questions_today": st.get("questions", 0),
        "unanswered": len(_unanswered()),
        "kb_docs": len(knowledge.list_docs()),
        "mentees": mentees.stats(),
        "chatbot_enabled": store.setting("chatbot_enabled"),
        "idea_wait": idea.waiting(),
    }


@app.get("/api/admin/doctor", dependencies=[Depends(require_admin)])
async def doctor():
    checks = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    if chat.use_ai():
        key = await openai_api.check_key()
        add("답변 방식: AI(OpenAI)", key["ok"], key["detail"] if key["ok"] else f"{key['detail']} — 그동안은 가이드 조문 안내로 답함")
    else:
        why = "관리자 설정" if store.setting("answer_mode") == "guide" else "OpenAI 키 없음"
        add("답변 방식: 가이드 조문 안내(AI 없음)", True, f"{why} — 명단의 사유·근거와 가이드 원문으로 답함, 비용 없음")
    changed = bool(store.secrets_all().get("admin_pw_hash"))
    add("관리자 비밀번호 변경", changed, "설정에서 처음 받은 비밀번호를 바꿔 주세요" if not changed else "")
    docs = knowledge.list_docs()
    add("가이드 자료", bool(docs), f"{len(docs)}개 파일" if docs else "자료 탭에서 가이드를 올려 주세요")
    stt = mentees.stats()
    add("불인정 내역 명단", stt["people"] > 0, f"{stt['people']}명 · {stt['items']}건 · {stt['total']}")
    if stt["people"]:
        add("본인 확인 정보", stt["missing_auth"] == 0, "모두 갖춤" if not stt["missing_auth"] else f"닉네임·전화번호가 빠진 {stt['missing_auth']}명은 접속 불가")
    return checks


# ====================================================================== 관리 — 자료
@app.get("/api/admin/kb", dependencies=[Depends(require_admin)])
async def kb_list():
    return knowledge.list_docs()


@app.post("/api/admin/kb/upload", dependencies=[Depends(require_admin)])
async def kb_upload(files: list[UploadFile] = File(...)):
    results = []
    for f in files:
        data = await f.read()
        try:
            results.append({"ok": True, **(await knowledge.ingest(f.filename or "파일", data))})
        except Exception as e:  # noqa: BLE001
            results.append({"ok": False, "filename": f.filename, "error": str(e)})
    return results


@app.delete("/api/admin/kb/{doc_id}", dependencies=[Depends(require_admin)])
async def kb_delete(doc_id: str):
    knowledge.delete_doc(doc_id)
    return {"ok": True}


@app.post("/api/admin/kb/search", dependencies=[Depends(require_admin)])
async def kb_search(payload: dict):
    return await knowledge.search(str(payload.get("query", "")), k=5)


@app.post("/api/admin/mentees/upload", dependencies=[Depends(require_admin)])
async def mentees_upload(file: UploadFile = File(...), replace: str = Form("1")):
    data = await file.read()
    try:
        res = mentees.import_disallowances(file.filename or "", data, replace=replace == "1")
    except ValueError as e:
        raise HTTPException(400, str(e))
    chat._states.clear()
    return {"ok": True, **res}


@app.get("/api/admin/test-account", dependencies=[Depends(require_admin)])
async def test_account_get():
    return mentees.get_test_account()


@app.post("/api/admin/test-account", dependencies=[Depends(require_admin)])
async def test_account_create():
    res = mentees.create_test_account()
    chat._states.clear()
    return {"ok": True, **res}


@app.delete("/api/admin/test-account", dependencies=[Depends(require_admin)])
async def test_account_delete():
    mentees.delete_test_account()
    chat._states.clear()
    return {"ok": True}


@app.get("/api/admin/mentees/last-import", dependencies=[Depends(require_admin)])
async def mentees_last_import():
    return mentees.last_import() or {}


@app.get("/api/admin/mentees", dependencies=[Depends(require_admin)])
async def mentees_list(q: str = ""):
    return mentees.list_all(q)[:500]


@app.get("/api/admin/mentees/{mid}", dependencies=[Depends(require_admin)])
async def mentee_detail(mid: str):
    return mentees.get_disallowance(mid)


@app.get("/api/admin/templates/disallowance.xlsx", dependencies=[Depends(require_admin)])
async def template_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "불인정내역"
    ws.append(["성명", "닉네임", "전화번호", "불인정항목", "사용일", "불인정금액", "불인정사유", "근거조문", "비고"])
    ws.append(["홍길동", "길동이", "010-1234-5678", "노트북 구입", "2026-10-15", 1290000, "자산성 물품 구입", "가이드 27쪽", ""])
    ws.append(["홍길동", "길동이", "010-1234-5678", "카페 음료", "2026-10-20", 18000, "클린카드 제한업종", "가이드 25쪽", ""])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E79")
    for col, w in zip("ABCDEFGHI", (10, 12, 15, 22, 12, 12, 26, 16, 12)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return Response(
        buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''disallowance_template.xlsx"},
    )


# ====================================================================== 관리 — 상담 기록
@app.get("/api/admin/conversations", dependencies=[Depends(require_admin)])
async def conversations(limit: int = 100, q: str = ""):
    rows = []
    names: dict = {}
    for cid, r in store.store().recent("conversations", "last_at", 400):
        if not r.get("turns"):
            continue
        mid = r.get("mentee_id")
        if mid not in names:
            m = mentees.get_mentee(mid) or {}
            names[mid] = (m.get("name", ""), m.get("nickname", ""))
        msgs = _loads(r.get("messages_json", "[]"))
        if q and q not in names[mid][0] and q not in names[mid][1] and q not in r.get("messages_json", ""):
            continue
        rows.append(
            {
                "id": cid,
                "started_at": r.get("started_at"),
                "last_at": r.get("last_at"),
                "turns": r.get("turns", 0),
                "unanswered": r.get("unanswered", 0),
                "name": names[mid][0],
                "nickname": names[mid][1],
                "test": mentees.is_test(mid),
                "first_question": next((m["text"] for m in msgs if m.get("role") == "user"), ""),
            }
        )
        if len(rows) >= min(limit, 300):
            break
    return rows


@app.get("/api/admin/conversations/{cid}", dependencies=[Depends(require_admin)])
async def conversation_detail(cid: str):
    r = chat.conversation(cid)
    if not r:
        raise HTTPException(404)
    m = mentees.get_mentee(r.get("mentee_id")) or {}
    return {
        "id": cid,
        "started_at": r.get("started_at"),
        "last_at": r.get("last_at"),
        "turns": r.get("turns", 0),
        "unanswered": r.get("unanswered", 0),
        "name": m.get("name", ""),
        "nickname": m.get("nickname", ""),
        "messages": _loads(r.get("messages_json", "[]")),
    }


@app.get("/api/admin/unanswered", dependencies=[Depends(require_admin)])
async def unanswered():
    return _unanswered()


# ====================================================================== 관리 — 설정
EDITABLE = ("chatbot_enabled", "org_name", "program_name", "welcome", "notice", "contact", "answer_mode",
            "idea_enabled", "idea_daily_limit", "idea_wait_hours")


@app.get("/api/admin/settings", dependencies=[Depends(require_admin)])
async def get_settings(request: Request):
    s = store.settings_all()
    key = openai_api.api_key()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    return {k: s.get(k) for k in EDITABLE} | {
        "chat_url": f"https://{host}/" if host and "localhost" not in host and "127.0.0.1" not in host else str(request.base_url),
        "text_model": settings.text_model,
        "openai_key_set": bool(key),
        "openai_key_hint": (key[:7] + "…" + key[-4:]) if len(key) > 12 else "",
        "uses_ai": chat.use_ai(),
        "idea_used_today": idea.used_today(),
    }


@app.post("/api/admin/settings", dependencies=[Depends(require_admin)])
async def save_settings(payload: dict):
    vals = {k: v for k, v in payload.items() if k in EDITABLE}
    if "answer_mode" in vals and vals["answer_mode"] not in ("auto", "guide"):
        vals.pop("answer_mode")
    for k, low, high in (("idea_daily_limit", 0, 1000), ("idea_wait_hours", 1, 336)):
        if k in vals:
            try:
                vals[k] = max(low, min(high, int(vals[k])))
            except (TypeError, ValueError):
                vals.pop(k)
    if vals:
        store.settings_update(vals)
    return {"ok": True}


@app.post("/api/admin/openai-key", dependencies=[Depends(require_admin)])
async def set_openai_key(payload: dict):
    key = str(payload.get("key", "")).strip()
    if key and not key.startswith("sk-"):
        raise HTTPException(400, "OpenAI API 키는 sk- 로 시작합니다.")
    store.secrets_update({"openai_api_key": key})
    return await openai_api.check_key() if key else {"ok": True, "detail": "키를 지웠습니다"}


# ====================================================================== 관리 — AI 심층진단
@app.get("/api/admin/ideas", dependencies=[Depends(require_admin)])
def ideas():
    return idea.admin_list()


@app.get("/api/admin/ideas/prompt", dependencies=[Depends(require_admin)])
def ideas_prompt(id: str = ""):
    return idea.review_prompt(id)


@app.post("/api/admin/ideas/import", dependencies=[Depends(require_admin)])
def ideas_import(payload: dict):
    return idea.import_results(payload.get("text"))


@app.post("/api/admin/ideas/publish", dependencies=[Depends(require_admin)])
def ideas_publish(payload: dict):
    ids = payload.get("ids")
    return idea.publish(ids if isinstance(ids, list) else [])


@app.post("/api/admin/ideas/{rid}", dependencies=[Depends(require_admin)])
def ideas_save(rid: str, payload: dict):
    return idea.save_result(rid, payload)


@app.post("/api/admin/ideas/{rid}/wait", dependencies=[Depends(require_admin)])
def ideas_wait(rid: str):
    return idea.back_to_wait(rid)


@app.delete("/api/admin/ideas/{rid}", dependencies=[Depends(require_admin)])
def ideas_delete(rid: str):
    return idea.admin_delete(rid)


@app.post("/api/admin/password", dependencies=[Depends(require_admin)])
async def change_password(payload: dict):
    cur, new = str(payload.get("current", "")), str(payload.get("new", ""))
    if not _check_admin_password(cur):
        raise HTTPException(400, "현재 비밀번호가 맞지 않습니다.")
    if len(new) < 8:
        raise HTTPException(400, "새 비밀번호는 8자 이상으로 정해 주세요.")
    _set_admin_password(new)
    return {"ok": True}


def _set_admin_password(new: str) -> None:
    salt = pysecrets.token_hex(16)
    store.secrets_update({"admin_pw_hash": _hash_pw(new, salt), "admin_pw_salt": salt})


# 비밀번호를 잊었을 때 — 확인 코드를 DB에만 적어 두고 화면에는 보여 주지 않음.
# Firebase 콘솔에 들어갈 수 있는 프로젝트 소유자만 코드를 읽을 수 있으므로 본인 확인이 됨
RESET_DOC, RESET_MIN, RESET_TRY = "password_reset", 30, 30


def _reset_rec() -> dict | None:
    r = store.store().get("config", RESET_DOC)
    return r if r and time.time() - float(r.get("ts") or 0) < RESET_MIN * 60 else None


@app.post("/api/admin/reset/start", dependencies=[Depends(_same_site)])
def reset_start():
    if not _reset_rec():  # 유효한 코드가 있으면 그대로 둠(다른 사람이 눌러 코드를 바꿔 버리지 못하게 함)
        code = "".join(pysecrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(12))
        store.store().set("config", RESET_DOC, {"code": "-".join((code[:4], code[4:8], code[8:])), "ts": time.time(), "tries": 0,
                                                "expires_at": store.kst_after(RESET_MIN * 60)})
    pid = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCLOUD_PROJECT") or "yutech-moduui-chat"
    return {"url": f"https://console.firebase.google.com/project/{pid}/firestore/databases/-default-/data/~2Fconfig~2F{RESET_DOC}", "minutes": RESET_MIN}


@app.post("/api/admin/reset/finish", dependencies=[Depends(_same_site)])
def reset_finish(payload: dict):
    code = "".join(ch for ch in str(payload.get("code", "")).upper() if ch.isalnum())
    new = str(payload.get("new", ""))
    if len(new) < 8:
        raise HTTPException(400, "새 비밀번호는 8자 이상으로 정해 주세요.")
    if not _reset_rec():
        raise HTTPException(400, "확인 코드의 유효 시간이 지났습니다. 코드를 다시 만들어 주세요.")
    store.store().increment("config", RESET_DOC, "tries")  # 먼저 세고 비교함
    r = _reset_rec() or {}
    if int(r.get("tries") or 0) > RESET_TRY:
        raise HTTPException(429, f"확인 코드를 여러 번 잘못 입력했습니다. {RESET_MIN}분 뒤에 코드를 다시 만들어 주세요.")
    if not r.get("code") or not hmac.compare_digest(code, r["code"].replace("-", "")):
        raise HTTPException(400, "확인 코드가 맞지 않습니다.")
    _set_admin_password(new)
    store.store().delete("config", RESET_DOC)
    return {"ok": True}


@app.get("/api/health")
async def health():
    return {"ok": True}


# ====================================================================== 내 PC 시험 실행용 화면(Firebase에서는 Hosting이 맡음)
PUBLIC = ROOT_DIR / "public"
if (PUBLIC / "index.html").exists() and not store.running_in_cloud():
    from fastapi.staticfiles import StaticFiles

    app.mount("/static", StaticFiles(directory=PUBLIC / "static"), name="static")

    @app.get("/")
    async def _index():
        return FileResponse(PUBLIC / "index.html")

    @app.get("/idea")
    async def _idea():
        return FileResponse(PUBLIC / "idea.html")

    @app.get("/fonts/{name}")
    async def _font(name: str):
        p = (PUBLIC / "fonts" / name).resolve()
        if p.parent != (PUBLIC / "fonts").resolve() or not p.exists():
            raise HTTPException(404)
        return FileResponse(p)

    @app.get("/img/{name}")
    async def _img(name: str):
        p = (PUBLIC / "img" / name).resolve()
        if p.parent != (PUBLIC / "img").resolve() or not p.exists():
            raise HTTPException(404)
        return FileResponse(p)

    @app.get("/admin")
    async def _admin():
        return FileResponse(PUBLIC / "admin.html")

    @app.get("/{name}.webmanifest")
    async def _manifest(name: str):
        return FileResponse(PUBLIC / f"{name}.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js")
    async def _sw():
        return FileResponse(PUBLIC / "sw.js", media_type="application/javascript")

    @app.get("/chat")
    async def _chat():
        return RedirectResponse("/")
