-- 06 비즈니스 대시보드용 Live 롤업(bi 스키마). 수천만 행 원본을 패널마다 다시 묶지 않게 미리 집계한다.
--
-- 테이블 소유자(앱 계정) 또는 superuser 로, grafana-reader.sql 다음에 실행한다. 반복 실행하면 bi 를 지우고 다시 만든다.
--   psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -f grafana-rollup.sql
-- 갱신: SELECT bi.refresh();  (kind 는 deploy.py 의 CronJob bi-refresh 가 5분마다, 데모는 run.sh 가 적재 직후)
--
-- materialized view 를 쓰지 않는다. 뷰는 원본 컬럼에 의존 관계를 만들어 이후 Flyway 마이그레이션(컬럼 변경·삭제)을 막는다.
-- 롤업 테이블 + plpgsql 함수는 의존 관계가 없어 마이그레이션에 영향을 주지 않는다.
-- Live V11(broadcast_window_order)이 아직 없으면 아무것도 만들지 않는다. V11 적용 뒤 다시 실행한다.
\set ON_ERROR_STOP on
-- 갱신 CronJob 의 접속 비밀번호를 맞출 수 있게 계정은 Live DB·V11 이 없어도 만든다.
SELECT 'CREATE ROLE sl_bi_refresher LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'sl_bi_refresher')\gexec
ALTER ROLE sl_bi_refresher WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

SELECT EXISTS (SELECT FROM pg_database WHERE datname = 'live') AS has_db \gset
\if :has_db
\connect live
SELECT to_regclass('public.broadcast_window_order') IS NOT NULL AS ready \gset
\if :ready
GRANT CONNECT ON DATABASE live TO sl_bi_refresher;
GRANT USAGE ON SCHEMA public TO sl_bi_refresher;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO sl_bi_refresher;
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT ON TABLES TO sl_bi_refresher', owner)
  FROM (SELECT current_user::text AS owner UNION SELECT tableowner::text FROM pg_tables WHERE schemaname = 'public') owners\gexec

BEGIN;
DROP SCHEMA IF EXISTS bi CASCADE;
CREATE SCHEMA bi;

-- 방송 × 사람(로그인 회원 ID, 아니면 브라우저 ID). 시청 분 = 시청 분 행 수(판매자 API 와 같은 기준).
CREATE TABLE bi.viewer (
    broadcast_id BIGINT NOT NULL,
    person TEXT NOT NULL,
    member BOOLEAN NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL,
    minutes INTEGER NOT NULL,       -- 시청 분 행 수
    browsers INTEGER NOT NULL,      -- 이 사람의 브라우저 수
    chats INTEGER NOT NULL,
    liked BOOLEAN NOT NULL,
    alert BOOLEAN NOT NULL,         -- 마지막 알림 상태가 신청
    buyer BOOLEAN NOT NULL,         -- 이 방송에 귀속된 주문이 있다
    amount BIGINT NOT NULL          -- 귀속 금액
);
-- 방송 × 경과 분의 동시 시청 행 수.
CREATE TABLE bi.minute (
    broadcast_id BIGINT NOT NULL,
    minute_offset INTEGER NOT NULL,
    viewers INTEGER NOT NULL,
    members INTEGER NOT NULL
);
-- 방송 × 시(hour) × 종류 × 상품·프로모션 × 로그인 여부의 상호작용 건수. 채팅은 type 'CHAT'.
CREATE TABLE bi.hourly (
    broadcast_id BIGINT NOT NULL,
    bucket TIMESTAMPTZ NOT NULL,
    type TEXT NOT NULL,
    product_id BIGINT,
    promotion_id BIGINT,
    member BOOLEAN NOT NULL,
    cnt BIGINT NOT NULL
);
-- 방송 1개 = 1행.
CREATE TABLE bi.broadcast (
    broadcast_id BIGINT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ,
    viewers BIGINT NOT NULL,          -- 고유 시청자
    member_viewers BIGINT NOT NULL,
    browsers BIGINT NOT NULL,         -- 고유 viewer_id
    watch_minutes BIGINT NOT NULL,
    peak_concurrent INTEGER NOT NULL,
    enter_count BIGINT NOT NULL,
    chat_count BIGINT NOT NULL,
    like_count BIGINT NOT NULL,
    share_count BIGINT NOT NULL,
    alert_count BIGINT NOT NULL,      -- 마지막 알림 상태가 신청인 회원(시청 여부 무관)
    buyers BIGINT NOT NULL,           -- 귀속 주문이 있는 시청 회원
    attributed_orders BIGINT NOT NULL,
    attributed_quantity BIGINT NOT NULL,
    attributed_amount BIGINT NOT NULL,
    window_orders BIGINT NOT NULL,
    window_quantity BIGINT NOT NULL,
    window_amount BIGINT NOT NULL
);
CREATE TABLE bi.refreshed (at TIMESTAMPTZ NOT NULL);

