-- 분석 저장소의 공통 테이블. 모든 문이 IF NOT EXISTS 라 다시 실행해도 같다.
-- 토픽별 적재 객체(Kafka 엔진 테이블과 MV 하나)는 ingest.sql.tmpl 을 apply.py 가 토픽마다 채워 만든다.
--
-- 흐름: kafka_<토픽> → mv_<토픽> → events_ingest(Null) → mv_ingest_raw → events_raw
--                                                    └→ mv_ingest_dlq → events_dlq
-- raw/DLQ 분류를 여기 공용 MV 두 개에 모아 둔다. 토픽 쪽 MV 가 하나뿐이라 토픽을 붙이거나 다시 만들 때
-- "raw 로 가는 길만 붙은" 순간이 없다. 그런 순간에 읽은 묶음은 DLQ 몫이 어디에도 안 남은 채 오프셋이 커밋된다.

-- raw: Kafka 메시지를 원본 그대로 쌓는다. 추가만 하고 고치거나 지우지 않는다(TTL 없음).
-- Kafka 엔진은 최소 한 번 전달이라 같은 메시지가 두 번 들어올 수 있다. 중복 제거는 raw 가 아니라 뷰에서 event_id 로 한다.
-- 봉투 필드(event_id 등)는 조회·정렬용으로 꺼내 둔 사본이고, 원본은 message 다.
CREATE TABLE IF NOT EXISTS analytics.events_raw
(
    received_at     DateTime64(3, 'UTC'),
    topic           LowCardinality(String),
    partition       UInt32,
    offset          UInt64,
    kafka_key       String,
    kafka_timestamp Nullable(DateTime64(3, 'UTC')),
    event_id        String,
    event_type      LowCardinality(String),
    schema_version  UInt32,
    source          LowCardinality(String),
    aggregate_id    String,
    occurred_at     DateTime64(3, 'UTC'),
    message         String CODEC(ZSTD(3))
)
ENGINE = MergeTree
-- 받은 달로 나눈다. 늦게 도착한 이벤트가 오래된 파티션을 새로 만들지 않게 한다.
PARTITION BY toYYYYMM(received_at)
-- 지표 뷰는 토픽·이벤트 종류를 고르고 발생 시각 범위로 읽는다.
ORDER BY (topic, event_type, occurred_at, event_id);

-- DLQ: raw 에 넣지 못한 메시지와 사유. 고친 뒤 다시 넣을 수 있게 원본을 남긴다.
-- 보관 기간은 Backend DLT 토픽(local/init/kafka/topics.tsv, retention.ms 30일)과 맞춘다.
CREATE TABLE IF NOT EXISTS analytics.events_dlq
(
    received_at DateTime64(3, 'UTC'),
    topic       LowCardinality(String),
    partition   UInt32,
    offset      UInt64,
    kafka_key   String,
    raw_message String CODEC(ZSTD(3)),
    error       String
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(received_at)
ORDER BY (topic, received_at)
TTL toDateTime(received_at) + INTERVAL 30 DAY;

-- 분류 전 경유지. Null 엔진이라 저장하지 않고, 들어온 묶음을 아래 두 MV 에 넘기기만 한다.
-- parse_error 는 Kafka 엔진이 메시지를 읽지 못했을 때의 사유다(보통 비어 있다).
-- 이름을 error 로 두지 않는다. DLQ MV 가 SELECT 에서 error 라는 별칭을 만드는데, ClickHouse 는 WHERE 에서도
-- 별칭을 먼저 찾으므로 같은 이름이면 WHERE 가 원래 컬럼 대신 별칭을 읽어 모든 메시지가 DLQ 로 간다.
CREATE TABLE IF NOT EXISTS analytics.events_ingest
(
    received_at     DateTime64(3, 'UTC'),
    topic           LowCardinality(String),
    partition       UInt32,
    offset          UInt64,
    kafka_key       String,
    kafka_timestamp Nullable(DateTime64(3, 'UTC')),
    message         String,
    parse_error     String
)
ENGINE = Null;

-- 봉투가 온전한 메시지 → raw. 조건은 아래 DLQ MV 의 조건과 정확히 반대다(test_apply.py 가 확인).
-- SELECT 의 시각 변환도 OrNull 을 쓴다. 걸러질 행에서 예외가 나면 묶음 전체가 실패해 적재가 멈추기 때문이다.
CREATE MATERIALIZED VIEW IF NOT EXISTS analytics.mv_ingest_raw TO analytics.events_raw AS
SELECT
    received_at,
    topic,
    partition,
    offset,
    kafka_key,
    kafka_timestamp,
    JSONExtractString(message, 'eventId') AS event_id,
    JSONExtractString(message, 'eventType') AS event_type,
    JSONExtractUInt(message, 'schemaVersion') AS schema_version,
    JSONExtractString(message, 'source') AS source,
    JSONExtractString(message, 'aggregateId') AS aggregate_id,
    assumeNotNull(parseDateTime64BestEffortOrNull(JSONExtractString(message, 'occurredAt'), 3, 'UTC')) AS occurred_at,
    message
FROM analytics.events_ingest
WHERE parse_error = ''
  AND isValidJSON(message)
  AND JSONExtractString(message, 'eventId') != ''
  AND JSONExtractString(message, 'eventType') != ''
  AND JSONExtractUInt(message, 'schemaVersion') > 0
  AND parseDateTime64BestEffortOrNull(JSONExtractString(message, 'occurredAt'), 3, 'UTC') IS NOT NULL;

-- 나머지 → DLQ. 사유는 위 조건을 앞에서부터 확인해 처음 걸린 것이다.
CREATE MATERIALIZED VIEW IF NOT EXISTS analytics.mv_ingest_dlq TO analytics.events_dlq AS
SELECT
    received_at,
    topic,
    partition,
    offset,
    kafka_key,
    message AS raw_message,
    multiIf(
        parse_error != '', parse_error,
        NOT isValidJSON(message), 'JSON 아님',
        JSONExtractString(message, 'eventId') = '', 'eventId 없음',
        JSONExtractString(message, 'eventType') = '', 'eventType 없음',
        JSONExtractUInt(message, 'schemaVersion') = 0, 'schemaVersion 없음',
        'occurredAt 없음 또는 형식 오류'
    ) AS error
FROM analytics.events_ingest
WHERE NOT (
    parse_error = ''
    AND isValidJSON(message)
    AND JSONExtractString(message, 'eventId') != ''
    AND JSONExtractString(message, 'eventType') != ''
    AND JSONExtractUInt(message, 'schemaVersion') > 0
    AND parseDateTime64BestEffortOrNull(JSONExtractString(message, 'occurredAt'), 3, 'UTC') IS NOT NULL
);
