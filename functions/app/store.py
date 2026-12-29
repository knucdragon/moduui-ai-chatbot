"""저장소 — Firebase에서는 Firestore, 내 PC 시험 실행·자동 시험에서는 메모리(+JSON 파일)를 씀.

Firestore 구조
- config/settings   관리자 설정(안내 문구·공지·연락처 등) + 가이드 버전 번호
- config/secrets    OpenAI API 키, 관리자 비밀번호(해시), 로그인 유지용 비밀값 — 브라우저에서 직접 읽을 수 없음(보안 규칙으로 전부 차단)
- kb_docs/{id}      올린 가이드 파일 정보
- kb_chunks/{id}    가이드를 나눈 조각(원문·쪽·임베딩)
- mentees/{id}      도전자(성명·닉네임·전화번호)와 불인정 내역
- conversations/{id} 상담 대화
- auth_fail/{ip}    본인 확인 실패 기록(잠금용)
- stats/{날짜}       일별 접속·질문 수
- idea_reviews/{id}  심층진단 접수 글과 검토 결과(90일 뒤 자동 삭제)
- idea_people/{닉네임 해시}  심층진단 닉네임과 비밀번호 해시
- idea_fail/{닉네임 해시-시간대}  비밀번호 오류 횟수(잠금용)
- idea_usage/{날짜}  심층진단 접수 건수
- config/password_reset  관리자 비밀번호 재설정 코드(30분 동안만 유효) — Firebase 콘솔에서 소유자만 볼 수 있음
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

KST = timezone(timedelta(hours=9))


def now_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


def kst_after(sec: float) -> str:
    return (datetime.now(KST) + timedelta(seconds=sec)).strftime("%Y-%m-%d %H:%M:%S")


def today_kst() -> str:
    return now_kst()[:10]


# ====================================================================== 메모리 저장소
class MemoryStore:
    """시험·로컬 실행용. path를 주면 바뀔 때마다 JSON 파일로 저장함."""

    def __init__(self, path: str | None = None):
        self._lock = threading.RLock()
        self._path = Path(path) if path else None
        self.d: dict[str, dict[str, dict]] = {}
        if self._path and self._path.exists():
            self.d = json.loads(self._path.read_text(encoding="utf-8"))

    def _col(self, name: str) -> dict[str, dict]:
        return self.d.setdefault(name, {})

    def _save(self) -> None:
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.d, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._path)

    # 기본 동작 -------------------------------------------------------
    def get(self, col: str, doc_id: str) -> dict | None:
        with self._lock:
            v = self._col(col).get(doc_id)
            return copy.deepcopy(v) if v is not None else None

    def set(self, col: str, doc_id: str, data: dict, merge: bool = False) -> None:
        with self._lock:
            c = self._col(col)
            if merge and doc_id in c:
                c[doc_id].update(copy.deepcopy(data))
            else:
                c[doc_id] = copy.deepcopy(data)
            self._save()

    def add(self, col: str, data: dict) -> str:
        doc_id = uuid.uuid4().hex[:20]
        self.set(col, doc_id, data)
        return doc_id

    def create(self, col: str, doc_id: str, data: dict) -> bool:
        """같은 이름의 문서가 없을 때만 만듦."""
        with self._lock:
            if doc_id in self._col(col):
                return False
            self.set(col, doc_id, data)
            return True

    def delete(self, col: str, doc_id: str) -> None:
        with self._lock:
            self._col(col).pop(doc_id, None)
            self._save()

    def all(self, col: str) -> list[tuple[str, dict]]:
        with self._lock:
            return [(k, copy.deepcopy(v)) for k, v in self._col(col).items()]

    def where(self, col: str, field: str, value: Any) -> list[tuple[str, dict]]:
        return [(k, v) for k, v in self.all(col) if v.get(field) == value]

    def where_gt(self, col: str, field: str, value: Any) -> list[tuple[str, dict]]:
        return [(k, v) for k, v in self.all(col) if (v.get(field) or 0) > value]

    def recent(self, col: str, field: str, limit: int) -> list[tuple[str, dict]]:
        rows = sorted(self.all(col), key=lambda kv: kv[1].get(field) or "", reverse=True)
        return rows[:limit]

    def increment(self, col: str, doc_id: str, field: str, n: int = 1) -> None:
        with self._lock:
            c = self._col(col)
            doc = c.setdefault(doc_id, {})
            doc[field] = (doc.get(field) or 0) + n
            self._save()

    def delete_all(self, col: str) -> None:
        with self._lock:
            self.d[col] = {}
            self._save()

    def batch_set(self, col: str, items: list[tuple[str, dict]]) -> None:
        with self._lock:
            c = self._col(col)
            for doc_id, data in items:
                c[doc_id] = copy.deepcopy(data)
            self._save()

    def delete_where(self, col: str, field: str, value: Any) -> None:
        with self._lock:
            c = self._col(col)
            for k in [k for k, v in c.items() if v.get(field) == value]:
                c.pop(k)
            self._save()


# ====================================================================== Firestore 저장소
class FirestoreStore:
    def __init__(self) -> None:
        import firebase_admin
        from firebase_admin import firestore

        if not firebase_admin._apps:
            firebase_admin.initialize_app()
        self.db = firestore.client()
        self._fs = firestore

    def get(self, col: str, doc_id: str) -> dict | None:
        snap = self.db.collection(col).document(doc_id).get()
        return snap.to_dict() if snap.exists else None

    def set(self, col: str, doc_id: str, data: dict, merge: bool = False) -> None:
        self.db.collection(col).document(doc_id).set(data, merge=merge)

    def add(self, col: str, data: dict) -> str:
        ref = self.db.collection(col).document()
        ref.set(data)
        return ref.id

    def create(self, col: str, doc_id: str, data: dict) -> bool:
        from google.api_core.exceptions import AlreadyExists

        try:
            self.db.collection(col).document(doc_id).create(data)
            return True
        except AlreadyExists:
            return False

    def delete(self, col: str, doc_id: str) -> None:
        self.db.collection(col).document(doc_id).delete()

    def all(self, col: str) -> list[tuple[str, dict]]:
        return [(s.id, s.to_dict()) for s in self.db.collection(col).stream()]

    def _filter(self, col: str, field: str, op: str, value: Any):
        from google.cloud.firestore_v1.base_query import FieldFilter

        return self.db.collection(col).where(filter=FieldFilter(field, op, value))

    def where(self, col: str, field: str, value: Any) -> list[tuple[str, dict]]:
        return [(s.id, s.to_dict()) for s in self._filter(col, field, "==", value).stream()]

    def where_gt(self, col: str, field: str, value: Any) -> list[tuple[str, dict]]:
        return [(s.id, s.to_dict()) for s in self._filter(col, field, ">", value).stream()]

    def recent(self, col: str, field: str, limit: int) -> list[tuple[str, dict]]:
        q = self.db.collection(col).order_by(field, direction=self._fs.Query.DESCENDING).limit(limit)
        return [(s.id, s.to_dict()) for s in q.stream()]

    def increment(self, col: str, doc_id: str, field: str, n: int = 1) -> None:
        self.db.collection(col).document(doc_id).set({field: self._fs.Increment(n)}, merge=True)

    def _batched(self, refs_ops) -> None:
        batch = self.db.batch()
        count = 0
        for op in refs_ops:
            op(batch)
            count += 1
            if count >= 400:
                batch.commit()
                batch = self.db.batch()
                count = 0
        if count:
            batch.commit()

    def delete_all(self, col: str) -> None:
        refs = [s.reference for s in self.db.collection(col).select([]).stream()]
        self._batched([(lambda b, r=r: b.delete(r)) for r in refs])

    def batch_set(self, col: str, items: list[tuple[str, dict]]) -> None:
        c = self.db.collection(col)
        self._batched([(lambda b, i=i, d=d: b.set(c.document(i), d)) for i, d in items])

    def delete_where(self, col: str, field: str, value: Any) -> None:
        refs = [s.reference for s in self._filter(col, field, "==", value).stream()]
        self._batched([(lambda b, r=r: b.delete(r)) for r in refs])


# ====================================================================== 선택
_store: Any = None
_lock = threading.Lock()


def running_in_cloud() -> bool:
    return bool(os.environ.get("K_SERVICE") or os.environ.get("FUNCTION_TARGET"))


def store():
    global _store
    with _lock:
        if _store is None:
            kind = os.environ.get("STORE", "firestore" if running_in_cloud() else "json")
            if kind == "firestore":
                _store = FirestoreStore()
            elif kind == "memory":
                _store = MemoryStore()
            else:
                path = os.environ.get("LOCAL_STORE_PATH", str(Path(__file__).resolve().parents[2] / "data" / "local_store.json"))
                _store = MemoryStore(path)
        return _store


def use_store(s) -> None:
    """시험용: 저장소를 바꿔 끼움."""
    global _store
    with _lock:
        _store = s
    _cache.clear()


# ====================================================================== 설정·비밀값(짧게 캐시)
DEFAULT_SETTINGS: dict[str, Any] = {
    "chatbot_enabled": True,
    "org_name": "영남대학교기술지주",
    "program_name": "모두의 창업",
    "welcome": (
        "창업활동자금 정산 결과 불인정된 항목이 왜 불인정인지, 가이드에 적힌 조문을 그대로 보여 드리고 "
        "차근차근 설명해 드립니다. 아래 항목을 누르거나 궁금한 점을 입력해 주세요."
    ),
    "notice": "",
    "answer_mode": "auto",  # auto: OpenAI 키가 있으면 AI, 없거나 실패하면 조문 안내 / guide: 조문 안내만
    "contact": "영남대학교기술지주 기술사업팀 053-810-4325, 053-810-4326",
    "kb_version": 0,
    "idea_enabled": True,  # AI 심층진단 접수 여부
    "idea_daily_limit": 50,  # AI 심층진단 하루 최대 접수 건수
    "idea_wait_hours": 24,  # 접수한 뒤 결과를 확인하러 오라고 안내할 시간
}

_cache: dict[str, tuple[float, Any]] = {}
CACHE_SEC = 10


def _cached(key: str, loader):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SEC:
        return copy.deepcopy(hit[1])
    val = loader()
    _cache[key] = (time.time(), val)
    return copy.deepcopy(val)


def settings_all() -> dict[str, Any]:
    def load():
        out = dict(DEFAULT_SETTINGS)
        out.update(store().get("config", "settings") or {})
        return out

    return _cached("settings", load)


def setting(key: str) -> Any:
    return settings_all().get(key)


def settings_update(values: dict[str, Any]) -> None:
    store().set("config", "settings", values, merge=True)
    _cache.pop("settings", None)


def secrets_all() -> dict[str, Any]:
    return _cached("secrets", lambda: store().get("config", "secrets") or {})


def secrets_update(values: dict[str, Any]) -> None:
    store().set("config", "secrets", values, merge=True)
    _cache.pop("secrets", None)


def bump_kb_version() -> int:
    v = int(settings_all().get("kb_version") or 0) + 1
    settings_update({"kb_version": v})
    return v
