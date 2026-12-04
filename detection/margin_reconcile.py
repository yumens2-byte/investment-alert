"""
제목: 신용잔고 월별 합의 판정 — 단일 진입점 (DN2026_0136, P1)
내용: 경로 A(Claude 웹 조회 원값)와 경로 B(FINRA xlsx 원값)를 월별로 비교해 상태를 정한다.
      판정은 decide_months() 한 곳에서만 한다(STD-PROC-13). 상세설계 v0.2-2 표.

  CONFIRMED : A·B 세 값(신용잔고·현금계좌·신용계좌) 완전 일치
  FILE_ONLY : B만 있음(과거 월 백필 등). B는 원본 파일이므로 확정으로 본다
  SINGLE    : A만 있음(B 업로드 전)
  CONFLICT  : A·B 불일치 → B 값 채택, 카드 보류·알림
  REVISED   : 이전에 확정(CONFIRMED·FILE_ONLY)된 월의 값이 바뀜 → 최신 값, 재발행 없음·알림
"""

from __future__ import annotations

from dataclasses import dataclass

from collectors.margin_xlsx_parser import MonthRow
from config import margin_settings as cfg

VERSION = "1.0.1"   # PR #47 리뷰 반영: REVISED 유지, 비교 키에 fc_total 포함

_FINAL = frozenset({cfg.CONFIRMED, cfg.FILE_ONLY, cfg.REVISED})


@dataclass(frozen=True)
class MonthDecision:
    month: str
    status: str
    row: MonthRow                  # 채택한 값
    sources: tuple[str, ...]       # 값이 확인된 소스
    reason: str = ""               # CONFLICT·REVISED 상세


def _cmp_key(r: MonthRow) -> tuple:
    # 2010-01 이전 월은 fc_cash·fc_margin 이 없고 fc_total 만 있으므로 fc_total 까지 비교한다
    return (r.debit, r.fc_cash, r.fc_margin, r.fc_total)


def decide_months(
    a_rows: dict[str, MonthRow],
    b_rows: dict[str, MonthRow],
    prev: dict[str, tuple[str, MonthRow]] | None = None,
) -> dict[str, MonthDecision]:
    """
    제목: 월별 상태 판정
    Args:
        a_rows: 경로 A 최신 원값 {month: MonthRow}
        b_rows: 경로 B 최신 원값 {month: MonthRow}
        prev:   직전 확정 테이블 {month: (status, MonthRow)} — REVISED 판정용
    Returns:
        {month: MonthDecision}
    """
    prev = prev or {}
    out: dict[str, MonthDecision] = {}
    for month in sorted(set(a_rows) | set(b_rows)):
        a, b = a_rows.get(month), b_rows.get(month)
        if a and b:
            if _cmp_key(a) == _cmp_key(b):
                dec = MonthDecision(month, cfg.CONFIRMED, b, (cfg.SOURCE_A, cfg.SOURCE_B))
            else:
                dec = MonthDecision(
                    month, cfg.CONFLICT, b, (cfg.SOURCE_B,),
                    reason=f"A={_cmp_key(a)} B={_cmp_key(b)}",
                )
        elif b:
            dec = MonthDecision(month, cfg.FILE_ONLY, b, (cfg.SOURCE_B,))
        else:
            assert a is not None
            dec = MonthDecision(month, cfg.SINGLE, a, (cfg.SOURCE_A,))

        before = prev.get(month)
        if (
            before
            and before[0] in _FINAL
            and dec.status in _FINAL
            and _cmp_key(before[1]) != _cmp_key(dec.row)
        ):
            dec = MonthDecision(
                month, cfg.REVISED, dec.row, dec.sources,
                reason=f"이전={_cmp_key(before[1])} 신규={_cmp_key(dec.row)}",
            )
        elif before and before[0] == cfg.REVISED and dec.status in _FINAL:
            # 정정된 월은 값이 그대로여도 REVISED 를 유지한다(다음 실행에서 CONFIRMED 로 돌아가
            # 카드가 발행되는 것을 막음)
            dec = MonthDecision(month, cfg.REVISED, dec.row, dec.sources, reason="정정 이력 유지")
        out[month] = dec
    return out


def jump_warnings(decisions: dict[str, MonthDecision]) -> set[str]:
    """제목: 신용잔고 전월 대비 변동이 기준(±JUMP_WARN_PCT)을 넘는 월 — 기록만, 거부하지 않음"""
    months = sorted(decisions)
    warn: set[str] = set()
    for prev_m, cur_m in zip(months, months[1:], strict=False):
        p, c = decisions[prev_m].row.debit, decisions[cur_m].row.debit
        if p > 0 and abs(c / p - 1) * 100 > cfg.JUMP_WARN_PCT:
            warn.add(cur_m)
    return warn
