"""
제목: FINRA 신용잔고 xlsx 파서 — 경로 B (DN2026_0136, P1)
내용: 마스터가 월 1회 업로드한 data/finra/margin-statistics_YYYY-MM.xlsx 를
      표준 라이브러리(zipfile + xml)로 읽는다(D2). 결정적 파싱이며 외부 호출이 없다.

실측 형식(P0b, 2026-12-04, FINRA 원본 Last-Modified 2026-11-13):
  - 시트 1개, 첫 행 헤더("Year-Month", "Debit Balances in ...", ...)
  - 월 표기 "YYYY-MM"(웹페이지의 "Oct-26"과 다름). 다른 표기도 방어적으로 읽는다.
  - 2010-01 이전 행은 2열(신용잔고, 예탁금 합계), 2010-02부터 3열(신용잔고, 현금계좌, 신용계좌)
  - 단위: 백만 달러, 정수

규칙: 형식이 기대와 다르면 MarginFormatError — 일부만 읽고 넘어가지 않는다.
"""

from __future__ import annotations

import hashlib
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import date, timedelta
from io import BytesIO

from config import margin_settings as cfg

VERSION = "1.0.0"

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_YM_RE = re.compile(r"^(\d{4})-(\d{2})$")
_MON_YY_RE = re.compile(r"^([A-Za-z]{3})-(\d{2})$")
_FILE_RE = re.compile(r"^margin-statistics_(\d{4}-\d{2})\.xlsx$")


class MarginFormatError(ValueError):
    """제목: xlsx 형식이 기대와 다름(SOURCE_FORMAT)"""


@dataclass(frozen=True)
class MonthRow:
    """제목: 월별 원값(백만 달러). 2010-01 이전은 fc_cash·fc_margin이 None."""

    month: str                 # YYYY-MM
    debit: int
    fc_cash: int | None
    fc_margin: int | None
    fc_total: int

    def values(self) -> tuple[int, int | None, int | None, int]:
        return (self.debit, self.fc_cash, self.fc_margin, self.fc_total)

    def value_hash(self) -> str:
        raw = f"{self.month}|{self.debit}|{self.fc_cash}|{self.fc_margin}|{self.fc_total}"
        return hashlib.sha256(raw.encode()).hexdigest()


def normalize_month(text: str) -> str | None:
    """제목: 'YYYY-MM' · 'Mon-YY' · 엑셀 날짜 일련번호 → 'YYYY-MM'. 해석 불가면 None"""
    s = (text or "").strip()
    m = _YM_RE.match(s)
    if m and 1 <= int(m.group(2)) <= 12:
        return s
    m = _MON_YY_RE.match(s)
    if m and m.group(1).lower() in _MONTHS:
        yy = int(m.group(2))
        year = 2000 + yy if yy < 70 else 1900 + yy
        return f"{year:04d}-{_MONTHS.index(m.group(1).lower()) + 1:02d}"
    try:
        serial = float(s)
    except ValueError:
        return None
    if 20000 < serial < 80000:
        d = date(1899, 12, 30) + timedelta(days=int(serial))
        return f"{d.year:04d}-{d.month:02d}"
    return None


def _parse_int(text: str) -> int | None:
    s = (text or "").replace(",", "").strip()
    if not s:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    if f < 0 or f != int(f):
        return None
    return int(f)


def _col_index(ref: str) -> int:
    n = 0
    for ch in ref:
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def read_sheet_rows(data: bytes) -> list[list[str]]:
    """제목: 첫 번째 시트의 셀 문자열을 행 단위로 읽는다"""
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile as e:
        raise MarginFormatError(f"xlsx(zip) 아님: {e}") from e
    with zf:
        names = zf.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter(f"{_NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{_NS}t")))
        sheets = sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        if not sheets:
            raise MarginFormatError("시트 없음")
        root = ET.fromstring(zf.read(sheets[0]))
    rows: list[list[str]] = []
    for row in root.iter(f"{_NS}row"):
        cells: dict[int, str] = {}
        for c in row.iter(f"{_NS}c"):
            v = c.find(f"{_NS}v")
            text = v.text if v is not None and v.text is not None else ""
            ctype = c.get("t")
            if ctype == "s" and text:
                text = shared[int(text)]
            elif ctype == "inlineStr":
                text = "".join(t.text or "" for t in c.iter(f"{_NS}t"))
            cells[_col_index(c.get("r", "A1"))] = text
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return rows


def _parse_data_row(raw: list[str]) -> MonthRow:
    month = normalize_month(raw[0])
    if month is None:
        raise MarginFormatError(f"월 표기 해석 불가: {raw[:1]}")
    nums = [_parse_int(v) for v in raw[1:4]]
    present = [n for n in nums if n is not None]
    if month < cfg.SPLIT_START_MONTH:
        # 2010-01 이전: 신용잔고, 예탁금 합계 2열
        if len(present) != 2 or nums[0] is None or nums[1] is None:
            raise MarginFormatError(f"{month} 2열 형식 아님: {raw[1:4]}")
        return MonthRow(month, nums[0], None, None, nums[1])
    if any(n is None for n in nums):
        raise MarginFormatError(f"{month} 3열 형식 아님: {raw[1:4]}")
    debit, cash, margin = nums  # type: ignore[misc]
    return MonthRow(month, debit, cash, margin, cash + margin)  # type: ignore[operator]


def _month_index(month: str) -> int:
    return int(month[:4]) * 12 + int(month[5:7])


def parse_finra_xlsx(data: bytes) -> list[MonthRow]:
    """
    제목: FINRA xlsx → MonthRow 목록(월 오름차순)
    내용: 헤더·월 표기·열 수·정수·월 연속·중복을 검사한다. 하나라도 어긋나면 예외.
    """
    rows = read_sheet_rows(data)
    if not rows:
        raise MarginFormatError("빈 시트")
    header = " | ".join(rows[0]).lower()
    if cfg.EXPECTED_HEADER_KEY not in header:
        raise MarginFormatError(f"헤더 불일치: {rows[0][:2]}")
    parsed = [_parse_data_row(r) for r in rows[1:] if any(c.strip() for c in r)]
    if not parsed:
        raise MarginFormatError("데이터 행 없음")
    parsed.sort(key=lambda r: r.month)
    months = [r.month for r in parsed]
    if len(set(months)) != len(months):
        raise MarginFormatError("중복 월 존재")
    for a, b in zip(months, months[1:], strict=False):
        if _month_index(b) - _month_index(a) != 1:
            raise MarginFormatError(f"월 누락: {a} → {b}")
    return parsed


def file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_latest_file(data_dir: str = cfg.DATA_DIR) -> str | None:
    """제목: data/finra/ 에서 파일명 월이 가장 큰 xlsx 경로. 없으면 None"""
    if not os.path.isdir(data_dir):
        return None
    candidates = []
    for name in os.listdir(data_dir):
        m = _FILE_RE.match(name)
        if m:
            candidates.append((m.group(1), name))
    if not candidates:
        return None
    return os.path.join(data_dir, max(candidates)[1])
