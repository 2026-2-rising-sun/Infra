# 로컬 kind 관측 1단계 — 구현·실행·다음 실험

목표는 **프론트에서 구매 버튼을 누른 뒤 API → DB/Outbox → Kafka → 소비 서비스까지 실제로 확인하고, 이후 부하테스트의 기준점을 만드는 것**이다. 구현 시점은 2026-10-22이며 수치는 단일 개발 환경의 기능 검증 결과다.

**팀원이 처음 설치할 때는 [최초 설치·실행 가이드](../local/team/README.md)의 `make setup` → `make start`를 사용한다.** 아래 기존 환경 수동 적용 절차와 구분한다. 새 전용 클러스터 `shoppinglive-team`과 원격 고정 커밋으로 검증했으며, 기존 Frontend 미커밋 파일은 실행에 필요하지 않다.

### 팀원 최초 설치 검증

Backend `a8c630170e14`, Frontend `21cbf49e677c`를 원격에서 새로 받아 전용 클러스터에 설치했다. Apple Silicon / Docker 8GB에서 기존 kind를 잠시 중지한 상태로 검증했다.

- `make start`: 프론트·API 5개·관리 UI 3개 연결. 검증 시 `PORT_OFFSET=1000` 사용.
- 프론트 실제 클릭: 로그인 → 상품 1 구매 → 주문 `OD-20261022-629600` → 통합 결제 `PG-37fcfd44-ee83-48a6-a4d3-faee9b52b4f6` 성공 → 환불 1 완료.
- 방송 1 입장: 화면 시청자 1명, Redis `live:viewers:1` 생성과 양수 TTL 확인.
- Kafka UI: `commerce.payment-group.v1` 메시지 3개, `commerce.sales-info.v1` 4개, `live.broadcast.v1` 2개 확인.
- Grafana: Prometheus 대상 13개 모두 up, 서비스 5개의 HTTP 요청 수, Loki의 Commerce 로그, Tempo trace 검색 조회. 백분율 패널은 0~100% 축으로 고정.
- `make setup` 재실행: 앱·인프라 Pod 8개 UID와 상품·방송 ID 동일.
- 안전장치 테스트 3개, Python 구문 검사, JSON 생성, kustomize overlay 4개 렌더링 통과.

새 RedisInsight는 초기 약관 화면까지 확인했다. 이후 Browser 조작은 사용자 동의 후 진행한다. 실제 PG·IVS·배포·부하테스트·Windows/Linux 최초 설치는 검증하지 않았다. API·이벤트 계약 변경은 없다.

![새 환경의 프론트 Mock 통합 결제 완료](assets/observability-phase1/team-onboarding-payment.png)

![새 환경의 Grafana 전체 현황](assets/observability-phase1/team-onboarding-grafana.png)

## 결과물과 적용 순서

