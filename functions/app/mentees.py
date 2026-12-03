"""도전자 불인정 내역 — 엑셀/CSV 올리기, 성명·닉네임·전화번호 본인 확인, 개인별 내역 조회."""
from __future__ import annotations

import csv
import io
import re
from typing import Any

from . import store

# ---------------------------------------------------------------- 전화번호
def normalize_phone(raw: str | None) -> str:
    if not raw:
        return ""
    digits = re.sub(r"\D", "", str(raw))
    if digits.startswith("82") and len(digits) >= 11:
        digits = "0" + digits[2:]
    if digits.startswith("00"):  # 국제 접두
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("10"):  # 엑셀에서 앞 0이 빠진 경우
        digits = "0" + digits
    return digits


def mask_phone(p: str) -> str:
    p = normalize_phone(p)
    if len(p) >= 8:
        return p[:3] + "-****-" + p[-4:]
    return p


def won(n: int | None) -> str:
    return f"{int(n or 0):,}원"


# ---------------------------------------------------------------- 올리기
COLS = {
    "name": ("성명", "이름", "도전자", "진출자", "대표자", "신청자"),
    "nickname": ("닉네임", "별명", "활동명", "팀명"),
    "phone": ("전화번호", "휴대폰번호", "연락처", "휴대폰", "휴대전화", "핸드폰", "전화", "phone"),
    "birth": ("생년월일", "생일", "birth"),
    "item": ("불인정항목", "항목", "사용내역", "내역", "품목", "사용처", "가맹점", "적요"),
    "used_on": ("사용일", "사용일자", "승인일", "일자", "날짜"),
    "amount": ("불인정금액", "불인정액", "금액"),
    "reason": ("불인정사유", "사유"),
    "basis": ("근거조문", "근거", "관련조문", "관련규정", "관련근거", "가이드", "책자", "참고"),
    "note": ("비고", "메모"),
}


def _map_headers(headers: list[str]) -> dict[str, int]:
    norm = [re.sub(r"[\s()\[\]]", "", str(h or "")).lower() for h in headers]
    mapping: dict[str, int] = {}
    for field, keys in COLS.items():
        for k in keys:
            hit = next((i for i, h in enumerate(norm) if h == k.lower() and i not in mapping.values()), None)
            if hit is None:
                hit = next((i for i, h in enumerate(norm) if k.lower() in h and i not in mapping.values()), None)
            if hit is not None:
                mapping[field] = hit
                break
    return mapping


def _to_int(v: Any) -> int:
    if v is None or v == "":
        return 0
    if isinstance(v, (int, float)):
        return int(round(v))
    digits = re.sub(r"[^\d-]", "", str(v))
    try:
        return int(digits) if digits not in ("", "-") else 0
    except ValueError:
        return 0


def _birth(v: Any) -> str:
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y%m%d")
    d = re.sub(r"\D", "", str(v))
    return d


def _date(v: Any) -> str:
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v).strip()


