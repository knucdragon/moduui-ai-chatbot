"""상담 대화 — 질문을 받아 가이드 조문 원문 + 차근차근 설명 형태의 답을 만듦."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

from . import guide_answer, knowledge, mentees, openai_api, store
from .citations import match_quote
from .config import settings
from .prompts import ANSWER_SCHEMA, NOTICE_ID, SEARCH_TOOL, build_instructions, notice_passage

log = logging.getLogger("chat")

DEADLINE_SEC = 52  # Firebase Hosting은 60초가 넘으면 끊으므로 그 전에 마무리
NO_BASIS = "가이드에서 이 질문의 근거 조문을 정확히 찾지 못했습니다. 잘못 안내드리지 않도록 담당자에게 확인해 주세요."


@dataclass
class ConvState:
    conv_id: str
    mentee_id: str
    prev_id: str | None = None
    evidence: list[dict] = field(default_factory=list)
    seen: dict[str, dict] = field(default_factory=dict)  # 근거 번호 → 원문
    kb_ver: int = -1


_states: dict[str, ConvState] = {}
_ip_hits: dict[str, deque] = defaultdict(deque)


class ChatError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- 대화 시작·상태
async def find_evidence(mentee_id: str) -> list[dict]:
    """불인정 항목마다 관련 조문을 미리 찾아 둠."""
    found: dict[str, dict] = {}
    for it in mentees.get_disallowance(mentee_id).get("내역", []):
        q = " ".join(x for x in (it.get("항목"), it.get("사유"), it.get("근거")) if x)
        if not q:
            continue
        for hit in await knowledge.search(q, k=2, focus_chars=900, focus_ratio=0.5):
            found.setdefault(hit["id"], {"id": hit["id"], "출처": hit["출처"], "내용": hit["내용"]})
    return list(found.values())[:8]


def start_conversation(mentee_id: str, ip: str) -> str:
    now = store.now_kst()
    return store.store().add(
        "conversations",
        {"mentee_id": mentee_id, "started_at": now, "last_at": now, "messages_json": "[]", "turns": 0,
         "unanswered": 0, "ip": ip, "prev_id": None},
    )


async def _state(conv_id: str, mentee_id: str) -> ConvState:
    st = _states.get(conv_id)
    kb_ver = int(store.setting("kb_version") or 0)
    if st is None or st.mentee_id != mentee_id or st.kb_ver != kb_ver:
        prev = st.prev_id if st and st.mentee_id == mentee_id else None
        st = ConvState(conv_id=conv_id, mentee_id=mentee_id, prev_id=prev, kb_ver=kb_ver)
        st.evidence = await find_evidence(mentee_id)
        for p in st.evidence:
            st.seen[p["id"]] = p
        _states[conv_id] = st
    nt = notice_passage()
    if nt:
        st.seen[NOTICE_ID] = nt
    return st


def conversation(conv_id: str) -> dict | None:
    return store.store().get("conversations", str(conv_id))


def history(conv_id: str) -> list[dict]:
    row = conversation(conv_id)
    try:
        return json.loads(row.get("messages_json") or "[]") if row else []
    except json.JSONDecodeError:
        return []


def _rate_check(ip: str) -> None:
    q = _ip_hits[ip]
    now = time.time()
    while q and now - q[0] > 600:
        q.popleft()
    if len(q) >= settings.chat_rate_per_10min:
        raise ChatError("질문이 너무 많습니다. 잠시 후 다시 시도해 주세요.", 429)
    q.append(now)


# ---------------------------------------------------------------- 답변 정리(조문 원문 대조)
def render(st: ConvState, data: dict) -> dict:
    contact = str(store.setting("contact") or "")
    cites = []
    for c in data.get("citations", []) or []:
        pid = str(c.get("passage_id", "")).strip().strip("[]").strip()
        p = st.seen.get(pid) or knowledge.get_passage(pid)
        if not p:
            log.info("없는 근거 번호 %s — 인용 제외", pid)
            continue
        m = match_quote(p["내용"], str(c.get("quote", "")))
        if not m:
            log.info("원문과 다른 인용 — 제외(%s)", pid)
            continue
        if any(x["text"] == m["text"] for x in cites):
            continue
        cites.append({"id": pid, "source": p["출처"], "text": m["text"], "exact": m["exact"]})

    kind = data.get("kind", "일반")
    out = {
        "kind": kind,
        "intro": str(data.get("intro", "")).strip(),
        "citations": cites,
        "steps": [str(s).strip() for s in (data.get("steps") or []) if str(s).strip()],
        "conclusion": str(data.get("conclusion", "")).strip(),
        "next_action": str(data.get("next_action", "")).strip(),
        "needs_staff": bool(data.get("needs_staff")),
    }
    # 설명형 답변인데 확인된 조문이 하나도 없으면 설명을 내보내지 않음
    if kind in ("불인정_설명", "규정_안내") and not cites:
        out.update(kind="답변_불가", intro=NO_BASIS, steps=[], conclusion="", next_action="", needs_staff=True)
    if kind == "답변_불가" and not out["intro"]:
        out["intro"] = NO_BASIS
    if out["kind"] == "답변_불가":
        out["needs_staff"] = True
    if out["needs_staff"]:
        out["contact"] = contact
    return out


def _parse(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 혹시 JSON이 아니면 일반 답변으로 취급(조문 인용 없음)
        return {"kind": "일반", "intro": text.strip()[:1500], "citations": [], "steps": [], "conclusion": "", "next_action": "", "needs_staff": False}


# ---------------------------------------------------------------- 질문 처리
def use_ai() -> bool:
    """AI로 답할지 — 관리자가 '조문 안내만'으로 정했거나 OpenAI 키가 없으면 AI 없이 답함."""
    return store.setting("answer_mode") != "guide" and bool(openai_api.api_key())


async def _generate(st: ConvState, instructions: str, next_input: list[dict]) -> dict | None:
    text_format = {"format": {"type": "json_schema", "name": "guide_answer", "schema": ANSWER_SCHEMA, "strict": True}}
    for _ in range(settings.max_tool_rounds + 1):
        body = {"instructions": instructions, "input": next_input, "tools": [SEARCH_TOOL], "text": text_format, "store": True}
        if st.prev_id:
            body["previous_response_id"] = st.prev_id
        resp = await openai_api.create_response(body)
        st.prev_id = resp.get("id")
        calls = [o for o in resp.get("output", []) if o.get("type") == "function_call"]
        if not calls:
            return _parse(openai_api.response_text(resp))
        next_input = []
        for c in calls:
            try:
                q = json.loads(c.get("arguments") or "{}").get("query", "")
            except json.JSONDecodeError:
                q = ""
            hits = await knowledge.search(str(q), k=4, focus_chars=900, focus_ratio=0.5)
            for h in hits:
                st.seen[h["id"]] = {"id": h["id"], "출처": h["출처"], "내용": h["내용"]}
            out = {"found": bool(hits), "results": [{"id": h["id"], "출처": h["출처"], "내용": h["내용"]} for h in hits]}
            if not hits:
                out["message"] = "가이드에서 찾지 못함 — 추측하지 말고 답변_불가로 답할 것"
            next_input.append({"type": "function_call_output", "call_id": c["call_id"], "output": json.dumps(out, ensure_ascii=False)})
    return None


async def ask(conv_id: str, mentee_id: str, message: str, ip: str) -> dict:
    if not store.setting("chatbot_enabled"):
        raise ChatError("지금은 AI 상담을 운영하지 않습니다.", 503)
    message = (message or "").strip()[:1000]
    if not message:
        raise ChatError("질문을 입력해 주세요.")
    row = conversation(conv_id)
    if not row or str(row.get("mentee_id")) != str(mentee_id):
        raise ChatError("상담 정보가 없습니다. 다시 본인 확인을 해 주세요.", 401)
    if int(row.get("turns") or 0) >= settings.chat_max_turns:
        raise ChatError("상담이 길어졌습니다. 다시 본인 확인 후 새로 시작해 주세요.", 429)
    _rate_check(ip)

    msgs = json.loads(row.get("messages_json") or "[]")
    st = _states.get(conv_id)
    answer = None
    if use_ai():
        try:
            answer = await _ask_ai(conv_id, mentee_id, message, row, msgs)
        except ChatError as e:
            if e.status not in (503, 504):
                raise
            log.warning("AI 답변 실패 — 조문 안내로 바꿔 답함: %s", e)
        except Exception as e:  # 키 만료·한도 초과 등 무엇이든 AI가 안 되면 조문 안내로
            log.exception("AI 답변 오류 — 조문 안내로 바꿔 답함: %s", e)
    if answer is None:
        answer = await guide_answer.answer(mentee_id, message)
    st = _states.get(conv_id) or st

    now = store.now_kst()
    msgs.append({"role": "user", "text": message, "at": now})
    msgs.append({"role": "ai", "answer": answer, "at": now})
    store.store().set(
        "conversations",
        conv_id,
        {
            "messages_json": json.dumps(msgs, ensure_ascii=False),
            "last_at": now,
            "turns": int(row.get("turns") or 0) + 1,
            "unanswered": int(row.get("unanswered") or 0) + (1 if answer["needs_staff"] else 0),
            "prev_id": st.prev_id if st else row.get("prev_id"),
        },
        merge=True,
    )
    if not mentees.is_test(mentee_id):  # 시험용 계정 질문은 운영 통계에서 뺌
        store.store().increment("stats", store.today_kst(), "questions")
    return answer


async def _ask_ai(conv_id: str, mentee_id: str, message: str, row: dict, msgs: list[dict]) -> dict:
    st = await _state(conv_id, mentee_id)
    if not st.prev_id and row.get("prev_id"):
        st.prev_id = row["prev_id"]  # 다른 서버(인스턴스)에서 이어지는 대화
    instructions = build_instructions(mentee_id, st.evidence)

    next_input: list[dict] = []
    if not st.prev_id and msgs:
        recent = []
        for m in msgs[-6:]:
            if m["role"] == "user":
                recent.append(f"도전자: {m['text']}")
            else:
                a = m.get("answer", {})
                recent.append(f"상담원: {a.get('intro', '')} {a.get('conclusion', '')}".strip())
        next_input.append({"role": "user", "content": "[앞선 대화]\n" + "\n".join(recent)})
    next_input.append({"role": "user", "content": message})

    try:
        data = await asyncio.wait_for(_generate(st, instructions, next_input), timeout=DEADLINE_SEC)
    except asyncio.TimeoutError:
        st.prev_id = None
        raise ChatError("답변을 만드는 데 시간이 오래 걸리고 있습니다. 질문을 조금 짧게 나눠서 다시 해 주세요.", 504)
    except openai_api.ModelUnavailable as e:
        log.error("답변 생성 실패: %s", e)
        st.prev_id = None
        raise ChatError("지금 AI 답변이 원활하지 않습니다. 잠시 후 다시 시도해 주세요.", 503)

    if data is None:
        data = {"kind": "답변_불가", "intro": "", "citations": [], "steps": [], "conclusion": "", "next_action": "", "needs_staff": True}
    return render(st, data)
