-- db/migrations/009_add_margin_tables.sql — 미국 신용잔고(FINRA) 월간 파이프라인 (DN2026_0136, P1)
-- 적용: 마스터 지시 후 Supabase(ccomoimhhttaklfadaos)에 적용. 여러 번 실행해도 안전(멱등, STD-DB-02).
-- 권한: 운영 중인 ia_alert_run 과 같은 패턴(RLS 비활성 + anon·service_role 권한).
--       SUPABASE_KEY 종류 기록이 엇갈려(레포 카드) 두 역할 모두에 부여한다(STD-DB-03).
-- 데드캣 판정 테이블(ia_deadcat_*)은 P2에서 별도 마이그레이션으로 추가한다.

BEGIN;

-- 소스별 원값 이력(INSERT 전용) — 경로 A(Claude 예약 작업)·경로 B(xlsx)
CREATE TABLE IF NOT EXISTS public.ia_margin_vintage (
  id             BIGSERIAL PRIMARY KEY,
  month          DATE NOT NULL,                       -- 매월 1일로 정규화
  source         TEXT NOT NULL CHECK (source IN ('claude_webfetch', 'finra_xlsx_manual')),
  debit          BIGINT NOT NULL,                     -- 백만 달러
  fc_cash        BIGINT,                              -- 2010-01 이전 NULL
  fc_margin      BIGINT,                              -- 2010-01 이전 NULL
  fc_total       BIGINT NOT NULL,
  value_hash     TEXT NOT NULL,
  extract_check  TEXT,                                -- 경로 A: 두 추출 일치 여부('match')
  fetched_by     TEXT,                                -- 경로 A: 예약 작업 실행 식별자
  file_sha256    TEXT,                                -- 경로 B: 업로드 파일 해시
  run_id         TEXT,
  fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (month, source, value_hash)
);

-- 월별 확정값과 상태
CREATE TABLE IF NOT EXISTS public.ia_margin_monthly (
  month          DATE PRIMARY KEY,
  status         TEXT NOT NULL CHECK (status IN ('CONFIRMED', 'FILE_ONLY', 'SINGLE', 'CONFLICT', 'REVISED')),
  debit          BIGINT NOT NULL,
  fc_cash        BIGINT,
  fc_margin      BIGINT,
  fc_total       BIGINT NOT NULL,
  sources        JSONB NOT NULL DEFAULT '[]'::jsonb,
  reason         TEXT,
  available_at   TIMESTAMPTZ NOT NULL,
  jump_warn      BOOLEAN NOT NULL DEFAULT false,
  version        TEXT NOT NULL,
  run_id         TEXT,
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 채널별 발행·운영자 알림 1회 기록(STD-PUB-01)
CREATE TABLE IF NOT EXISTS public.ia_margin_publish (
  id          BIGSERIAL PRIMARY KEY,
  month       DATE NOT NULL,
  channel     TEXT NOT NULL CHECK (channel IN ('x', 'telegram', 'facebook') OR channel LIKE 'ops:%'),
  status      TEXT NOT NULL CHECK (status IN ('pending', 'ok', 'failed', 'unknown', 'dry_run', 'disabled')),
  post_id     TEXT,
  reason      TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (month, channel)
);

ALTER TABLE public.ia_margin_vintage DISABLE ROW LEVEL SECURITY;
ALTER TABLE public.ia_margin_monthly DISABLE ROW LEVEL SECURITY;
ALTER TABLE public.ia_margin_publish DISABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT ON public.ia_margin_vintage TO anon, service_role;            -- UPDATE·DELETE 없음
GRANT SELECT, INSERT, UPDATE ON public.ia_margin_monthly TO anon, service_role;
GRANT SELECT, INSERT, UPDATE ON public.ia_margin_publish TO anon, service_role;
GRANT USAGE, SELECT ON SEQUENCE public.ia_margin_vintage_id_seq TO anon, service_role;
GRANT USAGE, SELECT ON SEQUENCE public.ia_margin_publish_id_seq TO anon, service_role;

-- Supabase 기본 권한(default privileges)이 새 테이블에 ALL 을 주므로 설계 권한으로 되돌린다
-- (2026-12-04 운영 적용 시 확인·반영, 마이그레이션 이름 009b_margin_revoke_default_privileges)
REVOKE UPDATE, DELETE, TRUNCATE ON public.ia_margin_vintage FROM anon, authenticated, service_role;
REVOKE DELETE, TRUNCATE ON public.ia_margin_monthly FROM anon, authenticated;
REVOKE DELETE, TRUNCATE ON public.ia_margin_publish FROM anon, authenticated;

COMMIT;

NOTIFY pgrst, 'reload schema';

-- 배포 전 점검(STD-DB-03·04):
-- SELECT c.relname, c.relrowsecurity,
--        has_table_privilege('anon', 'public.'||c.relname, 'INSERT') AS anon_ins,
--        has_table_privilege('anon', 'public.'||c.relname, 'UPDATE') AS anon_upd
--   FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
--  WHERE n.nspname = 'public' AND c.relname LIKE 'ia_margin%';
-- 기대: 3행 모두 relrowsecurity=false, anon_ins=true, ia_margin_vintage 만 anon_upd=false
