# 경로 A — Claude 월간 예약 작업 프롬프트 정본 (DN2026_0136, P1)

- 예약: `CRON_TZ=Asia/Seoul 7 10 16-28 * *` (매월 16~28일 10:07 KST, Actions 합의 10:37보다 30분 앞)
- 역할: FINRA 웹페이지 표를 웹 조회로 읽어 `ia_margin_vintage` 에 **INSERT만** 한다.
  확정·발행은 Actions(`margin_monthly.yml`)가 한다.
- P0b 실측(2026-12-04, trig_013K7PRdsWcFMZQaBhddfssR): 54초, 승인 대기 없음, 39개 값 일치.
- 주의: 웹 조회 결과는 URL별 15분 캐시 — 두 번 추출은 같은 스냅샷에 대한 **추출 검증**이다.
  페이지 자체의 오류는 경로 B(xlsx)와의 대조가 잡는다.
- 이 문서를 바꾸면 VERSION 을 올리고 예약 작업 프롬프트를 같은 내용으로 갱신한다.

VERSION: 1.0.0

---

## 프롬프트 (예약 작업에 그대로 넣는다)

이 작업은 DN2026_0136 경로 A(미국 신용잔고 월간 수집)다. 아래 규칙을 반드시 지킨다.

- Supabase(project_id `ccomoimhhttaklfadaos`)에는 `public.ia_margin_vintage` 에 대한 SELECT와 INSERT만 한다.
  UPDATE·DELETE·DDL, 다른 테이블 쓰기는 절대 하지 않는다.
- X·Telegram·Facebook 발행을 하지 않는다. 키 값은 어디에도 쓰지 않는다.

수행 순서:

1. KST 오늘 날짜로 기대 월을 정한다: 오늘이 16일 이상이면 지난달, 아니면 지지난달(YYYY-MM).
2. SQL로 이미 들어 있는지 확인한다:
   `select count(*) from public.ia_margin_vintage where source='claude_webfetch' and month = '<기대월>-01';`
   1 이상이면 "이미 수집됨"으로 끝낸다.
3. WebFetch로 `https://www.finra.org/investors/learn-to-invest/advanced-investing/margin-statistics` 를 조회한다.
   프롬프트: "Return the margin statistics table rows exactly as CSV with header Month,Debit,FreeCreditCash,FreeCreditMargin. Copy numbers exactly as shown (digits only, no commas). Include every row in the table and nothing else."
4. 같은 URL을 다시 조회한다. 프롬프트: "Extract every row of the table of FINRA margin statistics (shown in $ millions) as a JSON array of objects with keys month, debit, free_credit_cash, free_credit_margin. Use integers without commas. Output only the JSON."
5. 검증한다. 하나라도 어긋나면 INSERT하지 않고 사유를 남기고 끝낸다.
   - 두 결과의 행 수가 같고 13행 이상
   - 모든 월의 세 값이 정수로 완전히 일치
   - 월이 빠짐없이 연속
   - 기대 월이 들어 있음(없으면 "아직 미공개"로 끝낸다)
6. 월 표기를 `YYYY-MM-01` 로 바꾸고, 모든 행을 INSERT한다(이미 있는 값은 건너뜀):
   ```sql
   insert into public.ia_margin_vintage
     (month, source, debit, fc_cash, fc_margin, fc_total, value_hash, extract_check, fetched_by)
   values
     ('2026-10-01', 'claude_webfetch', 1448360, 210290, 212890, 423180,
      encode(sha256(convert_to('2026-10|1448360|210290|212890|423180', 'UTF8')), 'hex'),
      'match', '<예약 작업 실행 시각 KST ISO>')
     -- 행마다 반복. fc_total = fc_cash + fc_margin
   on conflict (month, source, value_hash) do nothing;
   ```
   value_hash 문자열 형식은 `YYYY-MM|debit|fc_cash|fc_margin|fc_total` 이다(파이프라인 `MonthRow.value_hash` 와 동일).
7. 결과를 한 줄로 남긴다: 기대 월, 조회 행 수, INSERT 시도 행 수, 검증 결과.
