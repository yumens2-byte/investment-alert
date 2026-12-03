"""DN2026_0136 — 경로 B xlsx 파서 (MS-01~03, MS-16 일부)"""

from __future__ import annotations

import pytest

from collectors import margin_xlsx_parser as p
from tests.margin_fixtures import HEADER, make_xlsx, sample_table


def test_ms01_parse_real_values_and_split_format() -> None:
    rows = p.parse_finra_xlsx(make_xlsx(sample_table()))
    by = {r.month: r for r in rows}
    assert rows[0].month == "2009-11" and rows[-1].month == "2026-10"
    assert by["2026-10"] == p.MonthRow("2026-10", 1448360, 210290, 212890, 423180)
    # 2010-01 이전은 2열(신용잔고, 예탁금 합계)
    assert by["2010-01"].fc_cash is None and by["2010-01"].fc_margin is None
    assert by["2010-01"].fc_total > 0
    assert by["2010-02"].fc_cash is not None
    assert [r.month for r in rows] == sorted(r.month for r in rows)


def test_ms02_header_mismatch_raises() -> None:
    table = sample_table()
    table[0] = ["Month", "Something else"]
    with pytest.raises(p.MarginFormatError, match="헤더"):
        p.parse_finra_xlsx(make_xlsx(table))


def test_gap_raises() -> None:
    table = sample_table()
    del table[5]
    with pytest.raises(p.MarginFormatError, match="월 누락"):
        p.parse_finra_xlsx(make_xlsx(table))


def test_duplicate_raises() -> None:
    table = sample_table()
    table.insert(2, list(table[1]))
    with pytest.raises(p.MarginFormatError, match="중복"):
        p.parse_finra_xlsx(make_xlsx(table))


def test_three_column_row_missing_value_raises() -> None:
    table = [HEADER, ["2026-10", "1448360", "210290", ""]]
    with pytest.raises(p.MarginFormatError, match="3열"):
        p.parse_finra_xlsx(make_xlsx(table))


def test_pre_2010_row_with_three_values_raises() -> None:
    table = [HEADER, ["2009-12", "1", "2", "3"]]
    with pytest.raises(p.MarginFormatError, match="2열"):
        p.parse_finra_xlsx(make_xlsx(table))


def test_non_integer_and_negative_rejected() -> None:
    for bad in ("12.5", "-3", "abc"):
        with pytest.raises(p.MarginFormatError):
            p.parse_finra_xlsx(make_xlsx([HEADER, ["2026-10", bad, "1", "2"]]))


def test_bad_zip_and_empty_sheet() -> None:
    with pytest.raises(p.MarginFormatError, match="zip"):
        p.parse_finra_xlsx(b"not a zip")
    with pytest.raises(p.MarginFormatError, match="데이터 행 없음"):
        p.parse_finra_xlsx(make_xlsx([HEADER]))


def test_unparseable_month_raises() -> None:
    with pytest.raises(p.MarginFormatError, match="월 표기"):
        p.parse_finra_xlsx(make_xlsx([HEADER, ["Q4-2026", "1", "2", "3"]]))


def test_excel_serial_month_cells() -> None:
    # 2026-10-01 = 엑셀 일련번호 46296
    table = [HEADER, ["46296", "1448360", "210290", "212890"]]
    rows = p.parse_finra_xlsx(make_xlsx(table, numeric_months=True))
    assert rows[0].month == "2026-10"


@pytest.mark.parametrize("raw,expected", [
    ("2026-10", "2026-10"), ("Oct-26", "2026-10"), ("Jan-97", "1997-01"),
    ("2026-13", None), ("Foo-26", None), ("", None), ("123", None),
])
def test_normalize_month(raw: str, expected: str | None) -> None:
    assert p.normalize_month(raw) == expected


def test_value_hash_is_stable_and_value_sensitive() -> None:
    a = p.MonthRow("2026-10", 1, 2, 3, 5)
    assert a.value_hash() == p.MonthRow("2026-10", 1, 2, 3, 5).value_hash()
    assert a.value_hash() != p.MonthRow("2026-10", 1, 2, 4, 6).value_hash()
    assert a.values() == (1, 2, 3, 5)


def test_find_latest_file(tmp_path) -> None:
    assert p.find_latest_file(str(tmp_path / "none")) is None
    assert p.find_latest_file(str(tmp_path)) is None
    for name in ("margin-statistics_2026-09.xlsx", "margin-statistics_2026-10.xlsx",
                 "other.xlsx", "margin-statistics_latest.xlsx"):
        (tmp_path / name).write_bytes(b"x")
    assert p.find_latest_file(str(tmp_path)).endswith("margin-statistics_2026-10.xlsx")


def test_file_sha256() -> None:
    assert len(p.file_sha256(b"abc")) == 64
