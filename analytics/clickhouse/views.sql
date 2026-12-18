-- 지표 뷰. raw 를 읽어 공통 규칙대로 계산한다. schema.sql 다음에 apply.py 가 실행한다.
-- 매출·순위·쿠폰은 Core 주문 이벤트(commerce.orders.v1), PG 승인 결과는 Payment 이벤트(payment.execution.results.v1)가 기준이다.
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

-- 주문 ------------------------------------------------------------------------------------

-- 주문 이벤트 1건. 아래 매출·품목·환불 뷰가 모두 이 뷰를 읽어 중복 제거와 제외 회원 규칙을 한 곳에 둔다.
-- 이벤트는 발생 시점의 주문 전체(금액, 품목)를 싣는다. 품목은 message 에서 꺼낸다.
CREATE OR REPLACE VIEW analytics.v_order_events AS
SELECT
    event_id,
    occurred_at,
    event_type,
    toDate(occurred_at, 'Asia/Seoul') AS day,
    JSONExtractUInt(message, 'payload', 'orderId') AS order_id,
    JSONExtractString(message, 'payload', 'orderNumber') AS order_number,
    JSONExtractString(message, 'payload', 'memberId') AS member_id,
    message
FROM
(
    SELECT event_id, occurred_at, event_type, any(message) AS message
    FROM analytics.events_raw
    WHERE topic = 'commerce.orders.v1'
    GROUP BY event_id, occurred_at, event_type
)
WHERE member_id NOT IN (SELECT member_id FROM analytics.excluded_members);

-- 결제 완료(OrderPaid). 주문 하나가 1건이다. paid_amount 는 할인 뒤 금액이고 환불해도 바뀌지 않는다.
CREATE OR REPLACE VIEW analytics.v_payments AS
SELECT
    event_id,
    occurred_at,
    day,
    order_id,
    order_number,
    member_id,
    JSONExtractInt(message, 'payload', 'amounts', 'paid') AS paid_amount,
    JSONExtractInt(message, 'payload', 'amounts', 'discount') AS discount_amount,
    if(arrayExists(i -> JSONExtractString(i, 'couponId') != '', JSONExtractArrayRaw(message, 'payload', 'items')), '쿠폰 사용', '쿠폰 없음') AS coupon_group
FROM analytics.v_order_events
WHERE event_type = 'OrderPaid';

-- 환불 완료(OrderRefunded). 환불 요청 1건이 한 행이고 부분 환불이면 주문 하나에 여러 행이다.
-- refunded_amount 는 이번 환불분이다. day 는 환불이 완료된 날이다(순매출은 이 날짜로 뺀다).
CREATE OR REPLACE VIEW analytics.v_refunds AS
SELECT
    event_id,
    occurred_at,
    day,
    order_id,
    order_number,
    member_id,
    JSONExtractUInt(message, 'payload', 'refund', 'refundId') AS refund_id,
    JSONExtractInt(message, 'payload', 'refund', 'amount') AS refunded_amount
FROM analytics.v_order_events
WHERE event_type = 'OrderRefunded';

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

-- 결제 완료 1건의 주문 품목 하나가 한 행이다. 상품, 판매자, 가격대별 매출을 여기서 센다.
-- 매출(revenue) = 수량 × 단가 − 품목 할인액. 주문의 품목 합계가 결제 금액이므로 어떤 기준으로 묶어도 v_payments 의 합계(GMV)와 같다.
-- 이름과 단가는 주문할 때의 값이다. 이름을 저장하기 전의 주문은 상품 번호로 보인다.
CREATE OR REPLACE VIEW analytics.v_payment_items AS
SELECT
    event_id,
    occurred_at,
    day,
    order_id,
    member_id,
    JSONExtractUInt(item, 'orderItemId') AS order_item_id,
    JSONExtractUInt(item, 'skuId') AS sku_id,
    JSONExtractUInt(item, 'productId') AS product_id,
    JSONExtractString(item, 'sellerId') AS seller_id,
    if(JSONExtractString(item, 'productName') = '', concat('상품 ', toString(product_id)), JSONExtractString(item, 'productName')) AS product_name,
    JSONExtractString(item, 'optionName') AS option_name,
    JSONExtractUInt(item, 'quantity') AS quantity,
    JSONExtractInt(item, 'unitPrice') AS unit_price,
    JSONExtractInt(item, 'discountAmount') AS discount_amount,
    quantity * unit_price - discount_amount AS revenue,
    JSONExtractString(item, 'couponId') AS coupon_id,
    multiIf(unit_price < 10000, 1, unit_price < 30000, 2, unit_price < 50000, 3, unit_price < 100000, 4, 5) AS price_band_order,
    ['1만 원 미만', '1만~3만 원', '3만~5만 원', '5만~10만 원', '10만 원 이상'][price_band_order] AS price_band