CREATE FUNCTION bi.refresh() RETURNS void LANGUAGE plpgsql SET work_mem = '64MB' SET search_path = pg_catalog, public AS $$
BEGIN
    -- 동시에 두 번 갱신하지 않는다.
    PERFORM pg_advisory_xact_lock(hashtext('bi.refresh'));
    -- TRUNCATE 대신 DELETE: 갱신 중에도 대시보드는 이전 값을 막힘 없이 읽는다(MVCC).
    DELETE FROM bi.viewer;
    DELETE FROM bi.minute;
    DELETE FROM bi.hourly;
    DELETE FROM bi.broadcast;
    DELETE FROM bi.refreshed;

    INSERT INTO bi.viewer
    WITH w AS (
        SELECT broadcast_id, COALESCE(member_id, viewer_id::text) AS person, bool_or(member_id IS NOT NULL) AS member,
               min(recorded_at) AS first_seen, count(*)::int AS minutes, count(DISTINCT viewer_id)::int AS browsers
          FROM public.viewer_watch_minute GROUP BY 1, 2),
    chats AS (SELECT broadcast_id, member_id::text AS person, count(*)::int AS n FROM public.broadcast_chat GROUP BY 1, 2),
    likes AS (SELECT broadcast_id, member_id AS person FROM public.broadcast_member_like WHERE liked),
    alerts AS (
        SELECT broadcast_id, member_id AS person FROM (
            SELECT DISTINCT ON (broadcast_id, member_id) broadcast_id, member_id, type FROM public.broadcast_interaction
             WHERE type IN ('ALERT_SUBSCRIBE', 'ALERT_UNSUBSCRIBE') AND member_id IS NOT NULL
             ORDER BY broadcast_id, member_id, occurred_at DESC, id DESC) last WHERE type = 'ALERT_SUBSCRIBE'),
    orders AS (SELECT broadcast_id, member_id AS person, sum(amount)::bigint AS amount FROM public.broadcast_attributed_order GROUP BY 1, 2)
    SELECT w.broadcast_id, w.person, w.member, w.first_seen, w.minutes, w.browsers, COALESCE(c.n, 0), l.person IS NOT NULL,
           a.person IS NOT NULL, o.person IS NOT NULL, COALESCE(o.amount, 0)
      FROM w
      LEFT JOIN chats c ON c.broadcast_id = w.broadcast_id AND c.person = w.person
      LEFT JOIN likes l ON l.broadcast_id = w.broadcast_id AND l.person = w.person
      LEFT JOIN alerts a ON a.broadcast_id = w.broadcast_id AND a.person = w.person
      LEFT JOIN orders o ON o.broadcast_id = w.broadcast_id AND o.person = w.person;

    INSERT INTO bi.minute
    SELECT broadcast_id, minute_offset, count(*), count(member_id) FROM public.viewer_watch_minute GROUP BY 1, 2;

    INSERT INTO bi.hourly
    SELECT broadcast_id, date_trunc('hour', occurred_at), type, product_id, promotion_id, member_id IS NOT NULL, count(*)
      FROM public.broadcast_interaction GROUP BY 1, 2, 3, 4, 5, 6
    UNION ALL
    SELECT broadcast_id, date_trunc('hour', created_at), 'CHAT', NULL, NULL, true, count(*)
      FROM public.broadcast_chat GROUP BY 1, 2;

    INSERT INTO bi.broadcast
    WITH v AS (
        SELECT broadcast_id, count(*) AS viewers, count(*) FILTER (WHERE member) AS member_viewers, sum(browsers) AS browsers,
               sum(minutes) AS watch_minutes, count(*) FILTER (WHERE buyer) AS buyers, count(*) FILTER (WHERE alert) AS alert_viewers
          FROM bi.viewer GROUP BY 1),
    m AS (SELECT broadcast_id, max(viewers) AS peak FROM bi.minute GROUP BY 1),
    h AS (SELECT broadcast_id, sum(cnt) FILTER (WHERE type = 'BROADCAST_ENTER') AS enters, sum(cnt) FILTER (WHERE type = 'CHAT') AS chats,
                 sum(cnt) FILTER (WHERE type = 'SHARE') AS shares FROM bi.hourly GROUP BY 1),
    l AS (SELECT broadcast_id, count(*) AS likes FROM public.broadcast_member_like WHERE liked GROUP BY 1),
    a AS (
        SELECT broadcast_id, count(*) AS alerts FROM (
            SELECT DISTINCT ON (broadcast_id, member_id) broadcast_id, member_id, type FROM public.broadcast_interaction
             WHERE type IN ('ALERT_SUBSCRIBE', 'ALERT_UNSUBSCRIBE') AND member_id IS NOT NULL
             ORDER BY broadcast_id, member_id, occurred_at DESC, id DESC) last WHERE type = 'ALERT_SUBSCRIBE' GROUP BY 1),
    o AS (SELECT broadcast_id, count(*) AS orders, sum(quantity) AS quantity, sum(amount) AS amount
            FROM public.broadcast_attributed_order GROUP BY 1),
    x AS (SELECT broadcast_id, count(*) AS orders, sum(quantity) AS quantity, sum(amount) AS amount
            FROM public.broadcast_window_order GROUP BY 1)
    SELECT b.id, b.title, b.status, b.started_at, b.ended_at, COALESCE(v.viewers, 0), COALESCE(v.member_viewers, 0),
           COALESCE(v.browsers, 0), COALESCE(v.watch_minutes, 0), COALESCE(m.peak, 0), COALESCE(h.enters, 0), COALESCE(h.chats, 0),
           COALESCE(l.likes, 0), COALESCE(h.shares, 0), COALESCE(a.alerts, 0), COALESCE(v.buyers, 0), COALESCE(o.orders, 0),
           COALESCE(o.quantity, 0), COALESCE(o.amount, 0), COALESCE(x.orders, 0), COALESCE(x.quantity, 0), COALESCE(x.amount, 0)
      FROM public.broadcast b
      LEFT JOIN v ON v.broadcast_id = b.id LEFT JOIN m ON m.broadcast_id = b.id LEFT JOIN h ON h.broadcast_id = b.id
      LEFT JOIN l ON l.broadcast_id = b.id LEFT JOIN a ON a.broadcast_id = b.id LEFT JOIN o ON o.broadcast_id = b.id
      LEFT JOIN x ON x.broadcast_id = b.id
     WHERE b.started_at IS NOT NULL;

    INSERT INTO bi.refreshed VALUES (now());
    ANALYZE bi.viewer, bi.minute, bi.hourly, bi.broadcast;
