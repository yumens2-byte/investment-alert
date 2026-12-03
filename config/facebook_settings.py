"""
제목: Facebook 페이지 게시 설정 (DN2026_0136, P1)
내용: investment-os config/settings.py 의 FACE_* 값과 같은 이름·버전을 쓴다.
      Secret 이름: FACE_PAGE_ID, FACE_PAGE_TOKEN (이 레포에 신규 등록 필요).
      값은 호출 시점에 환경변수에서 읽는다(테스트에서 monkeypatch 가능).
"""

from __future__ import annotations

import os

GRAPH_BASE = "https://graph.facebook.com/v25.0"
HTTP_TIMEOUT_SEC = 60


def page_id() -> str:
    return (os.getenv("FACE_PAGE_ID") or "").strip()


def page_token() -> str:
    return (os.getenv("FACE_PAGE_TOKEN") or "").strip()