FROM
(
    SELECT event_id, occurred_at, day, order_id, member_id, arrayJoin(JSONExtractArrayRaw(message, 'payload', 'items')) AS item
    FROM analytics.v_order_events
    WHERE event_type = 'OrderPaid'
);

-- 환불 1건에서 환불한 품목 하나가 한 행이다. refund 와 quantity 는 이번 환불분이다(누적이 아니다).
-- 품목 정보(판매자, 상품, 쿠폰)는 같은 환불 이벤트에 실린 주문 품목에서 찾는다.
-- order_day 는 원 결제의 날이다. 환불률은 결제 코호트(결제한 날 기준)로 센다. 결제가 raw 에 없으면 NULL.
CREATE OR REPLACE VIEW analytics.v_refund_items AS
SELECT
    r.event_id AS event_id,
    r.occurred_at AS occurred_at,
    r.day AS day,
    p.order_day AS order_day,
    r.order_id AS order_id,
    r.member_id AS member_id,
    r.order_item_id AS order_item_id,
    JSONExtractUInt(r.item, 'skuId') AS sku_id,
    JSONExtractUInt(r.item, 'productId') AS product_id,
    JSONExtractString(r.item, 'sellerId') AS seller_id,
    if(JSONExtractString(r.item, 'productName') = '', concat('상품 ', toString(product_id)), JSONExtractString(r.item, 'productName')) AS product_name,
    JSONExtractString(r.item, 'optionName') AS option_name,
    JSONExtractString(r.item, 'couponId') AS coupon_id,
    r.quantity AS quantity,
    r.refund AS refund
FROM
(
    SELECT
        event_id, occurred_at, day, order_id, member_id,
        JSONExtractUInt(refunded, 'orderItemId') AS order_item_id,
        JSONExtractUInt(refunded, 'quantity') AS quantity,
        JSONExtractInt(refunded, 'amount') AS refund,
        arrayFirst(i -> JSONExtractUInt(i, 'orderItemId') = order_item_id, JSONExtractArrayRaw(message, 'payload', 'items')) AS item
    FROM
    (
        SELECT *, arrayJoin(JSONExtractArrayRaw(message, 'payload', 'refund', 'items')) AS refunded
        FROM analytics.v_order_events
        WHERE event_type = 'OrderRefunded'
    )
) AS r
LEFT JOIN
(
    SELECT order_id, toNullable(day) AS order_day FROM analytics.v_payments
) AS p ON p.order_id = r.order_id;

-- 쿠폰 ----------------------------------------------------------------------------------

-- 쿠폰 1개의 최신 이름과 판매자. sellerId 는 나중에 추가한 필드라 옛 메시지에는 없다. 한 번이라도 실렸으면 그 값을 쓴다.
CREATE OR REPLACE VIEW analytics.v_coupons AS
SELECT
    JSONExtractString(message, 'payload', 'couponId') AS coupon_id,
    argMaxIf(JSONExtractString(message, 'payload', 'name'), occurred_at, JSONExtractString(message, 'payload', 'name') != '') AS name,
    argMaxIf(JSONExtractString(message, 'payload', 'sellerId'), occurred_at, JSONExtractString(message, 'payload', 'sellerId') != '') AS seller_id
FROM analytics.events_raw
WHERE topic = 'commerce.coupon-info.v1'
GROUP BY coupon_id;

-- 쿠폰 발급 1건 = (회원, 쿠폰) 한 쌍. 같은 쌍이 두 번 발급돼도 처음 발급 하나로 센다. 사용률은 발급 코호트 기준이다.
-- used_at: 같은 회원이 같은 쿠폰을 적용한 품목을 처음 결제한 시각이 발급 뒤면 그 시각, 아니면 NULL. 환불로 돌려받은 쿠폰도 사용으로 남는다.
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
    FROM analytics.v_payment_items
    WHERE coupon_id != ''
    GROUP BY coupon_id, member_id
) AS u ON i.coupon_id = u.coupon_id AND i.member_id = u.member_id
WHERE i.member_id NOT IN (SELECT member_id FROM analytics.excluded_members);

-- O1 데이터 신선도 --------------------------------------------------------------------------

