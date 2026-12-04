"""DN2026_0136 — 합의 판정·파생 지표·모드 파서 (MS-04~06, MS-08~10, MS-14~16)"""

from __future__ import annotations

import pytest

from collectors.margin_xlsx_parser import MonthRow
from config import margin_settings as cfg
from detection import margin_metrics as mm
from detection import margin_reconcile as mr
from tests.margin_fixtures import real_rows


def _row(month: str, debit: int, cash: int = 10, margin: int = 20) -> MonthRow:
    return MonthRow(month, debit, cash, margin, cash + margin)


def test_ms04_confirmed_when_a_equals_b() -> None:
    a = b = {"2026-10": _row("2026-10", 100)}
    dec = mr.decide_months(a, b)["2026-10"]
    assert dec.status == cfg.CONFIRMED
    assert dec.sources == (cfg.SOURCE_A, cfg.SOURCE_B)


def test_ms15_conflict_takes_b_value() -> None:
    dec = mr.decide_months({"2026-10": _row("2026-10", 101)}, {"2026-10": _row("2026-10", 100)})
    d = dec["2026-10"]
    assert d.status == cfg.CONFLICT and d.row.debit == 100 and "A=" in d.reason


def test_ms16_file_only_and_ms14_single() -> None:
    dec = mr.decide_months({"2026-11": _row("2026-11", 5)}, {"2009-12": _row("2009-12", 1)})
    assert dec["2009-12"].status == cfg.FILE_ONLY
    assert dec["2026-11"].status == cfg.SINGLE


def test_ms06_revised_when_final_value_changes() -> None:
    prev = {"2026-10": (cfg.CONFIRMED, _row("2026-10", 100))}
    dec = mr.decide_months({}, {"2026-10": _row("2026-10", 99)}, prev)
    assert dec["2026-10"].status == cfg.REVISED and "이전=" in dec["2026-10"].reason


def test_no_revised_when_previous_was_single_or_unchanged() -> None:
    prev = {"2026-10": (cfg.SINGLE, _row("2026-10", 100)),
            "2026-09": (cfg.CONFIRMED, _row("2026-09", 90))}
    b = {"2026-10": _row("2026-10", 99), "2026-09": _row("2026-09", 90)}
    dec = mr.decide_months({}, b, prev)
    assert dec["2026-10"].status == cfg.FILE_ONLY
    assert dec["2026-09"].status == cfg.FILE_ONLY


def test_revised_is_sticky_when_values_unchanged() -> None:
    # PR #47 리뷰 1: 정정 후 같은 값으로 재실행해도 CONFIRMED 로 돌아가지 않아야 한다
    row = _row("2026-10", 99)
    prev = {"2026-10": (cfg.REVISED, row)}
    dec = mr.decide_months({"2026-10": row}, {"2026-10": row}, prev)["2026-10"]
    assert dec.status == cfg.REVISED
    dec = mr.decide_months({}, {"2026-10": row}, prev)["2026-10"]
    assert dec.status == cfg.REVISED
    # 정정된 월이 다시 바뀌면 새 사유로 REVISED
    dec = mr.decide_months({}, {"2026-10": _row("2026-10", 98)}, prev)["2026-10"]
    assert dec.status == cfg.REVISED and "이전=" in dec.reason
    # 판정 전 상태(CONFLICT)는 정정 이력 유지 대상이 아님
    prev_c = {"2026-10": (cfg.CONFLICT, row)}
    assert mr.decide_months({}, {"2026-10": row}, prev_c)["2026-10"].status == cfg.FILE_ONLY


def test_pre_2010_total_change_is_revised() -> None:
    # PR #47 리뷰 2: 2010-01 이전 월은 fc_total 만 있으므로 그 값의 정정도 REVISED
    old = MonthRow("2009-12", 100, None, None, 500)
    new = MonthRow("2009-12", 100, None, None, 501)
    prev = {"2009-12": (cfg.FILE_ONLY, old)}
    dec = mr.decide_months({}, {"2009-12": new}, prev)["2009-12"]
    assert dec.status == cfg.REVISED and "501" in dec.reason
    # A·B 비교에도 fc_total 반영
    assert mr.decide_months({"2009-12": old}, {"2009-12": new})["2009-12"].status == cfg.CONFLICT


