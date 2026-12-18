-- 더는 쓰지 않는 객체를 지운다. apply.py 가 지표 뷰 다음에 실행하고, 모두 IF EXISTS 라 다시 실행해도 같다.
-- events_raw 는 지우지 않는다. 지운 토픽에서 이미 받은 원본은 그대로 남는다.

-- topics.txt 에서 뺀 토픽의 적재 객체. MV 를 먼저 지워 소비를 멈춘 뒤 Kafka 테이블을 지운다.
DROP VIEW IF EXISTS analytics.mv_commerce_payment_group_v1;
DROP TABLE IF EXISTS analytics.kafka_commerce_payment_group_v1;
DROP VIEW IF EXISTS analytics.mv_catalog_behavior_v1;
DROP TABLE IF EXISTS analytics.kafka_catalog_behavior_v1;
DROP VIEW IF EXISTS analytics.mv_commerce_catalog_snapshots_v1;
DROP TABLE IF EXISTS analytics.kafka_commerce_catalog_snapshots_v1;

-- views.sql 에서 뺀 지표 뷰.
DROP VIEW IF EXISTS analytics.v_products;
DROP VIEW IF EXISTS analytics.v_skus;
DROP VIEW IF EXISTS analytics.v_refunds_by_order;
DROP VIEW IF EXISTS analytics.v_coupon_holdout_activity;
