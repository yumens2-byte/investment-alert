"""DN2026_0136 — run_margin 흐름(MS-08, MS-11, MS-12, MS-15, MS-17)·워크플로 정적 검사(WF-01)"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime
from pathlib import Path

import pytest

import run_margin as rm
from collectors.margin_xlsx_parser import MonthRow
from config import margin_settings as cfg
from tests.margin_fixtures import make_xlsx, real_rows, sample_table

# KST 2026-12-04(금) 10:37 = UTC 01:37
FRI = datetime(2026, 12, 4, 1, 37, tzinfo=UTC)
SAT = datetime(2026, 12, 5, 1, 37, tzinfo=UTC)
NOV26 = datetime(2026, 11, 26, 1, 37, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_step_summary(monkeypatch):
    # CI 에서 테스트 실행 결과가 Actions 작업 요약에 섞이지 않도록 차단
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


class FakeStore:
    def __init__(self, a=None, prev=None, fail=False) -> None:
        self.a = a or {}
        self.prev = prev or {}
        self.fail = fail
        self.vintage: list = []
        self.monthly: list = []
        self.claims: dict = {}

    def insert_vintage(self, rows, source, run_id, file_sha256=None):
        if self.fail:
            raise RuntimeError("db down")
        self.vintage.append((source, len(rows), file_sha256))
        return len(rows)

    def fetch_vintage_latest(self, source, since):
        return {m: (r, "2026-12-04T01:07:00+00:00") for m, r in self.a.items() if m >= since}

    def fetch_monthly(self):
        return self.prev

    def fetch_first_seen(self):
        return {"2026-10": "2026-11-20T01:07:00+00:00"}

    def upsert_monthly(self, records):
        self.monthly.extend(records)

    def claim(self, month, channel):
        if (month, channel) in self.claims:
            return False
        self.claims[(month, channel)] = "pending"
        return True

    def finish(self, month, channel, status, post_id=None, reason=None):
        self.claims[(month, channel)] = status


def _deps(store, now=FRI, fb_configured=True):
    sent: dict = {"x": [], "free": [], "internal": [], "fb": []}

    def x(text):
        sent["x"].append(text)
        return "tw1"

    def free(text):
        sent["free"].append(text)
        return "tg1"

    def internal(text):
        sent["internal"].append(text)
        return "in1"

    def fb(text):
        sent["fb"].append(text)
        return {"status": "ok", "post_id": "fb1"}

    deps = rm.Deps(store=store, x_publish=x, tg_free=free, tg_internal=internal,
                   fb_publish=fb, fb_configured=lambda: fb_configured,
                   now=lambda: now, sleep=lambda s: None, rng=random.Random(0))
    return deps, sent


def _data_dir(tmp_path: Path, table=None) -> str:
    d = tmp_path / "finra"
    d.mkdir()
    (d / "margin-statistics_2026-10.xlsx").write_bytes(make_xlsx(table or sample_table()))
    return str(d)


def _out(tmp_path: Path) -> str:
    return str(tmp_path / "out" / "ctx.json")


def test_ms11_dry_run_writes_nothing(tmp_path) -> None:
    store = FakeStore(a=real_rows())
    deps, sent = _deps(store)
    code = rm.run(_data_dir(tmp_path), _out(tmp_path), "dry_run", deps)
    assert code == 0
    assert store.vintage == [] and store.monthly == [] and store.claims == {}
    assert not any(sent.values())
    payload = json.loads(Path(_out(tmp_path)).read_text(encoding="utf-8"))
    assert payload["card_month"] == "2026-10" and payload["context"]["status"] == "CONFIRMED"
    assert "$1조 4,484억" in payload["preview"]


def test_shadow_records_without_publishing(tmp_path) -> None:
    store = FakeStore(a=real_rows())
    deps, sent = _deps(store)
    assert rm.run(_data_dir(tmp_path), _out(tmp_path), "shadow", deps) == 0
    assert store.vintage[0][0] == cfg.SOURCE_B and store.vintage[0][2]
    statuses = {r["month"]: r["status"] for r in store.monthly}
    assert statuses["2026-10-01"] == "CONFIRMED" and statuses["2009-11-01"] == "FILE_ONLY"
    oct_rec = next(r for r in store.monthly if r["month"] == "2026-10-01")
    assert oct_rec["available_at"].startswith("2026-11-20")
    assert not sent["x"] and not sent["free"] and not sent["fb"]


def test_live_publishes_confirmed_once(tmp_path) -> None:
    store = FakeStore(a=real_rows())
    deps, sent = _deps(store)
    data_dir = _data_dir(tmp_path)
    assert rm.run(data_dir, _out(tmp_path), "live", deps) == 0
    assert len(sent["x"]) == 1 and len(sent["free"]) == 1 and len(sent["fb"]) == 1
    assert len(sent["internal"]) == 1                       # TG 검수 사본
    assert store.claims[("2026-10", "x")] == "ok"
    # MS-12: 같은 월 재실행 → 발행 0건
    deps2, sent2 = _deps(store)
    assert rm.run(data_dir, _out(tmp_path), "live", deps2) == 0
    assert not sent2["x"] and not sent2["free"] and not sent2["fb"]


def test_live_weekend_and_fb_not_configured(tmp_path) -> None:
    store = FakeStore(a=real_rows())
    deps, sent = _deps(store, now=SAT)
    rm.run(_data_dir(tmp_path), _out(tmp_path), "live", deps)
    assert not sent["x"] and store.claims == {}
    deps, sent = _deps(store, fb_configured=False)
    rm.run(str(tmp_path / "finra"), _out(tmp_path), "live", deps)
    assert store.claims[("2026-10", "facebook")] == "disabled" and not sent["fb"]


def test_ms14_single_month_not_published(tmp_path) -> None:
    # B 없이 A만 있음 → SINGLE, 카드 없음
    store = FakeStore(a=real_rows())
    deps, sent = _deps(store)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert rm.run(str(empty), _out(tmp_path), "live", deps) == 0
    assert not sent["x"]
    payload = json.loads(Path(_out(tmp_path)).read_text(encoding="utf-8"))
    assert payload["card_month"] is None and payload["context"]["status"] == "SINGLE"


def test_ms15_conflict_alert_and_no_card(tmp_path) -> None:
    a = real_rows()
    a["2026-10"] = MonthRow("2026-10", 1448361, 210290, 212890, 423180)
    store = FakeStore(a=a)
    deps, sent = _deps(store)
    rm.run(_data_dir(tmp_path), _out(tmp_path), "shadow", deps)
    assert any("CONFLICT" in t for t in sent["internal"])
    assert store.claims[("2026-10", "ops:CONFLICT")] == "ok"
    payload = json.loads(Path(_out(tmp_path)).read_text(encoding="utf-8"))
    assert payload["card_month"] == "2026-09"


def test_revised_month_never_becomes_card_month(tmp_path) -> None:
    # PR #47 리뷰 1: 정정된 월은 다음 실행(값 동일)에서도 카드 대상이 되지 않는다
    rows = real_rows()
    prev = {m: (cfg.CONFIRMED, r) for m, r in rows.items()}
    prev["2026-10"] = (cfg.REVISED, rows["2026-10"])
    store = FakeStore(a=rows, prev=prev)
    deps, sent = _deps(store)
    assert rm.run(_data_dir(tmp_path), _out(tmp_path), "live", deps) == 0
    payload = json.loads(Path(_out(tmp_path)).read_text(encoding="utf-8"))
    assert payload["card_month"] == "2026-09"
    assert ("2026-10", "x") not in store.claims
    assert not any(r["month"] == "2026-10-01" for r in store.monthly)   # 정정 사유 보존(덮어쓰기 없음)


def test_ms17_reminder_once_after_25th(tmp_path) -> None:
    a = {"2026-10": real_rows()["2026-10"]}
    store = FakeStore(a=a)
    empty = tmp_path / "empty"
    empty.mkdir()
    deps, sent = _deps(store, now=NOV26)
    rm.run(str(empty), _out(tmp_path), "shadow", deps)
    assert sum("B_UPLOAD_NEEDED" in t for t in sent["internal"]) == 1
    deps, sent = _deps(store, now=NOV26)
    rm.run(str(empty), _out(tmp_path), "shadow", deps)
    assert not sent["internal"]


def test_missing_alert_after_28th(tmp_path) -> None:
    store = FakeStore()
    empty = tmp_path / "empty"
    empty.mkdir()
    deps, sent = _deps(store, now=datetime(2026, 11, 28, 1, 37, tzinfo=UTC))
    rm.run(str(empty), _out(tmp_path), "shadow", deps)
    assert any("MISSING" in t for t in sent["internal"])


def test_ms08_format_error_exits_1(tmp_path) -> None:
    table = sample_table()
    table[0] = ["bad header"]
    store = FakeStore()
    deps, sent = _deps(store)
    assert rm.run(_data_dir(tmp_path, table), _out(tmp_path), "shadow", deps) == 1
    assert any("SOURCE_FORMAT" in t for t in sent["internal"])


def test_db_failure_exits_1_in_shadow_but_not_dry_run(tmp_path) -> None:
    store = FakeStore(fail=True)
    deps, _ = _deps(store)
    data_dir = _data_dir(tmp_path)
    assert rm.run(data_dir, _out(tmp_path), "shadow", deps) == 1

    class Broken(FakeStore):
        def fetch_vintage_latest(self, source, since):
            raise RuntimeError("no creds")

    deps, _ = _deps(Broken())
    assert rm.run(data_dir, _out(tmp_path), "dry_run", deps) == 0


def test_publish_exception_mapping(tmp_path) -> None:
    def boom_env(text):
        raise RuntimeError("TG FREE 환경변수 누락 (bot_token=없음)")

    def boom_net(text):
        raise RuntimeError("X 발행 실패: timeout")

    assert rm._wrap_raise(boom_env, "t")["status"] == "failed"
    assert rm._wrap_raise(boom_net, "t")["status"] == "unknown"
    assert rm._wrap_raise(lambda t: "id9", "t") == {"status": "ok", "post_id": "id9"}


def test_expected_month_and_available_at() -> None:
    assert rm.expected_month(datetime(2026, 12, 4, tzinfo=cfg.KST)) == "2026-10"
    assert rm.expected_month(datetime(2026, 12, 16, tzinfo=cfg.KST)) == "2026-11"
    assert rm.expected_month(datetime(2027, 1, 20, tzinfo=cfg.KST)) == "2026-12"
    # 백필: 다음 달 말일 23:59 KST
    assert rm.available_at("1997-01", None).startswith("1997-02-28T23:59:00+09:00")
    # 처음 본 시각이 더 이르면 그 시각
    assert rm.available_at("2026-10", "2026-11-20T01:07:00+00:00").startswith("2026-11-20")
    assert rm.available_at("2026-10", "2026-12-04T01:07:00Z").startswith("2026-11-30T23:59")


def test_main_with_injected_deps(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(cfg.MODE_ENV, "dry_run")
    deps, _ = _deps(FakeStore(a=real_rows()))
    code = rm.main(["--data-dir", _data_dir(tmp_path), "--out", _out(tmp_path)], deps=deps)
    assert code == 0


WORKFLOW = Path(".github/workflows/margin_monthly.yml")


def test_wf01_workflow_contract() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert '"on":' in text
    assert ("MARGIN_MODE: ${{ github.event_name == 'workflow_dispatch' && inputs.mode "
            "|| vars.MARGIN_MODE || 'dry_run' }}") in text
    assert "- cron: '37 1 16-28 * *'" in text and "'37 1 16-28 * *'  →" in text
    assert '"data/finra/**"' in text
    assert "run: python run_margin.py" in text
    assert "DRY_RUN:" not in text                              # 전역 DRY_RUN env 미주입
    assert "${{ inputs" not in text.split("steps:")[1]        # inputs는 env로만(STD-SCHED-08)
    assert "secrets.FACE_PAGE_TOKEN" in text and "permissions:\n  contents: read" in text


def test_ddl_contract() -> None:
    sql = Path("db/migrations/009_add_margin_tables.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS public.ia_margin_vintage" in sql
    for status in cfg.STATUSES:
        assert f"'{status}'" in sql
    assert f"'{cfg.SOURCE_A}'" in sql and f"'{cfg.SOURCE_B}'" in sql
    assert "UNIQUE (month, source, value_hash)" in sql
    assert "GRANT SELECT, INSERT ON public.ia_margin_vintage" in sql
    assert "NOTIFY pgrst, 'reload schema'" in sql
    # 기본 권한 회수 — 원값 이력은 INSERT 전용
    assert ("REVOKE UPDATE, DELETE, TRUNCATE ON public.ia_margin_vintage "
            "FROM anon, authenticated, service_role") in sql
