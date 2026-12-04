"""AI 없이 답하기 — 명단(항목·금액·사유·근거)과 가이드 조문 검색 결과를 정해진 틀에 채워 답을 만듦.

OpenAI 키가 없거나, 관리자가 '조문 안내만'으로 정했거나, AI 호출이 실패하면 이 방식으로 답함.
답 모양은 AI 답과 같음(intro·citations·steps·conclusion·next_action) — 화면은 그대로 씀.
"""
from __future__ import annotations

import re

from . import knowledge, mentees, store
from .prompts import notice_passage

NO_BASIS = "가이드에서 이 질문과 맞는 조문을 찾지 못했습니다. 잘못 안내드리지 않도록 담당자에게 확인해 주세요."
GREET_RE = re.compile(r"안녕|감사|고마|수고")
WHY_RE = re.compile(r"왜|불인정|안\s*되|안\s*돼|인정\s*안|부적정|이유|안\s*된")
ALL_RE = re.compile(r"항목\s*별|전체|모두|전부|모든|각각|하나씩")
NUM_RE = re.compile(r"(\d{1,3})\s*번")
APPEAL_RE = re.compile(r"소명|이의\s*제기|이의신청|보완|회신|제출|기한|마감|언제까지")
ALLOWED_RE = re.compile(r"써도|사용해도|사용할\s*수|쓸\s*수|가능한\s*비용|어떤\s*비용|사용\s*가능|집행\s*가능|살\s*수|구입할\s*수|구매할\s*수")
ITEM_STOP = {"구입", "구매", "결제", "비용", "사용", "지출", "집행", "건", "내역"}


def _cite(hit: dict) -> dict:
    return {"id": hit["id"], "source": hit["출처"], "text": hit["내용"], "exact": True}


def _flat(s: str) -> str:
    return re.sub(r"\s", "", s or "")


def _relevant(hits: list[dict], query: str) -> list[dict]:
    """찾은 조각 가운데 질문의 낱말이 실제로 들어 있는 것만 남김."""
    terms = knowledge._terms(query)
    out = []
    for h in hits:
        body = _flat(h["내용"])
        if any(t in body for t in terms):
            out.append(h)
    return out


def _coverage(text: str, terms: list[str]) -> float:
    if not terms:
        return 0.0
    body = _flat(text)
    return sum(1 for t in terms if t in body) / len(terms)


async def item_evidence(it: dict, k: int = 2) -> list[dict]:
    """불인정 항목 하나의 근거 조문 — 담당자가 적은 근거(제n조·쪽)를 먼저, 없으면 사유·항목으로 검색."""
    basis = it.get("근거") or ""
    reason = it.get("사유") or ""
    found = knowledge.find_by_reference(basis, f"{reason} {it.get('항목') or ''}") if basis else []
    if found:
        return found[:k]  # 담당자가 적은 쪽·조문으로 찾았으면 그것만 보여 줌
    if len(found) < k:
        q = " ".join(x for x in (reason, it.get("항목"), basis) if x)
        if q.strip():
            hits = await knowledge.search(q, k=6, focus_chars=600, focus_ratio=0.75)
            hits = _relevant(hits, reason or q) or _relevant(hits, q)
            # 사유·근거의 낱말이 조각 전체에 많이 들어 있을수록 앞으로(검색 점수와 함께 봄)
            rt, bt = knowledge._terms(reason), knowledge._terms(basis)
            hits.sort(key=lambda h: -(h["점수"] + 0.6 * _coverage(knowledge.chunk_text(h["id"]), rt)
                                      + 0.6 * _coverage(knowledge.chunk_text(h["id"]), bt)))
            for h in hits:
                # 근거 쪽·조문으로 이미 찾았으면, 사유 낱말이 절반 넘게 든 조문만 더 붙임
                if found and _coverage(knowledge.chunk_text(h["id"]), rt) < 0.5:
                    continue
                if all(h["id"] != f["id"] for f in found):
                    found.append(h)
                if len(found) >= k:
                    break
    return found[:k]