END
$$;

ALTER SCHEMA bi OWNER TO sl_bi_refresher;
ALTER TABLE bi.viewer OWNER TO sl_bi_refresher;
ALTER TABLE bi.minute OWNER TO sl_bi_refresher;
ALTER TABLE bi.hourly OWNER TO sl_bi_refresher;
ALTER TABLE bi.broadcast OWNER TO sl_bi_refresher;
ALTER TABLE bi.refreshed OWNER TO sl_bi_refresher;
ALTER FUNCTION bi.refresh() OWNER TO sl_bi_refresher;
REVOKE ALL ON FUNCTION bi.refresh() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION bi.refresh() TO sl_bi_refresher;

SELECT bi.refresh();

CREATE INDEX ix_bi_viewer_broadcast ON bi.viewer (broadcast_id);
CREATE INDEX ix_bi_viewer_first_seen ON bi.viewer (first_seen);
CREATE INDEX ix_bi_minute_broadcast ON bi.minute (broadcast_id, minute_offset);
CREATE INDEX ix_bi_hourly_bucket ON bi.hourly (bucket);
CREATE INDEX ix_bi_hourly_broadcast ON bi.hourly (broadcast_id);

GRANT USAGE ON SCHEMA bi TO sl_grafana_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA bi TO sl_grafana_reader;
COMMIT;
\else
\echo 'Live V11(broadcast_window_order)이 아직 없어 bi 롤업을 만들지 않는다. V11 적용 뒤 다시 실행한다.'
\endif
\endif
