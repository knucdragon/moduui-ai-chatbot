"""조문 원문 대조 — AI가 적은 인용문이 가이드 원문과 같은지 서버가 직접 확인함.

- 원문에 그대로 있으면 그대로 보여 줌
- 띄어쓰기·줄바꿈만 다르면 원문 기준으로 보여 줌
- 조금 다르게 옮겼으면(요약·말 바꿈) AI 문장을 버리고, 가장 비슷한 원문 문장들을 대신 보여 줌
- 비슷한 원문이 없으면 인용 자체를 뺌 → 지어낸 조문이 화면에 나갈 수 없음
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

MIN_RATIO = 0.55


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


# 줄 첫머리가 이런 기호면 새 줄(조·항·호·목, 목록 기호)로 보고, 아니면 PDF 줄바꿈으로 보고 이어 붙임
_LINE_START = re.compile(r"^(제\s*\d+\s*(조|장|절|항)|[①-⑳]|\(?\d{1,2}[.)]|[가-하][.)]|[-•○●□■◆◇※▶·◦]|<|\[)")


def _clean_display(s: str) -> str:
    s = re.sub(r"[ \t]+", " ", s or "")
    lines = [l.strip() for l in re.split(r"\s*\n\s*", s) if l.strip()]
    out: list[str] = []
    for line in lines:
        if out and not _LINE_START.match(line):
            out[-1] = out[-1] + " " + line
        else:
            out.append(line)
    return "\n".join(out).strip()


def _units(text: str) -> list[str]:
    """원문을 줄·문장 단위로 나눔(조문 번호·항목 기호 기준 유지)."""
    lines = [l.strip() for l in re.split(r"\n+", text) if l.strip()]
    out: list[str] = []
    for line in lines:
        parts = re.split(r"(?<=[.。!?])\s+", line)
        out.extend(p for p in parts if p.strip())
    return out


def match_quote(passage: str, quote: str) -> dict | None:
    """원문(passage)에서 인용문(quote)에 해당하는 부분을 찾아 원문 그대로 돌려줌."""
    q = _squash(quote)
    if not q or not passage:
        return None

    # 1) 띄어쓰기 무시하고 원문 안에 그대로 있음 → 원문 해당 부분을 잘라서 보여 줌
    src = passage
    flat_chars: list[tuple[int, str]] = [(i, ch) for i, ch in enumerate(src) if not ch.isspace()]
    flat = "".join(ch for _, ch in flat_chars)
    pos = flat.find(q)
    if pos >= 0:
        start = flat_chars[pos][0]
        end = flat_chars[pos + len(q) - 1][0] + 1
        return {"text": _clean_display(src[start:end]), "exact": True, "ratio": 1.0}

    # 2) 비슷한 연속 문장 찾기
    units = _units(passage)
    best = (0.0, "")
    for i in range(len(units)):
        joined = ""
        for j in range(i, min(i + 6, len(units))):
            joined = (joined + "\n" + units[j]).strip()
            ratio = SequenceMatcher(None, q, _squash(joined), autojunk=False).ratio()
            if ratio > best[0]:
                best = (ratio, joined)
    if best[0] >= MIN_RATIO:
        return {"text": _clean_display(best[1]), "exact": False, "ratio": round(best[0], 2)}
    return None
