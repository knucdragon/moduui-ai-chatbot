import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "functions"))
sys.path.insert(0, str(ROOT))

os.environ["STORE"] = "memory"
os.environ["ADMIN_PASSWORD"] = "pw-initial"
os.environ["USE_EMBEDDINGS"] = "0"

import pytest  # noqa: E402

from app import chat, knowledge, store  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_store():
    store.use_store(store.MemoryStore())
    store.secrets_update({"openai_api_key": "sk-test-key-123456"})
    knowledge._index_version = -1
    knowledge.rebuild_index()
    chat._states.clear()
    chat._ip_hits.clear()
    yield


SAMPLE_DISALLOW_CSV = """성명,닉네임,전화번호,불인정항목,사용일,불인정금액,불인정사유,근거조문,비고
홍길동,길동이,010-1234-5678,노트북 구입,2026-10-15,"1,290,000",자산성 물품 구입,가이드 27쪽 자산성 물품,
홍길동,길동이,010-1234-5678,카페 음료,2026-10-20,18000,클린카드 제한업종,가이드 25쪽 제한업종,
김영희,영희,01099998888,택시비,2026-10-03,32000,업무 관련성 증빙 없음,가이드 14쪽 교통비,
김영희,영희2,01077776666,식대,2026-10-05,15000,식대 집행 불가,가이드 12쪽,
""".encode("utf-8")

SAMPLE_GUIDE_TXT = """제5조(자산성 물품) ① 창업활동자금으로 노트북, 태블릿, 카메라 등 사업 종료 후에도 남는 자산성 물품은 구입할 수 없다.
② 제1항을 위반하여 집행한 금액은 불인정하며 환수한다.

제6조(클린카드 제한업종) ① 음식점, 카페, 주점 등 클린카드 제한업종에서 결제한 금액은 불인정한다.
② 다만, 사전에 멘토기관의 승인을 받은 회의비는 예외로 한다.

제7조(교통비) 업무 수행을 위한 이동임을 출장 목적과 일정으로 증빙한 경우에 한하여 교통비를 인정한다.

제9조(소명) 불인정 통보를 받은 도전자는 통보일로부터 7일 이내에 소명서와 증빙자료를 멘토기관에 제출하여 재검토를 요청할 수 있다.
""".encode("utf-8")
