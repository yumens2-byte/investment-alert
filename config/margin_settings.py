"""
제목: 미국 신용잔고(FINRA) 월간 파이프라인 설정 (DN2026_0136, P1)
내용: 상세설계 v0.2 — 경로 A(Claude 예약 작업 웹 조회)·경로 B(월 1회 xlsx 업로드)를
      합의해 월별 확정값을 만들고, CONFIRMED 월만 월간 카드로 발행한다.
      사람이 바꾸는 값은 이 파일의 상수로만 둔다(변경은 DN + VERSION 갱신).
"""

from __future__ import annotations

import logging
import os
from datetime import timedelta, timezone

VERSION = "1.0.0"

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

# ── 모드 (STD-MODE-01) ───────────────────────────────────────
MODES = ("dry_run", "shadow", "live")
MODE_ENV = "MARGIN_MODE"

# ── 경로 B (xlsx) ──────────────────────────────────────────
DATA_DIR = "data/finra"
XLSX_NAME_PREFIX = "margin-statistics_"     # margin-statistics_YYYY-MM.xlsx
EXPECTED_HEADER_KEY = "debit balances"      # 첫 행(헤더)에 반드시 포함
SPLIT_START_MONTH = "2010-02"               # 이 월부터 예탁금이 현금·신용 계좌로 나뉜다

# ── 소스 이름 (ia_margin_vintage.source CHECK와 동일) ───────────
SOURCE_A = "claude_webfetch"
SOURCE_B = "finra_xlsx_manual"

# ── 상태 (ia_margin_monthly.status CHECK와 동일) ──────────────
CONFIRMED = "CONFIRMED"
FILE_ONLY = "FILE_ONLY"
SINGLE = "SINGLE"
CONFLICT = "CONFLICT"
REVISED = "REVISED"
STATUSES = (CONFIRMED, FILE_ONLY, SINGLE, CONFLICT, REVISED)
# 판정 엔진(F5)에서 값을 쓸 수 있는 상태 — CONFLICT는 B 값(원본 파일)을 쓴다
USABLE_STATUSES = frozenset({CONFIRMED, FILE_ONLY, SINGLE, CONFLICT, REVISED})

# ── 검증·알림 기준 ──────────────────────────────────────────
JUMP_WARN_PCT = 20.0        # 신용잔고 전월 대비 변동 경고(거부하지 않음)
A_LOOKBACK_MONTHS = 24      # DB에서 경로 A 원값을 읽는 기간(월)
REMINDER_DAY = 25           # 이 날(KST) 이후 SINGLE이면 xlsx 업로드 독촉 1회
MISSING_ALERT_DAY = 28      # 이 날(KST) 이후 기대 월이 없으면 알림
PUBLISH_DAY_FROM = 16       # FINRA 공개(다음 달 셋째 주) 이후에만 기대 월로 본다

# ── 발행 ─────────────────────────────────────────────────
CHANNELS = ("x", "telegram", "facebook")
X_DELAY_RANGE_SEC = (180, 600)   # X 발행 전 무작위 대기(STD-PUB-10)

# ── 경로 ─────────────────────────────────────────────────
OUTPUT_JSON = "data/outputs/margin_context.json"


def parse_mode(raw: str | None) -> str:
    """MARGIN_MODE 파서. 3값 외(빈 값·오타 포함)는 dry_run으로 강등하고 WARNING."""
    value = (raw or "").strip().lower()
    if value in MODES:
        return value
    if value:
        logger.warning("[Margin] %s=%r 은 표준값이 아님 → dry_run 처리", MODE_ENV, raw)
    return "dry_run"


def current_mode() -> str:
    return parse_mode(os.getenv(MODE_ENV))
