# ClickHouse 적재 (Kafka → raw)

비즈니스 지표용 분석 저장소의 테이블과 Kafka 적재 설정이다. ClickHouse 자체는 [`k8s/overlays/dev/datatier/clickhouse.yaml`](../../k8s/overlays/dev/datatier/clickhouse.yaml)이 띄운다.

## 구성

| 객체 | 개수 | 하는 일 |
|---|---|---|
| `analytics.events_raw` | 1 | 원본 메시지를 그대로 추가만 한다. 지우지 않는다 |
| `analytics.events_dlq` | 1 | raw에 넣지 못한 메시지와 사유. 30일 보관 |
| `analytics.events_ingest` + `mv_ingest_raw`·`mv_ingest_dlq` | 1 | 모든 토픽이 모이는 경유지(Null). 여기서 raw와 DLQ로 나눈다 |
| `analytics.kafka_<토픽>` | 토픽마다 | Kafka 소비자. 메시지를 바이트 그대로 읽고 저장하지 않는다. 소비자 그룹은 `clickhouse-analytics.<토픽>` |
| `analytics.mv_<토픽>` | 토픽마다 | 읽은 묶음을 경유지로 보낸다 |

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
python3 analytics/clickhouse/apply.py            # 실행할 SQL 출력만
python3 analytics/clickhouse/apply.py --apply    # kind dev 의 clickhouse-0 에 적용
```

- 테이블은 `IF NOT EXISTS`, 지표 뷰는 `CREATE OR REPLACE`라 다시 실행해도 같다.
- 브로커 기본값은 `kafka-kafka-bootstrap:9092`이며, 다른 주소는 `--broker`로 준다.

**토픽 추가**
1. [`topics.txt`](topics.txt)에 한 줄을 추가한다.
2. `--apply`로 다시 적용한다. 새 소비자 그룹은 토픽의 처음부터 읽는다.

**행동 로그 (L6)**
- `catalog.behavior.v1`(Catalog `event_outbox` → CDC)을 적재한다. 정제는 `v_behavior_events`가 `event_id`로 한 번만 센다.
- 화면 조작부터 raw 도착, 중복 1건까지의 로컬 확인은 [`local/cdc/behavior_e2e.py`](../../local/cdc/README.md#행동-로그-도착-확인-l6-infra79)로 한다. 이 스크립트는 같은 `apply.render`로 독립 ClickHouse에 적용한다.

## 확인

```sql
SELECT topic, count() FROM analytics.events_raw GROUP BY topic;           -- 도착 건수
SELECT topic, error, count() FROM analytics.events_dlq GROUP BY topic, error;
SELECT table, num_messages_read, last_commit_time, exceptions.text
FROM system.kafka_consumers;                                              -- 소비자 상태·오류
```

## 지표 뷰

[`views.sql`](views.sql)은 raw를 읽어 공통 규칙대로 계산하는 뷰다. `apply.py`가 토픽 객체 다음에 만든다. 공통 규칙은 리서치 추천값으로 개발했고 M2 회의(Backend#477)에서 확정한다.

| 뷰 | 한 행 | 태스크 |
|---|---|---|
| `v_payments` | 결제 성공 1건(결제 묶음 1개) | S2 |
| `v_refunds` | 환불 완료 1건. `day`는 환불 완료일 | S2 |
| `v_refunds_by_order` | `v_refunds`에 결제일(`order_day`)을 붙인 것. 환불률용 | S2 |
| `v_sales_daily` | 한국 날짜 하루. GMV, 주문 수, 환불액, 순매출, 객단가 | S2 |
| `v_coupon_issues` | 쿠폰 발급 1건(회원, 쿠폰 쌍)과 사용 여부 | C2 |
| `v_coupons` | 쿠폰 1개와 최신 이름 | C2 |
| `v_ingest_status` | 토픽 1개. Kafka 위치로 센 원천 메시지, 저장, 누락, DLQ, 마지막 도착 | O1 |
| `v_metric_reconcile` | 한국 날짜와 지표 1쌍. raw 고유 이벤트 수와 지표 뷰가 센 수, 차이 | O1 |
| `v_products` | 상품 1개의 현재 이름, 카테고리, 판매자, 삭제 여부 | P1 |
| `v_skus` | SKU 1개의 현재 판매가(`current_price`), 판매 상태 | P1 |
| `v_payment_items` | 결제 성공 1건의 주문 줄 1개. 매출, 카테고리, 가격대 | P2 |
| `v_behavior_events` | 행동 기록 1건(방문, 상품 상세, 구매 클릭) | F1 |
| `v_visitor_members` | 방문자 1명과 마지막으로 로그인한 회원 | F1 |
| `v_funnel_people` | 한국 날짜와 사람 1쌍. 단계별 도달(0, 1)과 집계 중 | F1 |
| `v_funnel_daily` | 한국 날짜 하루. 단계별 사람 수와 전환율 | F1 |
| `v_payment_attempts` | 결제 묶음 1개. 만든 날, 결과(성공, 실패, 취소, 만료, 결과 불명, 진행 중) | O2 |
| `v_refund_items` | 환불 1건을 결제의 주문 줄로 나눈 값. 원 결제일, 카테고리, 상품 | O2 |
| `v_member_first_payment` | 회원 1명의 첫 결제일 | O3 |
| `v_coupon_holdout_activity(key, percent)` | 회원 활동 1건(로그인 행동 기록, 결제 성공, 쿠폰 발급)과 비교군 칸 번호, 비교군 여부. 키와 비율을 인자로 받는다 | O4 |

**공통 규칙**
- 날짜(`day`)는 발생 시각을 한국 시간 날짜로 바꾼 값이다. 시각은 UTC로 둔다.
- 같은 이벤트는 `event_id`로 한 번만 센다. `GROUP BY event_id, occurred_at`으로 묶어 패널의 기간 조건이 raw 정렬 키를 타게 한다(`LIMIT 1 BY`는 조건을 막아 전체 이력을 읽는다).
- `excluded_members`에 넣은 회원은 뷰에서 빠진다. raw는 그대로 남는다.
- 일반 VIEW라 저장하지 않고 읽을 때 계산한다. 늦게 온 기록도 다음 조회에 바로 들어가고, raw로 직접 계산한 값과 항상 같다.

**매출 (S2)**
- GMV = 결제 성공 금액(`paidAmount`, 할인 뒤) 합. 결제 묶음 하나가 1건이다.
- 순매출 = GMV − 같은 기간에 **완료된** 환불. 지난달 판매가 이번 달에 환불되면 이번 달에서 빠진다.
- 객단가 = GMV ÷ 주문 수. 주문이 0건이면 NULL(화면에서 `-`).
- 환불률을 볼 때는 `v_refunds_by_order.order_day`(결제일)로 묶는다.
- 화면의 '데이터 없음'은 그 기간에 결제와 환불이 하나도 없을 때다. 환불만 있는 기간의 GMV와 주문 수는 0이다.

**쿠폰 (C2)**
- 발급 1건 = (회원, 쿠폰) 한 쌍. 같은 쌍이 두 번 발급돼도 처음 발급 하나로 센다.
- 사용 = 같은 회원이 같은 쿠폰으로 처음 결제한 시각이 발급 시각 이후.
- 사용률 = 기간 안에 발급된 건 중 사용된 비율(발급 코호트). 발급 뒤 지금까지의 사용을 세므로, 최근 발급분은 시간이 지나며 오를 수 있다. 그래서 이번 기간이 직전 기간보다 낮게 나오기 쉽다. 관찰 기간을 고정할지(예: 발급 뒤 7일 안 사용)는 M2에서 정한다.
- 쿠폰 ID가 없는 결제(Backend#486 이전 형식 포함)는 `coupon_group = '쿠폰 없음'`이다. 할인액이 없는 이전 결제의 `discount_amount`는 NULL(알 수 없음)이다.

**제외 회원 관리**

```sql
INSERT INTO analytics.excluded_members (member_id, reason) VALUES ('<회원 ID>', '테스트 계정');
ALTER TABLE analytics.excluded_members DELETE WHERE member_id = '<회원 ID>';
```

**데이터 신선도 (O1)**
- 비즈니스 대시보드 세 개 모두 아래에 `데이터 상태` 행이 있다. 마지막 반영 후 경과 시간(1시간 넘으면 노랑, 6시간 넘으면 빨강), 토픽별 누락, 지표별 원천 대조를 보여 준다.
- 누락 = 최근 29일에 받은 것 중, 파티션마다 가장 작은 위치부터 가장 큰 위치 사이에서 raw와 DLQ 어디에도 없는 위치 수. 0이 아니면 적재가 메시지를 건너뛴 것이다. DLQ가 30일 뒤 지워지므로 29일로 자른다.
- 토픽을 지우고 다시 만들면 위치가 0부터 다시 시작해 옛 raw와 섞인다. 그때는 raw도 함께 비운다.
- 아직 읽지 않은 최신 메시지(소비 지연)는 ClickHouse 안에서는 보이지 않는다. Prometheus 알림 `AnalyticsIngestLagging`(소비자 그룹 `clickhouse-analytics.<토픽>` 랙이 15분 넘게 남음)으로 본다.
- 원천 대조의 차이는 제외 계정이다. 쿠폰 발급은 같은 회원이 같은 쿠폰을 다시 받은 건도 차이에 들어간다.

## Grafana에서 보기

`observability/local/deploy.py --apply`가 Grafana에 ClickHouse 데이터소스(uid `clickhouse`)와 `07 · 비즈니스 지표` 대시보드를 만든다.

| 항목 | 내용 |
|---|---|
| 플러그인 | `grafana-clickhouse-datasource` 버전 고정. Grafana가 뜬 뒤 백그라운드로 grafana.com에서 받아 PVC에 둔다. 받지 못하면 Grafana는 뜨고 이 대시보드만 비어 있다 |
| 계정 | 읽기 전용 `grafana_reader`(`analytics.*` SELECT만). 비밀번호는 관측 네임스페이스 Secret `grafana-clickhouse` |
| 주소 | `clickhouse.<앱 네임스페이스>.svc.cluster.local:8123` |
| ClickHouse가 없는 환경 | 계정을 만들지 않고 Grafana는 그대로 뜬다. 데이터소스만 연결 오류로 남는다 |
| ClickHouse가 준비되지 않음 | 경고만 출력하고 나머지 관측 스택은 배포한다. 다시 실행하면 같은 비밀번호로 계정을 맞춘다 |
| 비밀번호가 바뀜 | Grafana Pod가 다시 떠서 새 비밀번호를 읽는다 |

ClickHouse가 있는 앱 네임스페이스를 지정해 적용한다.

```sh
python3 observability/local/deploy.py --app-namespace shoppinglive-dev --apply
```

## 알아 둘 동작

| 동작 | 이유 / 대응 |
|---|---|
| raw에 같은 이벤트가 두 번 들어올 수 있다 | Kafka 엔진은 최소 한 번 전달이다. 지표 뷰에서 `event_id`로 중복을 거른다 |
| ClickHouse 재시작 직후 1분 안팎 적재가 멈춘다 | 이전 소비자의 Kafka 세션(기본 45초)이 끝나야 파티션을 다시 받는다. 쌓인 메시지는 이어서 읽는다 |
| 템플릿을 바꿔도 이미 만든 객체는 그대로다 | 해당 토픽의 `mv_<토픽>`을 먼저, 그다음 `kafka_<토픽>`을 지우고 다시 적용한다. 읽은 위치는 소비자 그룹에 남아 있어 이어서 읽는다 |
| `occurredAt`이 1900~2299년 밖이면 그 끝값으로 잘린다 | ClickHouse 시각 타입의 범위다. 지표 뷰에서 기간으로 거른다 |
| 값이 빈 메시지(톰스톤)는 raw·DLQ 어디에도 남지 않는다 | Kafka 엔진이 건너뛴다. 서비스는 Outbox로 항상 봉투를 채워 보내므로 생기지 않는다 |
| 목록에서 토픽을 빼도 객체가 남는다 | 실수로 적재가 끊기지 않게 자동으로 지우지 않는다. 필요하면 직접 `DROP`한다 |

**상품 (P1)**
- `commerce.catalog.snapshots.v1`의 상품, SKU 스냅샷을 적재한다. 같은 토픽의 60초 재고 스냅샷(`InventorySnapshotChanged`)도 raw에는 쌓이지만 뷰는 쓰지 않는다.
- 최신은 `metadataVersion`이 가장 큰 스냅샷이다. 계약상 `occurredAt`으로 순서를 정하지 않는다.
- 지워진 상품도 남긴다(`deleted = 1`). 과거 결제의 카테고리를 찾아야 하기 때문이다. 카테고리가 없으면 '미분류'다.
- **결제 시점 가격과 현재 가격은 다르다.**

| 가격 | 어디서 | 쓰는 곳 |
|---|---|---|
| 결제 시점 가격 | 결제 이벤트 `orders[].amount` ÷ `quantity` | 매출, 상품군 성과(P2, P3). 지난 결제는 늘 이 값 |
| 현재 판매가 | `v_skus.current_price` | 가격대 필터처럼 "지금" 상품을 볼 때만 |

- 카테고리, 판매자는 현재 값을 쓴다. 상품의 카테고리를 바꾸면 지난 매출도 새 카테고리로 묶인다. 결제 시점 카테고리가 필요해지면 그때 결제 시각 기준으로 스냅샷을 고르는 뷰를 따로 만든다.

**결제 × 상품 (P2)**
- 한 행은 결제 성공 1건의 주문 줄 하나다. 카테고리, 상품, 판매자, 가격대로 묶어 매출과 주문을 센다.
- 매출(`revenue`)은 결제 금액(`paidAmount`)을 줄 금액(`orders[].amount`) 비율로 나눈 값이다. 원 단위 나머지는 첫 줄에 붙인다. 그래서 **카테고리 합계 = 전체 매출(GMV)**이다.
- 상품 ID가 없는 이전 결제는 '알 수 없음', 상품 정보를 아직 받지 못한 상품은 '미분류'로 묶는다. 줄을 버리지 않는다.
- 주문 수는 줄 수가 아니라 `uniqExact(group_number)`로 센다(한 결제에 여러 상품).
- 수량이 없는 이전 형식은 1로 본다.

**가격대 구간**

| 순서 | 구간 | 결제 시점 단가 |
|---|---|---|
| 1 | 1만 원 미만 | 0 ~ 9,999 |
| 2 | 1만~3만 원 | 10,000 ~ 29,999 |
| 3 | 3만~5만 원 | 30,000 ~ 49,999 |
| 4 | 5만~10만 원 | 50,000 ~ 99,999 |
| 5 | 10만 원 이상 | 100,000 ~ |

- 단가 = 줄 금액 ÷ 수량(할인 나누기 전). 쿠폰 할인으로 구간이 바뀌지 않게 한다.
- 화면 정렬은 `price_band_order`로 한다.

**퍼널 (F1)**
- 단계: 방문(`PAGE_VIEW`) → 상품 상세(`PRODUCT_DETAIL_VIEW`) → 구매 클릭(`PURCHASE_CLICK`) → 주문 완료(결제 성공).
- 사람: 로그인한 적이 있는 방문자는 회원(`m:회원 ID`), 아니면 방문자(`v:방문자 ID`). 같은 사람이 여러 번 하거나 브라우저를 바꿔도 하루 1명이다.
- 주문 완료: 구매 클릭 뒤 24시간 안에 같은 회원이 결제 성공. 상품 ID가 있는 결제는 클릭한 상품과 같아야 한다(공통 정의 '귀속').
- 닫힌 퍼널: 그날 앞 단계에 닿은 사람만 다음 단계로 센다. 그래서 전환율이 100%를 넘지 않는다.
- 제외 회원으로 로그인한 방문자는 로그인 전 기록까지 뺀다.
- `counting = 1`은 오늘과 어제(KST)다. 늦은 기록과 귀속 때문에 숫자가 바뀔 수 있어 화면에 '집계 중'으로 표시한다.
- 기간 전체 사람 수는 `v_funnel_people`에서 `uniqExactIf(person, 단계)`로 센다(날짜별 합이 아님).

**결제와 환불 (O2)**
- 결제 성공률 = 성공 ÷ 결제 시도(결제 묶음). 묶음이 만들어진 날 기준이고, 아직 만료 시각 + 10분 전인 '진행 중'은 뺀다.
- 승인 거절(DECLINED)은 같은 묶음에서 다시 결제하므로 이벤트가 없다. 다시 결제해 성공하면 성공이다.
- 결과 불명: 결과 이벤트 없이 만료 시각에서 10분(승인 처리 기한 600초)이 지난 묶음. 0이 아니면 결제 흐름이나 발행을 확인한다.
- 환불률 = 기간 안 결제의 환불액 ÷ 그 결제의 매출(결제 코호트, 금액). `RefundCompleted`는 어느 줄을 환불했는지 싣지 않아, 묶음 환불액을 줄 매출 비율로 나눈다. 나머지 원 단위는 첫 줄에 붙인다.

**고객 (O3)**
- 신규: 기간 안에 결제했고 첫 결제가 기간 안. 재구매: 기간 안에 결제했고 그 전에도 결제함. 재구매율 = 재구매 ÷ 구매 고객.
- 첫 결제는 raw에 남은 결제 중 가장 이른 날이다. raw에 넣기 전 구매 이력은 모른다.

**쿠폰 비교군 (O4)**
- Backend ADR 0484(Backend#484)의 비교군을 같은 계산으로 다시 나눈다. 칸 번호 = SHA-256(`키:회원 ID`) 앞 8바이트(big-endian) % 10000, 칸 번호 < 비율 × 100 이면 비교군.
- ClickHouse는 Backend 설정을 모르므로 키와 비율을 인자로 넘긴다: `analytics.v_coupon_holdout_activity(key = 'coupon-holdout-v1', percent = 10)`. `09 쿠폰 상세`에서는 대시보드 변수 `비교군 키`, `비교군 비율(%)`가 넘긴다. Backend 설정과 같게 둔다.
- 비교군은 Backend에서 켠 기간만 의미가 있다(기본값 0, 꺼짐). 기간 안에 비교군 회원의 쿠폰 발급이 있으면 화면이 '비교군이 꺼져 있었음'을 보인다.
- 모집단 = 기간 안에 로그인 행동 기록이나 결제 성공이 있는 회원. 구매율 = 결제 성공 1건 이상 회원 ÷ 모집단. 객단가 = 결제 금액 합 ÷ 결제 건수. 비교군 모집단이 1,000명 미만이면 '판단 보류'.
- 증분 구매자당 쿠폰 비용 = 나머지 회원의 쿠폰 결제 할인액 합 ÷ ((나머지 구매율 − 비교군 구매율) × 나머지 모집단). 쿠폰이 없었어도 샀을 사람에게 준 할인까지 포함한다. 증분이 0 이하이거나 '비교 가능'이 아니면 비운다.
- 계정을 여러 개 만들 수 있어 사람 단위 무작위 배정이 아니다. 인과를 보장하지 않는다.