-- 토픽별 적재 상태. Kafka 위치(오프셋)로 원천 토픽과 분석 저장소를 대조한다.
-- 파티션마다 받은 가장 작은 위치부터 가장 큰 위치까지가 원천에 있던 메시지다. 그중 raw 와 DLQ 어디에도 없는 위치가 누락이다.
-- 가장 큰 위치 뒤에 아직 읽지 않은 메시지(소비 지연)는 여기서 보이지 않는다. 그건 마지막 반영 시각과 Kafka 랙 알림으로 본다.
-- 같은 위치가 두 번 들어온 것(최소 한 번 전달)은 한 번으로 센다.
-- 최근 29일에 받은 것만 대조한다. DLQ 는 30일 뒤 지워지므로 그보다 긴 구간을 보면 지워진 DLQ 위치가 누락으로 잡힌다.
-- 토픽을 지우고 다시 만들어 위치가 0 부터 다시 시작하면 옛 raw 와 섞여 숫자가 틀린다. 그때는 raw 도 함께 비운다.
CREATE OR REPLACE VIEW analytics.v_ingest_status AS
SELECT
    topic,
    sum(span) AS source_messages,
    sum(stored) AS stored_messages,
    sum(span - stored) AS missing_messages,
    sum(dlq) AS dlq_messages,
    max(last_received_at) AS last_received_at,
    max(last_occurred_at) AS last_occurred_at
FROM
(
    SELECT
        topic,
        partition,
        max(offset) - min(offset) + 1 AS span,
        uniqExact(offset) AS stored,
        uniqExactIf(offset, is_dlq) AS dlq,
        maxIfOrNull(received_at, NOT is_dlq) AS last_received_at,
        maxIfOrNull(occurred_at, NOT is_dlq) AS last_occurred_at
    FROM
    (
        SELECT topic, partition, offset, received_at, occurred_at, false AS is_dlq FROM analytics.events_raw
        WHERE received_at > now64(3, 'UTC') - INTERVAL 29 DAY
        UNION ALL
        SELECT topic, partition, offset, received_at, toDateTime64(0, 3, 'UTC'), true FROM analytics.events_dlq
        WHERE received_at > now64(3, 'UTC') - INTERVAL 29 DAY
    )
    GROUP BY topic, partition
)
GROUP BY topic;

-- F1 퍼널 -------------------------------------------------------------------------------------

-- 행동 기록 1건. analytics-service 가 받아 analytics.behavior.v1 로 보낸다. 같은 이벤트는 event_id 로 한 번만 센다.
-- 제외 회원으로 로그인한 적이 있는 방문자는 로그인 전 기록까지 모두 뺀다(공통 정의 '제외 계정').
-- memberId 가 null 이면 '' 다(비회원). 배너 기록(BANNER_IMPRESSION, BANNER_CLICK)만 banner_id, slot, position 이 있다.
-- 문구 기록(COPY_IMPRESSION, COPY_CLICK)만 experiment_key, copy_group(A, B), copy_id 가 있다(payload 의 experimentKey, group, copyId).
CREATE OR REPLACE VIEW analytics.v_behavior_events AS
SELECT
    event_id,
    occurred_at,
    toDate(occurred_at, 'Asia/Seoul') AS day,
    event_type,
    JSONExtractString(message, 'payload', 'visitorId') AS visitor_id,
    JSONExtractString(message, 'payload', 'sessionId') AS session_id,
    JSONExtractString(message, 'payload', 'memberId') AS member_id,
    JSONExtractString(message, 'payload', 'screen') AS screen,
    JSONExtractUInt(message, 'payload', 'productId') AS product_id,
    JSONExtractString(message, 'payload', 'action') AS action,
    JSONExtractString(message, 'payload', 'entry') AS entry,
    JSONExtractString(message, 'payload', 'bannerId') AS banner_id,
    JSONExtractString(message, 'payload', 'slot') AS slot,
    JSONExtractUInt(message, 'payload', 'position') AS position,
    JSONExtractString(message, 'payload', 'experimentKey') AS experiment_key,
    JSONExtractString(message, 'payload', 'group') AS copy_group,
    JSONExtractString(message, 'payload', 'copyId') AS copy_id
FROM
(
    SELECT event_id, occurred_at, any(event_type) AS event_type, any(message) AS message
    FROM analytics.events_raw
    WHERE topic = 'analytics.behavior.v1'
    GROUP BY event_id, occurred_at
)
WHERE visitor_id NOT IN
(
    SELECT JSONExtractString(message, 'payload', 'visitorId')
    FROM analytics.events_raw
    WHERE topic = 'analytics.behavior.v1'
      AND JSONExtractString(message, 'payload', 'memberId') IN (SELECT member_id FROM analytics.excluded_members)
);