def _next_action() -> str:
    nt = notice_passage()
    if nt:
        return nt["내용"]
    return "다른 사정이나 추가 증빙이 있으면 담당자에게 문의해 주세요."


def _item_line(it: dict) -> str:
    parts = [x for x in (it.get("사용일"), it.get("항목")) if x]
    return f"{' '.join(parts) or '해당 내역'} — {it['금액']}"


async def explain_item(it: dict) -> dict:
    cites = [_cite(h) for h in await item_evidence(it)]
    steps = []
    if cites:
        steps.append(f"가이드 기준: 위 원문({cites[0]['source']})에 집행 기준이 이렇게 정해져 있습니다.")
    steps.append(f"해당 내역: {_item_line(it)}")
    if it.get("사유"):
        steps.append(f"검토 결과: {it['사유']}")
    if it.get("근거"):
        steps.append(f"담당자가 적은 근거: {it['근거']}")
    if it.get("비고"):
        steps.append(f"참고: {it['비고']}")
    name = it.get("항목") or "해당"
    out = {
        "kind": "불인정_설명" if cites else "일반",
        "intro": f"{it['번호']}번 「{name}」 건이 불인정된 이유를 가이드 원문과 함께 안내드립니다.",
        "citations": cites,
        "steps": steps,
        "conclusion": f"이 건의 불인정 금액은 {it['금액']}입니다.",
        "next_action": _next_action(),
        "needs_staff": not cites,
    }
    if not cites:
        out["intro"] += " 다만 가이드에서 이 건에 맞는 조문을 자동으로 찾지 못해, 담당자가 적은 사유만 보여 드립니다."
    return out


async def explain_all(d: dict) -> dict:
    items = d.get("내역", [])
    shown = items[:6]
    cites, steps = [], []
    for it in shown:
        ev = await item_evidence(it, k=1)
        for h in ev:
            if all(c["text"] != h["내용"] for c in cites):
                c = _cite(h)
                c["source"] = f"{it['번호']}번 관련 · {h['출처']}"
                cites.append(c)
        steps.append(f"{it['번호']}번 {_item_line(it)}" + (f": {it['사유']}" if it.get("사유") else ""))
    more = f" 이 중 {len(shown)}건을 먼저 보여 드립니다." if len(items) > len(shown) else ""
    return {
        "kind": "불인정_설명" if cites else "일반",
        "intro": f"불인정 내역은 {d['불인정_건수']}건, 합계 {d['불인정_합계']}입니다.{more} 항목마다 관련 가이드 원문과 검토 결과를 정리했습니다.",
        "citations": cites,
        "steps": steps,
        "conclusion": "항목별로 더 자세한 설명이 필요하면 위 목록의 '왜 불인정인가요?'를 누르거나 'n번은 왜 불인정인가요?'처럼 물어봐 주세요.",
        "next_action": _next_action(),
        "needs_staff": not cites,
    }


async def guide_search(query: str, intro: str, extra: str = "", must: tuple[str, ...] = ()) -> dict | None:
    """질문 낱말로 가이드를 찾음. 질문에 내용 낱말이 없을 때만 extra 낱말로 찾음. must가 있으면 그 말이 든 조문만."""
    own = knowledge._terms(query)
    q = " ".join(own) if own else extra  # '있나요' 같은 말끝은 빼고 내용 낱말로만 찾음
    hits = await knowledge.search(q, k=4, focus_chars=500, focus_ratio=0.75)
    hits = _relevant(hits, query if own else extra)
    if own and len(own) > 1 and not must:
        # 질문 낱말 대부분이 한 조문 안에 함께 있어야 관련 조문으로 봄('주식 투자'에 '투자'만 걸리는 경우 거름)
        cov = {h["id"]: _coverage(h["내용"], own) for h in hits}
        top = max(cov.values(), default=0)
        hits = [h for h in hits if cov[h["id"]] >= 0.5] if top >= 0.6 else []
    if must:
        hits = [h for h in hits if any(m in _flat(h["내용"]) for m in must)]
    if not hits:
        return None
    return {
        "kind": "규정_안내",
        "intro": intro,
        "citations": [_cite(h) for h in hits[:3]],
        "steps": [],
        "conclusion": "위 원문은 질문의 낱말로 가이드를 찾아 보여 드린 것입니다. 내 경우에 맞는지 판단이 어려우면 담당자에게 확인해 주세요.",
        "next_action": "",
        "needs_staff": False,
    }


