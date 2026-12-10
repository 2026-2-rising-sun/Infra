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


-- P1 상품 -------------------------------------------------------------------------------------

-- 상품 1개의 현재 정보. 결제 이벤트에는 상품 ID만 있어 카테고리, 판매자는 여기서 찾는다.
-- 최신은 metadataVersion 이 가장 큰 스냅샷이다. 계약상 occurredAt 으로 순서를 정하지 않는다.
-- 지워진 상품도 남긴다(deleted = 1). 과거 결제의 카테고리를 찾아야 하기 때문이다.
-- 카테고리가 없는 상품은 '미분류'다(계약상 category 는 null 일 수 있다).
CREATE OR REPLACE VIEW analytics.v_products AS
SELECT
    product_id,
    argMax(name, version) AS name,
    argMax(category, version) AS category,
    argMax(seller_id, version) AS seller_id,
    argMax(deleted, version) AS deleted,
    max(version) AS metadata_version,
    argMax(occurred_at, version) AS updated_at
FROM
(
    SELECT
        JSONExtractUInt(message, 'payload', 'productId') AS product_id,
        JSONExtractUInt(message, 'payload', 'metadataVersion') AS version,
        JSONExtractString(message, 'payload', 'name') AS name,
        if(JSONExtractString(message, 'payload', 'category') = '', '미분류', JSONExtractString(message, 'payload', 'category')) AS category,
        JSONExtractString(message, 'payload', 'sellerId') AS seller_id,
        toUInt8(JSONExtractString(message, 'payload', 'deletedAt') != '') AS deleted,
        occurred_at
    FROM analytics.events_raw
    WHERE topic = 'commerce.catalog.snapshots.v1' AND event_type = 'ProductSnapshotChanged'
)
WHERE product_id > 0
GROUP BY product_id;

-- SKU 1개의 현재 판매가. 이것은 "지금" 가격이다. 지난 결제의 금액에 쓰지 않는다.
-- 결제 시점 가격은 결제 이벤트의 orders[].amount ÷ quantity 다(P2 결제 × 상품 연결 뷰).
CREATE OR REPLACE VIEW analytics.v_skus AS
SELECT
    sku_id,
    argMax(product_id, version) AS product_id,
    argMax(price, version) AS current_price,
    argMax(sale_status, version) AS sale_status,
    argMax(deleted, version) AS deleted,
    max(version) AS metadata_version
FROM
(
    SELECT
        JSONExtractUInt(message, 'payload', 'skuId') AS sku_id,
        JSONExtractUInt(message, 'payload', 'metadataVersion') AS version,
        JSONExtractUInt(message, 'payload', 'productId') AS product_id,
        JSONExtractUInt(message, 'payload', 'price') AS price,
        JSONExtractString(message, 'payload', 'saleStatus') AS sale_status,
        toUInt8(JSONExtractString(message, 'payload', 'deletedAt') != '') AS deleted
    FROM analytics.events_raw
    WHERE topic = 'commerce.catalog.snapshots.v1' AND event_type = 'SkuSnapshotChanged'
)
WHERE sku_id > 0
GROUP BY sku_id;

-- P2 결제 × 상품 -------------------------------------------------------------------------------

-- 결제 성공 1건의 주문 줄 하나가 한 행이다. 카테고리, 상품, 가격대별 매출을 여기서 센다.
-- 매출(revenue)은 결제 금액(paidAmount)을 줄 금액(orders[].amount) 비율로 나눈 값이다. 나머지 원 단위는 첫 줄에 붙인다.
-- 그래서 어떤 기준으로 묶어도 revenue 합계는 v_payments 의 paid_amount 합계(GMV)와 같다.
-- 결제 시점 단가(unit_price) = 줄 금액 ÷ 수량. 현재 판매가(v_skus.current_price)를 쓰지 않는다.
-- 상품 ID 가 없는 이전 결제는 '알 수 없음', 상품 정보를 아직 받지 못한 상품은 '미분류'로 묶는다(빠뜨리지 않는다).
-- 수량이 없는 이전 형식은 1로 본다(Backend 계약).
CREATE OR REPLACE VIEW analytics.v_payment_items AS
SELECT
    l.event_id AS event_id,
    l.occurred_at AS occurred_at,
    l.day AS day,
    l.group_number AS group_number,
    l.member_id AS member_id,
    l.coupon_group AS coupon_group,
    l.line_no AS line_no,
    l.product_id AS product_id,
    l.quantity AS quantity,
    l.line_amount AS line_amount,
    l.revenue AS revenue,
    intDiv(l.line_amount, l.quantity) AS unit_price,
    multiIf(l.product_id = 0, '알 수 없음', p.category = '', '미분류', p.category) AS category,
    if(p.name = '', l.product_name, p.name) AS product_name,
    if(p.seller_id = '', '알 수 없음', p.seller_id) AS seller_id,
    multiIf(unit_price < 10000, 1, unit_price < 30000, 2, unit_price < 50000, 3, unit_price < 100000, 4, 5) AS price_band_order,
    ['1만 원 미만', '1만~3만 원', '3만~5만 원', '5만~10만 원', '10만 원 이상'][price_band_order] AS price_band
