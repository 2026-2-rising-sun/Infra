-- Grafana 비즈니스 대시보드용 읽기 전용 계정. 앱의 쓰기 계정을 재사용하지 않는다.
-- 테이블 소유자(앱 계정, 보통 POSTGRES_USER) 또는 superuser 로 실행한다. 반복 실행해도 같은 결과다.
--   psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -v reader_password=... -f grafana-reader.sql
-- deploy.py 는 비밀번호를 \set 한 줄로 앞에 붙여 stdin 으로 넘긴다(명령행·로그에 남기지 않는다).
\set ON_ERROR_STOP on
SELECT 'CREATE ROLE sl_grafana_reader LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'sl_grafana_reader')\gexec
ALTER ROLE sl_grafana_reader WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'reader_password';
-- 실수로 쓰기 SQL 이 들어와도 거절하고, 무거운 대시보드 쿼리가 DB 를 오래 잡지 않게 한다.
ALTER ROLE sl_grafana_reader SET default_transaction_read_only = on;
ALTER ROLE sl_grafana_reader SET statement_timeout = '15s';

-- 아직 없는 DB(이전 서비스 구성 등)는 건너뛴다. Flyway 가 나중에 만드는 테이블은 DEFAULT PRIVILEGES 로 읽게 한다.
-- DEFAULT PRIVILEGES 는 "테이블을 만드는 역할" 기준이므로 실행 계정과 현재 테이블 소유자 모두에 건다.
SELECT EXISTS (SELECT FROM pg_database WHERE datname = 'live') AS has_db \gset
\if :has_db
\connect live
GRANT CONNECT ON DATABASE live TO sl_grafana_reader;
GRANT USAGE ON SCHEMA public TO sl_grafana_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO sl_grafana_reader;
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT ON TABLES TO sl_grafana_reader', owner)
  FROM (SELECT current_user::text AS owner UNION SELECT tableowner::text FROM pg_tables WHERE schemaname = 'public') owners\gexec
\endif

SELECT EXISTS (SELECT FROM pg_database WHERE datname = 'commercecore') AS has_db \gset
\if :has_db
\connect commercecore
GRANT CONNECT ON DATABASE commercecore TO sl_grafana_reader;
GRANT USAGE ON SCHEMA public TO sl_grafana_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO sl_grafana_reader;
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT ON TABLES TO sl_grafana_reader', owner)
  FROM (SELECT current_user::text AS owner UNION SELECT tableowner::text FROM pg_tables WHERE schemaname = 'public') owners\gexec
\endif

SELECT EXISTS (SELECT FROM pg_database WHERE datname = 'payment') AS has_db \gset
\if :has_db
\connect payment
GRANT CONNECT ON DATABASE payment TO sl_grafana_reader;
GRANT USAGE ON SCHEMA public TO sl_grafana_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO sl_grafana_reader;
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT ON TABLES TO sl_grafana_reader', owner)
  FROM (SELECT current_user::text AS owner UNION SELECT tableowner::text FROM pg_tables WHERE schemaname = 'public') owners\gexec
\endif
