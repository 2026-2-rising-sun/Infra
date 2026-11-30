-- 홈 광고 배너 노출·클릭(데모 전용). 서비스에는 아직 수집이 없어 Flyway 가 아니라 run.sh 가 commercecore DB 에 만든다.
-- kind 는 BRAND(브랜드 광고 띠 배너)·EXHIBITION(Today's Brand 기획전 배너), position 은 그날 걸린 자리다.
-- 브랜드 광고는 TOP(추천 상품 아래)·BOTTOM(Today's Brand 아래), 기획전 배너는 P1~P3(한 페이지 2장, 몇 번째 페이지인지).
-- 구매는 따로 두지 않는다. 대시보드가 클릭한 회원의 24시간 안 주문(orders)과 이어 전환을 계산한다.
CREATE TABLE ad_banner (
    key VARCHAR(64) PRIMARY KEY,
    kind VARCHAR(16) NOT NULL CHECK (kind IN ('BRAND', 'EXHIBITION')),
    title VARCHAR(100) NOT NULL
);
CREATE TABLE ad_banner_daily (
    banner_key VARCHAR(64) NOT NULL REFERENCES ad_banner (key),
    day DATE NOT NULL,
    position VARCHAR(8) NOT NULL CHECK (position IN ('TOP', 'BOTTOM', 'P1', 'P2', 'P3')),
    impressions BIGINT NOT NULL CHECK (impressions >= 0),
    PRIMARY KEY (banner_key, day)
);
CREATE TABLE ad_banner_click (
    id BIGINT PRIMARY KEY,
    banner_key VARCHAR(64) NOT NULL REFERENCES ad_banner (key),
    position VARCHAR(8) NOT NULL CHECK (position IN ('TOP', 'BOTTOM', 'P1', 'P2', 'P3')),
    member_id VARCHAR(36),
    clicked_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX ix_ad_banner_click_time ON ad_banner_click (clicked_at);
-- 전환 계산이 클릭한 회원의 다음 24시간 주문을 찾는다.
CREATE INDEX ix_demo_orders_member_created ON orders (member_id, created_at);