FROM
(
    SELECT
        event_id, occurred_at, day, group_number, member_id, coupon_group,
        line_no,
        JSONExtractUInt(line, 'productId') AS product_id,
        JSONExtractString(line, 'productName') AS product_name,
        greatest(JSONExtractUInt(line, 'quantity'), 1) AS quantity,
        JSONExtractInt(line, 'amount') AS line_amount,
        share + if(line_no = 1, paid_amount - arraySum(shares), 0) AS revenue
    FROM
    (
        SELECT
            *,
            arrayMap(o -> JSONExtractInt(o, 'amount'), orders) AS amounts,
            arraySum(amounts) AS total,
            arrayMap(a -> if(total = 0, 0, intDiv(paid_amount * a, total)), amounts) AS shares
        FROM
        (
            SELECT
                event_id,
                occurred_at,
                toDate(occurred_at, 'Asia/Seoul') AS day,
                aggregate_id AS group_number,
                JSONExtractString(message, 'payload', 'memberId') AS member_id,
                JSONExtractInt(message, 'payload', 'paidAmount') AS paid_amount,
                if(JSONExtractString(message, 'payload', 'couponId') = '', '쿠폰 없음', '쿠폰 사용') AS coupon_group,
                JSONExtractArrayRaw(message, 'payload', 'orders') AS orders
            FROM
            (
                SELECT event_id, occurred_at, any(aggregate_id) AS aggregate_id, any(message) AS message
                FROM analytics.events_raw
                WHERE topic = 'commerce.payment-group.v1' AND event_type = 'PaymentSucceeded'
                GROUP BY event_id, occurred_at
            )
            WHERE member_id NOT IN (SELECT member_id FROM analytics.excluded_members)
        )
    )
    ARRAY JOIN orders AS line, shares AS share, arrayEnumerate(orders) AS line_no
) AS l
LEFT JOIN analytics.v_products AS p ON p.product_id = l.product_id;

-- F1 퍼널 -------------------------------------------------------------------------------------

