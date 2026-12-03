"""
제목: 신용잔고 테스트 픽스처 (DN2026_0136)
내용: FINRA xlsx와 같은 구조(시트 1개, sharedStrings 헤더, 'YYYY-MM' 월, 2010-01 이전 2열)를
      표준 라이브러리로 만든다. 최근 13개월(2025-10~2026-10)은 P0b에서 원본 xlsx·웹페이지 양쪽으로
      확인한 실측값이고, 그 이전 월은 형식 검증용 합성값이다.
"""

from __future__ import annotations

import io
import zipfile

from collectors.margin_xlsx_parser import MonthRow

REAL_13 = {  # month: (debit, fc_cash, fc_margin) — FINRA 실측(P0b 2026-12-04)
    "2026-10": (1448360, 210290, 212890),
    "2026-09": (1480054, 215328, 218581),
    "2026-08": (1453832, 207641, 217499),
    "2026-07": (1417225, 205132, 217305),
    "2026-06": (1502072, 217441, 223412),
    "2026-05": (1415557, 206600, 217256),
    "2026-04": (1304281, 217836, 215445),
    "2026-03": (1220922, 221860, 205600),
    "2026-02": (1253192, 205060, 200047),
    "2026-01": (1279042, 203700, 196911),
    "2025-12": (1225597, 211720, 199762),
    "2025-11": (1214321, 202131, 194418),
    "2025-10": (1183654, 197923, 195376),
}
HEADER = [
    "Year-Month",
    "Debit Balances in Customers' Securities Margin Accounts",
    "Free Credit Balances in Customers' Cash Accounts",
    "Free Credit Balances in Customers' Securities Margin Accounts",
]


def month_range(start: str, end: str) -> list[str]:
    y, m = int(start[:4]), int(start[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= end:
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def sample_table(start: str = "2009-11") -> list[list[str]]:
    """제목: 헤더 + 월 내림차순 데이터 행(FINRA 파일과 같은 정렬)"""
    rows: list[list[str]] = []
    for i, month in enumerate(month_range(start, "2026-10")):
        if month in REAL_13:
            d, c, mg = REAL_13[month]
            rows.append([month, str(d), str(c), str(mg)])
        elif month < "2010-02":
            rows.append([month, str(250000 + i * 1000), str(280000 + i)])
        else:
            rows.append([month, str(300000 + i * 1000), str(100000 + i), str(150000 + i)])
    rows.reverse()
    return [HEADER, *rows]


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def make_xlsx(table: list[list[str]], numeric_months: bool = False) -> bytes:
    """제목: 표 → xlsx 바이트. 헤더는 sharedStrings, 월은 문자열(또는 엑셀 일련번호), 값은 숫자"""
    shared: list[str] = []

    def sidx(text: str) -> int:
        if text not in shared:
            shared.append(text)
        return shared.index(text)

    sheet_rows = []
    for r, row in enumerate(table, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{_col(c)}{r}"
            if r == 1 or (c == 0 and not numeric_months):
                cells.append(f'<c r="{ref}" t="s"><v>{sidx(value)}</v></c>')
            else:
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
        sheet_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    sheet = f'<worksheet xmlns="{ns}"><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    sst = "".join(f"<si><t>{s}</t></si>" for s in shared)
    sst_xml = f'<sst xmlns="{ns}" count="{len(shared)}" uniqueCount="{len(shared)}">{sst}</sst>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", f'<workbook xmlns="{ns}"/>')
        zf.writestr("xl/sharedStrings.xml", sst_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def real_rows() -> dict[str, MonthRow]:
    return {m: MonthRow(m, d, c, mg, c + mg) for m, (d, c, mg) in REAL_13.items()}
