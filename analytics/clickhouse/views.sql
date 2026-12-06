-- 지표 뷰. raw 를 읽어 공통 규칙대로 계산한다. schema.sql 다음에 apply.py 가 실행한다.
-- 공통 규칙은 리서치 추천값으로 개발했고 M2 회의(Backend#477)에서 확정한다.
--
-- 모두 일반 VIEW 라 저장하지 않고 읽을 때마다 raw 에서 계산한다.
-- - 늦게 도착한 기록도 다음 조회에 바로 들어간다(다시 계산할 구간이 없다).
-- - raw 로 직접 계산한 값과 항상 같다.
-- raw 가 커져 느려지면 그때 미리 계산하는 방식으로 바꾸고, 최근 3일을 다시 계산한다.
--
-- 날짜(day)는 발생 시각을 한국 시간(Asia/Seoul) 날짜로 바꾼 값이다. 시각은 UTC 그대로 둔다.
-- 중복은 event_id 로 한 번만 센다(Kafka 엔진은 최소 한 번 전달).
-- 중복 제거는 GROUP BY event_id, occurred_at 으로 한다. 같은 이벤트는 발생 시각도 같아 결과는 LIMIT 1 BY event_id 와 같고,
-- 패널의 기간 조건(occurred_at)이 묶기 전으로 내려가 raw 의 정렬 키를 탄다. LIMIT 1 BY 는 조건을 막아 전체 이력을 읽는다.

-- 제외 회원 ID 목록. 팀원, 테스트, 시연 계정을 넣는다. raw 는 지우지 않고 지표 뷰에서만 뺀다.
-- 넣기: INSERT INTO analytics.excluded_members (member_id, reason) VALUES ('<회원 ID>', '테스트 계정');
-- 빼기: ALTER TABLE analytics.excluded_members DELETE WHERE member_id = '<회원 ID>';
CREATE TABLE IF NOT EXISTS analytics.excluded_members
(
    member_id String,
    reason    String,
    added_at  DateTime('UTC') DEFAULT now()
)
ENGINE = MergeTree
ORDER BY member_id;

-- S2 매출 ----------------------------------------------------------------------------------

-- 결제 성공. 결제 묶음 하나가 1건이다(사람 기준이 아니라 건 기준).
-- 쿠폰 ID, 할인액은 Backend#486 에서 추가한 선택 필드다. 그 전 결제는 coupon_id 가 '' 이고 '쿠폰 없음'으로 본다.
-- 할인액이 없는 이전 결제는 알 수 없음(NULL)이다. 0 과 섞지 않는다.
CREATE OR REPLACE VIEW analytics.v_payments AS
SELECT
    event_id,
    occurred_at,
    toDate(occurred_at, 'Asia/Seoul') AS day,
    aggregate_id AS group_number,
    JSONExtractString(message, 'payload', 'memberId') AS member_id,
    JSONExtractInt(message, 'payload', 'paidAmount') AS paid_amount,
    JSONExtractString(message, 'payload', 'couponId') AS coupon_id,
    if(coupon_id = '', '쿠폰 없음', '쿠폰 사용') AS coupon_group,
    if(JSONHas(message, 'payload', 'discountAmount'), JSONExtractInt(message, 'payload', 'discountAmount'), NULL) AS discount_amount
FROM
(
    SELECT event_id, occurred_at, any(aggregate_id) AS aggregate_id, any(message) AS message
    FROM analytics.events_raw
    WHERE topic = 'commerce.payment-group.v1' AND event_type = 'PaymentSucceeded'
    GROUP BY event_id, occurred_at
)
WHERE member_id NOT IN (SELECT member_id FROM analytics.excluded_members);

-- 환불 완료. day 는 환불이 완료된 날이다(순매출은 이 날짜로 뺀다).
-- 제외 회원은 환불 이벤트의 memberId 로 판단한다(결제 묶음 이벤트는 모두 memberId 를 싣는다).
CREATE OR REPLACE VIEW analytics.v_refunds AS
SELECT
    event_id,
    occurred_at,
    toDate(occurred_at, 'Asia/Seoul') AS day,
    aggregate_id AS group_number,
    JSONExtractString(message, 'payload', 'memberId') AS member_id,
    JSONExtractInt(message, 'payload', 'refundedAmount') AS refunded_amount
FROM
(
    SELECT event_id, occurred_at, any(aggregate_id) AS aggregate_id, any(message) AS message
    FROM analytics.events_raw
    WHERE topic = 'commerce.payment-group.v1' AND event_type = 'RefundCompleted'
    GROUP BY event_id, occurred_at
)
WHERE member_id NOT IN (SELECT member_id FROM analytics.excluded_members);

-- 환불률용. 환불마다 같은 결제 묶음의 결제일(order_day)을 붙인다. 결제가 raw 에 없으면 NULL.
-- 결제 전체를 묶어 붙이므로 매출 패널은 v_refunds 를 읽고, 환불률을 볼 때만 이 뷰를 읽는다.
CREATE OR REPLACE VIEW analytics.v_refunds_by_order AS
SELECT r.*, p.order_day AS order_day
FROM analytics.v_refunds AS r
LEFT JOIN
(
    SELECT group_number, toNullable(min(day)) AS order_day
    FROM analytics.v_payments
    GROUP BY group_number
) AS p ON r.group_number = p.group_number;

-- 한국 날짜별 매출. 결제와 환불이 하나도 없는 날은 행이 없다.
-- 순매출 = 그날 GMV − 그날 완료된 환불. 객단가는 주문이 0건이면 NULL(화면에서 '-').
CREATE OR REPLACE VIEW analytics.v_sales_daily AS
SELECT
    day,
    sum(paid) AS gmv,
    sum(cnt) AS orders,
    sum(refunded) AS refund,
    gmv - refund AS net_sales,
    round(gmv / nullIf(orders, 0)) AS aov
FROM
(
    SELECT day, paid_amount AS paid, 1 AS cnt, 0 AS refunded FROM analytics.v_payments
    UNION ALL
    SELECT day, 0, 0, refunded_amount FROM analytics.v_refunds
)
GROUP BY day;

-- C2 쿠폰 ----------------------------------------------------------------------------------

-- 쿠폰 발급 1건 = (회원, 쿠폰) 한 쌍. 같은 쌍이 두 번 발급돼도 처음 발급 하나로 센다. 사용률은 발급 코호트 기준이다.
-- used_at: 같은 회원이 같은 쿠폰으로 처음 결제한 시각이 발급 뒤면 그 시각, 아니면 NULL.
-- 사용률 = 기간 안에 발급된 건 중 used = 1 인 비율(발급 뒤 지금까지의 사용을 센다. 최근 발급분은 시간이 지나며 오른다).
CREATE OR REPLACE VIEW analytics.v_coupon_issues AS
SELECT
    i.event_id AS event_id,
    i.coupon_id AS coupon_id,
    i.member_id AS member_id,
    i.issued_at AS issued_at,
    toDate(i.issued_at, 'Asia/Seoul') AS day,
    u.first_used_at >= i.issued_at AS used,
    if(used, toNullable(u.first_used_at), NULL) AS used_at
FROM
(
    SELECT coupon_id, member_id, min(occurred_at) AS issued_at, argMin(event_id, occurred_at) AS event_id
    FROM
    (
        SELECT
            event_id,
            occurred_at,
            JSONExtractString(any(message), 'payload', 'couponId') AS coupon_id,
            JSONExtractString(any(message), 'payload', 'memberId') AS member_id
        FROM analytics.events_raw
        WHERE topic = 'commerce.coupon-info.v1' AND event_type = 'CouponIssued'
        GROUP BY event_id, occurred_at
    )
    GROUP BY coupon_id, member_id
) AS i
LEFT JOIN
(
    SELECT coupon_id, member_id, min(occurred_at) AS first_used_at
    FROM analytics.v_payments
    WHERE coupon_id != ''
    GROUP BY coupon_id, member_id
) AS u ON i.coupon_id = u.coupon_id AND i.member_id = u.member_id
WHERE i.member_id NOT IN (SELECT member_id FROM analytics.excluded_members);

-- 쿠폰 이름. 쿠폰 이벤트에 실린 가장 최근 이름.
CREATE OR REPLACE VIEW analytics.v_coupons AS
SELECT
    JSONExtractString(message, 'payload', 'couponId') AS coupon_id,
    argMax(JSONExtractString(message, 'payload', 'name'), occurred_at) AS name
FROM analytics.events_raw
WHERE topic = 'commerce.coupon-info.v1' AND JSONExtractString(message, 'payload', 'name') != ''
GROUP BY coupon_id;
