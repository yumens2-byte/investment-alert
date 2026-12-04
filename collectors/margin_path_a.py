"""
제목: 경로 A 검증·SQL 생성기 — 예약 작업이 git에서 받아 실행 (DN2026_0140)
내용: Claude 월간 예약 작업이 FINRA 웹페이지를 웹 조회로 두 번 읽어 저장한 원문
      (CSV 1개, JSON 1개)을 결정적으로 파싱·검증하고 ia_margin_vintage INSERT 문장 1개를 만든다.
      value_hash 는 경로 B 와 같은 MonthRow.value_hash() 로 계산한다.

실행(레포 루트, 표준 라이브러리만 사용 — 추가 설치 불필요):
  python3 -m collectors.margin_path_a --csv /tmp/a1.txt --json /tmp/a2.txt \
      --sql-out /tmp/margin_a.sql --summary-out /tmp/margin_a.json [--now 2026-12-16T10:07:00+09:00]

결과 status:
  OK        검증 통과, SQL 생성(종료코드 0)
  NOT_YET   기대 월이 아직 표에 없음, SQL 없음(종료코드 0)
  MISMATCH  두 추출 결과 불일치, SQL 없음(종료코드 2)
  FORMAT    원문을 해석할 수 없음·행 수 부족·월 불연속, SQL 없음(종료코드 2)

규칙: 어떤 경우에도 ia_margin_vintage 외의 테이블·INSERT 외의 문장을 만들지 않는다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime

from collectors.margin_xlsx_parser import MonthRow, normalize_month
from config import margin_settings as cfg
from detection.margin_metrics import shift_month

VERSION = "1.0.0"
DOC_VERSION = "2.0.0"           # docs/margin_scheduled_task.md 와 같아야 한다(예약 작업이 대조)
MIN_ROWS = 13
TABLE = "public.ia_margin_vintage"

_FENCE_RE = re.compile(r"```[a-zA-Z]*")
_CSV_ROW_RE = re.compile(r"^\s*([A-Za-z]{3}-\d{2}|\d{4}-\d{2})\s*,\s*([\d,\s]+?)\s*$")
_RUN_AT_RE = re.compile(r"^[0-9T:+\-.Z ]{0,40}$")


class PathAError(ValueError):
    """제목: 원문 해석 불가(FORMAT)"""


def expected_month(now_kst: datetime) -> str:
    """제목: 공개됐어야 하는 최신 월 — run_margin.expected_month 와 같은 규칙(테스트로 대조)"""
    prev = shift_month(f"{now_kst.year:04d}-{now_kst.month:02d}", -1)
    return prev if now_kst.day >= cfg.PUBLISH_DAY_FROM else shift_month(prev, -1)


def _strip(text: str) -> str:
    return _FENCE_RE.sub("", text or "").strip()


def _int(value: object) -> int:
    if isinstance(value, bool):
        raise PathAError(f"정수 아님: {value!r}")
    if isinstance(value, int):
        n = value
    else:
        s = str(value).replace(",", "").strip()
        if not s.isdigit():
            raise PathAError(f"정수 아님: {value!r}")
        n = int(s)
    if n < 0:
        raise PathAError(f"음수: {value!r}")
    return n


def _row(month_raw: str, debit: object, cash: object, margin: object) -> MonthRow:
    month = normalize_month(str(month_raw))
    if month is None or month < cfg.SPLIT_START_MONTH:
        raise PathAError(f"월 표기 해석 불가 또는 3열 이전 월: {month_raw!r}")
    c, m = _int(cash), _int(margin)
    return MonthRow(month, _int(debit), c, m, c + m)


def parse_csv(text: str) -> dict[str, MonthRow]:
    """제목: 추출 1(CSV). 헤더·빈 줄은 건너뛰고, 데이터 행은 월 + 정수 3개여야 한다"""
    rows: dict[str, MonthRow] = {}
    for line in _strip(text).splitlines():
        if not line.strip() or line.lower().startswith("month"):
            continue
        m = _CSV_ROW_RE.match(line)
        if not m:
            raise PathAError(f"CSV 행 해석 불가: {line[:60]!r}")
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 4:
            raise PathAError(f"CSV 열 수 {len(parts)}(4 필요): {line[:60]!r}")
        row = _row(*parts)
        if row.month in rows:
            raise PathAError(f"CSV 월 중복: {row.month}")
        rows[row.month] = row
    return rows


def parse_json(text: str) -> dict[str, MonthRow]:
    """제목: 추출 2(JSON 배열 — month, debit, free_credit_cash, free_credit_margin)"""
    try:
        data = json.loads(_strip(text))
    except json.JSONDecodeError as e:
        raise PathAError(f"JSON 해석 불가: {e.msg}") from e
    if not isinstance(data, list):
        raise PathAError("JSON 최상위가 배열이 아님")
    rows: dict[str, MonthRow] = {}
    for item in data:
        if not isinstance(item, dict):
            raise PathAError("JSON 항목이 객체가 아님")
        try:
            row = _row(item["month"], item["debit"], item["free_credit_cash"],
                       item["free_credit_margin"])
        except KeyError as e:
            raise PathAError(f"JSON 키 누락: {e.args[0]}") from e
        if row.month in rows:
            raise PathAError(f"JSON 월 중복: {row.month}")
        rows[row.month] = row
    return rows


def _contiguous(months: list[str]) -> bool:
    return all(shift_month(a, 1) == b for a, b in zip(months, months[1:], strict=False))


def validate(a: dict[str, MonthRow], b: dict[str, MonthRow], expected: str) -> tuple[str, str]:
    """제목: (status, 사유). OK 이면 a 를 그대로 쓴다(a == b 가 보장됨)"""
    if len(a) < MIN_ROWS or len(b) < MIN_ROWS:
        return "FORMAT", f"행 수 부족 CSV={len(a)} JSON={len(b)} (최소 {MIN_ROWS})"
    if set(a) != set(b):
        diff = sorted(set(a) ^ set(b))
        return "MISMATCH", f"월 구성 불일치: {diff[:6]}"
    bad = [m for m in sorted(a) if a[m] != b[m]]
    if bad:
        m = bad[0]
        return "MISMATCH", f"값 불일치 {len(bad)}개월, 첫 월 {m}: {a[m].values()} vs {b[m].values()}"
    months = sorted(a)
    if not _contiguous(months):
        return "FORMAT", f"월 불연속: {months[0]}~{months[-1]} {len(months)}행"
    if expected not in a:
        return "NOT_YET", f"기대 월 {expected} 미공개(최신 {months[-1]})"
    return "OK", f"{months[0]}~{months[-1]} {len(months)}행 일치"


def build_sql(rows: list[MonthRow], run_at: str) -> str:
    """제목: ia_margin_vintage 단일 INSERT 문장(값은 검증된 정수·월 문자열만 들어간다)"""
    if not rows:
        raise PathAError("INSERT 할 행 없음")
    if not _RUN_AT_RE.match(run_at):
        raise PathAError(f"실행 시각 형식 오류: {run_at!r}")
    values = ",\n".join(
        f"('{r.month}-01', '{cfg.SOURCE_A}', {r.debit}, {r.fc_cash}, {r.fc_margin}, {r.fc_total}, "
        f"'{r.value_hash()}', 'match', 'scheduled-task {run_at}')"
        for r in sorted(rows, key=lambda x: x.month)
    )
    return (
        f"insert into {TABLE} "
        "(month, source, debit, fc_cash, fc_margin, fc_total, value_hash, extract_check, fetched_by)"
        f"\nvalues\n{values}\non conflict (month, source, value_hash) do nothing;\n"
    )


def is_safe_sql(sql: str) -> bool:
    """제목: 예약 작업이 실행 전에 대조하는 규칙과 같다 — 대상 테이블 INSERT 1문장뿐인가"""
    s = sql.strip()
    return (s.lower().startswith(f"insert into {TABLE} ")
            and s.count(";") == 1 and s.endswith(";")
            and "--" not in s and "/*" not in s)


def run(csv_text: str, json_text: str, now_kst: datetime) -> dict:
    """제목: 원문 2개 → 결과 요약(dict). OK 이면 'sql' 키에 문장"""
    expected = expected_month(now_kst)
    out = {"version": VERSION, "doc_version": DOC_VERSION, "expected_month": expected,
           "run_at": now_kst.isoformat(timespec="seconds")}
    try:
        a, b = parse_csv(csv_text), parse_json(json_text)
    except PathAError as e:
        return {**out, "status": "FORMAT", "reason": str(e), "rows": 0}
    status, reason = validate(a, b, expected)
    out.update(status=status, reason=reason, rows=len(a),
               first=min(a) if a else None, last=max(a) if a else None)
    if status == "OK":
        out["sql"] = build_sql(list(a.values()), out["run_at"])
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="경로 A 검증·SQL 생성 (DN2026_0140)")
    p.add_argument("--csv", required=True, help="추출 1 원문 파일(CSV)")
    p.add_argument("--json", required=True, help="추출 2 원문 파일(JSON)")
    p.add_argument("--sql-out", required=True)
    p.add_argument("--summary-out", required=True)
    p.add_argument("--now", default=None, help="ISO 시각(기본: 지금 KST)")
    args = p.parse_args(argv)

    now = datetime.fromisoformat(args.now) if args.now else datetime.now(cfg.KST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=cfg.KST)
    now = now.astimezone(cfg.KST)
    with open(args.csv, encoding="utf-8") as f1, open(args.json, encoding="utf-8") as f2:
        result = run(f1.read(), f2.read(), now)

    sql = result.pop("sql", "")
    with open(args.sql_out, "w", encoding="utf-8") as f:
        f.write(sql)
    result["sql_written"] = bool(sql)
    result["sql_safe"] = is_safe_sql(sql) if sql else None
    with open(args.summary_out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"[MarginPathA] v{VERSION} status={result['status']} expected={result['expected_month']} "
          f"rows={result['rows']} reason={result['reason']}")
    return 0 if result["status"] in ("OK", "NOT_YET") else 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
