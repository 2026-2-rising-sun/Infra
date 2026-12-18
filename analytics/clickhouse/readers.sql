-- 읽기 전용 계정. 로컬 Compose 에 적용할 때만 실행한다(kind 의 Grafana 계정은 observability/local/deploy.py 가 만든다).
-- 비밀번호는 컨테이너 환경 변수를 쿼리 인자로 받는다. SQL 과 쿼리 기록에 남지 않는다.
-- observability/local/deploy.py 의 grafana_reader 와 같은 권한이다. SELECT 만 준다. readonly = 2 는 쓰기와 DDL 을 막고 쿼리 설정 변경은 허용한다.

-- Grafana 대시보드
CREATE USER IF NOT EXISTS grafana_reader IDENTIFIED WITH sha256_password BY {grafana_password:String} SETTINGS readonly = 2;
ALTER USER grafana_reader IDENTIFIED WITH sha256_password BY {grafana_password:String} SETTINGS readonly = 2;
GRANT SELECT ON analytics.* TO grafana_reader;

-- analytics-service 의 판매자 조회 API
CREATE USER IF NOT EXISTS analytics_api_reader IDENTIFIED WITH sha256_password BY {api_password:String} SETTINGS readonly = 2;
ALTER USER analytics_api_reader IDENTIFIED WITH sha256_password BY {api_password:String} SETTINGS readonly = 2;
GRANT SELECT ON analytics.* TO analytics_api_reader;