-- 방문자와 회원 연결. 한 방문자가 로그인한 기록이 있으면 마지막으로 로그인한 회원과 같은 사람이다.
CREATE OR REPLACE VIEW analytics.v_visitor_members AS
SELECT visitor_id, argMax(e.member_id, e.occurred_at) AS member_id
FROM analytics.v_behavior_events AS e
WHERE e.member_id != ''
GROUP BY visitor_id;

-- 한국 날짜와 사람 한 쌍이 한 행이다. 그날 그 사람이 각 단계에 닿았는지(0, 1).
-- 사람 = 로그인한 적이 있으면 회원('m:회원 ID'), 아니면 방문자('v:방문자 ID'). 같은 사람이 여러 번 해도 1명이다.
-- 주문 완료 = 구매 클릭 뒤 24시간 안에 같은 회원이 결제 성공(공통 정의 '귀속').
--   클릭한 상품을 결제해야 한다.
--   결제는 로그인해야 하므로 비회원 클릭은 주문 완료로 이어지지 않는다.
-- 닫힌 퍼널이다. 그날 앞 단계에 닿은 사람만 다음 단계로 센다(전환율이 100%를 넘지 않는다).
--   자정을 넘겨 어제 본 상세에서 오늘 구매 클릭하면 오늘 구매 클릭에 들어가지 않는다.
CREATE OR REPLACE VIEW analytics.v_funnel_people AS
WITH
    events AS
    (
        SELECT e.day AS day, e.occurred_at AS occurred_at, e.event_type AS event_type, e.product_id AS product_id,
               m.member_id AS member_id,
               if(m.member_id != '', concat('m:', m.member_id), concat('v:', e.visitor_id)) AS person
        FROM analytics.v_behavior_events AS e
        LEFT JOIN analytics.v_visitor_members AS m ON m.visitor_id = e.visitor_id
    ),
    purchases AS
    (
        SELECT c.day AS day, c.person AS person
        FROM events AS c
        INNER JOIN analytics.v_payment_items AS p ON p.member_id = c.member_id
        WHERE c.event_type = 'PURCHASE_CLICK' AND c.member_id != ''
          AND p.occurred_at >= c.occurred_at AND p.occurred_at < c.occurred_at + toIntervalHour(24)
          AND p.product_id = c.product_id
        GROUP BY day, person
    )
SELECT
    f.day AS day,
    f.person AS person,
    f.visited AS visited,
    f.viewed AS viewed,
    f.clicked AS clicked,
    toUInt8(f.clicked AND p.person != '') AS purchased,
    toUInt8(f.day >= toDate(now(), 'Asia/Seoul') - 1) AS counting
FROM
(
    SELECT day, person,
           max(event_type = 'PAGE_VIEW') AS visited,
           toUInt8(visited AND max(event_type = 'PRODUCT_DETAIL_VIEW')) AS viewed,
           toUInt8(viewed AND max(event_type = 'PURCHASE_CLICK')) AS clicked
    FROM events
    GROUP BY day, person
) AS f
LEFT JOIN purchases AS p ON p.day = f.day AND p.person = f.person;

-- 한국 날짜 하루의 단계별 사람 수와 전환율. 분모가 0이면 NULL(화면에서 '-').
-- counting = 1 은 오늘과 어제다. 늦은 기록(24시간)과 귀속(24시간) 때문에 아직 바뀔 수 있다('집계 중').
CREATE OR REPLACE VIEW analytics.v_funnel_daily AS
SELECT
    day,
    uniqExactIf(person, visited) AS visitors,
    uniqExactIf(person, viewed) AS viewers,
    uniqExactIf(person, clicked) AS clickers,
    uniqExactIf(person, purchased) AS buyers,
    round(100 * viewers / nullIf(visitors, 0), 1) AS view_rate,
    round(100 * clickers / nullIf(viewers, 0), 1) AS click_rate,
    round(100 * buyers / nullIf(clickers, 0), 1) AS purchase_rate,
    round(100 * buyers / nullIf(visitors, 0), 1) AS conversion_rate,
    max(counting) AS counting
FROM analytics.v_funnel_people
GROUP BY day;

-- PG 승인 ----------------------------------------------------------------------------------

