"""관리자 비밀번호 재설정 — Firebase 콘솔에서 코드를 볼 수 있는 소유자만 가능."""
import time

import pytest
from fastapi.testclient import TestClient

from app import store, web


@pytest.fixture
def c():
    return TestClient(web.app)


def code():
    return store.store().get("config", "password_reset")["code"]


def finish(c, value, new="new-pass-99"):
    return c.post("/api/admin/reset/finish", json={"code": value, "new": new})


def login(c, pw):
    return c.post("/api/admin/login", json={"password": pw}).status_code


def test_reset(c):
    r = c.post("/api/admin/reset/start", json={})
    assert r.status_code == 200 and code() not in r.text and "password_reset" in r.json()["url"]
    assert finish(c, "AAAA-BBBB-CCCC").status_code == 400 and login(c, "pw-initial") == 200
    assert finish(c, code(), "짧음").status_code == 400
    assert finish(c, " " + code().lower().replace("-", " ")).status_code == 200
    assert login(c, "new-pass-99") == 200 and login(c, "pw-initial") == 401
    assert store.store().get("config", "password_reset") is None  # 한 번 쓰면 사라짐


def test_nothing_without_code(c):
    for v in ("", "undefined", "None"):
        assert finish(c, v).status_code == 400
    c.post("/api/admin/reset/start", json={})
    store.store().set("config", "password_reset", {"code": ""}, merge=True)
    assert finish(c, "").status_code == 400 and login(c, "pw-initial") == 200


def test_restart_keeps_code_and_expiry(c):
    c.post("/api/admin/reset/start", json={})
    a = code()
    c.post("/api/admin/reset/start", json={})
    assert code() == a  # 다른 사람이 다시 눌러도 바뀌지 않음
    store.store().set("config", "password_reset", {"ts": time.time() - 31 * 60}, merge=True)
    assert finish(c, a).status_code == 400
    c.post("/api/admin/reset/start", json={})
    assert code() != a


def test_try_limit_and_cross_site(c):
    c.post("/api/admin/reset/start", json={})
    codes = [finish(c, f"WRNG-{i:04d}-XXXX").status_code for i in range(web.RESET_TRY + 1)]
    assert codes[-1] == 429 and finish(c, code()).status_code == 429 and login(c, "pw-initial") == 200
    assert c.post("/api/admin/reset/start", json={}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