def test_jump_warnings() -> None:
    dec = mr.decide_months({}, {"2026-01": _row("2026-01", 100), "2026-02": _row("2026-02", 125),
                                "2026-03": _row("2026-03", 130)})
    assert mr.jump_warnings(dec) == {"2026-02"}


def _decisions(status: str = cfg.CONFIRMED) -> dict[str, mr.MonthDecision]:
    return {m: mr.MonthDecision(m, status, r, (cfg.SOURCE_B,)) for m, r in real_rows().items()}


def test_metrics_match_finra_oct_2026() -> None:
    ctx = mm.build_context(_decisions())
    assert ctx is not None
    assert ctx.as_of_month == "2026-10" and ctx.status == cfg.CONFIRMED
    assert ctx.debit == 1448360 and ctx.fc_total == 423180 and ctx.net_credit == -1025180
    assert ctx.debit_mom_pct == -2.14
    assert ctx.debit_yoy_pct == 22.36
    assert ctx.leverage_ratio == 3.42 and ctx.leverage_ratio_1y == 3.01
    assert ctx.debit_12m_peak_month == "2026-06"
    assert ctx.debit_dd_from_12m_peak_pct == -3.58
    # 6월 고점 이후 7월↓ 8월↑ 9월↑ 10월↓ → 4개월 중 2개월 감소
    assert ctx.decline_months_since_peak == 2
    assert ctx.single_source is False
    assert ctx.to_dict()["as_of_month"] == "2026-10"


def test_ms09_missing_month_gives_none() -> None:
    dec = _decisions()
    del dec["2025-10"]   # 전년 월 결측
    del dec["2026-01"]   # 12개월 창 결측
    ctx = mm.build_context(dec)
    assert ctx.debit_yoy_pct is None and ctx.leverage_ratio_1y is None
    assert ctx.debit_dd_from_12m_peak_pct is None and ctx.decline_months_since_peak is None
    assert ctx.debit_mom_pct == -2.14


def test_context_as_of_and_empty_cases() -> None:
    assert mm.build_context({}) is None
    dec = _decisions()
    assert mm.build_context(dec, as_of="2030-01") is None
    assert mm.build_context(dec, as_of="2026-09").as_of_month == "2026-09"
    single = _decisions(cfg.SINGLE)
    assert mm.build_context(single).single_source is True


def test_peak_is_current_month() -> None:
    dec = {m: mr.MonthDecision(m, cfg.CONFIRMED, _row(m, 100 + i), ())
           for i, m in enumerate(mm.shift_month("2026-10", -k) for k in range(12, -1, -1))}
    ctx = mm.build_context(dec)
    assert ctx.debit_12m_peak_month == "2026-10" and ctx.decline_months_since_peak == 0


@pytest.mark.parametrize("month,delta,expected", [
    ("2026-10", 1, "2026-11"), ("2026-12", 1, "2027-01"), ("2026-01", -1, "2025-12"),
    ("2026-10", -12, "2025-10"), ("2026-10", 0, "2026-10"),
])
def test_shift_month(month: str, delta: int, expected: str) -> None:
    assert mm.shift_month(month, delta) == expected


@pytest.mark.parametrize("raw,expected", [
    (None, "dry_run"), ("", "dry_run"), ("shadow", "shadow"), ("LIVE", "live"),
    (" live ", "live"), ("prod", "dry_run"), ("true", "dry_run"),
])
def test_ms10_parse_mode(raw: str | None, expected: str, monkeypatch) -> None:
    assert cfg.parse_mode(raw) == expected
    if raw is None:
        monkeypatch.delenv(cfg.MODE_ENV, raising=False)
    else:
        monkeypatch.setenv(cfg.MODE_ENV, raw)
    assert cfg.current_mode() == expected
