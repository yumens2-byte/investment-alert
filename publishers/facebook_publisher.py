"""
제목: Facebook 페이지 텍스트 게시 (DN2026_0136, P1)
내용: investment-os publishers/facebook_publisher.py v1.0.0(FB-1, 2026-10-05)의 텍스트(/feed)
      경로를 이식했다. 차이: DRY_RUN 전역값 대신 dry_run 인자를 받는다(파이프라인 모드로 제어),
      설정은 config/facebook_settings.py 에서 호출 시점에 읽는다. 이미지 게시는 이식하지 않았다.

운영 원칙(원본과 동일)
  - 쓰기 요청은 재시도하지 않는다(중복 게시 방지).
  - status: ok(게시 확정) / failed(미게시 확정) / unknown(전송 후 응답 미확정) / dry_run / disabled
  - 토큰은 로그·결과에 남기지 않는다(_redact). 예외를 밖으로 던지지 않는다.
"""

from __future__ import annotations

import re
from typing import Any

import requests

from config import facebook_settings as fb
from core.logger import get_logger

VERSION = "1.0.0"

logger = get_logger(__name__)

_MASK = "***"
_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(access_token|input_token)=[^&\s'\"<>]+"), rf"\1={_MASK}"),
    (re.compile(r"(?i)(\"?access_token\"?\s*:\s*\")[^\"]+"), rf"\1{_MASK}"),
    (re.compile(r"\bEAA[A-Za-z0-9]{20,}"), f"EAA{_MASK}"),
)


def _redact(text: Any) -> str:
    s = str(text)
    token = fb.page_token()
    if token and len(token) >= 8:
        s = s.replace(token, _MASK)
    for pattern, repl in _TOKEN_PATTERNS:
        s = pattern.sub(repl, s)
    return s


def _result(status: str, post_id: str = "", reason: str = "", error_code: int | None = None) -> dict:
    return {"success": status in ("ok", "dry_run"), "status": status, "post_id": post_id,
            "reason": reason, "error_code": error_code}


def _classify_error(code: int | None, http_status: int) -> str:
    if code == 190 or http_status == 401:
        return "auth_error"
    if code == 200:
        return "permission_error"
    if code == 80001:
        return "rate_limited"
    return "api_error"


def is_configured() -> bool:
    return bool(fb.page_id() and fb.page_token())


def publish_text(text: str, dry_run: bool) -> dict:
    """제목: 페이지에 텍스트 게시. 반환 dict: success, status, post_id, reason, error_code"""
    if not text or not text.strip():
        return _result("failed", reason="empty_text")
    logger.info(f"[FBPublisher] v{VERSION} {'[DRY RUN] ' if dry_run else ''}게시 시작 ({len(text)}자)")
    if dry_run:
        return _result("dry_run")
    if not is_configured():
        logger.warning("[FBPublisher] FACE_PAGE_ID / FACE_PAGE_TOKEN 미설정 — 게시 건너뜀")
        return _result("disabled", reason="not_configured")

    url = f"{fb.GRAPH_BASE}/{fb.page_id()}/feed"
    try:
        resp = requests.post(url, data={"message": text, "access_token": fb.page_token()},
                             timeout=fb.HTTP_TIMEOUT_SEC)
    except requests.exceptions.ConnectTimeout as e:
        logger.error(f"[FBPublisher] 연결 실패(미전송): {_redact(e)}")
        return _result("failed", reason="connect_timeout")
    except requests.exceptions.RequestException as e:
        logger.error(f"[FBPublisher] 응답 미확정 — 게시 여부 확인 필요: {_redact(e)}")
        return _result("unknown", reason=f"request_error:{type(e).__name__}")

    if resp.status_code == 200:
        try:
            body = resp.json()
        except ValueError:
            return _result("unknown", reason="invalid_json")
        post_id = str(body.get("post_id") or body.get("id") or "")
        if not post_id:
            return _result("unknown", reason="no_post_id")
        logger.info(f"[FBPublisher] 게시 완료: post_id={post_id}")
        return _result("ok", post_id=post_id)

    try:
        err = resp.json().get("error", {}) or {}
        code, message = err.get("code"), str(err.get("message", ""))[:200]
    except ValueError:
        code, message = None, (resp.text or "")[:200]
    if resp.status_code >= 500:
        logger.error(f"[FBPublisher] 서버 오류 {resp.status_code} — 확인 필요: {_redact(message)}")
        return _result("unknown", reason=f"http_{resp.status_code}", error_code=code)
    reason = _classify_error(code, resp.status_code)
    logger.error(f"[FBPublisher] 게시 실패 {resp.status_code} {reason}: {_redact(message)}")
    return _result("failed", reason=reason, error_code=code)