def _read_rows(filename: str, data: bytes) -> list[list[Any]]:
    low = filename.lower()
    if low.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    if low.endswith(".csv"):
        for enc in ("utf-8-sig", "cp949", "euc-kr"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("utf-8", errors="ignore")
        return list(csv.reader(io.StringIO(text)))
    raise ValueError("불인정 내역은 XLSX 또는 CSV 파일만 가능")


def import_disallowances(filename: str, data: bytes, replace: bool = True) -> dict:
    rows = [r for r in _read_rows(filename, data) if any(c not in (None, "") for c in r)]
    if not rows:
        raise ValueError("빈 파일")
    # 머리글 행 찾기(앞쪽 10행 안에서 '이름' 계열 열이 있는 행)
    header_idx = 0
    for i, r in enumerate(rows[:10]):
        m = _map_headers([str(c or "") for c in r])
        if "name" in m and ("amount" in m or "item" in m):
            header_idx = i
            break
    headers = [str(c or "") for c in rows[header_idx]]
    m = _map_headers(headers)
    missing = [f for f in ("name", "amount") if f not in m]
    if missing:
        raise ValueError("필수 열을 찾지 못함: 성명, 불인정금액 열이 있어야 함")

    def cell(r: list[Any], field: str) -> Any:
        i = m.get(field)
        return r[i] if i is not None and i < len(r) else None

    people: dict[tuple[str, str, str], dict] = {}
    order: list[tuple[str, str, str]] = []
    item_count = 0
    last_key: tuple[str, str, str] | None = None
    for r in rows[header_idx + 1 :]:
        name = str(cell(r, "name") or "").strip()
        phone = normalize_phone(str(cell(r, "phone") or ""))
        nick = str(cell(r, "nickname") or "").strip()
        if not name and last_key:  # 병합 셀처럼 이름이 비어 있으면 위 사람으로 봄
            key = last_key
        elif not name:
            continue
        else:
            key = (re.sub(r"\s", "", name), phone, re.sub(r"\s", "", nick))
        if key not in people:
            people[key] = {"name": name, "nickname": nick, "phone": phone, "birth": _birth(cell(r, "birth")), "items": []}
            order.append(key)
        last_key = key
        amount = _to_int(cell(r, "amount"))
        item = str(cell(r, "item") or "").strip()
        reason = str(cell(r, "reason") or "").strip()
        if not (amount or item or reason):
            continue
        people[key]["items"].append(
            {
                "item": item,
                "used_on": _date(cell(r, "used_on")),
                "amount": amount,
                "reason": reason,
                "basis": str(cell(r, "basis") or "").strip(),
                "note": str(cell(r, "note") or "").strip(),
            }
        )
        item_count += 1

    st = store.store()
    if replace:
        keep = st.get("mentees", TEST_ID)
        st.delete_all("mentees")
        if keep:  # 시험용 계정은 명단을 바꿔도 남김
            st.set("mentees", TEST_ID, keep)
    st.batch_set("mentees", [(f"m{i + 1:04d}", people[k]) for i, k in enumerate(order)])
    missing_auth = [people[k]["name"] for k in order if not people[k]["nickname"] or not people[k]["phone"]]
    return {
        "people": len(order),
        "items": item_count,
        "columns": {k: headers[v] for k, v in m.items()},
        "missing_auth": missing_auth,
    }


# ---------------------------------------------------------------- 조회·본인 확인
def get_mentee(mid: str) -> dict | None:
    d = store.store().get("mentees", str(mid))
    if d:
        d["id"] = str(mid)
    return d


def find_by_phone(phone: str) -> list[dict]:
    p = normalize_phone(phone)
    if not p:
        return []
    return [{"id": k, **v} for k, v in store.store().where("mentees", "phone", p)]


def _norm_text(s: str | None) -> str:
    return re.sub(r"\s", "", str(s or "")).lower()


def authenticate(name: str, nickname: str, phone: str) -> dict | None:
    """성명·닉네임·전화번호 3가지가 모두 같은 사람이면 그 사람을 돌려줌."""
    n, k = _norm_text(name), _norm_text(nickname)
    if not (n and k):
        return None
    for m in find_by_phone(phone):
        if _norm_text(m.get("name")) == n and _norm_text(m.get("nickname")) == k:
            return m
    return None


def get_disallowance(mentee_id: str) -> dict:
    m = get_mentee(mentee_id)
    if not m:
        return {"found": False}
    items = m.get("items") or []
    total = sum(int(i.get("amount") or 0) for i in items)
    return {
        "found": True,
        "성함": m.get("name", ""),
        "닉네임": m.get("nickname", ""),
        "불인정_건수": len(items),
        "불인정_합계": won(total),
        "내역": [
            {
                "번호": n,
                "항목": i.get("item", ""),
                "사용일": i.get("used_on", ""),
                "금액": won(i.get("amount")),
                "사유": i.get("reason", ""),
                "근거": i.get("basis", ""),
                **({"비고": i["note"]} if i.get("note") else {}),
            }
            for n, i in enumerate(items, start=1)
        ],
    }


def list_all(q: str = "") -> list[dict]:
    out = []
    for k, v in store.store().all("mentees"):
        if q and q not in (v.get("name") or "") and q not in (v.get("nickname") or ""):
            continue
        items = v.get("items") or []
        out.append(
            {
                "id": k,
                "name": v.get("name", ""),
                "nickname": v.get("nickname", ""),
                "phone": mask_phone(v.get("phone", "")),
                "items": len(items),
                "total": won(sum(int(i.get("amount") or 0) for i in items)),
                "missing_auth": not v.get("nickname") or not v.get("phone"),
                "test": k == TEST_ID,
            }
        )
    out.sort(key=lambda r: (not r["test"], r["name"]))
    return out


def stats() -> dict:
    """실제 명단 통계 — 시험용 계정은 빼고 셈."""
    people = [(k, v) for k, v in store.store().all("mentees") if k != TEST_ID]
    items = [i for _, v in people for i in (v.get("items") or [])]
    missing = sum(1 for _, v in people if not v.get("nickname") or not v.get("phone"))
    return {
        "people": len(people),
        "items": len(items),
        "total": won(sum(int(i.get("amount") or 0) for i in items)),
        "missing_auth": missing,
    }


# ---------------------------------------------------------------- 시험용 도전자
TEST_ID = "test"
TEST_LOGIN = {"name": "홍길동", "nickname": "테스트", "phone": "01000000000"}
TEST_ITEMS = [
    {"item": "노트북 구입(○○전자몰)", "used_on": "2026-10-18", "amount": 1890000,
     "reason": "자산성 물품 구입", "basis": "지원 안내 책자 — 자산성 물품", "note": "가상 시험용 내역"},
    {"item": "○○주점 회식", "used_on": "2026-10-25", "amount": 320000,
     "reason": "클린카드 제한업종(유흥주점) 결제", "basis": "지원 안내 책자 — 클린카드 제한업종", "note": "가상 시험용 내역"},
    {"item": "온라인 광고비", "used_on": "2026-11-07", "amount": 150000,
     "reason": "지출 증빙(세금계산서·거래명세서) 미제출", "basis": "지원 안내 책자 — 창업활동자금 증빙", "note": "가상 시험용 내역"},
]


def is_test(mentee_id: str | None) -> bool:
    return str(mentee_id or "") == TEST_ID


def get_test_account() -> dict:
    """시험용 계정 상태와 접속 정보."""
    d = store.store().get("mentees", TEST_ID)
    login = {**TEST_LOGIN, "phone": "010-0000-0000"}
    if not d:
        return {"exists": False, **login}
    items = d.get("items") or []
    return {"exists": True, **login, "items": len(items), "total": won(sum(int(i.get("amount") or 0) for i in items))}


def create_test_account() -> dict:
    """시험용 도전자(가상 불인정 3건)를 만들거나 처음 상태로 되돌림."""
    store.store().set("mentees", TEST_ID, {**TEST_LOGIN, "birth": "", "items": [dict(i) for i in TEST_ITEMS], "test": True})
    return get_test_account()


def delete_test_account() -> None:
    store.store().delete("mentees", TEST_ID)
