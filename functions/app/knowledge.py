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
    return [Piece(text=_clean(_decode(data)))]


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


_index = _Index()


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


async def search(query: str, k: int = 4) -> list[dict]:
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
    results = []
    for i in order[:k]:
        if combined[i] <= 0.05:
            continue
        d = _index.docs[i]
        results.append(
            {
                "id": f"p{d['id']}",
                "출처": source_label(d),
                "내용": d["text"][:1400],
                "점수": round(combined[i], 3),
            }
        )
    return results


def source_label(d: dict) -> str:
    name = re.sub(r"\.(pdf|hwpx|docx|xlsx|xlsm|csv|txt|md)$", "", d.get("filename", ""), flags=re.I)
    return name + (f" {d['page']}" if d.get("page") else "")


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
