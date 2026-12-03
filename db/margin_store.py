"""
제목: 신용잔고 Supabase 기록 (DN2026_0136, P1)
내용: 테이블(db/migrations/009_add_margin_tables.sql)
        ia_margin_vintage  — 소스별 원값 이력(INSERT 전용, 시점 정합)
        ia_margin_monthly  — 월별 확정값·상태
        ia_margin_publish  — 채널별 발행·운영자 알림 1회 기록
      호출 패턴: client.table(...).select/insert/upsert/update(...).execute() (STD-DB-01)
      쓰기는 shadow·live 모드에서만 한다. dry_run 에서는 읽기만 한다.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

from collectors.margin_xlsx_parser import MonthRow
from core.logger import get_logger

VERSION = "1.0.0"

logger = get_logger(__name__)

VINTAGE = "ia_margin_vintage"
MONTHLY = "ia_margin_monthly"
PUBLISH = "ia_margin_publish"
_PAGE = 1000


def month_to_date(month: str) -> str:
    return f"{month}-01"


def date_to_month(value: str) -> str:
    return str(value)[:7]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def row_from_record(rec: dict) -> MonthRow:
    return MonthRow(
        month=date_to_month(rec["month"]),
        debit=int(rec["debit"]),
        fc_cash=None if rec.get("fc_cash") is None else int(rec["fc_cash"]),
        fc_margin=None if rec.get("fc_margin") is None else int(rec["fc_margin"]),
        fc_total=int(rec["fc_total"]),
    )


class MarginStore:
    def __init__(self, client: object | None = None) -> None:
        self._client = client

    def _get_client(self):
        if self._client is not None:
            return self._client
        url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
        key = os.getenv("SUPABASE_KEY") or ""
        if not url or not key:
            raise RuntimeError("SUPABASE_URL/SUPABASE_KEY 환경변수 미설정")
        from supabase import create_client  # type: ignore[import]

        self._client = create_client(url, key)
        return self._client

    # ── 읽기 ────────────────────────────────────────────
    def fetch_vintage_latest(self, source: str, since_month: str) -> dict[str, tuple[MonthRow, str]]:
        """제목: 소스별 월마다 가장 최근 원값 {month: (MonthRow, fetched_at)}"""
        res = (
            self._get_client().table(VINTAGE)
            .select("month,debit,fc_cash,fc_margin,fc_total,fetched_at")
            .eq("source", source).gte("month", month_to_date(since_month))
            .order("fetched_at", desc=True).range(0, _PAGE - 1).execute()
        )
        out: dict[str, tuple[MonthRow, str]] = {}
        for rec in res.data or []:
            m = date_to_month(rec["month"])
            if m not in out:           # 최신 fetched_at 우선
                out[m] = (row_from_record(rec), str(rec["fetched_at"]))
        return out

    def fetch_first_seen(self) -> dict[str, str]:
        """제목: 월별 원값을 처음 본 시각(소스 무관) — available_at 산출용"""
        res = (
            self._get_client().table(VINTAGE).select("month,fetched_at")
            .order("fetched_at", desc=False).range(0, 9999).execute()
        )
        out: dict[str, str] = {}
        for rec in res.data or []:
            out.setdefault(date_to_month(rec["month"]), str(rec["fetched_at"]))
        return out

    def fetch_monthly(self) -> dict[str, tuple[str, MonthRow]]:
        res = (
            self._get_client().table(MONTHLY)
            .select("month,status,debit,fc_cash,fc_margin,fc_total")
            .range(0, _PAGE - 1).execute()
        )
        return {date_to_month(r["month"]): (r["status"], row_from_record(r)) for r in res.data or []}

    # ── 쓰기 (shadow·live) ─────────────────────────────────
    def insert_vintage(self, rows: list[MonthRow], source: str, run_id: str,
                       file_sha256: str | None = None) -> int:
        """제목: 원값 이력 INSERT — 같은 (month, source, value_hash)는 건너뜀(멱등)"""
        if not rows:
            return 0
        payload = [{
            "month": month_to_date(r.month), "source": source,
            "debit": r.debit, "fc_cash": r.fc_cash, "fc_margin": r.fc_margin,
            "fc_total": r.fc_total, "value_hash": r.value_hash(),
            "file_sha256": file_sha256, "run_id": run_id,
        } for r in rows]
        self._get_client().table(VINTAGE).upsert(
            payload, on_conflict="month,source,value_hash", ignore_duplicates=True,
        ).execute()
        return len(payload)

    def upsert_monthly(self, records: list[dict]) -> None:
        if records:
            stamped = [{**r, "updated_at": _now_iso()} for r in records]
            self._get_client().table(MONTHLY).upsert(stamped, on_conflict="month").execute()

    # ── 발행·알림 1회 기록 (STD-PUB-01: pending 선기록 → 발행 → 결과) ──
    def claim(self, month: str, channel: str) -> bool:
        """제목: pending 행을 만든다. 이미 있으면 False — 자동 재발행하지 않음(STD-PUB-03)"""
        client = self._get_client()
        existing = (client.table(PUBLISH).select("status")
                    .eq("month", month_to_date(month)).eq("channel", channel).limit(1).execute())
        if existing.data:
            logger.info(f"[MarginStore] {month} {channel} 기존 행 status="
                        f"{existing.data[0].get('status')} → 건너뜀")
            return False
        client.table(PUBLISH).insert({
            "month": month_to_date(month), "channel": channel, "status": "pending",
            "updated_at": _now_iso(),
        }).execute()
        return True

    def finish(self, month: str, channel: str, status: str,
               post_id: str | None = None, reason: str | None = None) -> None:
        (self._get_client().table(PUBLISH)
         .update({"status": status, "post_id": post_id, "reason": reason,
                  "updated_at": _now_iso()})
         .eq("month", month_to_date(month)).eq("channel", channel).execute())