def _no_basis() -> dict:
    return {"kind": "답변_불가", "intro": NO_BASIS, "citations": [], "steps": [], "conclusion": "", "next_action": "",
            "needs_staff": True}


def _pick_items(message: str, items: list[dict]) -> list[dict]:
    nums = {int(x) for x in NUM_RE.findall(message)}
    sel = [it for it in items if it["번호"] in nums]
    if sel or not WHY_RE.search(message):
        return sel
    flat = _flat(message)
    for it in items:
        terms = [t for t in knowledge._terms(it.get("항목") or "") if t not in ITEM_STOP]
        if any(t in flat for t in terms):
            sel.append(it)
    return sel


async def answer(mentee_id: str, message: str) -> dict:
    d = mentees.get_disallowance(mentee_id)
    items = d.get("내역", [])
    msg = message.strip()

    if len(msg) <= 15 and GREET_RE.search(msg):
        out = {"kind": "일반", "intro": "네, 반갑습니다. 위 불인정 내역에서 '왜 불인정인가요?'를 누르거나, '1번은 왜 불인정인가요?'처럼 물어봐 주시면 가이드 원문으로 안내드립니다.",
               "citations": [], "steps": [], "conclusion": "", "next_action": "", "needs_staff": False}
    elif sel := _pick_items(msg, items):
        out = await explain_item(sel[0]) if len(sel) == 1 else await explain_all({**d, "내역": sel, "불인정_건수": len(sel),
                                                                                    "불인정_합계": mentees.won(sum(int(re.sub(r'\D', '', i['금액']) or 0) for i in sel))})
    elif items and (ALL_RE.search(msg) or WHY_RE.search(msg)) and not ALLOWED_RE.search(msg):
        out = await explain_item(items[0]) if len(items) == 1 else await explain_all(d)
    elif WHY_RE.search(msg) and not items and not ALLOWED_RE.search(msg):
        out = {"kind": "일반", "intro": "확인된 불인정 내역이 없습니다.", "citations": [], "steps": [], "conclusion": "",
               "next_action": "", "needs_staff": False}
    elif APPEAL_RE.search(msg):
        nt = notice_passage()
        if nt:  # 소명 절차는 담당자 공지만 — 가이드의 주관기관용 이의신청 절차와 헷갈리지 않게
            out = {"kind": "규정_안내", "intro": "소명(이의신청)과 관련된 담당자 공지입니다.",
                   "citations": [{"id": nt["id"], "source": "담당자 공지", "text": nt["내용"], "exact": True}],
                   "steps": [], "conclusion": "", "next_action": "", "needs_staff": True}
        else:
            out = await guide_search(msg, "소명·보완 제출과 관련된 가이드 조문입니다.", extra="소명 이의신청 재검토",
                                     must=("소명", "이의신청", "이의제기", "재검토")) or _no_basis()
    elif ALLOWED_RE.search(msg):
        out = await guide_search(msg, "질문과 관련된 집행 기준을 가이드에서 찾았습니다. 아래 원문을 확인해 주세요.", extra="집행 가능 범위 사용 가능 비목") or _no_basis()
    else:
        out = await guide_search(msg, "질문과 관련된 가이드 조문을 찾았습니다. 아래 원문을 확인해 주세요.") or _no_basis()

    if out.get("needs_staff"):
        out["contact"] = str(store.setting("contact") or "")
    out["mode"] = "guide"
    return out
