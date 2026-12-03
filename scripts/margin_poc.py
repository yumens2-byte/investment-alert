"""
제목: FINRA 신용잔고·SPY 일봉 소스 도달성 PoC (DN2026_0135, P0)
내용: 상세설계 v0.1 §2 미확인 3건을 GitHub Actions에서 실측한다.
      1) S1 FINRA 웹페이지 표 / S2 xlsx / S3 Wayback 스냅샷 도달성·형식
      2) S2 xlsx 갱신 여부(Last-Modified·최신 월) / 2010-01·02 전후 시계열 연속성
      3) Yahoo v8 chart range=max 로 SPY 일봉(종가·거래량) 1997년 이후 확보 가능 여부

규칙:
  - 읽기 전용. DB 쓰기·발행·Secret 사용 없음(모드 변수 불필요).
  - 소스당 HTTP 1회, 재시도 없음. 실패는 사유를 summary에 기록하고 다음 소스로 진행.
  - 원문은 --out 디렉터리에 저장(이후 P1 테스트 픽스처 원본, STD-CI-11).
종료코드: 0 = 실행 완료(소스 실패 포함, 결과는 summary.json) / 1 = 예상하지 못한 예외
실행: python scripts/margin_poc.py --out poc_out
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import quote

import requests

VERSION = "0.3.0"  # 0.3.0: 확인 지표 과거 이력(P0b, DN2026_0136) · 0.2.0: 브라우저 헤더·차단 응답 진단·Wayback 429 1회 대기·SPY period 일봉

logger = logging.getLogger("margin_poc")

FINRA_PAGE_URL = (
    "https://www.finra.org/investors/learn-to-invest/advanced-investing/margin-statistics"
)
FINRA_XLSX_URL = "https://www.finra.org/sites/default/files/2021-03/margin-statistics.xlsx"
WAYBACK_AVAILABLE_URL = "https://archive.org/wayback/available"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
HISTORY_YAHOO = ("^VIX", "^VIX3M", "RSP")
HISTORY_FRED = ("DBAA", "DGS10", "BAMLH0A0HYM2")
HISTORY_START_EPOCH = "725846400"  # 1993-01-01 UTC
HTTP_TIMEOUT_SEC = 15
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
}
DIAG_HEADERS = ("Server", "Content-Type", "Retry-After", "Akamai-GRN", "X-Cache", "CF-RAY",
                "Set-Cookie")
WAYBACK_MAX_WAIT_SEC = 30
EXPECTED_HEADER_KEYS = ("debit balances", "free credit balances in customers' cash",
                        "free credit balances in customers' securities margin")
MONTH_RE = re.compile(r"^([A-Za-z]{3})-(\d{2})$")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


# ────────────────────────────────────────────────
# 공통
# ────────────────────────────────────────────────
def _setup_logging() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for name in ("hpack", "httpcore", "httpx", "h2", "hyperframe", "urllib3", "requests"):
        logging.getLogger(name).setLevel(logging.WARNING)  # STD-SEC-01


def _get(url: str, params: dict | None = None, referer: str | None = None) -> requests.Response:
    """제목: HTTP GET 1회(재시도 없음)"""
    headers = {**HEADERS, "Referer": referer} if referer else HEADERS
    return requests.get(url, headers=headers, params=params, timeout=HTTP_TIMEOUT_SEC)


def _diag(resp: requests.Response) -> dict:
    """제목: 비정상 응답 진단 — 헤더 일부와 본문 앞 300자(쿠키 값은 이름만)"""
    headers = {}
    for k in DIAG_HEADERS:
        v = resp.headers.get(k)
        if v is not None:
            headers[k] = v.split("=", 1)[0] if k == "Set-Cookie" else v
    body = " ".join(resp.text[:300].split()) if resp.content else ""
    return {"headers": headers, "body_head": body}


def _save(out_dir: str, name: str, data: bytes) -> str:
    path = os.path.join(out_dir, name)
    with open(path, "wb") as f:
        f.write(data)
    return path


def parse_month(label: str) -> str | None:
    """제목: 'Oct-26' → '2026-10'. 형식이 다르면 None"""
    m = MONTH_RE.match(label.strip())
    if not m or m.group(1).lower() not in MONTHS:
        return None
    yy = int(m.group(2))
    year = 2000 + yy if yy < 70 else 1900 + yy
    return f"{year:04d}-{MONTHS.index(m.group(1).lower()) + 1:02d}"


def parse_int(text: str) -> int | None:
    cleaned = text.replace(",", "").replace("$", "").strip()
    return int(cleaned) if cleaned.isdigit() else None


# ────────────────────────────────────────────────
# S1 · S3 HTML 표 파싱
# ────────────────────────────────────────────────
class _TableParser(HTMLParser):
    """제목: 문서 안 모든 <table>의 행·셀 텍스트를 모은다"""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):  # noqa: ARG002
        if tag == "table":
            self._depth += 1
            self.tables.append([])
        elif tag == "tr" and self._depth:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.tables[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._depth:
            self._depth -= 1

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_margin_table(html: str) -> dict:
    """제목: FINRA 표 추출 → {header, rows:[{month, debit, fc_cash, fc_margin}], errors}"""
    parser = _TableParser()
    parser.feed(html)
    for table in parser.tables:
        if not table:
            continue
        header = [c.lower() for c in table[0]]
        joined = " | ".join(header)
        if "debit balances" not in joined:
            continue
        missing = [k for k in EXPECTED_HEADER_KEYS if k not in joined]
        rows, errors = [], []
        for raw in table[1:]:
            if len(raw) < 4:
                errors.append(f"cols<4: {raw}")
                continue
            month = parse_month(raw[0])
            vals = [parse_int(v) for v in raw[1:4]]
            if month is None or any(v is None for v in vals):
                errors.append(f"format: {raw[:4]}")
                continue
            rows.append({"month": month, "debit": vals[0], "fc_cash": vals[1],
                         "fc_margin": vals[2]})
        return {"header": table[0], "header_missing": missing, "rows": rows, "errors": errors}
    return {"header": None, "header_missing": list(EXPECTED_HEADER_KEYS), "rows": [],
            "errors": ["margin table not found"], "tables_seen": len(parser.tables)}


def _contiguous(months: list[str]) -> bool:
    def idx(m: str) -> int:
        y, mo = m.split("-")
        return int(y) * 12 + int(mo)

    ordered = sorted(idx(m) for m in months)
    return all(b - a == 1 for a, b in zip(ordered, ordered[1:], strict=False))


def check_s1(out_dir: str) -> dict:
    result: dict = {"source": "finra_html", "url": FINRA_PAGE_URL}
    try:
        resp = _get(FINRA_PAGE_URL)
        result.update(status=resp.status_code, bytes=len(resp.content),
                      server=resp.headers.get("Server"),
                      last_modified=resp.headers.get("Last-Modified"))
        _save(out_dir, "s1_finra_page.html", resp.content)
        if resp.status_code != 200:
            result.update(ok=False, error=f"HTTP {resp.status_code}", diag=_diag(resp))
            return result
        html = resp.text
        parsed = parse_margin_table(html)
        rows = parsed["rows"]
        hrefs = sorted(set(re.findall(r'href="([^"]+\.xlsx)"', html)))
        result.update(
            ok=bool(rows) and not parsed["header_missing"],
            header=parsed["header"], header_missing=parsed["header_missing"],
            row_count=len(rows), parse_errors=parsed["errors"][:5],
            months=[r["month"] for r in rows],
            contiguous=_contiguous([r["month"] for r in rows]) if rows else None,
            latest=rows[0] if rows else None, xlsx_hrefs=hrefs, rows=rows,
        )
    except Exception as e:  # noqa: BLE001 — PoC: 사유 기록 후 다음 소스
        result.update(ok=False, error=f"{type(e).__name__}: {e}")
    return result


# ────────────────────────────────────────────────
# S2 xlsx (표준 라이브러리 파싱, D2)
# ────────────────────────────────────────────────
def _col_index(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha())
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def read_xlsx_rows(data: bytes) -> tuple[list[list[str]], dict]:
    """제목: 첫 번째 시트의 셀 원값(문자열)을 행 단위로 읽는다. 날짜 서식은 해석하지 않음"""
    meta: dict = {}
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = zf.namelist()
        meta["parts"] = [n for n in names if n.startswith("xl/")][:20]
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", XLSX_NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{XLSX_NS['m']}}}t")))
        sheets = sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        meta["sheets"] = sheets
        root = ET.fromstring(zf.read(sheets[0]))
        rows: list[list[str]] = []
        for row in root.iter(f"{{{XLSX_NS['m']}}}row"):
            cells: dict[int, str] = {}
            for c in row.findall("m:c", XLSX_NS):
                v = c.find("m:v", XLSX_NS)
                text = v.text if v is not None and v.text is not None else ""
                if c.get("t") == "s" and text:
                    text = shared[int(text)]
                elif c.get("t") == "inlineStr":
                    text = "".join(t.text or "" for t in c.iter(f"{{{XLSX_NS['m']}}}t"))
                cells[_col_index(c.get("r", "A1"))] = text
            if cells:
                width = max(cells) + 1
                rows.append([cells.get(i, "") for i in range(width)])
    return rows, meta


def excel_serial_to_month(text: str) -> str | None:
    """제목: 엑셀 날짜 일련번호(1900 체계) → 'YYYY-MM'. 숫자가 아니면 None"""
    try:
        serial = float(text)
    except ValueError:
        return None
    if not 20000 < serial < 80000:
        return None
    d = date(1899, 12, 30) + timedelta(days=int(serial))
    return f"{d.year:04d}-{d.month:02d}"


def normalize_xlsx_rows(rows: list[list[str]]) -> list[dict]:
    out = []
    for raw in rows:
        if len(raw) < 2:
            continue
        month = parse_month(raw[0]) or excel_serial_to_month(raw[0])
        if month is None:
            continue
        vals = []
        for v in raw[1:4]:
            try:
                vals.append(int(round(float(v.replace(",", ""))))) if v else vals.append(None)
            except ValueError:
                vals.append(None)
        while len(vals) < 3:
            vals.append(None)
        out.append({"month": month, "c1": vals[0], "c2": vals[1], "c3": vals[2]})
    return out


def check_s2(out_dir: str, xlsx_url: str) -> dict:
    result: dict = {"source": "finra_xlsx", "url": xlsx_url}
    try:
        resp = _get(xlsx_url, referer=FINRA_PAGE_URL)
        result.update(status=resp.status_code, bytes=len(resp.content),
                      content_type=resp.headers.get("Content-Type"),
                      last_modified=resp.headers.get("Last-Modified"),
                      etag=resp.headers.get("ETag"))
        _save(out_dir, "s2_margin_statistics.xlsx", resp.content)
        if resp.status_code != 200:
            result.update(ok=False, error=f"HTTP {resp.status_code}", diag=_diag(resp))
            return result
        raw_rows, meta = read_xlsx_rows(resp.content)
        rows = normalize_xlsx_rows(raw_rows)
        months = sorted(r["month"] for r in rows)
        around_2010 = [r for r in rows if "2009-10" <= r["month"] <= "2010-05"]
        result.update(
            ok=bool(rows), meta=meta, raw_head=raw_rows[:12], data_rows=len(rows),
            first_month=months[0] if months else None,
            last_month=months[-1] if months else None,
            contiguous=_contiguous(months) if months else None,
            around_2010=sorted(around_2010, key=lambda r: r["month"]),
            tail=sorted(rows, key=lambda r: r["month"])[-14:],
        )
    except Exception as e:  # noqa: BLE001
        result.update(ok=False, error=f"{type(e).__name__}: {e}")
    return result


# ────────────────────────────────────────────────
# S3 Wayback
# ────────────────────────────────────────────────
def check_s3(out_dir: str) -> dict:
    result: dict = {"source": "wayback"}
    try:
        avail = _get(WAYBACK_AVAILABLE_URL, params={"url": FINRA_PAGE_URL})
        result["available_status"] = avail.status_code
        snap = (avail.json().get("archived_snapshots") or {}).get("closest") or {}
        result["snapshot"] = {k: snap.get(k) for k in ("timestamp", "status", "url")}
        ts = snap.get("timestamp")
        if not ts:
            result.update(ok=False, error="no snapshot")
            return result
        raw_url = f"https://web.archive.org/web/{ts}id_/{FINRA_PAGE_URL}"
        resp = _get(raw_url)
        if resp.status_code == 429:  # 명시적 속도 제한: Retry-After 존중 1회만 대기 후 재요청
            wait = min(int(resp.headers.get("Retry-After", "10") or 10), WAYBACK_MAX_WAIT_SEC)
            result["retry_after_wait_sec"] = wait
            time.sleep(wait)
            resp = _get(raw_url)
        result.update(raw_url=raw_url, status=resp.status_code, bytes=len(resp.content))
        if resp.status_code != 200:
            result.update(ok=False, error=f"HTTP {resp.status_code}", diag=_diag(resp))
            return result
        _save(out_dir, "s3_wayback_page.html", resp.content)
        parsed = parse_margin_table(resp.text)
        rows = parsed["rows"]
        snap_dt = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        result.update(
            ok=resp.status_code == 200 and bool(rows),
            snapshot_age_days=(datetime.now(UTC) - snap_dt).days,
            row_count=len(rows), latest=rows[0] if rows else None,
            header_missing=parsed["header_missing"], rows=rows,
        )
    except Exception as e:  # noqa: BLE001
        result.update(ok=False, error=f"{type(e).__name__}: {e}")
    return result


# ────────────────────────────────────────────────
# SPY 일봉 range=max
# ────────────────────────────────────────────────
def check_spy(out_dir: str) -> dict:
    result: dict = {"source": "yahoo_spy_daily"}
    try:
        # range=max 는 월봉으로 내려오므로(v0.1.0 실측 408봉) period1·period2 로 일봉 요청
        resp = _get(YAHOO_CHART_URL.format(ticker="SPY"),
                    params={"interval": "1d", "period1": "725846400",
                            "period2": str(int(datetime.now(UTC).timestamp()))})
        result.update(status=resp.status_code, bytes=len(resp.content))
        _save(out_dir, "spy_chart_max.json", resp.content)
        node = (resp.json().get("chart", {}).get("result") or [{}])[0]
        ts = node.get("timestamp") or []
        quote = (node.get("indicators", {}).get("quote") or [{}])[0]
        closes, vols = quote.get("close") or [], quote.get("volume") or []
        adj = ((node.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or []
        days = [datetime.fromtimestamp(t, tz=UTC).strftime("%Y-%m-%d") for t in ts]
        result.update(
            ok=resp.status_code == 200 and len(days) > 5000,
            bars=len(days), first_day=days[0] if days else None,
            last_day=days[-1] if days else None,
            close_nulls=sum(1 for c in closes if c is None),
            volume_nulls=sum(1 for v in vols if v is None),
            volume_zero=sum(1 for v in vols if v == 0),
            has_adjclose=bool(adj), bars_since_1997=sum(1 for d in days if d >= "1997-01-01"),
            sample_2008_10=[
                {"day": d, "close": c, "volume": v}
                for d, c, v in zip(days, closes, vols, strict=False) if d.startswith("2008-10-1")
            ],
        )
    except Exception as e:  # noqa: BLE001
        result.update(ok=False, error=f"{type(e).__name__}: {e}")
    return result


# ────────────────────────────────────────────────
# P0b: 확인 지표 과거 이력 (DN2026_0136)
# ────────────────────────────────────────────────
def _mask(text: str) -> str:
    """제목: 쿼리 파라미터로 보내는 키를 로그·예외에서 가린다(STD-SEC-02)"""
    key = os.getenv("FRED_API_KEY") or ""
    return text.replace(key, "***") if key else text


def check_yahoo_history(symbol: str) -> dict:
    result: dict = {"source": f"yahoo:{symbol}"}
    try:
        resp = _get(YAHOO_CHART_URL.format(ticker=quote(symbol, safe="")),
                    params={"interval": "1d", "period1": HISTORY_START_EPOCH,
                            "period2": str(int(datetime.now(UTC).timestamp()))})
        result["status"] = resp.status_code
        node = (resp.json().get("chart", {}).get("result") or [{}])[0]
        ts = node.get("timestamp") or []
        quote_ = (node.get("indicators", {}).get("quote") or [{}])[0]
        closes = quote_.get("close") or []
        days = [datetime.fromtimestamp(t, tz=UTC).strftime("%Y-%m-%d") for t in ts]
        result.update(ok=resp.status_code == 200 and len(days) > 250, bars=len(days),
                      first_day=days[0] if days else None, last_day=days[-1] if days else None,
                      close_nulls=sum(1 for c in closes if c is None))
    except Exception as e:  # noqa: BLE001
        result.update(ok=False, error=f"{type(e).__name__}: {e}")
    return result


def check_fred_history(series_id: str) -> dict:
    result: dict = {"source": f"fred:{series_id}"}
    key = os.getenv("FRED_API_KEY") or ""
    if not key:
        result.update(ok=False, error="FRED_API_KEY 미설정")
        return result
    try:
        resp = requests.get(FRED_OBS_URL, params={"series_id": series_id, "api_key": key,
                                                  "file_type": "json",
                                                  "observation_start": "1990-01-01"},
                            timeout=HTTP_TIMEOUT_SEC)
        result["status"] = resp.status_code
        obs = resp.json().get("observations") or [] if resp.status_code == 200 else []
        valid = [o for o in obs if o.get("value") not in (None, ".", "")]
        result.update(ok=resp.status_code == 200 and len(valid) > 250, obs=len(obs),
                      valid=len(valid), missing=len(obs) - len(valid),
                      first_day=valid[0]["date"] if valid else None,
                      last_day=valid[-1]["date"] if valid else None)
        if resp.status_code != 200:
            result["error"] = _mask(resp.text[:200])
    except Exception as e:  # noqa: BLE001
        result.update(ok=False, error=_mask(f"{type(e).__name__}: {e}"))
    return result


# ────────────────────────────────────────────────
# 교차 비교
# ────────────────────────────────────────────────
def compare(s1: dict, s2: dict, s3: dict) -> dict:
    s1_rows = {r["month"]: r for r in s1.get("rows") or []}
    out: dict = {}
    s2_rows = {r["month"]: r for r in s2.get("tail") or []}
    overlap = sorted(set(s1_rows) & set(s2_rows))
    out["s1_vs_s2"] = {
        "overlap": overlap,
        "mismatch": [
            {"month": m, "s1": s1_rows[m], "s2": s2_rows[m]} for m in overlap
            if (s1_rows[m]["debit"], s1_rows[m]["fc_cash"], s1_rows[m]["fc_margin"])
            != (s2_rows[m]["c1"], s2_rows[m]["c2"], s2_rows[m]["c3"])
        ],
        "s2_lag_months": (len(set(s1_rows) - set(s2_rows)) if s2_rows else None),
    }
    s3_rows = {r["month"]: r for r in s3.get("rows") or []}
    overlap3 = sorted(set(s1_rows) & set(s3_rows))
    out["s1_vs_s3"] = {
        "overlap": overlap3,
        "mismatch": [m for m in overlap3 if s1_rows[m] != s3_rows[m]],
    }
    return out


def _summary_md(summary: dict) -> str:
    lines = [f"## Margin PoC v{VERSION} (DN2026_0135)", "", "| 소스 | ok | 상태 | 요약 |",
             "| --- | --- | --- | --- |"]
    for key in ("s1", "s2", "s3", "spy"):
        r = summary[key]
        brief = r.get("error") or ""
        if key in ("s1", "s3"):
            brief = brief or f"rows={r.get('row_count')} latest={(r.get('latest') or {}).get('month')}"
        elif key == "s2":
            brief = brief or (f"{r.get('first_month')}~{r.get('last_month')} "
                              f"rows={r.get('data_rows')} lm={r.get('last_modified')}")
        else:
            brief = brief or f"{r.get('first_day')}~{r.get('last_day')} bars={r.get('bars')}"
        lines.append(f"| {key} | {r.get('ok')} | {r.get('status')} | {brief} |")
        if r.get("diag"):
            d = r["diag"]
            lines.append(f"|  | | diag | headers={d['headers']} body={d['body_head'][:160]} |")
    cmp_ = summary["compare"]
    lines += ["", f"- S1 vs S2 겹침 {len(cmp_['s1_vs_s2']['overlap'])}개월, "
              f"불일치 {len(cmp_['s1_vs_s2']['mismatch'])}건",
              f"- S1 vs S3 겹침 {len(cmp_['s1_vs_s3']['overlap'])}개월, "
              f"불일치 {len(cmp_['s1_vs_s3']['mismatch'])}건"]
    lines += ["", "### P0b 확인 지표 과거 이력", "", "| 소스 | ok | 상태 | 시작 | 끝 | 개수 | 결측 |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in summary.get("history") or []:
        lines.append(f"| {r['source']} | {r.get('ok')} | {r.get('status')} | {r.get('first_day')} | "
                     f"{r.get('last_day')} | {r.get('bars', r.get('valid'))} | "
                     f"{r.get('close_nulls', r.get('missing'))} {r.get('error') or ''} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    _setup_logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="poc_out")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    logger.info("[MarginPoC] v%s 시작 | mode=read_only | run_id=%s | sha=%s", VERSION,
                os.getenv("GITHUB_RUN_ID", "-"), (os.getenv("GITHUB_SHA") or "-")[:7])
    try:
        s1 = check_s1(args.out)
        xlsx_url = FINRA_XLSX_URL
        for href in s1.get("xlsx_hrefs") or []:
            if "margin" in href.lower():
                xlsx_url = href if href.startswith("http") else f"https://www.finra.org{href}"
                break
        s2 = check_s2(args.out, xlsx_url)
        s3 = check_s3(args.out)
        spy = check_spy(args.out)
        history = [check_yahoo_history(s) for s in HISTORY_YAHOO]
        history += [check_fred_history(s) for s in HISTORY_FRED]
        summary = {"version": VERSION, "run_at": datetime.now(UTC).isoformat(),
                   "s1": s1, "s2": s2, "s3": s3, "spy": spy, "compare": compare(s1, s2, s3),
                   "history": history}
        with open(os.path.join(args.out, "summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        md = _summary_md(summary)
        logger.info("\n%s", md)
        step_summary = os.getenv("GITHUB_STEP_SUMMARY")
        if step_summary:
            with open(step_summary, "a", encoding="utf-8") as f:
                f.write(md)
        return 0
    except Exception as e:  # noqa: BLE001
        logger.exception("[MarginPoC] 예상하지 못한 예외: %s", type(e).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
