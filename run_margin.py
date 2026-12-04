"""
제목: 미국 신용잔고 월간 파이프라인 진입점 (DN2026_0136, P1)
내용: 상세설계 v0.2. 경로 B(data/finra/ xlsx)를 파싱해 원값을 쌓고, 경로 A(Claude 예약 작업이
      ia_margin_vintage 에 넣은 웹 조회 원값)와 합의해 월별 상태를 정한 뒤,
      CONFIRMED 월만 월간 카드로 발행한다.

실행: python run_margin.py [--data-dir data/finra] [--out data/outputs/margin_context.json]
모드 MARGIN_MODE (STD-MODE-01)
  dry_run : 파싱·합의·계산·미리보기만. DB 쓰기·발행·알림 없음(DB 읽기는 가능하면 함)
  shadow  : + DB 기록 + 운영자 알림(TELEGRAM_INTERNAL_CHANNEL_ID)
  live    : + 월간 카드 발행(X · Telegram FREE · Facebook)
  그 외 값은 dry_run. 전역 DRY_RUN 은 쓰지 않는다(발행 객체에 dry_run 인자를 직접 넘김).
종료코드: 0 = 정상(발행 실패는 기록 후 0) / 1 = xlsx 형식 오류·DB 기록 실패·예상하지 못한 예외
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from collectors.margin_xlsx_parser import (
    MarginFormatError,
    MonthRow,
    file_sha256,
    find_latest_file,
    parse_finra_xlsx,
)
from config import margin_settings as cfg
from core.logger import configure_root_logger, get_logger
from detection.margin_metrics import MarginContext, build_context, shift_month
from detection.margin_reconcile import MonthDecision, decide_months, jump_warnings
from publishers import margin_formatter as fmt

VERSION = cfg.VERSION

logger = get_logger("run_margin")


# ────────────────────────────────────────────────
# 의존성 (테스트에서 주입)
# ────────────────────────────────────────────────
@dataclass
class Deps:
    store: object | None = None
    x_publish: Callable[[str], str] | None = None
    tg_free: Callable[[str], str] | None = None
    tg_internal: Callable[[str], str] | None = None
    fb_publish: Callable[[str], dict] | None = None
    fb_configured: Callable[[], bool] | None = None
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    sleep: Callable[[float], None] = time.sleep
    rng: random.Random = field(default_factory=random.Random)


def _default_deps(mode: str) -> Deps:
    from db.margin_store import MarginStore
    from publishers import facebook_publisher
    from publishers.telegram_publisher import TelegramPublisher
    from publishers.x_publisher import XPublisher

    live = mode == "live"
    deps = Deps(store=MarginStore(),
                fb_publish=lambda text: facebook_publisher.publish_text(text, dry_run=not live),
                fb_configured=facebook_publisher.is_configured)
    if mode in ("shadow", "live"):
        tg = TelegramPublisher(dry_run=False)
        deps.tg_internal = tg.publish_internal
    if live:
        deps.x_publish = XPublisher(dry_run=False).publish
        deps.tg_free = TelegramPublisher(dry_run=False).publish_free
    return deps


# ────────────────────────────────────────────────
# 시간 규칙
# ────────────────────────────────────────────────
def expected_month(now_kst: datetime) -> str:
    """제목: 지금(KST) 공개됐어야 하는 최신 월. FINRA는 다음 달 셋째 주에 공개한다"""
    prev = shift_month(f"{now_kst.year:04d}-{now_kst.month:02d}", -1)
    return prev if now_kst.day >= cfg.PUBLISH_DAY_FROM else shift_month(prev, -1)


def available_at(month: str, first_seen_iso: str | None) -> str:
    """
    제목: 그 값을 쓸 수 있게 된 시각(시점 정합, 상세설계 §5·D3)
    내용: min(처음 본 시각, 기준월 다음 달 말일 23:59 KST). 두 값 모두 실제 공개(다음 달 셋째 주)
          이후이므로 백테스트에서 미래 정보를 쓰지 않는다.
    """
    nxt2 = shift_month(month, 2)
    end_next = (datetime(int(nxt2[:4]), int(nxt2[5:7]), 1, tzinfo=cfg.KST)
                - timedelta(minutes=1))
    if first_seen_iso:
        seen = datetime.fromisoformat(first_seen_iso.replace("Z", "+00:00"))
        return min(seen, end_next).isoformat()
    return end_next.isoformat()


# ────────────────────────────────────────────────
# 단계
# ────────────────────────────────────────────────
@dataclass
class RunState:
    mode: str
    run_id: str
    alerts: list[tuple[str, str, str]] = field(default_factory=list)   # (dedupe_month, kind, detail)
    publish: dict[str, dict] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def load_b(data_dir: str, st: RunState) -> tuple[list[MonthRow], str | None, str | None]:
    path = find_latest_file(data_dir)
    if path is None:
        st.notes.append("경로 B 파일 없음")
        return [], None, None
    with open(path, "rb") as f:
        data = f.read()
    try:
        rows = parse_finra_xlsx(data)
    except MarginFormatError as e:
        st.errors.append("SOURCE_FORMAT")
        st.alerts.append(("format", "SOURCE_FORMAT", f"{os.path.basename(path)}: {e}"))
        return [], path, None
    logger.info(f"[Margin] 경로 B {os.path.basename(path)}: {len(rows)}개월 "
                f"({rows[0].month}~{rows[-1].month})")
    return rows, path, file_sha256(data)


def _changed(dec: MonthDecision, prev: dict[str, tuple[str, MonthRow]]) -> bool:
    before = prev.get(dec.month)
    return before is None or before[0] != dec.status or before[1] != dec.row


def build_monthly_records(decisions: dict[str, MonthDecision], prev: dict, first_seen: dict,
                          jump: set[str], run_id: str) -> list[dict]:
    from db.margin_store import month_to_date

    out = []
    for m, d in decisions.items():
        if not _changed(d, prev):
            continue
        out.append({
            "month": month_to_date(m), "status": d.status,
            "debit": d.row.debit, "fc_cash": d.row.fc_cash, "fc_margin": d.row.fc_margin,
            "fc_total": d.row.fc_total, "sources": list(d.sources), "reason": d.reason or None,
            "available_at": available_at(m, first_seen.get(m)), "jump_warn": m in jump,
            "version": VERSION, "run_id": run_id,
        })
    return out


def collect_alerts(decisions: dict[str, MonthDecision], prev: dict, now_kst: datetime,
                   st: RunState) -> None:
    for m, d in decisions.items():
        if d.status in (cfg.CONFLICT, cfg.REVISED) and _changed(d, prev):
            st.alerts.append((m, d.status, f"{m}: {d.reason}"))
    exp = expected_month(now_kst)
    cur = decisions.get(exp)
    if cur and cur.status == cfg.SINGLE and now_kst.day >= cfg.REMINDER_DAY:
        st.alerts.append((exp, "B_UPLOAD_NEEDED",
                          f"{exp} 경로 A만 있음 — FINRA xlsx를 data/finra/ 에 업로드해 주세요"))
    if cur is None and now_kst.day >= cfg.MISSING_ALERT_DAY:
        st.alerts.append((exp, "MISSING", f"{exp} 원값 없음(경로 A·B 모두)"))


def send_alerts(st: RunState, deps: Deps) -> None:
    if st.mode == "dry_run" or not st.alerts:
        return
    for month_key, kind, detail in st.alerts:
        channel = f"ops:{kind}"
        dedupe_month = month_key if month_key[:4].isdigit() else datetime.now(UTC).strftime("%Y-%m")
        try:
            if not deps.store.claim(dedupe_month, channel):  # type: ignore[union-attr]
                continue
            msg_id = deps.tg_internal(fmt.format_ops(kind, detail, st.mode))  # type: ignore[misc]
            deps.store.finish(dedupe_month, channel, "ok", post_id=msg_id)  # type: ignore[union-attr]
        except Exception as e:  # noqa: BLE001 — 알림 실패는 파이프라인을 멈추지 않는다
            logger.warning(f"[Margin] 운영자 알림 실패 {kind}: {type(e).__name__}")


def _latest_confirmed(decisions: dict[str, MonthDecision]) -> str | None:
    months = [m for m, d in decisions.items() if d.status == cfg.CONFIRMED]
    return max(months) if months else None


def _publish_one(st: RunState, deps: Deps, month: str, channel: str,
                 send: Callable[[], dict]) -> None:
    store = deps.store
    if not store.claim(month, channel):  # type: ignore[union-attr]
        st.publish[channel] = {"status": "skipped", "reason": "already_claimed"}
        return
    result = send()
    store.finish(month, channel, result["status"], post_id=result.get("post_id") or None,  # type: ignore[union-attr]
                 reason=result.get("reason") or None)
    st.publish[channel] = result


def _wrap_raise(fn: Callable[[str], str], text: str) -> dict:
    """제목: 예외를 던지는 발행 함수 → 결과 dict. 설정 누락은 failed, 그 외 예외는 unknown(STD-PUB-03)"""
    try:
        return {"status": "ok", "post_id": fn(text)}
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        status = "failed" if "환경변수 누락" in msg else "unknown"
        return {"status": status, "reason": f"{type(e).__name__}"}


def publish_card(ctx: MarginContext, st: RunState, deps: Deps, now_kst: datetime) -> None:
    month = ctx.as_of_month
    if now_kst.weekday() >= 5:
        st.notes.append("주말 — 카드 발행은 다음 평일 실행")
        return
    x_text = fmt.format_x(ctx, deps.rng)
    tg_text = fmt.format_telegram(ctx)
    fb_text = fmt.format_facebook(ctx)

    def send_x() -> dict:
        lo, hi = cfg.X_DELAY_RANGE_SEC
        deps.sleep(deps.rng.uniform(lo, hi))
        return _wrap_raise(deps.x_publish, x_text)  # type: ignore[arg-type]

    def send_tg() -> dict:
        res = _wrap_raise(deps.tg_free, tg_text)  # type: ignore[arg-type]
        if res["status"] == "ok" and deps.tg_internal:
            _wrap_raise(deps.tg_internal, tg_text)   # 검수 사본(기록하지 않음)
        return res

    def send_fb() -> dict:
        if not (deps.fb_configured and deps.fb_configured()):
            return {"status": "disabled", "reason": "not_configured"}
        return deps.fb_publish(fb_text)  # type: ignore[misc]

    for channel, send in (("x", send_x), ("telegram", send_tg), ("facebook", send_fb)):
        _publish_one(st, deps, month, channel, send)


def _write_outputs(out_path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    ctx = payload.get("context") or {}
    lines = [f"## Margin v{VERSION} — mode={payload['mode']}",
             f"- 경로 B 파일: {payload.get('b_file') or '-'}",
             f"- 상태 집계: {payload.get('status_counts')}",
             f"- 최신 월: {ctx.get('as_of_month', '-')} ({ctx.get('status', '-')})",
             f"- 카드 대상: {payload.get('card_month') or '-'}",
             f"- 알림: {[a[1] + ' ' + a[0] for a in payload.get('alerts', [])]}",
             f"- 발행: {payload.get('publish')}",
             f"- 오류: {payload.get('errors')} / 메모: {payload.get('notes')}"]
    if payload.get("preview"):
        lines += ["", "### 미리보기(X)", "```", payload["preview"], "```"]
    with open(summary, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def run(data_dir: str, out_path: str, mode: str, deps: Deps) -> int:
    run_id = os.getenv("GITHUB_RUN_ID") or datetime.now(UTC).strftime("local-%Y%m%d%H%M%S")
    st = RunState(mode=mode, run_id=run_id)
    now_kst = deps.now().astimezone(cfg.KST)
    write = mode in ("shadow", "live")

    b_rows, b_path, b_sha = load_b(data_dir, st)

    a_latest: dict[str, MonthRow] = {}
    prev: dict[str, tuple[str, MonthRow]] = {}
    first_seen: dict[str, str] = {}
    try:
        if write and b_rows:
            deps.store.insert_vintage(b_rows, cfg.SOURCE_B, run_id, file_sha256=b_sha)  # type: ignore[union-attr]
        since = shift_month(expected_month(now_kst), -cfg.A_LOOKBACK_MONTHS)
        a_latest = {m: v[0] for m, v in deps.store.fetch_vintage_latest(cfg.SOURCE_A, since).items()}  # type: ignore[union-attr]
        prev = deps.store.fetch_monthly()  # type: ignore[union-attr]
        first_seen = deps.store.fetch_first_seen()  # type: ignore[union-attr]
    except Exception as e:  # noqa: BLE001
        if write:
            st.errors.append("DB_WRITE_FAILED")
            logger.error(f"[Margin] DB 접근 실패: {type(e).__name__}")
        else:
            st.notes.append(f"dry_run DB 읽기 생략({type(e).__name__})")

    decisions = decide_months(a_latest, {r.month: r for r in b_rows}, prev)
    jump = jump_warnings(decisions)
    ctx = build_context(decisions)
    card_month = _latest_confirmed(decisions)
    card_ctx = build_context(decisions, as_of=card_month) if card_month else None
    collect_alerts(decisions, prev, now_kst, st)

    if write and "DB_WRITE_FAILED" not in st.errors:
        try:
            deps.store.upsert_monthly(build_monthly_records(decisions, prev, first_seen, jump, run_id))  # type: ignore[union-attr]
        except Exception as e:  # noqa: BLE001
            st.errors.append("DB_WRITE_FAILED")
            logger.error(f"[Margin] 월별 기록 실패: {type(e).__name__}")

    send_alerts(st, deps)

    stale_limit = shift_month(expected_month(now_kst), -1)
    if (mode == "live" and card_ctx and not st.errors
            and card_ctx.as_of_month >= stale_limit):
        publish_card(card_ctx, st, deps, now_kst)
    elif mode == "live" and card_ctx:
        st.notes.append(f"카드 미발행: 대상 {card_ctx.as_of_month} (기준 {stale_limit} 이상, 오류 없음 필요)")

    counts: dict[str, int] = {}
    for d in decisions.values():
        counts[d.status] = counts.get(d.status, 0) + 1
    _write_outputs(out_path, {
        "version": VERSION, "mode": mode, "run_id": run_id,
        "b_file": os.path.basename(b_path) if b_path else None, "b_sha256": b_sha,
        "status_counts": counts, "context": ctx.to_dict() if ctx else None,
        "card_month": card_month, "alerts": st.alerts, "publish": st.publish,
        "errors": st.errors, "notes": st.notes,
        "preview": fmt.format_x(card_ctx, deps.rng) if card_ctx else None,
    })
    logger.info(f"[Margin] v{VERSION} 완료 | 상태 {counts} | 오류 {st.errors} | 발행 {st.publish}")
    return 1 if st.errors else 0


def main(argv: list[str] | None = None, deps: Deps | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=cfg.DATA_DIR)
    ap.add_argument("--out", default=cfg.OUTPUT_JSON)
    args = ap.parse_args(argv)
    configure_root_logger()
    mode = cfg.current_mode()
    logger.info(f"[Margin] v{VERSION} 시작 | mode={mode} | run_id={os.getenv('GITHUB_RUN_ID', '-')} "
                f"| sha={(os.getenv('GITHUB_SHA') or '-')[:7]}")
    try:
        return run(args.data_dir, args.out, mode, deps or _default_deps(mode))
    except Exception as e:  # noqa: BLE001
        logger.exception(f"[Margin] 예상하지 못한 예외: {type(e).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
