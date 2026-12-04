"""DN2026_0140 — 경로 A 검증·SQL 생성기 (예약 작업이 git에서 받아 실행)"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

import run_margin as rm
from collectors import margin_path_a as pa
from config import margin_settings as cfg
from tests.margin_fixtures import REAL_13, real_rows

_MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
NOW = datetime(2026, 12, 5, 8, 42, tzinfo=cfg.KST)     # 기대 월 2026-10


def _mon_yy(month: str) -> str:
    return f"{_MON[int(month[5:]) - 1]}-{month[2:4]}"


def csv_text(rows: dict = REAL_13) -> str:
    """제목: 2026-12-05 실제 추출 1과 같은 모양(헤더 + 'Oct-26,1448360,...')"""
    lines = ["Month,Debit,FreeCreditCash,FreeCreditMargin"]
    for m in sorted(rows, reverse=True):
        d, c, g = rows[m]
        lines.append(f"{_mon_yy(m)},{d},{c},{g}")
    return "\n".join(lines)


def json_text(rows: dict = REAL_13, fence: bool = True) -> str:
    """제목: 2026-12-05 실제 추출 2와 같은 모양(```json 울타리 포함)"""
    body = json.dumps([{"month": _mon_yy(m), "debit": d, "free_credit_cash": c,
                        "free_credit_margin": g} for m, (d, c, g) in
                       sorted(rows.items(), reverse=True)])
    return f"```json\n{body}\n```" if fence else body


def test_ok_real_extractions_and_hash_equals_path_b() -> None:
    out = pa.run(csv_text(), json_text(), NOW)
    assert out["status"] == "OK" and out["rows"] == 13 and out["expected_month"] == "2026-10"
    assert out["first"] == "2025-10" and out["last"] == "2026-10"
    sql = out["sql"]
    assert pa.is_safe_sql(sql)
    # 경로 B 와 같은 value_hash(같은 코드) — 13개월 모두 SQL 에 들어 있어야 한다
    for row in real_rows().values():
        assert f"'{row.value_hash()}'" in sql
        assert f"('{row.month}-01', 'claude_webfetch', {row.debit}, {row.fc_cash}" in sql
    assert sql.count("('") == 13
    assert "scheduled-task 2026-12-05T08:42:00+09:00" in sql


def test_sql_hash_equals_postgres_formula() -> None:
    # 2026-12-05 수동 수집 때 SQL(sha256(convert_to('2026-10|...')))로 넣은 값과 같은 문자열 규칙
    row = real_rows()["2026-10"]
    import hashlib
    assert row.value_hash() == hashlib.sha256(b"2026-10|1448360|210290|212890|423180").hexdigest()


def test_mismatch_value_and_months() -> None:
    other = dict(REAL_13)
    other["2026-09"] = (1480055, 215328, 218581)
    out = pa.run(csv_text(), json_text(other), NOW)
    assert out["status"] == "MISMATCH" and "2026-09" in out["reason"] and "sql" not in out
    fewer = {m: v for m, v in REAL_13.items() if m != "2025-10"}
    fewer["2025-09"] = (1, 2, 3)
    out = pa.run(csv_text(), json_text(fewer), NOW)
    assert out["status"] == "MISMATCH" and "월 구성" in out["reason"]


def test_not_yet_when_expected_month_missing() -> None:
    out = pa.run(csv_text(), json_text(), datetime(2026, 12, 16, 10, 7, tzinfo=cfg.KST))
    assert out["expected_month"] == "2026-11"
    assert out["status"] == "NOT_YET" and "sql" not in out


def test_format_errors() -> None:
    few = {m: REAL_13[m] for m in sorted(REAL_13)[-5:]}
    assert pa.run(csv_text(few), json_text(few), NOW)["status"] == "FORMAT"
    gap = dict(REAL_13)
    del gap["2026-03"]
    gap["2025-09"] = (1, 2, 3)
    assert pa.run(csv_text(gap), json_text(gap), NOW)["status"] == "FORMAT"
    for bad_csv in ("Oct-26,1,448,360,1,2", "Q4-26,1,2,3", "Oct-26,1.5,2,3", "Oct-26,-1,2,3"):
        out = pa.run(bad_csv, json_text(), NOW)
        assert out["status"] == "FORMAT" and out["rows"] == 0
    for bad_json in ("not json", '{"a": 1}', "[1]", '[{"month": "Oct-26"}]',
                     '[{"month":"Oct-26","debit":true,"free_credit_cash":1,"free_credit_margin":2}]',
                     '[{"month":"Jan-09","debit":1,"free_credit_cash":1,"free_credit_margin":2}]'):
        assert pa.run(csv_text(), bad_json, NOW)["status"] == "FORMAT"


def test_duplicates_rejected() -> None:
    dup_csv = csv_text() + "\nOct-26,1448360,210290,212890"
    assert "중복" in pa.run(dup_csv, json_text(), NOW)["reason"]
    items = json.loads(json_text(fence=False))
    items.append(items[0])
    assert "중복" in pa.run(csv_text(), json.dumps(items), NOW)["reason"]


def test_numbers_as_strings_and_unfenced_json_ok() -> None:
    items = json.loads(json_text(fence=False))
    for it in items:
        it["debit"] = f"{it['debit']:,}"
    out = pa.run(csv_text(), json.dumps(items), NOW)
    assert out["status"] == "OK"


def test_is_safe_sql_rejects_other_statements() -> None:
    good = pa.build_sql(list(real_rows().values()), "2026-12-16T10:07:00+09:00")
    assert pa.is_safe_sql(good)
    assert not pa.is_safe_sql(good + " delete from x;")
    assert not pa.is_safe_sql(good.replace("public.ia_margin_vintage", "public.ia_margin_monthly"))
    assert not pa.is_safe_sql(good.replace(";", "") + " -- x;")
    assert not pa.is_safe_sql("update public.ia_margin_vintage set debit=0;")
    with pytest.raises(pa.PathAError):
        pa.build_sql([], "x")
    with pytest.raises(pa.PathAError):
        pa.build_sql(list(real_rows().values()), "'); drop table x; --")


@pytest.mark.parametrize("day", [1, 5, 15, 16, 28, 31])
def test_expected_month_matches_run_margin(day: int) -> None:
    for month in (1, 3, 12):
        if day == 31 and month not in (1, 3, 12):
            continue
        now = datetime(2027, month, day, 10, 7, tzinfo=cfg.KST)
        assert pa.expected_month(now) == rm.expected_month(now)


def test_main_writes_files_and_exit_codes(tmp_path) -> None:
    c, j = tmp_path / "a1.txt", tmp_path / "a2.txt"
    c.write_text(csv_text(), encoding="utf-8")
    j.write_text(json_text(), encoding="utf-8")
    sql_out, summ = tmp_path / "a.sql", tmp_path / "a.json"
    args = ["--csv", str(c), "--json", str(j), "--sql-out", str(sql_out),
            "--summary-out", str(summ), "--now", "2026-12-05T08:42:00+09:00"]
    assert pa.main(args) == 0
    s = json.loads(summ.read_text(encoding="utf-8"))
    assert s["status"] == "OK" and s["sql_written"] and s["sql_safe"]
    assert pa.is_safe_sql(sql_out.read_text(encoding="utf-8"))
    # 시각대 없는 --now 는 KST 로 본다, 미공개는 0
    args[-1] = "2026-12-16T10:07:00"
    assert pa.main(args) == 0
    assert json.loads(summ.read_text(encoding="utf-8"))["status"] == "NOT_YET"
    assert sql_out.read_text(encoding="utf-8") == ""
    # 불일치는 2
    j.write_text(json_text({**REAL_13, "2026-10": (1, 2, 3)}), encoding="utf-8")
    args[-1] = "2026-12-05T08:42:00+09:00"
    assert pa.main(args) == 2
    # --now 생략(현재 시각) 경로
    assert pa.main(args[:-2]) in (0, 2)


def test_doc_version_and_prompt_contract() -> None:
    doc = Path("docs/margin_scheduled_task.md").read_text(encoding="utf-8")
    m = re.search(r"^VERSION: (\S+)$", doc, re.M)
    assert m and m.group(1) == pa.DOC_VERSION
    for must in ("python3 -m collectors.margin_path_a", "is_safe_sql", "sql_safe",
                 "ia_margin_vintage", f"DOC_VERSION = \"{pa.DOC_VERSION}\""):
        assert must in doc, must
