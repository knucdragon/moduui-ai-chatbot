"""고정 설정 — 환경변수(배포 시 functions/.env)에서 읽음. 바꿀 일이 잦은 값은 관리자 페이지 설정(Firestore)에 둠."""
from __future__ import annotations

import os
from pathlib import Path

FUNCTIONS_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = FUNCTIONS_DIR.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_load_dotenv(FUNCTIONS_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


class Settings:
    openai_base_url: str = _env("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    text_model: str = _env("TEXT_MODEL", "gpt-6.1-terra")
    text_model_fallbacks: list[str] = [
        m.strip() for m in _env("TEXT_MODEL_FALLBACKS", "gpt-6-luna,gpt-5.4-mini").split(",") if m.strip()
    ]
    idea_model: str = _env("IDEA_MODEL", "gpt-6.1-terra")  # 아이디어 진단용
    reasoning_effort: str = _env("REASONING_EFFORT", "low")
    embedding_model: str = _env("EMBEDDING_MODEL", "text-embedding-3-small")
    use_embeddings: bool = _env("USE_EMBEDDINGS", "1").lower() in ("1", "true", "yes", "on")

    # 처음 관리자 비밀번호(관리자 페이지에서 바꾸면 그 값이 우선)
    initial_admin_password: str = _env("ADMIN_PASSWORD")
    # 환경변수로 키를 줄 수도 있음(관리자 페이지에서 넣은 키가 우선)
    env_openai_key: str = _env("OPENAI_API_KEY")

    auth_fail_limit: int = _env_int("AUTH_FAIL_LIMIT", 5)
    chat_rate_per_10min: int = _env_int("CHAT_RATE_PER_10MIN", 30)
    chat_max_turns: int = _env_int("CHAT_MAX_TURNS", 60)
    session_hours: int = _env_int("SESSION_HOURS", 3)
    max_tool_rounds: int = _env_int("MAX_TOOL_ROUNDS", 3)


settings = Settings()
