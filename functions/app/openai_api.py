"""OpenAI 호출 — 답변 생성(Responses API)과 임베딩. API 키는 관리자 페이지에서 넣은 값을 씀."""
from __future__ import annotations

import logging
from typing import Any

import httpx

from . import store
from .config import settings

log = logging.getLogger("openai_api")


def api_key() -> str:
    return str(store.secrets_all().get("openai_api_key") or settings.env_openai_key or "").strip()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}


async def _post(path: str, payload: dict, timeout: float = 30.0) -> httpx.Response:
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
        return await client.post(f"{settings.openai_base_url}{path}", headers=_headers(), json=payload)


class ModelUnavailable(Exception):
    pass


async def create_response(payload: dict[str, Any]) -> dict[str, Any]:
    """Responses API 호출. 모델이 없으면 대체 모델로, 추론 설정을 못 받으면 설정을 빼고 다시 시도함."""
    if not api_key():
        raise ModelUnavailable("OpenAI API 키가 없음 — 관리자 페이지 설정에서 입력 필요")
    first = payload.get("model") or settings.text_model
    models = [first] + [m for m in settings.text_model_fallbacks if m != first]
    last_err = ""
    r = None
    for model in models:
        body = dict(payload)
        body["model"] = model
        if settings.reasoning_effort and "reasoning" not in body:
            body["reasoning"] = {"effort": settings.reasoning_effort}
        for _attempt in range(2):
            r = await _post("/responses", body, timeout=50.0)
            if r.status_code < 300:
                return r.json()
            last_err = f"{r.status_code} {r.text[:300]}"
            if r.status_code == 400 and "reasoning" in r.text.lower() and "reasoning" in body:
                body.pop("reasoning", None)
                continue
            break
        if r is not None and r.status_code in (400, 404) and "model" in r.text.lower():
            log.warning("모델 %s 사용 불가, 다음 모델 시도: %s", model, last_err)
            continue
        break
    raise ModelUnavailable(last_err)


def response_text(resp: dict[str, Any]) -> str:
    if isinstance(resp.get("output_text"), str):
        return resp["output_text"]
    parts: list[str] = []
    for item in resp.get("output", []) or []:
        if item.get("type") == "message":
            for c in item.get("content", []) or []:
                if c.get("type") in ("output_text", "text") and c.get("text"):
                    parts.append(c["text"])
    return "".join(parts)


async def embed(texts: list[str]) -> list[list[float]] | None:
    if not settings.use_embeddings or not api_key() or not texts:
        return None
    out: list[list[float]] = []
    try:
        for i in range(0, len(texts), 64):
            r = await _post("/embeddings", {"model": settings.embedding_model, "input": texts[i : i + 64]})
            if r.status_code >= 300:
                log.warning("임베딩 실패(키워드 검색만 사용): %s %s", r.status_code, r.text[:200])
                return None
            out.extend(d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"]))
        return out
    except httpx.HTTPError as e:
        log.warning("임베딩 오류(키워드 검색만 사용): %s", e)
        return None


async def check_key() -> dict:
    """관리자 페이지 '준비 상태'용: 키가 맞는지, 어떤 모델을 쓸 수 있는지."""
    if not api_key():
        return {"ok": False, "detail": "관리자 페이지 설정에서 OpenAI API 키를 넣어 주세요"}
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(f"{settings.openai_base_url}/models", headers=_headers())
    except httpx.HTTPError as e:
        return {"ok": False, "detail": str(e)}
    if r.status_code != 200:
        return {"ok": False, "detail": f"{r.status_code} {r.text[:120]}"}
    ids = {m["id"] for m in r.json().get("data", [])}
    usable = [m for m in [settings.text_model, *settings.text_model_fallbacks] if m in ids]
    return {"ok": bool(usable), "detail": ", ".join(usable) or "쓸 수 있는 모델 없음"}
