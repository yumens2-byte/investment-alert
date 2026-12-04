"""
제목: 신용잔고 파생 지표 — MarginContext (DN2026_0136, P1)
내용: 월간 카드와 데드캣 판정(F5, P2)이 함께 쓰는 계약. 결측은 None(STD-DATA-02).
      상세설계 §9 MarginContext 표.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from config import margin_settings as cfg
from detection.margin_reconcile import MonthDecision

VERSION = "1.0.0"


@dataclass(frozen=True)
class MarginContext:
    as_of_month: str
    status: str
    single_source: bool
    debit: int
    fc_cash: int | None
    fc_margin: int | None
    fc_total: int
    net_credit: int
    debit_mom_pct: float | None
    debit_yoy_pct: float | None
    leverage_ratio: float | None
    leverage_ratio_1y: float | None
    debit_12m_peak_month: str | None
    debit_dd_from_12m_peak_pct: float | None
    decline_months_since_peak: int | None

    def to_dict(self) -> dict:
        return asdict(self)


def shift_month(month: str, delta: int) -> str:
    """제목: 'YYYY-MM' 에 delta 개월을 더한다"""
    idx = int(month[:4]) * 12 + int(month[5:7]) - 1 + delta
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _pct(cur: int, base: int | None) -> float | None:
    if base is None or base <= 0:
        return None
    return round((cur / base - 1) * 100, 2)


def _ratio(debit: int, total: int | None) -> float | None:
    if not total:
        return None
    return round(debit / total, 2)


def build_context(decisions: dict[str, MonthDecision], as_of: str | None = None) -> MarginContext | None:
    """
    제목: 기준월(기본: 가장 최근 월)의 파생 지표
    내용: USABLE_STATUSES 월만 쓴다. 전월·전년·12개월 창에 빈 월이 있으면 해당 값은 None.
    """
    usable = {m: d for m, d in decisions.items() if d.status in cfg.USABLE_STATUSES}
    if not usable:
        return None
    month = as_of or max(usable)
    cur = usable.get(month)
    if cur is None:
        return None
    row = cur.row

    def debit_of(m: str) -> int | None:
        d = usable.get(m)
        return d.row.debit if d else None

    prev_debit = debit_of(shift_month(month, -1))
    yoy_month = shift_month(month, -12)
    yoy = usable.get(yoy_month)

    window = [shift_month(month, -k) for k in range(11, -1, -1)]   # 12개월(기준월 포함)
    window_debits = [debit_of(m) for m in window]
    if all(v is not None for v in window_debits):
        peak_val = max(window_debits)  # type: ignore[type-var]
        peak_month = window[window_debits.index(peak_val)]
        dd = _pct(row.debit, peak_val)  # type: ignore[arg-type]
        after = window[window.index(peak_month):]
        declines = sum(
            1 for p, c in zip(after, after[1:], strict=False)
            if (debit_of(c) or 0) < (debit_of(p) or 0)
        )
    else:
        peak_month, dd, declines = None, None, None

    return MarginContext(
        as_of_month=month,
        status=cur.status,
        single_source=cur.status == cfg.SINGLE,
        debit=row.debit,
        fc_cash=row.fc_cash,
        fc_margin=row.fc_margin,
        fc_total=row.fc_total,
        net_credit=row.fc_total - row.debit,
        debit_mom_pct=_pct(row.debit, prev_debit),
        debit_yoy_pct=_pct(row.debit, yoy.row.debit if yoy else None),
        leverage_ratio=_ratio(row.debit, row.fc_total),
        leverage_ratio_1y=_ratio(yoy.row.debit, yoy.row.fc_total) if yoy else None,
        debit_12m_peak_month=peak_month,
        debit_dd_from_12m_peak_pct=dd,
        decline_months_since_peak=declines,
    )
