# ClickHouse 적재 (Kafka → raw)

비즈니스 지표용 분석 저장소의 테이블, Kafka 적재 설정, 지표 뷰다. ClickHouse는 로컬 Compose의 `analytics` 프로필([`local/README.md`](../../local/README.md#비즈니스-지표-analytics-프로필))이나 kind의 [`k8s/overlays/dev/datatier/clickhouse.yaml`](../../k8s/overlays/dev/datatier/clickhouse.yaml)이 띄운다.

## 구성

| 객체 | 개수 | 하는 일 |
|---|---|---|
| `analytics.events_raw` | 1 | 원본 메시지를 그대로 추가만 한다. 지우지 않는다 |
| `analytics.events_dlq` | 1 | raw에 넣지 못한 메시지와 사유. 30일 보관 |
| `analytics.events_ingest` + `mv_ingest_raw`·`mv_ingest_dlq` | 1 | 모든 토픽이 모이는 경유지(Null). 여기서 raw와 DLQ로 나눈다 |
| `analytics.kafka_<토픽>` | 토픽마다 | Kafka 소비자. 메시지를 바이트 그대로 읽고 저장하지 않는다. 소비자 그룹은 `clickhouse-analytics.<토픽>` |
| `analytics.mv_<토픽>` | 토픽마다 | 읽은 묶음을 경유지로 보낸다 |
| `analytics.product_categories` | 1 | 상품 분류 딕셔너리. Catalog 내부 API를 5분마다 읽는다 |

분류 MV를 토픽마다 두지 않고 경유지 한 곳에 모은 이유: 토픽 쪽 MV가 하나뿐이라 붙이거나 다시 만들 때 "raw로 가는 길만 붙은" 순간이 없다. 그 순간에 읽은 묶음은 DLQ 몫이 사라진 채 오프셋이 커밋된다.

토픽마다 소비자를 따로 두는 이유는 두 가지다.
- 토픽을 추가해도 다른 토픽의 적재가 멈추지 않는다.
- 한 토픽에 문제가 생겨도 다른 토픽에 번지지 않는다.

**DLQ로 가는 경우**
- 메시지가 JSON 객체 하나가 아님(빈 메시지, 깨진 JSON 포함)
- 봉투의 `eventId`·`eventType`이 비었거나 문자열이 아님
- `schemaVersion`이 없거나 0
- `occurredAt`이 없거나 시각으로 읽을 수 없음

## 사용

```sh
python3 analytics/clickhouse/apply.py                    # 실행할 SQL 출력만
python3 analytics/clickhouse/apply.py --local --apply    # 로컬 Compose 의 shoppinglive-clickhouse 에 적용
python3 analytics/clickhouse/apply.py --apply            # kind dev 의 clickhouse-0 에 적용
```

- 테이블은 `IF NOT EXISTS`, 딕셔너리와 지표 뷰는 `CREATE OR REPLACE`라 다시 실행해도 같다.
- 브로커와 Catalog 주소의 기본값은 대상에 따라 다르다. 다른 주소는 `--broker`, `--catalog-url`로 준다.

| 대상 | 브로커 | Catalog | 읽기 계정 |
|---|---|---|---|
| `--local` | `kafka:9092` | `http://host.docker.internal:8082` (호스트에서 실행한 Catalog) | `grafana_reader`, `analytics_api_reader`를 함께 만든다([`readers.sql`](readers.sql)) |
| kind | `kafka-kafka-bootstrap:9092` | `http://catalog-service:8080` (kind에는 아직 Catalog가 없다) | `grafana_reader`는 `observability/local/deploy.py`가 만든다 |

**상품 분류 토큰**

딕셔너리는 Catalog `GET /v1/internal/product-categories`를 `X-Service-Token`으로 읽는다. 토큰은 Backend의 `ANALYTICS_CATALOG_SERVICE_TOKEN`과 같은 값을 환경 변수로 준다. 명령행 인자로는 받지 않는다.

```sh
ANALYTICS_CATALOG_SERVICE_TOKEN="$(jq -r .env.ANALYTICS_CATALOG_SERVICE_TOKEN <Backend>/build/local/msa-auth/env.json)" \
  python3 analytics/clickhouse/apply.py --local --apply
```

- 토큰 없이 적용해도 나머지는 모두 만들어진다. 분류를 쓰는 `v_category_sales`만 읽을 때 실패한다.
- 딕셔너리 DDL을 조회하면 주소와 토큰은 `[HIDDEN]`으로 가려진다.
- 한 번 읽은 뒤에는 Catalog가 꺼져도 마지막 값을 계속 쓴다. ClickHouse를 다시 띄우면 다시 읽어야 한다.

**토픽 추가와 삭제**
1. [`topics.txt`](topics.txt)에 한 줄을 추가하고 다시 적용한다. 새 소비자 그룹은 토픽의 처음부터 읽는다.
2. 줄을 빼도 이미 만든 `kafka_<토픽>`, `mv_<토픽>`은 남는다. [`cleanup.sql`](cleanup.sql)에 `mv_`, `kafka_` 순서로 `DROP`을 추가한다. 폐기한 지표 뷰도 여기서 지운다.
3. `events_raw`는 지우지 않는다. 지운 토픽에서 받은 원본은 그대로 남고, 지표 뷰는 읽지 않는다.

| 토픽 | 생산 | 쓰는 곳 |
|---|---|---|
| `commerce.orders.v1` | CommerceCore | 매출, 품목, 환불, 판매자 지표, 쿠폰 사용 |
| `commerce.coupon-info.v1` | CommerceCore | 쿠폰 이름, 판매자, 발급 |
| `analytics.behavior.v1` | analytics-service | 퍼널, 배너, 문구 A/B |
| `payment.execution.results.v1` | Payment | PG 승인 결과 |
| `payment.refund.results.v1` | Payment | raw에만 쌓는다 |

## 확인

```sql
SELECT topic, count() FROM analytics.events_raw GROUP BY topic;           -- 도착 건수
SELECT topic, error, count() FROM analytics.events_dlq GROUP BY topic, error;
SELECT table, num_messages_read, last_commit_time, exceptions.text
FROM system.kafka_consumers;                                              -- 소비자 상태·오류
```

## 지표 뷰

[`views.sql`](views.sql)은 raw를 읽어 공통 규칙대로 계산하는 뷰다. `apply.py`가 토픽 객체와 딕셔너리 다음에 만든다. Grafana 패널과 판매자 조회 API는 raw를 직접 읽지 않고 이 뷰만 읽는다.

| 뷰 | 한 행 |
|---|---|
| `v_order_events` | 주문 이벤트 1건. 아래 주문 뷰가 모두 이 뷰를 읽는다 |
| `v_payments` | 결제 완료 1건(주문 1개) |
| `v_refunds` | 환불 완료 1건. 부분 환불이면 주문 하나에 여러 행. `day`는 환불 완료일 |
| `v_sales_daily` | 한국 날짜 하루. GMV, 주문 수, 환불액, 순매출, 객단가 |
| `v_payment_items` | 결제 완료 1건의 주문 품목 1개. 상품, 판매자, 가격대, 쿠폰 |
| `v_refund_items` | 환불 1건에서 환불한 품목 1개와 원 결제일(`order_day`) |
| `v_coupons` | 쿠폰 1개의 최신 이름과 판매자 |
| `v_coupon_issues` | 쿠폰 발급 1건(회원, 쿠폰 쌍)과 사용 여부 |
| `v_payment_attempts` | PG 승인 시도 1건과 결과(승인, 거절, 결과 불명) |
| `v_category_sales` | 한국 날짜와 카테고리 1쌍. 매출, 주문 수, 원 결제일 기준 환불액 |
| `v_seller_sales_daily` | 판매자와 한국 날짜 1쌍. 자기 품목의 주문 수, 수량, 매출, 환불액, 순매출 |
| `v_seller_sku_daily` | 판매자, 한국 날짜, SKU 1쌍. 판매 순위용 |
| `v_seller_coupon_daily` | 판매자, 쿠폰, 한국 날짜 1쌍. 발급, 사용, 할인액, 쿠폰 적용 매출 |
| `v_behavior_events` | 행동 기록 1건 |
| `v_visitor_members` | 방문자 1명과 마지막으로 로그인한 회원 |
| `v_funnel_people` | 한국 날짜와 사람 1쌍. 단계별 도달(0, 1)과 집계 중 |
| `v_funnel_daily` | 한국 날짜 하루. 단계별 사람 수와 전환율 |
| `v_member_first_payment` | 회원 1명의 첫 결제일 |
| `v_banner_events`, `v_banner_clicks` | 배너 노출·클릭 1건, 클릭 뒤 구매 여부 |
| `v_copy_events`, `v_copy_clicks` | 문구 A/B 노출·클릭 1건, 클릭 뒤 구매 여부 |
| `v_ingest_status` | 토픽 1개. Kafka 위치로 센 원천 메시지, 저장, 누락, DLQ, 마지막 도착 |
| `v_metric_reconcile` | 한국 날짜와 지표 1쌍. raw 고유 이벤트 수와 지표 뷰가 센 수, 차이 |

**공통 규칙**
- 날짜(`day`)는 발생 시각을 한국 시간 날짜로 바꾼 값이다. 시각은 UTC로 둔다.
- 같은 이벤트는 `event_id`로 한 번만 센다. `GROUP BY event_id, occurred_at`으로 묶어 패널의 기간 조건이 raw 정렬 키를 타게 한다(`LIMIT 1 BY`는 조건을 막아 전체 이력을 읽는다).
- `excluded_members`에 넣은 회원은 뷰에서 빠진다. raw는 그대로 남는다.
- 일반 VIEW라 저장하지 않고 읽을 때 계산한다. 늦게 온 기록도 다음 조회에 바로 들어가고, raw로 직접 계산한 값과 항상 같다.
- 매출·순위·쿠폰은 Core 주문 이벤트, PG 성공률·실패 사유·결과 불명은 Payment 이벤트가 기준이다. 주문번호(`orderNumber`)와 Payment의 `orderRef`는 같은 값이다.
- 새 이벤트로 바꾸기 전의 주문은 지표에 나오지 않는다. 과거 데이터는 옮기지 않았다.

**매출**
- GMV = 결제 완료 금액(`amounts.paid`, 할인 뒤) 합. 주문 하나가 1건이다.
- 순매출 = GMV − 같은 기간에 **완료된** 환불. 환불액은 주문 금액이 아니라 `OrderRefunded`의 이번 환불분(`refund.amount`)이다. 지난달 판매가 이번 달에 환불되면 이번 달에서 빠진다.
- 객단가 = GMV ÷ 주문 수. 주문이 0건이면 NULL(화면에서 `-`).
- 환불률은 `v_refund_items.order_day`(결제일)로 묶는다(결제 코호트).
- 화면의 '데이터 없음'은 그 기간에 결제와 환불이 하나도 없을 때다. 환불만 있는 기간의 GMV와 주문 수는 0이다.

**품목**
- 품목 매출 = 수량 × 단가 − 품목 할인액. 주문의 품목 합계가 결제 금액이라 상품, 판매자, 가격대 어느 기준으로 묶어도 합계가 GMV와 같다.
- 이름과 단가는 주문할 때의 값이다. 이름을 저장하기 전의 주문은 `상품 <번호>`로 보인다.
- 주문 수는 품목 수가 아니라 `uniqExact(order_id)`로 센다.
- 가격대는 결제 시점 단가(할인 전)로 나눈다. 화면 정렬은 `price_band_order`로 한다.

| 순서 | 구간 | 단가 |
|---|---|---|
| 1 | 1만 원 미만 | 0 ~ 9,999 |
| 2 | 1만~3만 원 | 10,000 ~ 29,999 |
| 3 | 3만~5만 원 | 30,000 ~ 49,999 |
| 4 | 5만~10만 원 | 50,000 ~ 99,999 |
| 5 | 10만 원 이상 | 100,000 ~ |

**카테고리**
- 이벤트에 카테고리가 없어 딕셔너리로 붙인다. 상품의 지금 분류를 쓰므로 분류를 바꾸면 지난 매출도 새 분류로 묶인다.
- 분류가 없거나 Catalog에 없는 상품은 '미분류'다.
- 딕셔너리를 한 번도 읽지 못하면 `v_category_sales`만 실패한다. 매출·판매자 뷰는 카테고리를 쓰지 않는다.

**쿠폰**
- 발급 1건 = (회원, 쿠폰) 한 쌍. 같은 쌍이 두 번 발급돼도 처음 발급 하나로 센다.
- 사용 = 같은 회원이 그 쿠폰을 적용한 품목을 처음 결제한 시각이 발급 시각 이후. 환불로 돌려받은 쿠폰도 사용으로 남는다.
- 사용률 = 기간 안에 발급된 건 중 사용된 비율(발급 코호트). 발급 뒤 지금까지의 사용을 세므로 최근 발급분은 시간이 지나며 오를 수 있다.
- 쿠폰은 품목에 붙는다. 주문에 쿠폰을 적용한 품목이 하나라도 있으면 `v_payments.coupon_group = '쿠폰 사용'`이다.

**PG 승인**
- 승인 시도는 `pgOrderId`로 구분한다. 거절 뒤 다시 결제하면 새 시도다. 승인율 = 승인 ÷ 승인 시도.
- 결과 불명 뒤 조회로 확정되면 같은 `pgOrderId`로 승인이나 거절이 온다. 확정 결과로 한 번만 세고 `was_unknown = 1`로 남긴다.
- 결과 불명 뒤 취소로 끝난 결제는 새 이벤트가 없어 결과 불명으로 남는다(알려진 한계).
- PG에 요청이 나가지 않은 결제는 이벤트가 없어 분모에 들어가지 않는다.
- `pgOrderId`가 없는 옛 `PaymentApproved`는 이벤트 하나를 시도 하나로 본다.

**판매자**
- 세 뷰 모두 판매자의 품목만 센다. 다른 판매자의 품목이 섞인 주문도 자기 품목 금액만 들어간다.
- 쿠폰의 판매자는 쿠폰 이벤트의 `sellerId`다. `sellerId`가 없는 옛 쿠폰은 판매자 쿠폰 성과에 나오지 않는다.
- Backend analytics-service가 읽기 전용 계정 `analytics_api_reader`로 조회한다.

**퍼널**
- 단계: 방문(`PAGE_VIEW`) → 상품 상세(`PRODUCT_DETAIL_VIEW`) → 구매 클릭(`PURCHASE_CLICK`) → 주문 완료(결제 완료).
- 사람: 로그인한 적이 있는 방문자는 회원(`m:회원 ID`), 아니면 방문자(`v:방문자 ID`). 같은 사람이 여러 번 하거나 브라우저를 바꿔도 하루 1명이다.
- 주문 완료: 구매 클릭 뒤 24시간 안에 같은 회원이 클릭한 상품을 결제.
- 닫힌 퍼널: 그날 앞 단계에 닿은 사람만 다음 단계로 센다. 그래서 전환율이 100%를 넘지 않는다.
- 제외 회원으로 로그인한 방문자는 로그인 전 기록까지 뺀다.
- `counting = 1`은 오늘과 어제(KST)다. 늦은 기록과 귀속 때문에 숫자가 바뀔 수 있어 화면에 '집계 중'으로 표시한다.
- 기간 전체 사람 수는 `v_funnel_people`에서 `uniqExactIf(person, 단계)`로 센다(날짜별 합이 아님).

**고객**
- 신규: 기간 안에 결제했고 첫 결제가 기간 안. 재구매: 기간 안에 결제했고 그 전에도 결제함. 재구매율 = 재구매 ÷ 구매 고객.
- 첫 결제는 raw에 남은 결제 중 가장 이른 날이다. raw에 넣기 전 구매 이력은 모른다.

**제외 회원 관리**

```sql
INSERT INTO analytics.excluded_members (member_id, reason) VALUES ('<회원 ID>', '테스트 계정');
ALTER TABLE analytics.excluded_members DELETE WHERE member_id = '<회원 ID>';
```

**데이터 신선도**
- 비즈니스 대시보드마다 아래에 `데이터 상태` 행이 있다. 마지막 반영 후 경과 시간(1시간 넘으면 노랑, 6시간 넘으면 빨강), 토픽별 누락, 지표별 원천 대조를 보여 준다.
- 누락 = 최근 29일에 받은 것 중, 파티션마다 가장 작은 위치부터 가장 큰 위치 사이에서 raw와 DLQ 어디에도 없는 위치 수. 0이 아니면 적재가 메시지를 건너뛴 것이다. DLQ가 30일 뒤 지워지므로 29일로 자른다.
- 토픽을 지우고 다시 만들면 위치가 0부터 다시 시작해 옛 raw와 섞인다. 그때는 raw도 함께 비운다.
- 아직 읽지 않은 최신 메시지(소비 지연)는 ClickHouse 안에서는 보이지 않는다. Prometheus 알림 `AnalyticsIngestLagging`(소비자 그룹 `clickhouse-analytics.<토픽>` 랙이 15분 넘게 남음)으로 본다.
- 원천 대조의 차이는 제외 계정이다. 쿠폰 발급은 같은 회원이 같은 쿠폰을 다시 받은 건도 차이에 들어간다.

## Grafana에서 보기

대시보드는 [`observability/local/dashboard-business*.json`](../../observability/local) 9개다(개요, 매출, 쿠폰, 상품군, 퍼널, 결제와 환불, 고객, 배너, 문구 A/B). 데이터소스 uid는 `clickhouse`, 계정은 읽기 전용 `grafana_reader`(`analytics.*` SELECT만)다.

| | 로컬 Compose | kind |
|---|---|---|
| 띄우기 | `docker compose -f local/docker-compose.yml --profile analytics up -d` | `python3 observability/local/deploy.py --app-namespace shoppinglive-dev --apply` |
| 주소 | http://localhost:3300 | 관측 스택의 Grafana |
| 계정 생성 | `apply.py --local --apply` | `deploy.py --apply` |
| 비밀번호 | `local/.env`의 `CLICKHOUSE_GRAFANA_PASSWORD` | 관측 네임스페이스 Secret `grafana-clickhouse` |

- 플러그인 `grafana-clickhouse-datasource`는 버전을 고정했고 Grafana가 뜬 뒤 백그라운드로 grafana.com에서 받는다. 받지 못하면 Grafana는 뜨고 대시보드만 비어 있다.
- kind에서 ClickHouse가 없거나 준비되지 않았으면 계정을 만들지 않고 나머지 관측 스택만 배포한다. 다시 실행하면 같은 비밀번호로 맞춘다.
- `11 결제와 환불`의 PG 승인 결과(승인, 거절, 결과 불명)는 위쪽 변수 `결제 결과`로 골라 본다.

## 알아 둘 동작

| 동작 | 이유 / 대응 |
|---|---|
| raw에 같은 이벤트가 두 번 들어올 수 있다 | Kafka 엔진은 최소 한 번 전달이다. 지표 뷰에서 `event_id`로 중복을 거른다 |
| ClickHouse 재시작 직후 1분 안팎 적재가 멈춘다 | 이전 소비자의 Kafka 세션(기본 45초)이 끝나야 파티션을 다시 받는다. 쌓인 메시지는 이어서 읽는다 |
| 템플릿을 바꿔도 이미 만든 객체는 그대로다 | 해당 토픽의 `mv_<토픽>`을 먼저, 그다음 `kafka_<토픽>`을 지우고 다시 적용한다. 읽은 위치는 소비자 그룹에 남아 있어 이어서 읽는다 |
| `occurredAt`이 1900~2299년 밖이면 그 끝값으로 잘린다 | ClickHouse 시각 타입의 범위다. 지표 뷰에서 기간으로 거른다 |
| 값이 빈 메시지(톰스톤)는 raw·DLQ 어디에도 남지 않는다 | Kafka 엔진이 건너뛴다. 서비스는 Outbox로 항상 봉투를 채워 보내므로 생기지 않는다 |
| 목록에서 토픽을 빼도 객체가 남는다 | 실수로 적재가 끊기지 않게 자동으로 지우지 않는다. `cleanup.sql`에 `DROP`을 추가한다 |
| 지운 토픽의 옛 raw가 `v_ingest_status`에 보인다 | raw를 지우지 않기 때문이다. 최근 29일만 대조하므로 그 뒤에는 사라진다 |
