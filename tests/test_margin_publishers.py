"""DN2026_0136 — 월간 카드 포맷(MS-13)·Facebook 게시 이식"""

from __future__ import annotations

import random

import pytest
import requests

from config import margin_settings as cfg
from detection import margin_metrics as mm
from detection import margin_reconcile as mr
from publishers import facebook_publisher as fbp
from publishers import margin_formatter as fmt
from tests.margin_fixtures import real_rows

FORBIDDEN = ("매수", "매도", "확률", "하락한다", "상승한다", "추천")


def _ctx() -> mm.MarginContext:
    dec = {m: mr.MonthDecision(m, cfg.CONFIRMED, r, ()) for m, r in real_rows().items()}
    return mm.build_context(dec)


@pytest.mark.parametrize("value,expected", [
    (1448360, "$1조 4,484억"), (423180, "$4,232억"), (1000000, "$1조"), (None, "—"),
])
def test_kr_usd(value, expected) -> None:
    assert fmt.kr_usd(value) == expected


def test_usd_pct_ratio() -> None:
    assert fmt.usd_b(1448360) == "$1,448.4B"
    assert fmt.usd_b(None) == "—"
    assert fmt.pct(-2.14) == "-2.1%" and fmt.pct(22.36, 2) == "+22.36%" and fmt.pct(None) == "—"
    assert fmt.ratio(3.42) == "3.42" and fmt.ratio(None) == "—"


def test_ms13_channel_texts() -> None:
    ctx = _ctx()
    x = fmt.format_x(ctx, random.Random(1))
    fb = fmt.format_facebook(ctx)
    tg = fmt.format_telegram(ctx)
    for text in (x, fb, tg):
        assert "FINRA" in text and fmt.DISCLAIMER in text
        assert not any(w in text for w in FORBIDDEN)
    assert "$1조 4,484억" in x and "전월 -2.1%" in x and "전년 +22.4%" in x
    assert "4개월 중 2개월 감소" in x
    assert "11월 공개" in x
    assert "MMF" in fb and "2010년 이전" in fb
    assert "$1,448.4B" in tg and "순신용잔고</b>  -$1,025.2B" in tg


def test_x_text_is_randomized() -> None:
    ctx = _ctx()
    texts = {fmt.format_x(ctx, random.Random(seed)) for seed in range(10)}
    assert len(texts) >= 2


def test_peak_line_variants() -> None:
    ctx = _ctx()
    assert fmt._peak_line(ctx).startswith("📌 12개월 고점(2026년 6월)")
    from dataclasses import replace
    assert fmt._peak_line(replace(ctx, debit_12m_peak_month="2026-10")) == "📌 12개월 최고치 경신"
    assert fmt._peak_line(replace(ctx, debit_12m_peak_month=None)) is None
    assert "Margin shadow" in fmt.format_ops("CONFLICT", "x", "shadow")


class _Resp:
    def __init__(self, status: int, body: dict | None = None, text: str = "") -> None:
        self.status_code, self._body, self.text = status, body, text

    def json(self) -> dict:
        if self._body is None:
            raise ValueError("no json")
        return self._body


@pytest.fixture
def fb_env(monkeypatch):
    monkeypatch.setenv("FACE_PAGE_ID", "123")
    monkeypatch.setenv("FACE_PAGE_TOKEN", "EAAtokenvalue1234567890abcdefgh")


def test_fb_dry_run_and_disabled(monkeypatch) -> None:
    monkeypatch.delenv("FACE_PAGE_ID", raising=False)
    monkeypatch.delenv("FACE_PAGE_TOKEN", raising=False)
    assert fbp.publish_text("hi", dry_run=True)["status"] == "dry_run"
    assert fbp.publish_text("hi", dry_run=False)["status"] == "disabled"
    assert fbp.publish_text("  ", dry_run=False)["status"] == "failed"
    assert fbp.is_configured() is False


@pytest.mark.parametrize("resp,status,reason", [
    (_Resp(200, {"id": "1_2"}), "ok", ""),
    (_Resp(200, {}), "unknown", "no_post_id"),
    (_Resp(200, None), "unknown", "invalid_json"),
    (_Resp(500, {"error": {"code": 2}}), "unknown", "http_500"),
    (_Resp(400, {"error": {"code": 190, "message": "bad"}}), "failed", "auth_error"),
    (_Resp(403, {"error": {"code": 200}}), "failed", "permission_error"),
    (_Resp(400, {"error": {"code": 80001}}), "failed", "rate_limited"),
    (_Resp(400, None, "oops"), "failed", "api_error"),
])
def test_fb_responses(monkeypatch, fb_env, resp, status, reason) -> None:
    monkeypatch.setattr(fbp.requests, "post", lambda *a, **k: resp)
    out = fbp.publish_text("hello", dry_run=False)
    assert out["status"] == status and out["reason"] == reason


def test_fb_network_errors(monkeypatch, fb_env) -> None:
    def connect_timeout(*a, **k):
        raise requests.exceptions.ConnectTimeout("x")

    def read_timeout(*a, **k):
        raise requests.exceptions.ReadTimeout("x")

    monkeypatch.setattr(fbp.requests, "post", connect_timeout)
    assert fbp.publish_text("a", dry_run=False)["status"] == "failed"
    monkeypatch.setattr(fbp.requests, "post", read_timeout)
    assert fbp.publish_text("a", dry_run=False)["status"] == "unknown"


def test_fb_redacts_token(fb_env) -> None:
    s = fbp._redact("url?access_token=EAAtokenvalue1234567890abcdefgh&x=1")
    assert "EAAtokenvalue" not in s and "***" in s
