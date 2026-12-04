"""상담 근거 자료(가이드·FAQ) — 파일 읽기, 나누기, 검색, 원문 조회.

검색은 키워드(BM25, 한글 2글자 조각 단위)와 의미 검색(임베딩)을 섞어서 씀.
임베딩을 못 쓰는 상황이면 키워드 검색만으로 동작함.
"""
from __future__ import annotations

import csv
import io
import logging
import math
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

from . import store
from .openai_api import embed

log = logging.getLogger("knowledge")

CHUNK_CHARS = 800


# ---------------------------------------------------------------- 파일 읽기
@dataclass
class Piece:
    text: str
    page: str = ""
    title: str = ""


def _clean(s: str) -> str:
    s = s.replace(" ", " ").replace("\r", "")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _xml_paragraphs(xml_bytes: bytes, para_tag: str, text_tag: str) -> list[str]:
    """네임스페이스와 관계없이 문단(para_tag) 안의 글자(text_tag)를 모음."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []
    out: list[str] = []
    for el in root.iter():
        if el.tag.split("}")[-1] == para_tag:
            buf = []
            for t in el.iter():
                if t.tag.split("}")[-1] == text_tag and t.text:
                    buf.append(t.text)
            line = "".join(buf).strip()
            if line:
                out.append(line)
    # 중첩 문단(표 안 문단)이 겹쳐 나오는 것 정리
    dedup: list[str] = []
    for line in out:
        if not dedup or dedup[-1] != line:
            dedup.append(line)
    return dedup


def read_pdf(data: bytes) -> list[Piece]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pieces = []
    for i, page in enumerate(reader.pages, start=1):
        try:
            txt = page.extract_text() or ""
        except Exception:  # noqa: BLE001
            txt = ""
        txt = _clean(txt)
        if txt:
            pieces.append(Piece(text=txt, page=f"{i}쪽"))
    return pieces


def read_hwpx(data: bytes) -> list[Piece]:
    pieces = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = sorted(
            [n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n)],
            key=lambda n: int(re.findall(r"\d+", n)[-1]),
        )
        for idx, n in enumerate(names, start=1):
            paras = _xml_paragraphs(z.read(n), "p", "t")
            if paras:
                pieces.append(Piece(text="\n".join(paras), page=f"{idx}구역" if len(names) > 1 else ""))
    return pieces


def read_docx(data: bytes) -> list[Piece]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        paras = _xml_paragraphs(z.read("word/document.xml"), "p", "t")
    return [Piece(text="\n".join(paras))] if paras else []


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore")


QUESTION_KEYS = ("질문", "문의", "q", "question", "질의")
ANSWER_KEYS = ("답변", "답", "a", "answer", "회신", "안내")


def _find_col(headers: list[str], keys: tuple[str, ...]) -> int | None:
    norm = [re.sub(r"\s", "", (h or "")).lower() for h in headers]
    for k in keys:
        for i, h in enumerate(norm):
            if h == k or h.startswith(k):
                return i
    return None


def rows_to_pieces(rows: list[list[str]]) -> list[Piece]:
    rows = [[("" if c is None else str(c)).strip() for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        return []
    headers = rows[0]
    qi, ai = _find_col(headers, QUESTION_KEYS), _find_col(headers, ANSWER_KEYS)
    pieces: list[Piece] = []
    if qi is not None and ai is not None and qi != ai:
        extra_idx = [i for i in range(len(headers)) if i not in (qi, ai) and headers[i]]
        for r in rows[1:]:
            q = r[qi] if qi < len(r) else ""
            a = r[ai] if ai < len(r) else ""
            if not (q or a):
                continue
            extras = [f"{headers[i]}: {r[i]}" for i in extra_idx if i < len(r) and r[i]]
            text = f"질문: {q}\n답변: {a}" + ("\n" + "\n".join(extras) if extras else "")
            pieces.append(Piece(text=text, title=q[:80]))
        return pieces
    # 질문/답변 열이 없으면 행을 그대로 문장으로 만듦
    for r in rows[1:]:
        cells = [f"{headers[i]}: {v}" if i < len(headers) and headers[i] else v for i, v in enumerate(r) if v]
        if cells:
            pieces.append(Piece(text=" / ".join(cells)))
    return pieces


def read_xlsx(data: bytes) -> list[Piece]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    pieces: list[Piece] = []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        for p in rows_to_pieces(rows):
            p.page = ws.title if len(wb.worksheets) > 1 else ""
            pieces.append(p)
    return pieces


def read_csv(data: bytes) -> list[Piece]:
    rows = list(csv.reader(io.StringIO(_decode(data))))
    return rows_to_pieces(rows)


def read_text(data: bytes) -> list[Piece]:
    text = _decode(data)
    if "\f" in text:  # 쪽 나눔 문자가 있으면 쪽마다 나눔(PDF를 글자로 옮긴 파일 등)
        return [Piece(text=_clean(t), page=f"{i}쪽") for i, t in enumerate(text.split("\f"), 1) if t.strip()]
    return [Piece(text=_clean(text))]


READERS = {
    ".pdf": ("pdf", read_pdf),
    ".hwpx": ("hwpx", read_hwpx),
    ".docx": ("docx", read_docx),
    ".xlsx": ("xlsx", read_xlsx),
    ".xlsm": ("xlsx", read_xlsx),
    ".csv": ("csv", read_csv),
    ".txt": ("text", read_text),
    ".md": ("text", read_text),
}


def parse_file(filename: str, data: bytes) -> tuple[str, list[Piece]]:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == ".hwp":
        raise ValueError("HWP(구버전) 파일은 읽을 수 없음 — 한글에서 HWPX 또는 PDF로 저장해서 올려 주세요.")
    if ext not in READERS:
        raise ValueError(f"지원하지 않는 형식({ext}) — PDF·HWPX·DOCX·XLSX·CSV·TXT만 가능")
    kind, reader = READERS[ext]
    return kind, reader(data)


# ---------------------------------------------------------------- 나누기
def _split_long(text: str, limit: int) -> list[str]:
    sents = re.split(r"(?<=[.!?。])\s+|\n", text)
    out, buf = [], ""
    for s in sents:
        s = s.strip()
        if not s:
            continue
        if len(buf) + len(s) + 1 > limit and buf:
            out.append(buf)
            buf = s
        else:
            buf = f"{buf} {s}".strip()
    if buf:
        out.append(buf)
    # 그래도 긴 덩어리는 글자 수로 자름
    final = []
    for o in out:
        while len(o) > limit * 1.5:
            final.append(o[:limit])
            o = o[limit - 80 :]
        final.append(o)
    return final


def chunk_pieces(pieces: list[Piece], limit: int = CHUNK_CHARS) -> list[Piece]:
    chunks: list[Piece] = []
    for p in pieces:
        # 질문/답변 한 쌍은 그대로 하나로 둠
        if p.title or len(p.text) <= limit:
            if p.text.strip():
                chunks.append(p)
            continue
        paras = [x.strip() for x in re.split(r"\n\s*\n|\n", p.text) if x.strip()]
        buf: list[str] = []
        size = 0
        for para in paras:
            if len(para) > limit:
                if buf:
                    chunks.append(Piece("\n".join(buf), p.page))
                    buf, size = [], 0
                for part in _split_long(para, limit):
                    chunks.append(Piece(part, p.page))
                continue
            if size + len(para) > limit and buf:
                chunks.append(Piece("\n".join(buf), p.page))
                # 앞 덩어리의 마지막 문단을 겹쳐서 문맥 유지
                buf, size = [buf[-1]], len(buf[-1])
            buf.append(para)
            size += len(para)
        if buf:
            chunks.append(Piece("\n".join(buf), p.page))
    return chunks


# ---------------------------------------------------------------- 검색 색인
_TOKEN_RE = re.compile(r"[가-힣]+|[a-zA-Z]+|\d+")


def tokenize(text: str) -> list[str]:
    toks: list[str] = []
    for w in _TOKEN_RE.findall(text.lower()):
        if re.match(r"[가-힣]", w):
            if len(w) == 1:
                toks.append(w)
            else:
                toks.append(w)  # 단어 전체
                toks.extend(w[i : i + 2] for i in range(len(w) - 1))  # 2글자 조각
        else:
            toks.append(w)
    return toks


@dataclass
class _Index:
    ids: list[int] = field(default_factory=list)
    docs: list[dict] = field(default_factory=list)
    tfs: list[Counter] = field(default_factory=list)
    lens: list[int] = field(default_factory=list)
    df: Counter = field(default_factory=Counter)
    avgdl: float = 1.0
    vecs: list[list[float] | None] = field(default_factory=list)
    noise: dict[str, set] = field(default_factory=dict)  # 문서별 쪽 머리글(여러 쪽 맨 위에 되풀이되는 줄)


_index = _Index()


def _header_lines(rows: list[dict]) -> dict[str, set]:
    """여러 조각의 맨 위 몇 줄에 똑같이 되풀이되는 줄(쪽 머리글·차례 띠)을 문서별로 모음."""
    seen: dict[str, Counter] = {}
    for r in rows:
        top = {ln.strip() for ln in r["text"].split("\n")[:5] if len(ln.strip()) >= 8}
        seen.setdefault(str(r["doc_id"]), Counter()).update(top)
    return {k: {ln for ln, n in c.items() if n >= 3} for k, c in seen.items()}


_index_version = -1


def rebuild_index() -> None:
    global _index, _index_version
    docs = {k: v for k, v in store.store().all("kb_docs")}
    rows = []
    for cid, c in store.store().all("kb_chunks"):
        d = docs.get(c.get("doc_id"))
        if not d:
            continue
        rows.append({"id": cid, "text": c.get("text", ""), "page": c.get("page", ""), "title": c.get("title", ""),
                     "embedding": c.get("embedding"), "filename": d.get("filename", ""), "ord": c.get("ord", 0),
                     "doc_id": c.get("doc_id")})
    rows.sort(key=lambda r: (int(r["doc_id"]) if str(r["doc_id"]).isdigit() else 0, r["ord"]))
    idx = _Index()
    for r in rows:
        toks = tokenize((r["title"] or "") + " " + r["text"])
        tf = Counter(toks)
        idx.ids.append(r["id"])
        idx.docs.append(r)
        idx.tfs.append(tf)
        idx.lens.append(len(toks))
        idx.df.update(tf.keys())
        idx.vecs.append(r["embedding"] if isinstance(r["embedding"], list) and r["embedding"] else None)
    idx.avgdl = (sum(idx.lens) / len(idx.lens)) if idx.lens else 1.0
    idx.noise = _header_lines(rows)
    _index = idx
    _index_version = int(store.setting("kb_version") or 0)


def ensure_index() -> None:
    """다른 서버(인스턴스)에서 가이드를 바꿨으면 새로 읽음."""
    if _index_version != int(store.setting("kb_version") or 0):
        rebuild_index()


def _bm25(query_toks: list[str], k1: float = 1.2, b: float = 0.75) -> list[float]:
    n = len(_index.ids)
    scores = [0.0] * n
    q = Counter(query_toks)
    for term in q:
        df = _index.df.get(term, 0)
        if not df:
            continue
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        for i, tf in enumerate(_index.tfs):
            f = tf.get(term, 0)
            if f:
                denom = f + k1 * (1 - b + b * _index.lens[i] / _index.avgdl)
                scores[i] += idf * f * (k1 + 1) / denom
    return scores


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


async def search(query: str, k: int = 4, focus_chars: int = 500, focus_ratio: float = 0.75) -> list[dict]:
    ensure_index()
    if not _index.ids or not query.strip():
        return []
    bm = _bm25(tokenize(query))
    bmax = max(bm) or 1.0
    combined = [s / bmax for s in bm]

    if any(v is not None for v in _index.vecs):
        qv = await embed([query])
        if qv:
            cos = [(_cos(qv[0], v) if v is not None else 0.0) for v in _index.vecs]
            cmin, cmax = min(cos), max(cos)
            span = (cmax - cmin) or 1.0
            combined = [0.45 * combined[i] + 0.55 * ((cos[i] - cmin) / span) for i in range(len(cos))]

    order = sorted(range(len(combined)), key=lambda i: combined[i], reverse=True)
    top = combined[order[0]] if order else 0.0
    results = []
    for i in order[:k]:
        # 너무 약하게 걸린 조각(맨 위 결과의 30% 미만)은 빼서 관련 항목만 남김
        if combined[i] <= 0.05 or (results and combined[i] < top * 0.3):
            continue
        d = _index.docs[i]
        results.append(
            {
                "id": f"p{d['id']}",
                "출처": source_label(d),
                "내용": focus(d["text"], query, focus_chars, focus_ratio, _index.noise.get(str(d.get("doc_id")))),
                "점수": round(combined[i], 3),
            }
        )
    return results


# ---------------------------------------------------------------- 관련 부분만 잘라 보이기
# 조각(800자)에는 표의 여러 항목이 섞여 있으므로, 찾는 말이 든 항목과 그 아래 세부 줄만 보여 줌
_PAGE_LINE = re.compile(r"^\s*[-–—]\s*\d{1,3}\s*[-–—]\s*$|^\s*\d{1,3}\s*$")
_ITEM_START = re.compile(r"^\s*(?:[◦•●○■□▪◆◇▶▷]|제\s*\d+\s*조)")
_SUB_LINE = re.compile(r"^\s*(?:[-–*※ㆍ·]|\d{1,2}[).]\s|\d{1,2}\)|[가-하][.)]\s|\(\d{1,2}\)|[①-⑳]|[a-z][.)]\s)")
_ARTICLE = re.compile(r"^\s*제\s*\d+\s*조")
_STOP = {"항목", "불인정", "가이드", "조문", "근거", "설명", "주세요", "인가요", "인지", "지원", "안내", "책자", "관련", "기준", "경우", "어떻게", "무엇", "되나요", "가능", "가능한가요",
         "방법", "알려줘", "알려주세요", "알려", "궁금", "궁금해요", "궁금합니다", "문의", "어떤", "하나요", "있나요", "해야", "하면", "할까요", "인가", "건가요",
         "질문", "차근차근", "설명해", "해주세요", "해줘", "주실", "수있나요", "되는", "되요", "돼요", "인정", "인정되나요", "이유"}
_JOSA = ("으로", "에서", "까지", "부터", "은", "는", "이", "가", "을", "를", "도", "의", "에", "로", "와", "과")


def _terms(query: str) -> list[str]:
    out: list[str] = []
    for w in re.findall(r"[0-9A-Za-z가-힣]+", query):
        for j in _JOSA:
            if len(w) > len(j) + 1 and w.endswith(j):
                w = w[: -len(j)]
                break
        if len(w) >= 2 and w not in _STOP and w not in out:
            out.append(w)
    return out


def _line_score(line: str, terms: list[str], weight: dict[str, float] | None = None) -> float:
    flat = re.sub(r"\s", "", line)
    sc = 0.0
    for t in terms:
        w = (weight or {}).get(t, 1.0)
        if t in flat:
            sc += w * (1.5 if flat.startswith(t) else 1.0)  # 항목 이름으로 시작하면 더 높게
        elif len(t) >= 3:
            bg = {t[i : i + 2] for i in range(len(t) - 1)}
            hit = sum(1 for b in bg if b in flat) / len(bg)
            if hit >= 0.5:
                sc += 0.3 * hit
    return sc


def _is_heading(line: str) -> bool:
    """'유류비', '복리', '후생비'처럼 표 첫 칸에 있는 짧은 항목 이름."""
    flat = re.sub(r"\s", "", line)
    return len(flat) <= 6 and not _SUB_LINE.match(line) and not re.search(r"[.。,]$", flat)


_INLINE_ITEM = re.compile(r"^[^\s◦•●○▪]{1,10}(?:\s[^\s◦•●○▪]{1,6})?\s*[◦•●○▪]\s")  # '유류비 ◦ …'처럼 표 한 줄에 이름과 설명
_QA_START = re.compile(r"^\s*(?:Q|질문)\s*\d*\s*[.:)]")
# 번호 단계 — 숫자가 작을수록 상위 (제n조 > ① > 1. > 가. > 1) > 가) > -·※)
_RANKS = [
    (re.compile(r"^\s*제\s*\d+\s*조"), 0),
    (re.compile(r"^\s*[①-⑳]"), 1),
    (re.compile(r"^\s*\d{1,2}\.(?!\d)"), 2),
    (re.compile(r"^\s*[가-하]\.\s"), 3),
    (re.compile(r"^\s*(?:\d{1,2}\)|\(\d{1,2}\))"), 4),
    (re.compile(r"^\s*(?:[가-하]\)|\([가-하]\))"), 5),
    (re.compile(r"^\s*[-–*※ㆍ·]"), 6),
]


def _rank(line: str) -> int | None:
    for rx, r in _RANKS:
        if rx.match(line):
            return r
    return None


def _starts_item(line: str) -> bool:
    t = line.strip()
    return bool(
        _ITEM_START.match(line) or _INLINE_ITEM.match(line) or _QA_START.match(line)
        or (t.endswith("?") and len(t) <= 80 and "·" not in t and ":" not in t)  # FAQ 질문
    )


def _block(lines: list[str], a: int, limit: int) -> tuple[int, int]:
    """찾은 줄(a)이 속한 항목의 범위 — 위로는 항목 첫 줄·항목 이름까지, 아래로는 다음 항목 직전까지."""
    s = a
    size = len(lines[a])
    ra = _rank(lines[a])
    if not (_starts_item(lines[a]) or _is_heading(lines[a]) or (ra is not None and ra <= 5)):
        # '-·※' 세부 줄이거나 줄바꿈으로 이어진 줄 → 위로 올라가 그 항목의 첫 줄을 찾음
        i = a
        while i > 0 and a - i < 8:
            prev = lines[i - 1]
            if _is_heading(prev) or size + len(prev) > limit * 0.75:
                break
            i -= 1
            size += len(prev)
            rp = _rank(prev)
            if _starts_item(prev) or (rp is not None and rp <= 5) or (ra is None and rp == 6):
                break
        s = i
    rs = _rank(lines[s])
    k = 0  # '복리 / 후생비'처럼 위 칸에 따로 있는 항목 이름 붙이기
    while s > 0 and k < 4 and _is_heading(lines[s - 1]):
        s -= 1
        k += 1
        size += len(lines[s])

    e = a
    in_head = _is_heading(lines[a])  # 항목 이름 줄에서 찾았으면 그 아래 설명까지
    long_para = len(lines[a]) >= 120  # 긴 문단(조문 등)은 아래 번호 줄만 붙임
    while e + 1 < len(lines):
        nxt = lines[e + 1]
        if size + len(nxt) > limit:
            break
        if in_head:
            in_head = _is_heading(nxt)
        else:
            if _starts_item(nxt) or _ARTICLE.match(nxt) or _is_heading(nxt):
                break
            rn = _rank(nxt)
            if rs is not None and rn is not None and rn <= rs:  # 같은 단계의 다음 항목
                break
            if long_para and rn is None:
                break
        e += 1
        size += len(nxt)
    return s, e


def _trim_line(line: str, terms: list[str], limit: int) -> str:
    if len(line) <= limit:
        return line
    flat_pos = next((line.find(t) for t in terms if t in line), 0)
    start = max(0, flat_pos - limit // 3)
    cut = line[start : start + limit]
    # 문장 경계에 맞춤
    m = re.search(r"(?<=[.다함임])\s", cut[: limit // 3]) if start else None
    if m:
        cut = cut[m.end() :]
    return ("…" if start else "") + cut.strip() + ("…" if start + limit < len(line) else "")


def _lead(lines: list[str], s: int) -> int | None:
    """'1.', '가.' 같은 목록 항목이면 그 위의 머리 문장('② 다음 각 호의 경우에는 …') 위치."""
    rs = _rank(lines[s])
    if rs is None or not 2 <= rs <= 5:
        return None
    for j in range(s - 1, max(-1, s - 8), -1):
        rj = _rank(lines[j])
        if rj is not None and rj < rs:
            return j
        if _starts_item(lines[j]) or _is_heading(lines[j]):
            return None
    return None


def focus(text: str, query: str, limit: int = 500, ratio: float = 0.75, noise: set | None = None) -> str:
    """조각에서 질문과 관련된 항목만 잘라 냄. 관련 줄을 못 찾으면 앞부분을 보여 줌."""
    noise = noise or set()
    lines = [ln.strip() for ln in text.split("\n") if ln.strip() and not _PAGE_LINE.match(ln) and ln.strip() not in noise]
    if not lines:
        return text[:limit]
    terms = _terms(query)
    flats = [re.sub(r"\s", "", ln) for ln in lines]
    weight = {}
    for t in terms:
        cnt = sum(1 for f in flats if t in f)
        weight[t] = 1.0 / math.sqrt(cnt) if cnt else 1.0
    scores = [_line_score(ln, terms, weight) for ln in lines] if terms else [0.0] * len(lines)
    best = max(scores)
    if best <= 0:
        body = "\n".join(lines)
        return body[:limit] + ("…" if len(body) > limit else "")

    order = sorted(range(len(lines)), key=lambda i: (-scores[i], i))
    spans: list[tuple[int, int]] = []
    used = 0
    for a in order[:6]:
        if scores[a] < best * ratio or any(s0 <= a <= e0 for s0, e0 in spans):
            continue
        s0, e0 = _block(lines, a, limit - used if spans else limit)
        size = sum(len(x) for x in lines[s0 : e0 + 1])
        if spans and used + size > limit:
            continue
        spans.append((s0, e0))
        used += size
        if len(spans) == 3:
            break
    # 목록 항목이면 머리 문장도 붙임
    for s0, e0 in list(spans):
        j = _lead(lines, s0)
        if j is not None and not any(a0 <= j <= b0 for a0, b0 in spans) and used + len(lines[j]) <= limit + 150:
            spans.append((j, j))
            used += len(lines[j])
    spans.sort()
    merged: list[list[int]] = []
    for s0, e0 in spans:
        if merged and s0 <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], e0)
        else:
            merged.append([s0, e0])
    parts = []
    for s0, e0 in merged:
        seg = lines[s0 : e0 + 1]
        if len(seg) == 1:
            seg = [_trim_line(seg[0], terms, limit)]
        parts.append("\n".join(seg))
    return "\n…\n".join(parts)


# ---------------------------------------------------------------- 담당자가 적은 근거로 바로 찾기
_REF_ART = re.compile(r"제\s*(\d{1,3})\s*조")
_REF_PAGE = re.compile(r"(?:p\.?\s*(\d{1,3}))|(\d{1,3})\s*(?:쪽|페이지|면)", re.I)


def _lines(text: str, noise: set | None = None) -> list[str]:
    noise = noise or set()
    return [ln.strip() for ln in text.split("\n") if ln.strip() and not _PAGE_LINE.match(ln) and ln.strip() not in noise]


def find_by_reference(ref: str, query: str = "", limit: int = 700) -> list[dict]:
    """'세부관리기준 제30조', '안내 책자 21쪽'처럼 적힌 근거로 원문을 찾음. 못 찾으면 빈 목록."""
    ensure_index()
    if not ref or not _index.docs:
        return []
    hint = [t for t in _terms(_REF_PAGE.sub(" ", _REF_ART.sub(" ", ref))) if not t.isdigit()]
    docs = [d for d in _index.docs if any(t in re.sub(r"\s", "", d.get("filename", "")) for t in hint)] or _index.docs
    out: list[dict] = []
    m = _REF_ART.search(ref)
    if m:
        pat = re.compile(rf"^\s*제\s*{m.group(1)}\s*조(?!\s*의\s*\d)")
        for d in docs:
            lines = _lines(d["text"], _index.noise.get(str(d.get("doc_id"))))
            for i, ln in enumerate(lines):
                if pat.match(ln):
                    s0, e0 = _block(lines, i, limit)
                    out.append({"id": f"p{d['id']}", "출처": source_label(d), "내용": "\n".join(lines[s0 : e0 + 1]), "점수": 1.0})
                    break
            if out:
                return out
    pages: list[str] = []
    for a, b in re.findall(r"(\d{1,3})\s*[~\-–]\s*(\d{1,3})\s*(?:쪽|페이지|면)", ref):
        if int(a) <= int(b) <= int(a) + 5:
            pages += [str(n) for n in range(int(a), int(b) + 1)]
    for pm in _REF_PAGE.finditer(ref):
        n = pm.group(1) or pm.group(2)
        if n not in pages:
            pages.append(n)
    if pages:
        terms = _terms(query or ref)
        cands = []
        for n in pages:
            printed = re.compile(rf"^\s*(?:[-–—]\s*{n}\s*[-–—]|{n})\s*$")
            for d in docs:
                head = d["text"].split("\n")[:3]
                on_print = any(printed.match(h) for h in head)  # 쪽에 찍힌 번호(사람이 보는 번호)
                if on_print or d.get("page") == f"{n}쪽":
                    flat = re.sub(r"\s", "", d["text"])
                    cov = sum(1 for t in terms if t in flat) / max(1, len(terms))
                    cands.append((cov + (0.2 if on_print else 0), d))
        cands.sort(key=lambda x: -x[0])
        if cands:  # 쪽 번호는 한 문서를 가리키므로, 가장 잘 맞는 문서의 쪽만 씀
            best_doc = cands[0][1].get("doc_id")
            cands = [c for c in cands if c[1].get("doc_id") == best_doc]
        for cov, d in cands[:2]:
            if out and cov <= 0.2:
                break
            body = focus(d["text"], query or ref, limit, noise=_index.noise.get(str(d.get("doc_id"))))
            out.append({"id": f"p{d['id']}", "출처": source_label(d), "내용": body, "점수": 1.0})
    return out


def source_label(d: dict) -> str:
    name = re.sub(r"\.(pdf|hwpx|docx|xlsx|xlsm|csv|txt|md)$", "", d.get("filename", ""), flags=re.I)
    return name + (f" {d['page']}" if d.get("page") else "")


def chunk_text(pid: str) -> str:
    """근거 번호의 조각 전체 글(관련성 비교용)."""
    p = get_passage(pid)
    return p["내용"] if p else ""


def get_passage(pid: str) -> dict | None:
    """'p문서번호-조각번호' 근거 번호로 원문 조각을 찾음."""
    if not pid or not pid.startswith("p"):
        return None
    ensure_index()
    cid = pid[1:]
    for d in _index.docs:
        if d["id"] == cid:
            return {"id": pid, "출처": source_label(d), "내용": d["text"]}
    return None


# ---------------------------------------------------------------- 올리기·지우기
async def ingest(filename: str, data: bytes) -> dict:
    kind, pieces = parse_file(filename, data)
    chunks = chunk_pieces(pieces)
    if not chunks:
        raise ValueError("파일에서 글자를 찾지 못함 — 스캔 이미지 PDF라면 글자 인식(OCR)된 파일이 필요함")
    vecs = await embed([((c.title + "\n") if c.title else "") + c.text for c in chunks])
    # 근거 번호를 AI가 옮겨 적기 쉽게 짧은 번호(문서 3번의 12번째 조각 → p3-12)로 씀
    doc_id = str(int(store.setting("kb_doc_seq") or 0) + 1)
    store.settings_update({"kb_doc_seq": int(doc_id)})
    store.store().set(
        "kb_docs", doc_id, {"filename": filename, "kind": kind, "uploaded_at": store.now_kst(), "chunk_count": len(chunks)}
    )
    store.store().batch_set(
        "kb_chunks",
        [
            (
                f"{doc_id}-{i + 1}",
                {"doc_id": doc_id, "ord": i, "page": c.page, "title": c.title, "text": c.text,
                 "embedding": vecs[i] if vecs else None},
            )
            for i, c in enumerate(chunks)
        ],
    )
    store.bump_kb_version()
    rebuild_index()
    return {"doc_id": doc_id, "filename": filename, "chunks": len(chunks), "semantic": bool(vecs)}


def delete_doc(doc_id: str) -> None:
    store.store().delete_where("kb_chunks", "doc_id", doc_id)
    store.store().delete("kb_docs", doc_id)
    store.bump_kb_version()
    rebuild_index()


def list_docs() -> list[dict]:
    rows = [{"id": k, **v} for k, v in store.store().all("kb_docs")]
    rows.sort(key=lambda r: r.get("uploaded_at", ""), reverse=True)
    return rows