-- PG 승인 시도 1건이 한 행이다(Payment 이벤트). 시도는 pgOrderId 로 구분하고, 거절 뒤 다시 결제하면 새 시도다.
-- 결과: PaymentApproved 가 있으면 승인, PaymentDeclined 가 있으면 거절, PaymentOutcomeUnknown 만 있으면 결과 불명.
--   결과 불명 뒤 조회로 확정되면 같은 pgOrderId 로 승인이나 거절이 오므로 확정 결과로 한 번만 센다(was_unknown = 1 로 남는다).
--   결과 불명 뒤 취소로 끝난 결제는 새 이벤트가 없어 결과 불명으로 남는다.
-- PG 에 요청이 나가지 않은 결제는 이벤트가 없어 여기에 없다(성공률의 분모가 아니다).
-- pgOrderId 가 없는 옛 PaymentApproved 는 이벤트 하나를 시도 하나로 본다.
-- day 는 그 시도의 첫 이벤트가 난 날이다. 확정이 늦어도 날짜가 바뀌지 않는다.
-- Payment 이벤트에는 회원이 없어, 제외 회원은 주문 이벤트의 주문번호(Payment 의 orderRef 와 같은 값)로 뺀다.
CREATE OR REPLACE VIEW analytics.v_payment_attempts AS
SELECT
    attempt_id,
    order_number,
    pg_provider,
    amount,
    occurred_at,
    toDate(occurred_at, 'Asia/Seoul') AS day,
    multiIf(has(types, 'PaymentApproved'), '승인', has(types, 'PaymentDeclined'), '거절', '결과 불명') AS outcome,
    if(outcome = '거절', declined_code, '') AS code,
    toUInt8(has(types, 'PaymentOutcomeUnknown')) AS was_unknown
FROM
(
    SELECT
        if(pg_order_id = '', event_id, pg_order_id) AS attempt_id,
        any(order_ref) AS order_number,
        if(max(provider) = '', '알 수 없음', max(provider)) AS pg_provider,
        any(paid) AS amount,
        min(occurred_at) AS occurred_at,
        groupUniqArray(event_type) AS types,
        anyIf(declined, event_type = 'PaymentDeclined') AS declined_code
    FROM
    (
        SELECT
            event_id,
            occurred_at,
            event_type,
            JSONExtractString(any(message), 'payload', 'pgOrderId') AS pg_order_id,
            JSONExtractString(any(message), 'payload', 'orderRef') AS order_ref,
            JSONExtractString(any(message), 'payload', 'pgProvider') AS provider,
            JSONExtractInt(any(message), 'payload', 'amount') AS paid,
            JSONExtractString(any(message), 'payload', 'code') AS declined
        FROM analytics.events_raw
        WHERE topic = 'payment.execution.results.v1'
          AND event_type IN ('PaymentApproved', 'PaymentDeclined', 'PaymentOutcomeUnknown')
        GROUP BY event_id, occurred_at, event_type
    )
    GROUP BY attempt_id
)
WHERE order_number NOT IN
(
    SELECT JSONExtractString(message, 'payload', 'orderNumber')
    FROM analytics.events_raw
    WHERE topic = 'commerce.orders.v1'
      AND JSONExtractString(message, 'payload', 'memberId') IN (SELECT member_id FROM analytics.excluded_members)
);

-- O3 고객 ------------------------------------------------------------------------------------

-- 회원별 첫 결제일. raw 에 남은 결제 중 가장 이른 날이다(raw 보관 이전 결제는 모른다).
-- 신규 고객: 기간 안에 결제했고 첫 결제일이 기간 안이다. 재구매 고객: 기간 안에 결제했고 첫 결제일이 기간 전이다.
CREATE OR REPLACE VIEW analytics.v_member_first_payment AS
SELECT member_id, min(day) AS first_day
FROM analytics.v_payments
GROUP BY member_id;

-- B4 배너 -------------------------------------------------------------------------------------