-- 행동 기록 1건(Backend#478 행동 로그 명세). 같은 이벤트는 event_id 로 한 번만 센다.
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
    WHERE topic = 'catalog.behavior.v1'
    GROUP BY event_id, occurred_at
)
WHERE visitor_id NOT IN
(
    SELECT JSONExtractString(message, 'payload', 'visitorId')
    FROM analytics.events_raw
    WHERE topic = 'catalog.behavior.v1'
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
--   상품 ID 가 있는 결제는 클릭한 상품과 같아야 한다. 상품 ID 가 없는 이전 결제는 회원만 맞으면 잇는다.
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
          AND (p.product_id = c.product_id OR p.product_id = 0)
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

-- O2 결제와 환불 -----------------------------------------------------------------------------

-- 결제 묶음 1개가 한 행이다. day 는 묶음이 만들어진 날(PaymentGroupCreated)이다.
-- 결과는 묶음의 마지막 결과 이벤트로 정한다. 승인 거절(DECLINED)은 같은 묶음에서 다시 결제하므로 이벤트가 없다(Backend#418).
--   성공: PaymentSucceeded. 결제 실패: PaymentFailed(failureCode REJECTED 거절, TIMEOUT 시간 초과).
--   구매자 취소: OrderCancelled. 만료: OrderExpired(결제하지 않고 기한이 지남).
--   결과 불명: 결과 이벤트 없이 만료 시각(expiresAt)에서 10분(승인 처리 기한 600초)이 지났다.
--   진행 중: 아직 만료 시각 + 10분 전이다. 결제 성공률의 분모에서 뺀다.
CREATE OR REPLACE VIEW analytics.v_payment_attempts AS
SELECT
    group_number,
    toDate(created_at, 'Asia/Seoul') AS day,
    created_at,
    member_id,
    amount,
    multiIf(
        has(types, 'PaymentSucceeded'), '성공',
        has(types, 'PaymentFailed') AND failure_code = 'TIMEOUT', '결제 실패(시간 초과)',
        has(types, 'PaymentFailed'), '결제 실패(거절)',
        has(types, 'OrderCancelled'), '구매자 취소',
        has(types, 'OrderExpired'), '만료',
        expires_at + toIntervalMinute(10) < now64(3, 'UTC'), '결과 불명',
        '진행 중') AS outcome
FROM
(
    SELECT
        aggregate_id AS group_number,
        minIf(occurred_at, event_type = 'PaymentGroupCreated') AS created_at,
        anyIf(JSONExtractString(message, 'payload', 'memberId'), event_type = 'PaymentGroupCreated') AS member_id,
        anyIf(arraySum(arrayMap(o -> JSONExtractInt(o, 'amount'), JSONExtractArrayRaw(message, 'payload', 'orders'))),
              event_type = 'PaymentGroupCreated') AS amount,
        parseDateTime64BestEffortOrZero(anyIf(JSONExtractString(message, 'payload', 'expiresAt'), event_type = 'PaymentGroupCreated'), 3, 'UTC') AS expires_at,
        groupUniqArray(event_type) AS types,
        anyIf(JSONExtractString(message, 'payload', 'failureCode'), event_type = 'PaymentFailed') AS failure_code,
        countIf(event_type = 'PaymentGroupCreated') AS created
    FROM
    (
        SELECT event_id, occurred_at, event_type, any(aggregate_id) AS aggregate_id, any(message) AS message
        FROM analytics.events_raw
        WHERE topic = 'commerce.payment-group.v1'
          AND event_type IN ('PaymentGroupCreated', 'PaymentSucceeded', 'PaymentFailed', 'OrderCancelled', 'OrderExpired')
        GROUP BY event_id, occurred_at, event_type
    )
    GROUP BY aggregate_id
    HAVING created > 0
)
WHERE member_id NOT IN (SELECT member_id FROM analytics.excluded_members);

-- 환불 1건을 결제의 주문 줄로 나눈 값. 한 행 = (환불, 주문 줄).
-- RefundCompleted 는 어느 줄을 환불했는지 싣지 않는다(orders 는 묶음 전체). 그래서 환불액을 줄 매출(revenue) 비율로 나눈다.
-- 나머지 원 단위는 첫 줄에 붙여, 묶어도 합계가 환불액과 같다.
-- order_day 는 원 결제의 날이다. 카테고리, 상품별 환불률은 결제 코호트(결제한 날 기준)로 센다.
CREATE OR REPLACE VIEW analytics.v_refund_items AS
SELECT
    event_id, day, order_day, group_number, line_no, product_id, product_name, category,
    share + if(line_no = 1, refunded_amount - sum(share) OVER (PARTITION BY event_id), 0) AS refund
FROM
(
    SELECT
        r.event_id AS event_id,
        r.day AS day,
        i.day AS order_day,
        r.group_number AS group_number,
        r.refunded_amount AS refunded_amount,
        i.line_no AS line_no,
        i.product_id AS product_id,
        i.product_name AS product_name,
        i.category AS category,
        sum(i.revenue) OVER (PARTITION BY r.event_id) AS paid,
        if(paid = 0, 0, intDiv(r.refunded_amount * i.revenue, paid)) AS share
    FROM analytics.v_refunds AS r
    INNER JOIN analytics.v_payment_items AS i ON i.group_number = r.group_number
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
-- 상품 맞춤은 퍼널(v_funnel_people)과 같다. 상품 ID 가 있는 결제는 클릭한 상품과 같아야 하고, 상품 ID 가 없는 이전 결제는 회원만 맞으면 잇는다.
-- 구매전환율 = bought 클릭 ÷ 로그인 클릭. 비로그인 클릭은 분모에서 뺀다(결제는 로그인해야 한다, 배너와 같다).
--   한 결제가 그 앞 24시간 안의 같은 상품 클릭 여러 개를 모두 전환으로 만든다(클릭마다 따로 본다).
CREATE OR REPLACE VIEW analytics.v_copy_clicks AS
SELECT
    c.event_id AS event_id, c.occurred_at AS occurred_at, c.day AS day, c.experiment_key AS experiment_key,
    c.copy_group AS copy_group, c.copy_id AS copy_id, c.visitor_id AS visitor_id, c.member_id AS member_id, c.product_id AS product_id,
    toUInt8(c.member_id != '' AND countIf(p.occurred_at >= c.occurred_at AND p.occurred_at < c.occurred_at + toIntervalHour(24)
                                          AND (p.product_id = c.product_id OR p.product_id = 0)) > 0) AS bought
FROM (SELECT * FROM analytics.v_copy_events WHERE event_type = 'COPY_CLICK') AS c
LEFT JOIN analytics.v_payment_items AS p ON p.member_id = c.member_id AND c.member_id != ''
GROUP BY c.event_id, c.occurred_at, c.day, c.experiment_key, c.copy_group, c.copy_id, c.visitor_id, c.member_id, c.product_id;

-- O4 쿠폰 비교군 -------------------------------------------------------------------------------

-- 쿠폰 비교군(Backend ADR 0484) 비교용 회원 활동. 한 행 = 회원의 활동 1건이다.
--   visit: 로그인 상태의 행동 기록, payment: 결제 성공(paid_amount, coupon_id, discount_amount), claim: 쿠폰 발급(회원, 쿠폰 한 쌍의 첫 발급).
--   discount_amount 는 v_payments 와 같다(할인액이 없는 이전 결제는 NULL). 결제가 아닌 행은 coupon_id '', discount_amount NULL 이다.
-- 비교군 키와 비율을 인자로 받는 뷰다. 읽을 때 v_coupon_holdout_activity(key = 'coupon-holdout-v1', percent = 10) 처럼 넘긴다.
--   ClickHouse 는 Backend 설정(commercecore.coupons.holdout.key, percent)을 모른다. 화면(Grafana 변수)에서 같은 값을 넣는다.
--   값을 저장하지 않으므로 결과는 raw 와 인자만으로 정해진다.
-- 칸 번호 = SHA-256(키 + ':' + 회원 ID) 앞 8바이트를 부호 없는 big-endian 정수로 읽어 10000 으로 나눈 나머지.
--   reinterpretAsUInt64 는 little-endian 으로 읽어 8바이트를 뒤집는다. 회원 ID 는 JWT sub 문자열 그대로 쓴다(대소문자, 하이픈을 바꾸지 않는다).
--   칸 번호 < 비율 × 100 이면 비교군(holdout = 1)이다. 비율 0 이면 비교군이 없다(Backend 기본값, 꺼짐).
--   ADR 예시: 키 coupon-holdout-v1 에서 00000000-0000-4000-8000-000000000000 → 491, 11111111-1111-4111-8111-111111111111 → 7976.
-- 제외 회원은 읽는 뷰(v_behavior_events, v_payments, v_coupon_issues)에서 이미 빠진다.
CREATE OR REPLACE VIEW analytics.v_coupon_holdout_activity AS
SELECT
    member_id,
    occurred_at,
    day,
    kind,
    paid_amount,
    coupon_id,
    discount_amount,
    reinterpretAsUInt64(reverse(substring(SHA256(concat({key:String}, ':', member_id)), 1, 8))) % 10000 AS bucket,
    toUInt8(bucket < least({percent:UInt8}, 100) * 100) AS holdout
FROM
(
    SELECT member_id, occurred_at, day, 'visit' AS kind, toInt64(0) AS paid_amount, '' AS coupon_id, CAST(NULL, 'Nullable(Int64)') AS discount_amount
    FROM analytics.v_behavior_events
    UNION ALL
    SELECT member_id, occurred_at, day, 'payment', paid_amount, coupon_id, discount_amount FROM analytics.v_payments
    UNION ALL
    SELECT member_id, issued_at, day, 'claim', 0, '', NULL FROM analytics.v_coupon_issues
)
WHERE member_id != '';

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
           multiIf(event_type = 'PaymentSucceeded', '결제 성공', event_type = 'RefundCompleted', '환불 완료', topic = 'catalog.behavior.v1', '행동 기록', '쿠폰 발급') AS metric,
           1 AS src, 0 AS used
    FROM
    (
        SELECT event_id, occurred_at, event_type, topic
        FROM analytics.events_raw
        WHERE (topic = 'commerce.payment-group.v1' AND event_type IN ('PaymentSucceeded', 'RefundCompleted'))
           OR (topic = 'commerce.coupon-info.v1' AND event_type = 'CouponIssued')
           OR topic = 'catalog.behavior.v1'
        GROUP BY event_id, occurred_at, event_type, topic
    )
    UNION ALL SELECT day, '결제 성공', 0, 1 FROM analytics.v_payments
    UNION ALL SELECT day, '환불 완료', 0, 1 FROM analytics.v_refunds
    UNION ALL SELECT day, '쿠폰 발급', 0, 1 FROM analytics.v_coupon_issues
    UNION ALL SELECT day, '행동 기록', 0, 1 FROM analytics.v_behavior_events
)
GROUP BY day, metric;
