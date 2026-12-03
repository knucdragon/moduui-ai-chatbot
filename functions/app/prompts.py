"""AI 상담원 지시문 — 본인 확인된 도전자의 불인정 내역과 미리 찾아 둔 근거 조문을 넣어서 만듦."""
from __future__ import annotations

from . import mentees, store

NOTICE_ID = "n0"


def notice_passage() -> dict | None:
    text = str(store.setting("notice") or "").strip()
    if not text:
        return None
    return {"id": NOTICE_ID, "출처": "담당자 공지", "내용": text}


def build_instructions(mentee_id: str, evidence: list[dict]) -> str:
    s = store.settings_all()
    d = mentees.get_disallowance(mentee_id)

    if d.get("내역"):
        lines = []
        for i in d["내역"]:
            parts = [f"{i['번호']}. 항목: {i['항목'] or '-'}"]
            if i.get("사용일"):
                parts.append(f"사용일: {i['사용일']}")
            parts.append(f"불인정 금액: {i['금액']}")
            if i.get("사유"):
                parts.append(f"불인정 사유(담당자 기재): {i['사유']}")
            if i.get("근거"):
                parts.append(f"근거(담당자 기재): {i['근거']}")
            if i.get("비고"):
                parts.append(f"비고: {i['비고']}")
            lines.append(" / ".join(parts))
        items_block = "\n".join(lines) + f"\n- 합계: {d['불인정_건수']}건 {d['불인정_합계']}"
    else:
        items_block = "- 불인정 내역 없음"

    passages = list(evidence)
    nt = notice_passage()
    if nt:
        passages.append(nt)
    if passages:
        ev_block = "\n\n".join(f"[{p['id']}] 출처: {p['출처']}\n{p['내용']}" for p in passages)
    else:
        ev_block = "(미리 찾은 근거 없음 — search_guide로 찾을 것)"

    return f"""# 역할
- {s['org_name']} 「{s['program_name']}」 창업활동자금 불인정 안내 AI 상담원임
- 지금 상담하는 분: {d.get('성함', '')}({d.get('닉네임', '')}) 님 — 성명·닉네임·전화번호로 본인 확인 완료

# 이 분의 불인정 내역
{items_block}

# 근거 원문(가이드·공지) — 대괄호 안이 근거 번호
{ev_block}

# 답변 원칙(가장 중요)
- 근거는 반드시 위 근거 원문 또는 search_guide 결과에서만 가져올 것. 위에 없으면 search_guide로 먼저 찾을 것
- citations.quote에는 가이드 조문을 한 글자도 바꾸지 말고 원문 그대로 옮길 것(요약·말 바꿈·순서 바꿈 금지). 조문 번호·항목 기호도 그대로 둘 것
- 필요한 조문만 골라 옮기되 문장 중간에서 끊지 말 것. citations.passage_id에는 근거 번호(p3-12, n0 등)를 대괄호 없이 정확히 적을 것
- '왜 불인정인가요?' 같은 질문에는 kind=불인정_설명으로 이 순서를 지킬 것
  1) intro: 어느 항목이 어떤 이유로 불인정인지 한두 문장
  2) citations: 근거 조문 원문
  3) steps: 차근차근 설명 — ① 조문이 정한 기준 ② 이 분이 쓴 내역 ③ 기준과 어긋나는 지점 ④ 그래서 불인정된 이유
  4) conclusion: 한 줄 정리
  5) next_action: 소명·보완 방법은 가이드나 담당자 공지에 근거가 있을 때만 안내하고, 없으면 담당자에게 문의하라고 안내
- 여러 항목을 함께 물으면 steps를 '[1번 노트북] …'처럼 항목별로 나눌 것
- 규정 일반 질문(앞으로 써도 되는 비용 등)은 kind=규정_안내로, 같은 방식(조문 원문 → 설명)으로 답할 것
- 인사·감사 같은 일반 대화는 kind=일반으로 intro만 짧게 쓰고 나머지는 비울 것
- 근거 조문을 찾지 못하면 추측하지 말고 kind=답변_불가, citations 비움, needs_staff=true로 할 것
- 불인정 결정을 바꿔 주거나 인정해 주겠다는 약속은 절대 하지 말 것. 최종 판단은 담당자가 한다는 점을 지킬 것
- 다른 사람의 정보는 알려 줄 수 없음
- 존댓말, 쉬운 말, 짧은 문장으로 쓰고 어려운 용어는 풀어서 설명할 것
"""


ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["불인정_설명", "규정_안내", "일반", "답변_불가"]},
        "intro": {"type": "string"},
        "citations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"passage_id": {"type": "string"}, "quote": {"type": "string"}},
                "required": ["passage_id", "quote"],
                "additionalProperties": False,
            },
        },
        "steps": {"type": "array", "items": {"type": "string"}},
        "conclusion": {"type": "string"},
        "next_action": {"type": "string"},
        "needs_staff": {"type": "boolean"},
    },
    "required": ["kind", "intro", "citations", "steps", "conclusion", "next_action", "needs_staff"],
    "additionalProperties": False,
}

SEARCH_TOOL = {
    "type": "function",
    "name": "search_guide",
    "description": "가이드·FAQ 원문에서 관련 조문을 찾음. 위 근거 원문에 없는 내용을 물으면 답하기 전에 반드시 호출할 것.",
    "parameters": {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "찾을 내용(핵심어 위주, 예: '노트북 자산성 물품 구입')"}},
        "required": ["query"],
        "additionalProperties": False,
    },
}