-- 배너 노출과 클릭 1건(Backend#479 배너 기록). 홈 배너 ID 는 Catalog GET /v1/banners, 기획전 카드는 기획전 ID 다.
-- 두 ID 가 우연히 같을 수 있어 배너는 늘 (slot, banner_id) 로 묶는다.
-- 위치: 브랜드 광고는 상단(HOME_BRAND_TOP), 하단(HOME_BRAND_BOTTOM). 기획전 카드는 한 페이지 2장이라 page = ceil(position / 2).
-- 노출 = 절반 이상이 1초 넘게 보임. 화면 방문 1번에 배너당 1번만 보낸다(Frontend#95).
CREATE OR REPLACE VIEW analytics.v_banner_events AS
SELECT
    event_id, occurred_at, day, event_type, visitor_id, member_id, banner_id, slot, position,
    if(slot = 'HOME_EXHIBITION', intDiv(position + 1, 2), 0) AS page,
    multiIf(slot = 'HOME_BRAND_TOP', '상단 (추천 상품 아래)', slot = 'HOME_BRAND_BOTTOM', '하단 (Today''s Brand 아래)',
            slot = 'HOME_EXHIBITION', concat(toString(page), '페이지'), slot = 'HOME_HERO', '메인 배너', '알 수 없음') AS place
FROM analytics.v_behavior_events
WHERE event_type IN ('BANNER_IMPRESSION', 'BANNER_CLICK') AND banner_id != '';

-- 배너 클릭 1건이 한 행이다. bought = 로그인한 클릭이고, 클릭 뒤 24시간 안에 같은 회원의 결제 성공이 있다.
-- 팀원 PoC(Infra feat/#90 local/business-demo)와 같은 정의다.
--   클릭 후 구매 전환율 = bought 클릭 ÷ 로그인 클릭. 비로그인 클릭은 분모에서 뺀다(결제는 로그인해야 한다).
--   한 주문이 그 앞 24시간 안의 여러 배너 클릭을 모두 전환으로 만든다(클릭마다 따로 본다).
--   공통 정의의 '마지막 행동 하나에만 귀속'과 다르다. M2 에서 정하면 따라 고친다.
CREATE OR REPLACE VIEW analytics.v_banner_clicks AS
SELECT
    c.event_id AS event_id, c.occurred_at AS occurred_at, c.day AS day, c.member_id AS member_id,
    c.banner_id AS banner_id, c.slot AS slot, c.position AS position, c.page AS page, c.place AS place,
    toUInt8(c.member_id != '' AND countIf(p.occurred_at >= c.occurred_at AND p.occurred_at < c.occurred_at + toIntervalHour(24)) > 0) AS bought
FROM (SELECT * FROM analytics.v_banner_events WHERE event_type = 'BANNER_CLICK') AS c
LEFT JOIN analytics.v_payments AS p ON p.member_id = c.member_id AND c.member_id != ''
GROUP BY c.event_id, c.occurred_at, c.day, c.member_id, c.banner_id, c.slot, c.position, c.page, c.place;

-- R5 문구 A/B -------------------------------------------------------------------------------

-- 상품 카드 문구 노출과 클릭 1건(Backend ADR 0482 문구 A/B 배정). 실험 키와 그룹(A 지금 문구, B 바꾼 문구)을 함께 싣는다.
-- 사람 = 방문자(visitor_id). 배정은 로그인 전에는 방문자 ID, 로그인 뒤에는 회원 ID 로 하므로 실험 중 로그인하면 그룹이 바뀔 수 있다.
-- 한 실험에서 A, B 를 모두 본 방문자는 그 실험 분석에서 기록 전체를 뺀다(ADR 의 합의할 점, 여기서는 '뺀다'로 정했다).
--   어느 문구 때문에 클릭했는지 가를 수 없고, 남기면 두 그룹에 같은 사람이 섞인다.
-- 노출 = 상품 카드의 문구가 화면에 보임(Frontend#96). 실험 키가 없거나 그룹이 A, B 가 아닌 기록은 센 수 없어 뺀다.
CREATE OR REPLACE VIEW analytics.v_copy_events AS
SELECT event_id, occurred_at, day, event_type, experiment_key, copy_group, copy_id, visitor_id, member_id, product_id, screen
FROM analytics.v_behavior_events
WHERE event_type IN ('COPY_IMPRESSION', 'COPY_CLICK') AND experiment_key != '' AND copy_group IN ('A', 'B')
  AND (experiment_key, visitor_id) NOT IN
  (
      SELECT experiment_key, visitor_id
      FROM analytics.v_behavior_events
      WHERE event_type IN ('COPY_IMPRESSION', 'COPY_CLICK') AND experiment_key != '' AND copy_group IN ('A', 'B')
      GROUP BY experiment_key, visitor_id
      HAVING uniqExact(copy_group) > 1
  );

-- 문구 클릭 1건이 한 행이다. bought = 로그인한 클릭이고, 클릭 뒤 24시간 안에 같은 회원이 그 상품을 결제 성공했다(ADR 보조 지표).
-- 상품 맞춤은 퍼널(v_funnel_people)과 같다. 클릭한 상품을 결제해야 한다.
-- 구매전환율 = bought 클릭 ÷ 로그인 클릭. 비로그인 클릭은 분모에서 뺀다(결제는 로그인해야 한다, 배너와 같다).
--   한 결제가 그 앞 24시간 안의 같은 상품 클릭 여러 개를 모두 전환으로 만든다(클릭마다 따로 본다).
CREATE OR REPLACE VIEW analytics.v_copy_clicks AS
SELECT
    c.event_id AS event_id, c.occurred_at AS occurred_at, c.day AS day, c.experiment_key AS experiment_key,
    c.copy_group AS copy_group, c.copy_id AS copy_id, c.visitor_id AS visitor_id, c.member_id AS member_id, c.product_id AS product_id,
    toUInt8(c.member_id != '' AND countIf(p.occurred_at >= c.occurred_at AND p.occurred_at < c.occurred_at + toIntervalHour(24)
                                          AND p.product_id = c.product_id) > 0) AS bought
FROM (SELECT * FROM analytics.v_copy_events WHERE event_type = 'COPY_CLICK') AS c
LEFT JOIN analytics.v_payment_items AS p ON p.member_id = c.member_id AND c.member_id != ''
GROUP BY c.event_id, c.occurred_at, c.day, c.experiment_key, c.copy_group, c.copy_id, c.visitor_id, c.member_id, c.product_id;

-- 카테고리 ----------------------------------------------------------------------------------

-- 한국 날짜와 카테고리 한 쌍이 한 행이다. 환불(refund)은 원 결제일에 붙인다(결제 코호트).
-- 카테고리는 이벤트에 없어 딕셔너리 analytics.product_categories(Catalog 내부 API, 5분마다 갱신)로 붙인다.
-- 딕셔너리를 한 번도 읽지 못했으면 이 뷰만 실패한다. 그래서 카테고리는 이 뷰에서만 쓰고 매출·판매자 뷰에는 넣지 않는다.
-- 딕셔너리를 하위 쿼리로 감싸 붙인다. 바로 붙이거나 dictGet 을 쓰면 뷰를 만들 때 딕셔너리를 읽어, Catalog 가 꺼져 있으면 적용이 실패한다.
-- 상품의 지금 분류를 쓴다. 분류를 바꾸면 지난 매출도 새 분류로 묶인다. 분류가 없거나 Catalog 에 없는 상품은 '미분류'다.
CREATE OR REPLACE VIEW analytics.v_category_sales AS
SELECT
    s.day AS day,
    if(c.category = '', '미분류', c.category) AS category,
    uniqExactIf(s.order_id, s.paid) AS orders,
    sum(s.quantity) AS quantity,
    sum(s.revenue) AS revenue,
    sum(s.refund) AS refund
FROM
(
    SELECT day, product_id, order_id, true AS paid, quantity, revenue, 0 AS refund FROM analytics.v_payment_items
    UNION ALL
    SELECT assumeNotNull(order_day), product_id, order_id, false, 0, 0, refund FROM analytics.v_refund_items WHERE order_day IS NOT NULL
) AS s
LEFT JOIN
(
    SELECT productId, category FROM analytics.product_categories
) AS c ON c.productId = s.product_id
GROUP BY day, category;

-- 판매자 ------------------------------------------------------------------------------------

-- 판매자 화면(analytics-service 의 /v1/seller/**)이 읽는다. 모두 판매자의 품목만 센다. 여러 판매자의 품목이 섞인 주문도 자기 품목 금액만 들어간다.

-- 판매자와 한국 날짜 한 쌍. 환불은 환불이 완료된 날에 뺀다(v_sales_daily 와 같다).
CREATE OR REPLACE VIEW analytics.v_seller_sales_daily AS
SELECT
    seller_id,
    day,
    uniqExactIf(order_id, paid) AS orders,
    sum(quantity) AS quantity,
    sum(revenue) AS gmv,
    sum(refunded) AS refund,
    gmv - refund AS net_sales
FROM
(
    SELECT seller_id, day, order_id, true AS paid, quantity, revenue, 0 AS refunded FROM analytics.v_payment_items
    UNION ALL
    SELECT seller_id, day, order_id, false, 0, 0, refund FROM analytics.v_refund_items
)
GROUP BY seller_id, day;

-- 판매자, 한국 날짜, SKU 한 쌍. 판매 순위는 기간의 gmv 합으로 매긴다. 이름은 그날 마지막 주문의 값이다.
CREATE OR REPLACE VIEW analytics.v_seller_sku_daily AS
SELECT
    seller_id,
    day,
    sku_id,
    any(product_id) AS product_id,
    argMax(product_name, occurred_at) AS product_name,
    argMax(option_name, occurred_at) AS option_name,
    sum(quantity) AS quantity,
    sum(revenue) AS gmv,
    sum(refunded_quantity) AS refund_quantity,
    sum(refunded) AS refund
FROM
(
    SELECT seller_id, day, sku_id, product_id, product_name, option_name, occurred_at, quantity, revenue, 0 AS refunded_quantity, 0 AS refunded
    FROM analytics.v_payment_items
    UNION ALL
    SELECT seller_id, day, sku_id, product_id, product_name, option_name, occurred_at, 0, 0, quantity, refund
    FROM analytics.v_refund_items
)
GROUP BY seller_id, day, sku_id;

-- 판매자, 쿠폰, 한국 날짜 한 쌍. 쿠폰의 판매자는 쿠폰 이벤트의 sellerId 다. sellerId 가 없는 옛 쿠폰은 나오지 않는다.
-- issued 와 issued_used 는 발급일 기준이다(issued_used = 그날 발급분 중 지금까지 사용된 수).
-- orders, discount, gmv 는 결제일 기준이고, 그 쿠폰을 적용한 자기 품목만 센다.
CREATE OR REPLACE VIEW analytics.v_seller_coupon_daily AS
SELECT
    c.seller_id AS seller_id,
    a.coupon_id AS coupon_id,
    any(c.name) AS name,
    a.day AS day,
    sum(a.issued) AS issued,
    sum(a.issued_used) AS issued_used,
    uniqExactIf(a.order_id, a.paid) AS orders,
    sum(a.discount) AS discount,
    sum(a.revenue) AS gmv
FROM
(
    SELECT coupon_id, day, '' AS item_seller_id, false AS paid, 0 AS order_id, 1 AS issued, toUInt8(used) AS issued_used, 0 AS discount, 0 AS revenue
    FROM analytics.v_coupon_issues
    UNION ALL
    SELECT coupon_id, day, seller_id, true, order_id, 0, 0, discount_amount, revenue
    FROM analytics.v_payment_items
    WHERE coupon_id != ''
) AS a
INNER JOIN analytics.v_coupons AS c ON c.coupon_id = a.coupon_id
WHERE c.seller_id != '' AND (NOT a.paid OR a.item_seller_id = c.seller_id)
GROUP BY c.seller_id, a.coupon_id, a.day;

-- 대조 ----------------------------------------------------------------------------------------

-- 다른 지표 뷰를 모두 읽으므로 파일 맨 끝에 둔다(새 ClickHouse 에 처음 적용할 때 앞에서 만든 뷰만 쓸 수 있다).
-- 원천 이벤트와 지표 반영 건수 대조. 한국 날짜(발생 기준)별로 센다.
-- 원천 이벤트 = raw 의 고유 이벤트 수. 지표 반영 = 지표 뷰가 센 건수.
-- 차이는 제외 계정이고, 쿠폰 발급은 같은 회원이 같은 쿠폰을 다시 받은 건도 차이에 들어간다(발급은 회원, 쿠폰 한 쌍을 1건으로 센다).
CREATE OR REPLACE VIEW analytics.v_metric_reconcile AS
SELECT day, metric, sum(src) AS source_events, sum(used) AS metric_events, source_events - metric_events AS gap
FROM
(
    SELECT toDate(occurred_at, 'Asia/Seoul') AS day,
           multiIf(event_type = 'OrderPaid', '결제 성공', event_type = 'OrderRefunded', '환불 완료', topic = 'analytics.behavior.v1', '행동 기록', '쿠폰 발급') AS metric,
           1 AS src, 0 AS used
    FROM
    (
        SELECT event_id, occurred_at, event_type, topic
        FROM analytics.events_raw
        WHERE (topic = 'commerce.orders.v1' AND event_type IN ('OrderPaid', 'OrderRefunded'))
           OR (topic = 'commerce.coupon-info.v1' AND event_type = 'CouponIssued')
           OR topic = 'analytics.behavior.v1'
        GROUP BY event_id, occurred_at, event_type, topic
    )
    UNION ALL SELECT day, '결제 성공', 0, 1 FROM analytics.v_payments
    UNION ALL SELECT day, '환불 완료', 0, 1 FROM analytics.v_refunds
    UNION ALL SELECT day, '쿠폰 발급', 0, 1 FROM analytics.v_coupon_issues
    UNION ALL SELECT day, '행동 기록', 0, 1 FROM analytics.v_behavior_events
)
GROUP BY day, metric;
