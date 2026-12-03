"""
제목: 미국 신용잔고 월간 카드 포맷 — X · Facebook · Telegram (DN2026_0136, P1)
내용: 상세설계 §11 발행 포맷 계약. 입력은 MarginContext 하나.
      - 필수 문구: 출처·기준월·약 3주 지연·투자 권유 아님
      - 금지: 예측·매매 권유, 확률 표현
      - 결측(None)은 '—'(STD-DATA-02)
      - X는 후킹·해시태그를 무작위로 고른다(STD-PUB-10)
"""

from __future__ import annotations

import random

from detection.margin_metrics import MarginContext, shift_month

VERSION = "1.0.0"

DASH = "—"
SOURCE_LINE = "자료: FINRA Margin Statistics"
DISCLAIMER = "투자 권유가 아닌 데이터 기록입니다"

X_HOOKS = (
    "📊 미국 '빚투' 체크 — FINRA 신용잔고",
    "📊 월가 신용잔고, 이번 달은?",
    "📊 미국 증권계좌 빚, 얼마나 늘었나",
    "📊 FINRA 신용잔고 월간 기록",
)
X_HASHTAGS = ("#미국증시", "#신용잔고", "#FINRA", "#빚투", "#레버리지", "#미국주식")


def kr_usd(millions: int | None) -> str:
    """제목: 백만 달러 → '$1조 4,484억' (억 단위 반올림)"""
    if millions is None:
        return DASH
    eok = round(millions / 100)
    jo, rem = divmod(eok, 10000)
    if jo == 0:
        return f"${rem:,}억"
    return f"${jo}조 {rem:,}억" if rem else f"${jo}조"


def usd_b(millions: int | None) -> str:
    """제목: 백만 달러 → '$1,448.4B'"""
    if millions is None:
        return DASH
    return f"${millions / 1000:,.1f}B"


def pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return DASH
    return f"{value:+.{digits}f}%"


def ratio(value: float | None) -> str:
    return DASH if value is None else f"{value:.2f}"


def month_kr(month: str) -> str:
    return f"{int(month[:4])}년 {int(month[5:7])}월"


def _published_kr(month: str) -> str:
    nxt = shift_month(month, 1)
    return f"{int(nxt[5:7])}월"


def _peak_line(ctx: MarginContext) -> str | None:
    if ctx.debit_12m_peak_month is None or ctx.decline_months_since_peak is None:
        return None
    if ctx.debit_12m_peak_month == ctx.as_of_month:
        return "📌 12개월 최고치 경신"
    span = _month_gap(ctx.debit_12m_peak_month, ctx.as_of_month)
    return (f"📌 12개월 고점({month_kr(ctx.debit_12m_peak_month)}) 이후 "
            f"{span}개월 중 {ctx.decline_months_since_peak}개월 감소")


def _month_gap(a: str, b: str) -> int:
    return (int(b[:4]) * 12 + int(b[5:7])) - (int(a[:4]) * 12 + int(a[5:7]))


def format_x(ctx: MarginContext, rng: random.Random | None = None) -> str:
    rng = rng or random.Random()
    lines = [
        f"{rng.choice(X_HOOKS)} ({month_kr(ctx.as_of_month)})",
        "",
        f"💳 신용잔고  {kr_usd(ctx.debit)}",
        f"   전월 {pct(ctx.debit_mom_pct)} · 전년 {pct(ctx.debit_yoy_pct)}",
        f"   12개월 고점 대비 {pct(ctx.debit_dd_from_12m_peak_pct)}",
        "",
        f"💵 증권계좌 현금(예탁금)  {kr_usd(ctx.fc_total)}",
        f"⚖️ 현금 1달러당 빚 {ratio(ctx.leverage_ratio)}달러 (1년 전 {ratio(ctx.leverage_ratio_1y)})",
    ]
    peak = _peak_line(ctx)
    if peak:
        lines += ["", peak]
    tags = rng.sample(X_HASHTAGS, k=3)
    lines += [
        "",
        f"{SOURCE_LINE} ({month_kr(ctx.as_of_month)}말, {_published_kr(ctx.as_of_month)} 공개)",
        f"※ {DISCLAIMER}",
        "",
        " ".join(tags),
    ]
    return "\n".join(lines)


def format_facebook(ctx: MarginContext) -> str:
    lines = [
        f"[미국 빚투 월간 리포트] {month_kr(ctx.as_of_month)}",
        "",
        "미국 증권사 고객이 주식을 사기 위해 빌린 돈(신용잔고)이",
        f"{month_kr(ctx.as_of_month)} 말 {kr_usd(ctx.debit)}로 집계됐습니다.",
        "",
        f"▪ 전월 대비 {pct(ctx.debit_mom_pct)}, 전년 대비 {pct(ctx.debit_yoy_pct)}",
        f"▪ 12개월 고점 대비 {pct(ctx.debit_dd_from_12m_peak_pct)}",
    ]
    peak = _peak_line(ctx)
    if peak:
        lines.append("▪ " + peak.replace("📌 ", ""))
    lines += [
        "",
        f"같은 시점 증권계좌에 남아 있는 현금은 {kr_usd(ctx.fc_total)}입니다.",
        f"현금 1달러당 빚이 {ratio(ctx.leverage_ratio)}달러입니다"
        f"(1년 전 {ratio(ctx.leverage_ratio_1y)}달러).",
        "",
        "📎 알아두실 점",
        "· 이 수치는 매월 말 기준이며, 약 3주 뒤에 공개됩니다.",
        "· '현금'은 증권계좌 안의 인출 가능 현금만 포함합니다.",
        "  은행예금·MMF로 자동 이체된 대기자금은 빠져 있습니다.",
        "· 2010년 이전에는 집계 방식이 달라 장기 비교 시 주의가 필요합니다.",
        "",
        SOURCE_LINE,
        f"본 게시물은 {DISCLAIMER}.",
    ]
    return "\n".join(lines)


def format_telegram(ctx: MarginContext) -> str:
    """제목: Telegram HTML 본문(parse_mode=HTML)"""
    lines = [
        f"<b>🇺🇸 미국 신용잔고 | {ctx.as_of_month} (FINRA)</b>",
        "",
        f"<b>신용잔고</b>  {usd_b(ctx.debit)}",
        f"  MoM {pct(ctx.debit_mom_pct, 2)} · YoY {pct(ctx.debit_yoy_pct, 2)}",
        f"  12개월 고점 대비 {pct(ctx.debit_dd_from_12m_peak_pct, 2)}",
        "",
        f"<b>예탁금</b>  {usd_b(ctx.fc_total)}",
        f"  현금계좌 {usd_b(ctx.fc_cash)} / 신용계좌 {usd_b(ctx.fc_margin)}",
        "",
        f"<b>레버리지</b>  {ratio(ctx.leverage_ratio)}x  (1년 전 {ratio(ctx.leverage_ratio_1y)}x)",
        f"<b>순신용잔고</b>  {'-' if ctx.net_credit < 0 else ''}{usd_b(abs(ctx.net_credit))}",
    ]
    peak = _peak_line(ctx)
    if peak:
        lines.append(f"<b>추세</b>  {peak.replace('📌 ', '')}")
    lines += ["", f"<i>자료: FINRA · 월말 기준, 약 3주 지연 공개 · {DISCLAIMER}</i>"]
    return "\n".join(lines)


def format_ops(kind: str, detail: str, mode: str) -> str:
    """제목: 운영자 알림(TELEGRAM_INTERNAL_CHANNEL_ID) 본문"""
    return f"<b>[Margin {mode}] {kind}</b>\n{detail}"