| 작업 | 결과물 | 핵심 범위 |
|---|---|---|
| Infra 1 | [#13](https://github.com/2026-2-rising-sun/Infra/pull/13), 이슈 #11 | 기존 kind 조사·보호 백업, 정확한 서비스 네임스페이스에 Kafka UI·RedisInsight 연결 |
| Backend 1 | [#305](https://github.com/2026-2-rising-sun/Backend/pull/305), 이슈 #303 | 5개 서비스 공통 HTTP/JVM/DB 풀 메트릭, JSON 완료 로그, 별도 관리 포트 |
| Infra 2 | [#14](https://github.com/2026-2-rising-sun/Infra/pull/14), 이슈 #12 | Prometheus·Loki·Tempo·Alloy·Grafana, exporter, OTel agent 배포, 이 문서 |
| Backend 2 | [#306](https://github.com/2026-2-rising-sun/Backend/pull/306), 이슈 #304 | 주문·결제·환불·Outbox·소비 결과 및 미해결 업무 계측 |

Infra 1 → Backend 1과 Infra 2 → Backend 2 순서로 연결한다. Backend 2는 Backend 1, Infra 2는 Infra 1에 의존한다. 최종 통합 대상은 Backend `dev`, Infra `main`이며 팀원 실행은 Infra `main`의 최초 설치 가이드를 따른다.

프론트는 기존 Vite를 호스트에서 실행한다. 프론트 배포 코드는 옮기지 않는다. 실제 배포, k6/nGrinder, 용량 산정, 신규 캐시·대기열, 분산 비동기 추적은 다음 단계다.

## 세 작업은 이렇게 연결된다

- **Infra 1 — 기존 환경을 지키고 연결 대상을 확정한다.** `k8s/local/observe.py`가 기존 리소스와 볼륨을 조사하고 PostgreSQL·Kubernetes 설정을 보호 디렉터리에 백업한다. Kafka UI·RedisInsight는 별도 관측 네임스페이스에서 기존 Kafka·Redis에 연결한다.
- **Backend 1 — 모든 서비스가 같은 방식으로 데이터를 낸다.** `local,observability` 프로필에서 관리 포트 9090, HTTP 지연 histogram, JVM·Hikari 메트릭과 구조화 로그를 켠다. API 진입 포트의 Prometheus 접근은 거부한다. HTTP/JDBC 기본 span은 Infra가 이미지에 넣는 OTel agent가 생성한다.
- **Infra 2 — 수집·저장·조회 환경을 코드로 재현한다.** Prometheus가 메트릭을, Alloy가 Pod stdout 로그와 OTLP trace를 수집한다. Loki·Tempo에 저장하고 Grafana 5개 대시보드와 trace 조회로 확인한다. 설정 변경은 파일 → 재적용으로 반영한다.

```mermaid
flowchart LR
    F[호스트 Frontend :5174] --> A[5개 Backend / kind]
    A --> DB[(PostgreSQL)]
    A --> K[Kafka]
    A --> R[Redis]
    A -->|:9090 metrics| P[Prometheus]
    A -->|stdout JSON| AL[Alloy]
    A -->|OTLP HTTP trace| AL
    AL --> L[Loki]
    AL --> T[Tempo]
    E[인프라·노드 exporter] --> P
    P --> G[Grafana]
    L --> G
    T --> G
    KU[Kafka UI] --> K
    RI[RedisInsight] --> R
```

## Backend 2는 확정된 업무와 시도를 구분한다

성공 HTTP 응답, Outbox 저장, 브로커 ack, 소비 서비스 반영은 서로 다른 시점이다. 주문 식별자·eventId는 로그에서 연결하고, 메트릭에는 서비스·결과·고정된 이벤트 종류처럼 값의 종류가 제한되는 라벨만 붙인다.

| 업무 / 코드 경계 | 추가 지표 — Prometheus 이름 | 기록 기준 | 로그·확인 예시 |
|---|---|---|---|
| 주문·결제 묶음 생성 / `OrderCreationService`, `PaymentGroupService` | `shoppinglive_order_requests_total{unit,result,reason}` Counter | `unit=order/group`, `created/replayed`는 트랜잭션 커밋 후. 예외는 `rejected`와 ErrorCode로 구분 | 동일 멱등 키 두 번 → created 1, replayed 1. orderNumber/groupNumber는 로그만 |
| 결제 접수 / `PaymentGroupLifecycleService` | `shoppinglive_payment_operations_total{operation="payment_intake",result="accepted"}` Counter | 새 결제 시도 저장이 커밋된 때. 같은 시도 재조회는 접수 증가 없음 | 접수는 결제 완료와 다름. 최종 결과는 PaymentSucceeded/PaymentFailed 이벤트 확인 |
| 결제·환불 실행 / `PaymentRecoveryStore`, `RefundRecoveryStore`, `RefundOutcomeService` | `shoppinglive_payment_operations_total{operation,result}` Counter | `*_beginInvocation`: first_attempt/retry/skipped. `*_unknown`: unknown/skipped. payment_complete·refund_apply: SUCCESS/FAILED/skipped. 실행 오류는 error | paymentAttemptId/refundRequestId로 시도 로그 연결. 독립 트랜잭션에서 확정된 beginInvocation/unknown은 즉시 집계 |
| 환불 접수 / `RefundIntakeService` | 같은 Counter, `operation="refund_intake"`, `result=accepted/replayed` | 커밋 후 새 요청·재요청 구분 | 접수 후 처리 중 화면과 최종 RefundCompleted를 각각 확인 |
| 취소·만료 / `PaymentGroupService` | `shoppinglive_lifecycle_failures_total{operation}` Counter + 아래 도메인 이벤트 | 실패 시도는 cancel/expire. 확정 성공은 OrderCancelled/OrderExpired 이벤트 | API 호출 수를 실제 취소 건수로 해석하지 않음 |
| 도메인 이벤트 / `EventOutbox.append` | `shoppinglive_domain_events_total{event_type,topic}` Counter | Outbox append를 포함한 트랜잭션 커밋 후에만 증가 | PaymentGroupCreated, PaymentSucceeded, PaymentFailed, RefundCompleted, OrderCancelled, OrderExpired, InventoryChanged 등. eventId/aggregateId 로그 |
| Kafka 발행 / `OutboxRelay` | `shoppinglive_outbox_send_seconds_count`, `_sum`, `_max` Timer, `result=broker_acked/failed` | Kafka send future 결과가 확인된 때. 단위 초 | 브로커 ack와 DB published_at 갱신은 다름. ack 횟수에 중복 발행이 포함될 수 있음 |
| Shopping 반영 / sales·coupon listener/repository | `shoppinglive_consumer_seconds_count`, `_sum`, `_max`, `result=applied/duplicate_or_stale` | listener의 eventId 문맥에서 실제 repository 결과·커밋 후 | eventId, salesId/couponId, snapshotVersion. REST 보정 조회는 소비 지표에서 제외 |
| Notification 반영 / listener·`createAll` | 같은 Timer, `result=applied/duplicate_or_no_recipient` | 대상 이벤트의 실제 알림 생성 결과·커밋 후 | eventId/eventType/businessId. 0건은 중복 또는 수신 대상 없음이며 중복만으로 단정하지 않음 |
| 소비 실패 / Shopping·Notification listener | `shoppinglive_consumer_failures_total{result="failed"}` Counter | listener 실패 전달마다 한 번. 재시도는 별도 실패 시도로 남음 | eventId/topic/partition/offset. 원래 예외와 Kafka 재시도 정책 유지 |
| 미해결 업무 / `PendingWorkMetrics` | `shoppinglive_pending_count{kind}`, `shoppinglive_pending_oldest_seconds{kind}` Gauge | 별도 스레드가 30초마다 DB 조회. 쿼리 제한 2초, 시작 5초 후 첫 조회 | payment=PENDING/PROCESSING/UNKNOWN, refund=PROCESSING/UNKNOWN, outbox=published_at NULL, refund_retry_exhausted=해당 환불 중 retry_count≥3 |
| 집계 신선도 | `shoppinglive_pending_sample_timestamp_seconds` Gauge, `shoppinglive_pending_query_failures_total` Counter | 전체 집계 성공 시 시각 갱신. 실패 시 값 NaN·실패 증가 | 수집 실패를 미해결 0건으로 표시하지 않음. 동일 DB를 읽는 복제본 값은 max로 조회 |

`BusinessTelemetry`는 트랜잭션 커밋 콜백과 MDC 복원을 공통 처리한다. 로그 출력·메트릭 오류가 업무 결과를 바꾸지 않게 한다. 기존 비즈니스 정책, API·이벤트 payload, DB 스키마는 변경하지 않는다. 미해결 집계 SQL은 현행 PostgreSQL에서 실행 확인했으며 DB 규모 증가 시 조회 비용을 다시 측정한다.

### 로그는 Pod stdout에 남기고 Loki에서 찾는다

- 공통 완료 로그: `event=http_completed`, requestId, method, **경로 템플릿** route, status, durationMs. SSE는 연결 시작이 아닌 실제 종료 시 한 번 기록한다.
- 업무 로그: 위 표의 metric 이름을 event로 사용하며 업무 결과·식별자를 남긴다. agent가 있는 HTTP 문맥에는 `trace_id`, `span_id`가 추가된다.
- 본문, Authorization, 쿠키, 멱등 키 원문, 결제 수단은 새 로그에 넣지 않는다. 기존 업무 로그 전체를 재작성하는 범위는 아니다.
- Loki 색인은 service/namespace/pod/container다. 주문번호·eventId·traceId는 JSON에서 검색하며 색인 라벨로 승격하지 않는다.

```logql
{service="commerce-service"} | json | event="http_completed" | route="/v1/payment-groups/{number}/refunds"
{service=~"commerce-service|shopping-service|notification-service"} |= "05da9628-d7b9-4afc-9e05-c9ef2ce18a79"
```

요청 완료 로그의 requestId, 소비 로그의 eventId가 MDC와 중복되어 JSON 출력이 거부되는 문제를 실제 실행 중 발견했다. 중복 필드를 제거하고 실제 JSON 콘솔 출력까지 확인하는 회귀 테스트를 추가했다.

### 특정 API 지연도 확인한다

```promql
# API별 95백분위 응답 시간(초): 인스턴스 histogram을 먼저 합산한다.
histogram_quantile(0.95,
  sum by (le, service, uri) (
    rate(http_server_requests_seconds_bucket{service="commerce-service",uri!~"/actuator.*"}[5m])
  )
)

# 같은 DB를 조회하는 여러 Pod의 미해결 건수를 더하지 않는다.
max by (kind) (shoppinglive_pending_count{service="commerce-service"})

# 집계가 오래되었는지 확인한다. 임계값은 이후 운영 주기에 맞춰 결정한다.
time() - max(shoppinglive_pending_sample_timestamp_seconds)
```

지표의 `uri`는 `/orders/{orderNumber}` 같은 경로 템플릿이다. 주문마다 라벨을 만들지 않는다. HTTP 지연은 해당 요청이 끝날 때까지의 시간이며, 응답 후 비동기 결제·환불 완료 시간과 다르다. 기본 trace는 원인 탐색용이고, 별도 상용 APM을 추가하지 않는다.

## 화면은 서비스·인프라·노드로 나눈다

| 대시보드 | 가져오는 데이터 | 해석 |
|---|---|---|
| 01 전체 현황 | 5개 앱 up, 요청률, 5xx 비율, 수집기 상태 | 서비스가 실행 중인지와 실제로 메트릭이 수집되는지를 구분 |
| 02 서비스·API | API p95, 요청·오류, JVM heap/GC/thread, Hikari active/pending | 느린 API와 풀·GC 대기를 함께 확인 |
| 03 인프라 | PostgreSQL 연결·commit/rollback·lock wait·deadlock, Kafka lag, Redis 메모리·명령·eviction·연결·키 | exporter 상태와 실제 자원 지표를 함께 확인. 캐시 hit 비율은 앱의 캐시 적용 사실과 별도로 해석 |
| 04 노드·Pod | 노드 CPU·메모리, Pod CPU·메모리·재시작·OOM·Ready·복제본 | node-exporter는 노드마다 DaemonSet, kubelet/cAdvisor·kube-state-metrics 수집 |
| 05 구매 업무 | 확정 이벤트·주문·결제/환불·미해결·Outbox·소비·JSON 업무 로그(`commercecore`·`payment`·`notification` 서비스) | 브라우저 동작과 비동기 반영이 어디까지 갔는지 추적 |
| 06 비즈니스 지표 | Live(롤업)·CommerceCore·Payment DB를 읽기 전용 계정으로 직접 SQL 조회 | 전체 서비스(모든 판매자)의 방송 통계·관계 분석·라이브 참여(L1–L4)·매출·결제. 아래 [06 비즈니스 지표](#06-비즈니스-지표) |

Prometheus·Grafana는 로컬에서 한 세트를 공유하며 service/pod/node 라벨로 구분한다. Prometheus `applications` job과 Alloy 로그 수집은 Pod `app` 라벨이 `member`·`catalog`·`commercecore`·`live`·`notification`·`payment`(이전 구성의 `shopping`·`commerce` 포함)일 때 수집하고 `service`를 `<app>-service`로 붙인다. 이번 kind는 control-plane 1개다. 노드 지표는 kind/Docker 가상 환경 기준이고 물리 서버 3개의 성능·장애 격리를 증명하지 않는다.

## 06 비즈니스 지표

`observability/local/dashboard-business.json`(uid `business`). 전체 서비스(모든 판매자)를 본다. 판매자 본인 통계는 웹 판매자 콘솔이 담당한다. Prometheus가 아니라 업무 DB를 Grafana PostgreSQL 데이터소스로 직접 조회한다. 회원·상품·방송 ID 단위 분석이라 Prometheus 라벨에 넣지 않는다.

대규모 합성 데이터로 보려면 [local/business-demo](../local/business-demo/README.md)를 쓴다.

### 데이터소스와 읽기 전용 계정

| 항목 | 값 |
|---|---|
| 데이터소스 | `Live DB`(uid `pg-live`, DB `live`), `CommerceCore DB`(`pg-commercecore`, `commercecore`), `Payment DB`(`pg-payment`, `payment`) |
| 접속 | `postgres.<앱 네임스페이스>.svc.cluster.local:5432`, 계정 `sl_grafana_reader` |
| 권한 | DB `CONNECT`, `public` 스키마 `USAGE`, 기존 테이블 `SELECT`, 실행 계정·현재 테이블 소유자 기준 `ALTER DEFAULT PRIVILEGES ... GRANT SELECT`(Flyway가 나중에 만드는 테이블 포함) |
| 쓰기 차단 | 쓰기 권한 없음 + `default_transaction_read_only=on`, `statement_timeout=15s` |
| 생성 | `deploy.py --apply`가 매번 `grafana-reader.sql`을 앱 네임스페이스 `deployment/postgres`에서 `$POSTGRES_USER`로 실행한다(반복 실행 안전, 없는 DB는 건너뜀) |
| 비밀번호 | Secret `grafana-db-reader`(관측 네임스페이스). 없으면 생성, 있으면 재사용. Grafana에는 환경변수 `GRAFANA_DB_READER_PASSWORD` → `datasources.yml`의 `$GRAFANA_DB_READER_PASSWORD`로 넣는다. 출력·Git 저장 안 함 |
| docker compose(`local/`) | Grafana는 없다. 같은 계정이 필요하면 `docker exec -i shoppinglive-postgres psql -U shoppinglive -d postgres -v reader_password='<값>' < observability/local/grafana-reader.sql` |

### Live 롤업(`bi` 스키마)

시청 분·상호작용 원본은 수천만 행까지 커지므로 Live 패널은 미리 집계한 `bi` 테이블을 읽는다. 원본은 `observability/local/grafana-rollup.sql`.

| 테이블 | 1행 | 쓰는 패널 |
|---|---|---|
| `bi.viewer` | 방송 × 사람(로그인은 회원 ID, 아니면 viewer_id): 시청 분·채팅·좋아요·알림·구매 여부 | 시청자 수·전환·관계 분석·L1·L3 |
| `bi.minute` | 방송 × 경과 분 | 최대 동시 시청자, 잔존 곡선 |
| `bi.hourly` | 방송 × 시 × 종류 × 상품·프로모션 × 로그인 여부 | 누적 시청수·채팅·공유·클릭률·프로모션 |
| `bi.broadcast` | 방송 1개 | 방송별 통계·요약, 요일×시각, 규모×전환 |
| `bi.refreshed` | 마지막 갱신 시각 | 데이터 상태 |

| 항목 | 값 |
|---|---|
| 생성 | `deploy.py --apply`가 `grafana-reader.sql` 다음에 실행(매번 `bi`를 지우고 다시 만든다) |
| 갱신 | CronJob `bi-refresh`(관측 네임스페이스, 5분, `postgres:16-alpine`)가 `SELECT bi.refresh()` |
| 계정 | `sl_bi_refresher`: `public` 조회, `bi` 소유. Secret `bi-refresh`(`password`, `dsn`) |
| 마이그레이션 영향 | 없음. materialized view 대신 테이블 + plpgsql 함수라 원본 컬럼에 의존 관계가 생기지 않는다. 단 함수가 읽는 컬럼이 바뀌면 갱신이 실패하므로 SQL을 함께 고친다 |
| Live V11 전 | 계정만 만들고 `bi`는 만들지 않는다. Live 패널은 오류가 난다. **V11 적용 뒤 `deploy.py --apply`를 다시 실행**한다 |
| 갱신 중 조회 | `DELETE`+`INSERT` 한 트랜잭션이라 이전 값을 막힘 없이 읽는다 |

Postgres가 emptyDir이라 Pod가 다시 뜨면 계정도 사라진다. `deploy.py --apply`를 다시 실행하면 같은 비밀번호로 복구된다. 이전 5개 서비스 구성(`commerce`·`shopping`)처럼 `live`·`commercecore`·`payment` DB가 없으면 해당 데이터소스는 연결 오류로 보인다.

### 공통 규칙

| 규칙 | 내용 |
|---|---|
| 전월 대비 | 선택 구간을 1개월 앞으로 옮긴 같은 길이의 구간과 SQL로 비교. 금액·건수는 `%`, 비율은 `%p` |
| 전주 대비 | 일별 그래프에 7일 전 같은 요일 계열(점선) |
| 일 단위 | 서울 시각(`Asia/Seoul`) 기준 |
| 빈 데이터 | 합계·건수는 0, 분모가 0인 비율은 `-`(`NULLIF`) |
| 필터 | 아래 [필터](#필터) |
| 갱신 지연 | Live 롤업 패널은 최대 5분 늦다(`Live 롤업 갱신 시각` 패널) |
| 순매출 | 결제 완료 주문 항목(`orders.status` PAID·PARTIALLY_REFUNDED·REFUNDED·CANCEL_PENDING)의 `payable_amount`(쿠폰 할인 후) − 성공 환불액(`refund_target_order`, `refund_request.status=SUCCESS`). 주문 생성 시각 기준 |

### 필터

| 변수 | 원본 | 적용 |
|---|---|---|
| 기간 | Grafana 시간 선택(기본 30일) | 전체. 방송 통계·관계(방송 규모·요일)는 방송 시작 시각, 나머지는 각 이벤트 시각 |
| 판매자 `seller`(multi, All) | 선택지는 CommerceCore `product.seller_id` | Core 주문 항목·묶음(`seller_id_snapshot`), Payment(`payment_seller_amount`), Live는 방송 소유자 `broadcast.seller_id`(V12). 소유자 없는 기존 방송은 판매자를 고르면 빠진다 |
| 카테고리 `category`(multi, All) | `product.category` 7종 | Core, Live(그 카테고리 상품이 연결된 방송·상품). **Payment 패널에는 적용되지 않음**(상품 정보 없음) |
| 대상 상품 `product_ids`(숨김) | 판매자 ∩ 카테고리의 Core 상품 ID | Live 거래액 패널(기여 매출·귀속·객단가·상품 총 거래)이 판매자 상품만 세도록. 둘 다 All이면 `-1`(필터 없음) |
| 카테고리 상품 `category_ids`(숨김) | 카테고리의 Core 상품 ID | Live 방송 범위(`broadcast_product`)와 클릭률·상품별 표. All이면 `-1` |
| 방송 `broadcast` | Live `broadcast`(판매자 = 소유자, 카테고리 = 연결 상품, 최근 300) | Live 패널만 |
| 시청자 구분 `viewer` | 전체·회원·비회원 | Live 시청·상호작용 패널. 주문·좋아요·알림처럼 회원만 있는 값은 비회원 선택 시 0. 방송 시간 내 거래에는 적용 안 함 |

Live에는 상품 단위 정보가 없는 지표(시청·전환·채팅)가 있어, 카테고리 필터는 "그 카테고리 상품이 연결된 방송"의 값이다. 방송 단위 표·관계 분석의 금액은 그 방송의 모든 상품이다.

Live 패널은 `broadcast.seller_id`를 읽으므로 **Live V12 적용 전에는 오류**가 난다. 읽기 전용 계정은 테이블 단위 `SELECT`라 열 추가에 따른 권한 변경은 없고, 롤업(`bi`)은 소유자를 복제하지 않는다.\n\nCore 묶음 단위 패널(취소·환불율, 쿠폰 사용 비중·할인액 비중·객단가)은 판매자·카테고리를 고르면 그 항목의 금액·환불·쿠폰 할인만 센다.\n\n### 배포 순서\n\n| 순서 | 작업 | 이유 |\n|---|---|---|\n| 1 | Live V12까지 적용된 live-service 배포(Flyway가 기동 시 적용) | 대시보드가 `broadcast.seller_id`, 롤업이 V11 테이블을 읽는다 |\n| 2 | `observability/local/deploy.py --apply` | 읽기 전용 계정·`bi` 롤업·CronJob·대시보드를 함께 반영 |\n| 3 | Grafana `06 비즈니스 지표`에서 `Live 롤업 갱신 시각` 확인 | 롤업 생성과 Live 패널 동작 확인 |\n\n순서를 바꾸면 Live 패널과 `방송` 변수가 1이 끝날 때까지 오류다. V11 전에 2를 실행했다면 1 뒤에 2를 다시 실행해야 `bi`가 만들어진다.

### 패널

| 구역 | 패널 | 정의 | 데이터 |
|---|---|---|---|
| 핵심 | 방송 기여 매출 | Σ `broadcast_attributed_order.amount`(paid_at) | Live |
| 방송 통계 | 누적 시청수 / 누적 시청자 수 | `BROADCAST_ENTER` 건수 / 고유 `COALESCE(member_id, viewer_id)` | Live 롤업 |
| 방송 통계 | 평균 지속 시청 시간 | 시청 분 행 × 60초 ÷ max(진입 수, 고유 viewer_id) | Live 롤업 |
| 방송 통계 | 최대 동시 시청자 | 방송 × 경과 분 시청 행 수의 최댓값 | Live 롤업 |
| 방송 통계 | 채팅·좋아요·공유·알림 설정 | `broadcast_chat` 건수 / `liked=true` / `SHARE` 건수 / 마지막 알림 상태가 신청인 회원 | Live |
| 방송 통계 | 상품 총 거래액·건수·수량(방송 시간 내) | `broadcast_window_order`(겹치는 방송의 같은 주문은 1번) | Live |
| 방송 통계 | 방송별 통계 표, 일별 추이 2개 | 방송별 위 지표 + 방송 거래(24시간 귀속), 일별 시청수·채팅·공유, 거래액 비교 | Live |
| 관계 | 시청 시간 구간 / 채팅·좋아요 / 알림 × 전환 | 시청자(방송×사람) 중 귀속 주문이 있는 비율, 시청자당 거래액 | Live 롤업 |
| 관계 | 쿠폰 사용 × 객단가 | 결제 완료 `payment_group`의 쿠폰 사용 여부별 금액·객단가·할인율 | CommerceCore |
| 관계 | 방송 규모 × 전환 | 최대 동시 시청자 구간별 방송·전환·시청자당 거래액 | Live 롤업 |
| 관계 | 요일 × 시작 시각(전환율·방송당 거래액) | 방송 시작 KST 요일·시각 피벗 | Live 롤업 |
| 관계 | 판매자 × 카테고리 순매출 | 상위 30 판매자 피벗 | CommerceCore |
| 핵심·L3 | 시청→구매 전환율(로그인) | 같은 방송에 귀속 결제가 있는 회원 ÷ 시청 기록이 있는 로그인 회원(방송×회원) | Live |
| 핵심·결제 | 결제 승인 성공률(결제 기준) | 결제 1건 = 최종 결과 1개. APPROVED·PARTIALLY_REFUNDED·REFUNDED ÷ (그 셋 + CANCELED). 진행 중·UNKNOWN 제외 | Payment `payment` |
| 핵심·결제 | 결제 후 취소·환불율(건수) | 성공 환불이 있는 결제 완료 `payment_group` ÷ 결제 완료 `payment_group` | CommerceCore |
| L1 | 평균 시청 시간 | 시청자(방송×사람)당 기록 분 행 수 평균(1행 = 1분) | Live 롤업 `bi.viewer` |
| L1 | 입장 후 1분 잔존율 | 기록 2분 이상 시청자 ÷ 전체 시청자 | Live |
| L1 | 시청자 수 / 잔존 곡선 | 방송×사람 수 / 경과 분(minute_offset)별 시청 행 ÷ 시청자, 최대 300분 | Live 롤업 |
| L2 | 상세·바로 구매 클릭률 | `PRODUCT_DETAIL_CLICK`·`PRODUCT_BUY_CLICK` 건수 ÷ `PRODUCT_IMPRESSION` 건수 | Live `broadcast_interaction` |
| L2 | 상품별 표 | 상품별 노출·클릭·클릭률(노출 상위 100), 상품명은 CommerceCore `product.name`을 Grafana 변환으로 결합 | Live + CommerceCore |
| L3 | 귀속 주문 수·기여 객단가 | 귀속 행 수, 기여 매출 ÷ 귀속 행 수 | Live |
| L3 | 전환율(전체 시청자) | 귀속 주문이 있는 시청자 ÷ 방송×사람(비로그인 포함) | Live 롤업 |
| L3 | 방송별 요약 | 기간 안에 시작한 방송별 시청자·로그인 시청자·평균 시청·1분 잔존·구매자·전환율·귀속 주문·기여 매출(방송 전체 기간) | Live |
| L4 | 클릭률·X 닫기 비율 | `PROMOTION_CLICK`·`PROMOTION_CLOSE` 건수 ÷ `PROMOTION_IMPRESSION` 건수 | Live |
| L4 | 쿠폰 사용률 | `broadcast_promotion_coupon_use` 건수 ÷ `PROMOTION_CLAIM` 고유 회원×프로모션 | Live |
| L4 | 단계별 전환·프로모션별 표 | 노출 → 클릭 → 발급 → 사용, X 닫기와 단계 비율 | Live |
| 매출 | 순매출·주문 수·객단가 | 순매출, 결제 완료 `payment_group` 수, 순매출 ÷ 주문 수 | CommerceCore |
| 매출 | 일별 순매출 / 월별 12개월 | 전주 같은 요일 / 전월 대비(`LAG`) | CommerceCore |
| 매출 | 가격대별 | `orders.unit_price`: 1만원 미만, 1만~5만원, 5만~10만원, 10만원 이상 | CommerceCore |
| 매출 | 카테고리별·판매자별 | `product.category`(없으면 미분류), `orders.seller_id_snapshot` 상위 20 | CommerceCore |
| 매출 | 쿠폰 사용 비중 | `coupon_id`가 있는 결제 완료 `payment_group` 비율, 할인액 ÷ 할인 전 금액 | CommerceCore |
| 결제 | 승인 성공률(시도 기준) | `pg_call` CONFIRM 중 SUCCESS ÷ 전체(재시도 포함). 결제 기준보다 낮은 것이 정상 | Payment |
| 결제 | 최종 결과 분포 | 승인 / 거절 후 미승인 / 시도 없이 종료 / 진행 중 / 결과 불명 | Payment |
| 결제 | 실패 사유 | CONFIRM 중 SUCCESS 아닌 호출의 outcome·`result_code`별 건수 | Payment |
| 결제 | 취소·환불율(금액) | 성공 환불액(`refund_request`) ÷ 결제 완료 `payable_amount` | CommerceCore |
| 결제 | 결제 기한 만료율 | 확정된 `payment_group` 중 EXPIRED(진행 중 제외) | CommerceCore |
| 결제 | UNKNOWN 발생 | `pg_call.outcome=UNKNOWN` 건수(일별·종류별), 현재 UNKNOWN 결제·환불 수 | Payment |

### 알려진 한계

| 한계 | 영향 |
|---|---|
| 로컬 데이터는 시드·수동 조작으로 만든 합성 데이터 | 비율의 절대값을 해석하지 않는다. 쿼리 동작 확인용 |
| 롤업 5분 갱신 | 직전 5분의 시청·상호작용은 Live 패널에 없다. 갱신은 전체 재계산이라 원본이 커지면 시간이 늘어난다(합성 1,300만 시청 분 기준 약 14초) |
| 시청 기반 전환은 구매 시각과 무관 | 방송에 귀속 주문이 있으면 구매자. 귀속 금액 패널(결제 시각 기준)과 기간 경계가 다르다 |
| 귀속은 로그인 상태의 상품 클릭만, 마지막 클릭 24시간 창, 같은 상품 | 비로그인 클릭·다른 상품 구매·창 밖 구매는 방송 매출에 없다 |
| 방송 기여 매출은 귀속 시점 금액 | 이후 환불을 차감하지 않는다(순매출과 다름) |
| 노출은 화면 마운트당 1회, 클릭은 매번 | 클릭률이 100%를 넘을 수 있다 |
| 발급·사용·시청·결제는 각자 시각으로 기간을 자른다 | 구간 경계에서 사용률·전환율이 흔들릴 수 있다 |
| 순매출·환불율은 주문 생성 시각 기준 | 나중 환불이 과거 구간 값을 바꾼다 |
| 판매자는 ID만 | 이름은 Member 서비스에 있어 DB 조인 불가 |
| 늦은 승인 자동 보상(시스템 취소) | 고객 취소가 아니라 취소·환불율에서 제외 |

## 실행 순서

전제: Docker·kind·kubectl·Python 3·Java 21, 기존 `kind-shoppinglive-dev`, 실행 중인 5개 서비스와 PostgreSQL/Kafka/Redis. 새 클러스터를 만드는 스크립트가 아니다. 기본 앱 네임스페이스는 `shoppinglive-fe-dev-integration`이고 관측용은 `shoppinglive-observability`다.

```sh
# Infra 레포에서 실행. inspect는 비밀번호를 출력하지 않는다.
python3 k8s/local/observe.py inspect
python3 k8s/local/observe.py backup --output "$HOME/.shoppinglive-backup/phase1-YYYYMMDD"
python3 k8s/local/observe.py tools --apply
python3 observability/local/deploy.py --apply

# Backend 경로는 계측 PR을 포함하고 변경이 커밋된 작업 공간으로 지정한다.
# 자동으로 bootJar 빌드 → agent 체크섬 검증 → 이미지 빌드/load → 앱별 순차 rollout.
JAVA_HOME=/path/to/jdk21 python3 observability/local/instrument.py \
  --backend /absolute/path/to/Backend \
  --backup "$HOME/.shoppinglive-backup/apps-YYYYMMDD" --apply
```

- `deploy.py`, `observe.py tools`, `instrument.py`는 `--apply` 없이 실행하면 manifest/계획만 출력한다. `instrument.py`에는 backend/backup 인자가 필요하다.
- 백업은 새 경로여야 한다. 설정 백업과 SQL에는 비밀정보가 포함되므로 Git 밖에 두며 공유하지 않는다. 디렉터리 0700·파일 0600으로 저장한다. `observe.py`는 Kafka·Redis 데이터를 백업하지 않는다.
- 기존 PostgreSQL·Kafka가 emptyDir인 사실을 확인했으므로 Pod를 교체하지 않았다. 오래된 다른 네임스페이스도 임의 삭제하지 않았다. 앱의 `/tmp/images`는 교체 전에 tar로 보관하고 교체 뒤 복구한다.
- PostgreSQL exporter 전용 `sl_observer` 계정에 pg_monitor를 주며 접속 문자열은 Secret에 저장한다. Grafana 관리자 비밀번호도 Secret으로 만든다.
- OTel Java agent 2.20.0을 공식 GitHub 배포에서 내려받아 고정 SHA256을 검증한다. HTTP·JDBC·log MDC만 선택적으로 켠다. agent 자체 OTLP 로그·메트릭 export는 꺼서 중복 수집하지 않는다.
- `kubectl`로 변경한 임시 설정은 명시적으로 원복한다. 앱 원복은 보호 백업의 Deployment spec을 검토해 적용하며, DB migration은 이미지 원복만으로 되돌아가지 않는다.

관측 스택이 설치되어 있으면 Infra 폴더에서 한 번에 UI를 연결한다. 이 터미널은 계속 열어둔다.

```sh
make ui
```

Grafana(13000), Kafka UI(18080), RedisInsight(15540)의 접속 주소를 출력한다. Ctrl+C는 이번 실행의 연결만 종료하며 kind·서비스·DB는 유지한다. 이미 사용 중인 포트가 있으면 안내 후 종료하며 기존 프로세스를 끊지 않는다. `make`가 없으면 `python3 observability/local/ui.py`로 같은 기능을 실행할 수 있다.

Prometheus·Alertmanager 원본 화면이 필요할 때만 별도 터미널에서 추가한다.

```sh
kubectl --context kind-shoppinglive-dev -n shoppinglive-observability port-forward svc/prometheus 19090:9090
kubectl --context kind-shoppinglive-dev -n shoppinglive-observability port-forward svc/alertmanager 19093:9093
```

### Slack 알림

`observability/local/alerts.yml`의 규칙(서비스 다운·5xx 비율·p99·컨슈머 랙·Kafka/Redis 다운·결제·환불 DLT 유입·결제 미확정 건수·Pod 재시작·오토스케일 상한)이 울리면 Alertmanager가 Slack으로 보낸다. webhook은 Secret `alertmanager-slack`에만 두고 Git에 넣지 않는다.

```sh
SLACK_WEBHOOK_URL='https://hooks.slack.com/services/...' python3 observability/local/deploy.py --apply
```

결제·환불 알림은 두 개다. 알림에는 토픽·kind 같은 라벨과 건수만 담고 메시지 원문·key·결제 정보는 넣지 않는다.

| 알림 | 조건 | 지표 출처 |
|---|---|---|
| `PaymentDltMessageArrived` | `commerce.refund.requests.v1.payment.dlt`, `payment.{execution,refund}.results.v1.commercecore.dlt`의 끝 offset이 5분 안에 증가 | 관측 스택의 `kafka-exporter`(`--topic.filter=.*`) `kafka_topic_partition_current_offset` |
| `PaymentUnresolvedWork` | `max by (service, kind) (shoppinglive_payment_unresolved_count) > 0`, 울린 뒤 5분 유지(`keep_firing_for`) | payment-service `/actuator/prometheus` ([Backend #387](https://github.com/2026-2-rising-sun/Backend/issues/387)) |

`shoppinglive_payment_unresolved_count`는 payment-service가 `shoppinglive.observability.enabled=true`로 떠 있고 `applications` job이 그 Pod를 긁을 때만 생긴다. `applications` job의 `app` 라벨 필터에는 `payment`가 들어 있다. 지금 `k8s/base`에는 payment-service가 없으므로 dev 오버레이에서는 payment-service를 배포해야 이 알림이 동작한다. dev Kafka는 `storage: ephemeral`이라 브로커가 다시 뜨면 DLT 메시지는 30일 보관과 관계없이 사라진다. 규칙 검사는 `python3 -m unittest observability/local/test_alerts.py`(Docker `prom/prometheus:v3.5.0`의 promtool)로 한다.

환경변수 없이 실행하면 자리표시자 Secret이 만들어져 전송이 실패하고 `kubectl -n shoppinglive-observability logs deploy/alertmanager`에 `Notify attempt failed`로 남는다. 설정 뒤 같은 명령을 다시 실행하면 Secret이 갱신된다. Grafana의 Alerting 메뉴(데이터소스 Alertmanager)에서도 현재 알림과 silence를 볼 수 있다.

Frontend 레포에서는 별도 터미널로 기존 실행 경로를 사용한다.

```sh
KIND_NAMESPACE=shoppinglive-fe-dev-integration node scripts/local-frontend.mjs
```

Frontend는 [5174](http://127.0.0.1:5174), Grafana는 [13000](http://127.0.0.1:13000), Kafka UI는 [18080](http://127.0.0.1:18080), RedisInsight는 [15540](http://127.0.0.1:15540)이다. Pod가 교체되면 기존 port-forward가 끊길 수 있으므로 해당 터미널을 다시 실행한다. Grafana 일반 대시보드는 로컬 익명 Viewer이며 관리자 기능은 Secret의 계정으로 로그인한다. RedisInsight 첫 실행 약관은 사용자가 확인한다.

## 보존·추적 범위와 배포 환경 차이

- Prometheus·Loki·Tempo 데이터 보존은 24시간, PVC는 각각 2Gi다. Prometheus는 추가로 1GB 보존 크기를 설정했다. Alloy 수집 위치와 Grafana 설정도 각각 2Gi PVC를 사용한다. kind 삭제나 Docker 저장소 초기화까지 보존하지는 않는다.
- 요청 trace는 로컬에서 100% sampling. Alloy에서 SQL 원문과 URL query/full/target 필드를 제거한다. HTTP 요청과 해당 DB·동기 내부 HTTP 호출이 연결된다. Kafka 비동기 구간은 eventId로 로그를 연결하며 하나의 trace로 연결했다고 주장하지 않는다.
- 서비스 코드의 지표·로그 형식은 배포 환경에서도 재사용한다. 환경별 endpoint, sampling, 보존 기간, 리소스, 인증/TLS, 접근 통제, 저장소·HA, 경보 기준은 배포 설정으로 달리한다. 이 로컬 익명 UI 설정을 외부에 그대로 공개하지 않는다.
- 알림 라우팅·운영 SLO·장기 보존·대규모 인덱스 최적화는 이번 1단계에 포함하지 않는다.

## 실제 확인한 결과와 화면

아래 이미지는 2026-10-22 로컬에서 직접 캡처했다. 목업 이미지나 예시 성능 수치가 아니다. 테스트 외에도 기존 개발 데이터가 있으므로 토픽 누적 메시지 수를 이번 테스트의 발행 건수로 해석하지 않는다.

**전체 수집 상태:** 5개 서비스의 `up=1`을 Prometheus API와 Grafana에서 확인했다.

![5개 서비스와 수집기 실제 상태](assets/observability-phase1/overview.jpg)

**브라우저 구매·환불:** 상품 265, 주문 `OD-20261022-153927`, 결제 묶음 `PG-d4b3c4b4-1540-4b2d-8190-eb14da57c72f`에서 10,000원 Mock 결제 후 전체 환불을 완료했다. 환불 25는 API에서도 SUCCESS, 결제 묶음과 주문은 REFUNDED였다.

![브라우저 Mock 결제 완료](assets/observability-phase1/purchase.jpg)

![브라우저 전체 환불 완료](assets/observability-phase1/refund.jpg)

**이벤트·trace 교차 확인:** PaymentSucceeded의 eventId는 `7d6b9ad5-ff64-402c-9ac2-70df192cab8a`, RefundCompleted는 `05da9628-d7b9-4afc-9e05-c9ef2ce18a79`였다. refund 접수 trace `0eae6f26c6a99ed4cbdcdd14d1bf8f94`를 Tempo에서 조회해 HTTP·JDBC span 25개와 Member/Shopping 동기 호출을 확인했다. SQL 원문·URL query 속성은 저장된 trace에서 없음을 확인했다. 브로커 ack의 짧은 시간값을 전체 업무 지연이나 처리 성능으로 해석하지 않는다.

![Kafka UI에서 실제 결제·환불 이벤트 조회](assets/observability-phase1/kafka.jpg)

![Grafana에서 HTTP·내부 호출·JDBC span 조회](assets/observability-phase1/trace.jpg)

최종 Backend 이미지 `bae16ddadb80`에서도 주문 재요청(201→200, 같은 주문번호), 취소(204), 정상 요청 JSON 로그와 Notification 소비 로그를 확인했다. 복구 검증 주문 `OD-20261022-342469`는 `SUCCESS_RESPONSE_LOST` Mock 설정에서 PAYMENT_CONFIRMING이 되었고 `pending{kind="payment"}≥1`이 수집됐다. 관측을 위해 잠시 끈 recovery를 복구하자 PAID가 됐다. 임시 JVM 설정은 모두 원복했다. 이 과정의 Pod 교체 이후에도 Prometheus는 새 Pod를 자동 발견했다.

**Redis는 실제 사용 경로로 검증한다.** 현재 소스의 직접 Redis 호출은 Live 시청자 presence와 Pub/Sub에 있다. 모든 서비스가 상품 캐시를 사용하는 것은 아니다. 방송 87을 프론트에서 열었을 때 화면의 시청자 1명과 Redis `live:viewers:87`의 ZSET 1개·TTL을 교차 확인했다. 영상은 IVS stub이며 실제 송출 검증은 아니다. 사용자 승인으로 약관에 동의한 뒤 RedisInsight에서도 `live:viewers:87`의 타입 SORTED SET, Length 1, TTL 113초를 확인했다. 사용량 전송과 알림은 꺼두었다.

![구매 업무 결과와 미해결 지표 실제 그래프](assets/observability-phase1/commerce.jpg)

그래프의 Counter는 Pod 재시작 시 초기화된다. 화면의 누적값 감소를 업무 취소로 읽지 않는다. 다음 성능 비교에는 같은 데이터·측정 구간의 `increase()`와 실행 식별자를 함께 기록한다.

![프론트 접속으로 생성된 Live 시청자 상태](assets/observability-phase1/live-presence.jpg)

### 검증 결과를 구분해서 남긴다

| 검증 | 결과 / 한계 |
|---|---|
| Backend #305·#306 GitHub CI | 최종 코드의 Build, unit and integration tests 통과. publish는 PR에서 skipped |
| 최종 변경 영향 재검사 | common 통합 60, Shopping 통합 98, Notification 통합 56건 실패·스킵 0. 구조화 로그 실제 출력, 커밋/롤백, 멱등·소비 실패/중복 포함 |
| 외부 Kafka 테스트 | 소유한 임시 Kafka 4 컨테이너에서 SalesInfoEventKafkaTest·CouponSyncKafkaTest 2건 별도 실행 통과 |
| 전체 harness | 기본 Gradle build·계약 정적 검사 통과. 외부 Kafka 환경변수가 없는 기본 suite의 조건부 2건 skip 때문에 harness 상태는 incomplete. 외부 Kafka 분리 실행과 이벤트 직렬화 표본 25개 검사를 따로 완료했으며 harness 전체 통과로 표기하지 않음 |
| 테스트 중 실패 기록 | 외부 Kafka를 전체 suite에 한 번에 연결한 시도에서 H2 member_coupon 스키마 관련 실패가 있었음. 기본 suite와 해당 Kafka 2건을 분리한 최종 경로는 통과. 해당 혼합 실행 문제를 이번 변경으로 해결했다고 주장하지 않음 |
| Kubernetes 설정 | Python 구문·JSON 생성, 서버 dry-run 통과. 같은 설정 재적용 전후 관측 Pod UID 동일. 5개 앱의 새 Pod도 자동 발견하여 up=1 |
| 브라우저 | 기존 직접 구매 Playwright 1건 통과. 별도 실제 브라우저에서 구매·환불·Live 시청 상태 확인. Frontend 기존 변경은 수정하지 않음 |
| Kafka 중복 전달 | eventId `1e92126f-e5c5-4296-b25e-322be5cd7482`를 재전달해 Notification의 applied 다음 duplicate_or_no_recipient 로그, 해당 eventId의 DB 알림 1건 확인 |
| 수집기 일시 중단 | Alloy Pod가 0개인 상태를 확인한 뒤 주문 201·취소 204. Alloy 복구 후 해당 묶음 업무 로그 4건이 Loki에서 조회됨. 중단 시간 trace 전량 보존을 보장하는 검증은 아님 |
| 백업 | PostgreSQL dump를 별도 임시 PostgreSQL 16에 복원해 5개 서비스 DB 확인. 기존 DB·Kafka·Redis Pod 보존 |

검증용 상품 265와 방송 87은 로컬에서 시연할 수 있도록 남겼다. 임시 Kafka 검증 컨테이너는 정리한다. RedisInsight 키 탐색 화면과 실제 Redis 데이터·exporter를 모두 확인했다.

![같은 eventId의 반영·중복 처리 실제 Loki 로그](assets/observability-phase1/logs.jpg)

![RedisInsight 실제 Live 시청자 ZSET·TTL](assets/observability-phase1/redis.jpg)

## PR 리뷰 후 수정·실행 검증 (2026-10-22)

4개 PR을 동작·회귀와 보안 관점에서 각각 검토했다. 리뷰에서 찾은 P2 3건과 후속 실행에서 발견한 Tempo 문제를 수정했다. Infra #13과 Backend #305에는 추가로 확정한 문제가 없었다. 병합하지 않았다.

| 대상 | 문제와 수정 | 실제 확인 |
|---|---|---|
| Infra #14 대시보드 | `or`는 같은 라벨의 오른쪽 지표를 제외했다. 활성/대기, 커밋/롤백, 명령/축출을 별도 target·범례로 분리했다. 연결/키 수도 구분했다. | 수정 전 Hikari 5+5 시계열이 5개만 반환됨을 재현. 수정 후 Grafana의 활성·대기 범례와 각 조회 결과를 확인. PostgreSQL 커밋·롤백 각각 8개, Redis 명령·축출 각각 1개 반환 |
| Backend #306 재입고 | 입력 이벤트 이름을 알림 타입과 혼동했다. 실제 알림 타입 `Restocked`를 계측 대상으로 수정했다. | 회귀 테스트 2건이 수정 전 실패. 수정 후 Notification 통합 테스트 56건 실패·스킵 0, 변경 대상 harness passed. 실제 Kafka 소비로 알림 77 생성, 같은 eventId의 Loki `applied` 로그·Prometheus Timer 확인 |
| Infra #14 API 권한 | 공통 `observer`의 `nodes/proxy`를 제거하고 Prometheus·Alloy·kube-state-metrics 계정을 분리했다. 그 밖의 관측 Pod에는 토큰을 주입하지 않는다. | `kubectl auth can-i get nodes --subresource=proxy --as=...`가 모든 관측 계정에서 no. `--subresource=metrics`는 Prometheus만 yes. 앱/인프라/노드 13개 target 모두 up |
| Infra #14 Tempo | 256MiB 한도에서 cgroup memory max 이벤트와 약 7.9 CPU 사용, trace 조회 502·시간 초과가 발생했다. 한도를 768MiB, GOMEMLIMIT 600MiB, GOMAXPROCS 2로 설정하고 5MiB/5분 블록·동시 flush 1개로 조정했다. | 새 상품 조회 trace `b7c392b150aa4f5c9ce2b81c3ba3972b`의 HTTP/JDBC span 9개 조회 성공. 장애 중 모든 trace의 보존을 보장하지 않으며 부하 성능 수치로 해석하지 않는다 |

Kubernetes의 `nodes/proxy` GET은 단순 조회 권한이 아니다. [공식 보안 설명](https://kubernetes.io/docs/concepts/security/api-server-bypass-risks/)에 따라 회수했다. kubelet은 `nodes/metrics`로 직접 조회하며 TLS 검증을 유지한다. `deploy.py --apply`가 선택한 kind 노드와 Kubernetes 노드 목록을 대조하고 **공개** kubelet 인증서 체인을 읽어 ConfigMap에 넣는다. 노드 교체·인증서 갱신 후에는 같은 명령을 다시 실행한다. `--apply` 없는 출력은 구문 검사용 골격이며 인증서가 비어 있으므로 실제 설치에는 `--apply`를 사용한다. 기존 공통 ClusterRoleBinding·ClusterRole·ServiceAccount도 회수한다. Tempo 블록 옵션은 [사용 중인 2.8.2 소스](https://github.com/grafana/tempo/blob/v2.8.2/modules/ingester/config.go)를 기준으로 설정했다.

재입고 검증 상품은 **266**, 알림은 **77**, eventId는 `b61d42f1-0a67-44d6-a1f2-192927e565ac`다. 품절을 만들기 위해 생성한 주문 `OD-20261022-620876`은 브라우저에서 취소해 재고를 복구했다. 별도 브라우저 구매 주문 `OD-20261022-929139`는 Mock 결제 후 환불 26까지 완료했다. Kafka UI에서 `PaymentSucceeded`와 `RefundCompleted`를 같은 결제 묶음 `PG-95125e5a-ec13-4b7d-a3de-454a87ef92dc`로 확인했다. Live 87 접속으로 RedisInsight의 `live:viewers:87` Length 1·TTL 115초도 확인했다.

![수정 후 활성과 대기가 함께 표시되는 Grafana](assets/observability-phase1/review-services.jpg)

![리뷰 후 실제 브라우저 Mock 결제](assets/observability-phase1/review-purchase.jpg)

![리뷰 후 실제 브라우저 전체 환불](assets/observability-phase1/review-refund.jpg)

![이번 구매와 환불의 Kafka 이벤트](assets/observability-phase1/review-kafka.jpg)

![Tempo 수정 후 Shopping에서 Commerce로 이어지는 실제 9개 span](assets/observability-phase1/review-trace.jpg)

이 수정은 업무 정책·API·이벤트 payload를 바꾸지 않는다. 프론트 기존 변경은 유지했고, PostgreSQL·Kafka·Redis Pod를 교체하지 않았다. Notification 교체 전 설정과 업로드 파일을 별도 보호 디렉터리에 백업했다. 권한 분리 설정 재적용 전후 관측 Pod UID 12개가 같음을 확인했다. 다중 물리 노드·실제 PG/IVS·부하테스트는 여전히 범위 밖이다.

## 팀원은 시나리오별로 다음 실험을 이어간다

1단계 완료 기준은 **동작 → 데이터 → 화면이 연결되고 재현 가능한가**다. 이후에는 `시나리오·불변식 정의 → 스크립트 → 기준 측정 → 병목 가설 → 개선 → 같은 조건 재측정`을 반복한다.

| 이후 시나리오 | 부하 스크립트에서 확인할 내용 | 이번 지표의 역할 |
|---|---|---|
| 조회 유입 증가 | 고정 데이터·캐시 상태로 상품 목록/상세 요청률 단계 증가 | API p95, DB 풀 대기, CPU/GC. 현재 존재하지 않는 캐시 효과는 주장하지 않음 |
| 한정 재고 동시 구매 | 여러 사용자·서로 다른 멱등 키로 동시 요청, 성공 주문 합계≤초기 재고, 최종 재고≥0 DB 검증 | created/rejected/재고 부족, API 지연, lock wait. 지표만으로 정합성 증명 불가 |
| 동일 요청 재전송 | 동일 키·동일 payload 동시 재시도, 주문·결제 중복 생성 금지 | created/replayed, DB 레코드·결제 시도 수 교차 확인 |
| PG 지연·응답 유실 | 로컬 Mock 시나리오와 복구 스케줄러로 UNKNOWN→최종 결과 검증 | unknown/retry·미해결 건수/최고 대기·PaymentSucceeded |
| 취소·환불 경합 | 결제/취소/환불 동시 요청, 최종 상태·재고·환불액 불변식 | 확정 이벤트와 실패 시도, PostgreSQL 정합성 조회 |
| Kafka 지연·중복 | 테스트 소비 지연/같은 eventId 재전달, 중복 반영 방지 | lag·미발행 Outbox·consumer 결과·eventId 로그 |
| SSE/Live 연결 증가 | 동시 연결·재연결·느린 클라이언트, Live Redis 데이터 경로 구분 | JVM thread/heap·Pod 메모리·Redis 메모리, 종료 시 HTTP 지표 |

HTTP 부하 발생은 k6 같은 스크립트 도구로, 실제 화면 회귀는 Playwright로 분리한다. 이번 작업은 부하테스트 결과를 제공하지 않는다. 로컬 결과에는 부하 발생기·앱·DB·관측기가 같은 자원을 쓴다는 제약을 남기고, 배포 전 테스트 서버에서 동일 스크립트를 별도 발생기로 다시 측정한다.
