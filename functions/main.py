"""Firebase Cloud Functions 진입점 — /api/** 요청을 FastAPI 앱으로 넘김(서울 지역)."""
from a2wsgi import ASGIMiddleware
from firebase_functions import https_fn, options

from app.web import app as fastapi_app

_wsgi = ASGIMiddleware(fastapi_app)


@https_fn.on_request(
    region="asia-northeast3",
    memory=options.MemoryOption.GB_1,
    cpu=1,
    concurrency=40,
    timeout_sec=120,
    max_instances=10,
)
def api(req: https_fn.Request) -> https_fn.Response:
    return https_fn.Response.from_app(_wsgi, req.environ)
