"""Firebase Cloud Functions 진입점 — /api/** 요청을 FastAPI 앱으로 넘김(서울 지역)."""
import os
import threading

from firebase_functions import https_fn, options

from app.web import app as fastapi_app

# a2wsgi는 만들 때 이벤트 루프 스레드를 띄움 → 서버가 프로세스를 복제(fork)한 뒤에 만들어야 하므로
# 요청을 처음 받을 때, 프로세스마다 하나씩 만듦
_wsgi = None
_pid = None
_lock = threading.Lock()


def _bridge():
    global _wsgi, _pid
    with _lock:
        if _wsgi is None or _pid != os.getpid():
            from a2wsgi import ASGIMiddleware

            _wsgi = ASGIMiddleware(fastapi_app)
            _pid = os.getpid()
        return _wsgi


@https_fn.on_request(
    region="asia-northeast3",
    memory=options.MemoryOption.GB_1,
    cpu=1,
    concurrency=40,
    timeout_sec=120,
    max_instances=10,
)
def api(req: https_fn.Request) -> https_fn.Response:
    return https_fn.Response.from_app(_bridge(), req.environ)
