# local

Backend 로컬 미들웨어의 공통 실행 원본이다. PostgreSQL·Redis·Kafka·토픽 선언·CDC·가짜 PG(토스·MOCK_2)와 테스트용 DB·Redis를 이곳에서 관리한다. Backend 서비스는 호스트에서 직접 실행한다. Backend의 별도 미들웨어 Compose는 제거하며 서비스별 DB 분리는 유지한다([Backend #388](https://github.com/2026-2-rising-sun/Backend/issues/388), [Infra #62](https://github.com/2026-2-rising-sun/Infra/issues/62)).

다음 명령은 Infra 저장소 루트에서 실행한다. `.env` 복사는 최초 한 번만 수행하고 기존 설정을 덮어쓰지 않는다.

```sh
cp local/.env.example local/.env     # 비밀번호 등 값 채우기
docker compose --env-file local/.env -f local/docker-compose.yml up -d --wait
docker compose --env-file local/.env -f local/docker-compose.yml ps
```

내리기: `down`은 PostgreSQL·Redis 등의 이름 있는 볼륨을 남기고, `down -v`는 볼륨까지 삭제한다. 기본 Kafka에는 데이터 볼륨이 없어 컨테이너를 다시 만들면 메시지와 offset을 잃는다.

## 구성

| 컴포넌트 | 이미지 | 호스트 포트 |
|---|---|---|
| PostgreSQL | `postgres:16-alpine` | 5432 |
| Redis | `redis:7-alpine` | 6379 |
| 회귀 전용 Redis (`tests` 프로필) | `redis:7-alpine` | 56379 (loopback) |
| Kafka (KRaft, Zookeeper 없음) | `apache/kafka:4.0.0` | 29092 |
| 가짜 토스페이먼츠 (WireMock) | `shoppinglive/toss-mock:3.13.2` (로컬 빌드) | 59080 (loopback) |
| 가짜 2차 PG MOCK_2 (WireMock) | `shoppinglive/toss-mock:3.13.2` (로컬 빌드, 매핑 공유) | 59081 (loopback) |
| Elasticsearch + Nori (단일 노드) | `shoppinglive/elasticsearch-nori:8.18.8` (로컬 빌드) | 9200 (loopback) |

Elasticsearch 이미지는 `elasticsearch/Dockerfile`로 공식 8.18.8 이미지에 한국어 분석기 `analysis-nori`를 설치해 만든다. 처음 `up` 할 때 자동으로 빌드한다. 버전은 Backend catalog-service의 Elasticsearch 클라이언트와 맞춘다. 로컬 전용이라 보안을 껐고, 색인 데이터는 `elasticsearch-data` 볼륨에 남는다.

Kafka 토픽은 `init/kafka/topics.tsv`와 `kafka-init`이 명시적으로 생성한다. 기존 알림·Live 토픽과 auto-create는 유지한다. Core Outbox CDC용 Connect는 선택 `cdc` 프로필이며 [구성·독립 검증·복구 절차](cdc/README.md)를 따른다. 독립 smoke는 기본 스택과 다른 project/포트/DB/볼륨을 사용한다.

## 데이터 보존과 설정 적용

이 Compose의 PostgreSQL은 `postgres-data` 볼륨을 사용한다. logical WAL 옵션 때문에 컨테이너를 재생성하더라도 같은 project·볼륨을 유지해야 기존 DB를 이어 쓸 수 있다. 적용 전 대상 볼륨과 백업·복원 가능 여부를 확인하고, DB를 추가하려고 `down -v`를 실행하지 않는다. 기존 볼륨에는 아래의 [빠진 DB만 생성하는 절차](#서비스별-db-생성)를 사용한다.

[개발 Kubernetes PostgreSQL](../k8s/README.md)은 이 Compose와 다르다. `Recreate` 전략과 Pod 수명의 임시 볼륨 `emptyDir`를 사용하므로, args·env 변경을 적용해 Pod가 교체되면 기존 DB 데이터와 복제 slot/WAL을 잃을 수 있다. 적용 전에 데이터 보존 필요성과 백업·복원 계획을 소유자와 확인한다. init 스크립트가 DB 이름을 다시 만드는 것은 업무 데이터 복구가 아니다.

Infra #58과 [Backend #379](https://github.com/2026-2-rising-sun/Backend/pull/379)의 병합만으로 실행 환경의 CDC가 활성화되지는 않는다. 실제 연결 전에는 [스키마·relay 제외·초기 적재와 connector 등록 순서](cdc/README.md#core-db와-connector-등록)를 확인한다. 이 안내는 실제 배포나 운영 연동 완료 기록이 아니다.

## 외부 서비스 Mock

외부 서비스 대신 응답하는 가짜 서버다. 기본 `up` 에 함께 뜬다. 응답 정의는 `mocks/<이름>/mappings/` 에 둔다.

### 토스페이먼츠 (`toss-mock`, `localhost:59080`)

Backend payment-service 를 `local` 프로필로 띄우면 결제 승인을 실제 토스 대신 여기로 보낸다. 실제 토스 테스트 환경은 Backend 를 `local,toss-real` 프로필로 띄울 때만 쓴다.

브라우저 결제 인증도 여기서 흉내 낸다. Frontend 를 `VITE_PG_AUTH_DOUBLE_URL=http://127.0.0.1:59080` 으로 띄우면 결제창 대신 `POST /fixture/authentications` 가 항상 인증 성공과 `pk-ok-<uuid>` 결제 키를 돌려주고(CORS 허용), 이어지는 승인은 위 S1 시나리오로 성공한다. 응답 정의는 `mocks/toss/mappings/auth-double.json` 이다.

| 승인 요청의 paymentKey (`pk-<시나리오>` 또는 `pk-<시나리오>-<아무값>`) | 응답 (orderId·금액은 요청 값, `pk-mismatch` 금액만 1) |
|---|---|
| 아래 시나리오 키가 아닌 값 | 요청한 orderId·금액으로 승인(DONE) |
| `pk-ok` / `pk-decline` / `pk-retry` | 승인 / 거절(403) / 승인 |
| `pk-slow` | 12초 뒤 승인 |
| `pk-5xx` | 승인 500. 요청한 orderId·금액을 DONE 상태로 저장해 이후 조회·취소는 승인된 결제로 응답 |
| `pk-mismatch` | 금액 1로 승인 → Backend 가 보상 취소, 이후 조회에 취소 내역 반영 |

시나리오 키는 `pk-<시나리오>`(예: `pk-slow`)와 `pk-<시나리오>-<아무값>`(예: `pk-slow-<uuid>`)이 모두 맞는다. Payment DB는 paymentKey가 유일해야 하므로 실제 Core·Payment를 거치는 반복 실행에는 `pk-<시나리오>-<uuid>`를 쓴다. 승인 응답과 저장 상태의 paymentKey·orderId·금액은 요청 값을 따른다(`pk-mismatch`의 금액만 1로 고정). 시나리오별 순서와 기대 결과는 Backend `services/payment-service/local/README.md` 에 있다. 요청 기록은 `curl localhost:59080/__admin/requests` 로 보고 `curl -X DELETE localhost:59080/__admin/requests` 로 지운다. 응답 정의를 바꿨다면 `docker compose -f local/docker-compose.yml restart toss-mock`.

일반 키의 승인·조회·취소는 WireMock state extension에 결제별 상태를 보관한다. 부분 취소는 잔액을 줄이고 내역을 누적하며 금액 없는 취소는 남은 잔액을 취소한다. 같은 `Idempotency-Key`의 취소는 처음 응답을 재생한다. 이미 전액 취소한 결제는 400, 존재하지 않는 결제는 404다. 위 시나리오 매핑은 일반 매핑보다 우선한다. Dockerfile은 Maven Central에서 고정 버전 확장을 받아 이미지에 넣는다.

이 Mock의 상태는 메모리에만 있어 재시작하면 사라진다. Compose는 확장 기본값인 3600초를 명시하며 마지막 쓰기부터 해당 시간이 지나면 컨텍스트가 만료된다. 동시 취소는 읽기와 갱신이 원자적이지 않아 잔액 갱신을 유실할 수 있으며 같은 멱등 키의 동시 요청도 두 번 반영될 수 있다. 요청값 검증이나 실제 토스 API의 모든 오류는 구현하지 않았으므로 유효한 금액과 단순 문자열을 사용하는 로컬 개발용이다. 같은 paymentKey를 재승인하면 이전 취소 목록이 남을 수 있으므로 새 키를 사용한다. `pk-5xx` 조회도 이 컨테이너가 받은 승인 요청의 저장 상태를 읽으므로, 승인 없이 조회하거나 재시작·만료 뒤 조회하면 404다.

장애를 주입하려면 WireMock admin API에 우선순위 1의 503 stub을 추가하고, 실험 후 응답의 `id`로 삭제한다. 지연된 오류는 `response`에 `"fixedDelayMilliseconds":12000`을 추가한다.

```sh
curl -X POST localhost:59080/__admin/mappings -H 'Content-Type: application/json' -d '{"priority":1,"request":{"method":"GET","urlPath":"/v1/payments/pk-fault"},"response":{"status":503}}'
curl -X DELETE localhost:59080/__admin/mappings/<반환된-id>
```

확장 호환 버전 사용을 위해 WireMock 3.9.1에서 3.13.2로 올렸다. Dockerfile을 변경한 뒤에는 `docker compose -f local/docker-compose.yml up -d --build toss-mock pg-mock2`으로 이미지를 다시 빌드한다. Mock 회귀 검사는 `python3 tests/local/toss-state-smoke.py`로 실행하며, 다른 주소는 `TOSS_MOCK_URL`로 지정한다.

### 2차 PG MOCK_2 (`pg-mock2`, `localhost:59081`)

Backend #400(PG 서킷 브레이커와 2차 PG 라우팅)을 로컬에서 확인하기 위한 별도 WireMock 컨테이너다. `toss-mock`과 같은 이미지(`shoppinglive/toss-mock:3.13.2`, state extension 포함)와 매핑 디렉터리(`local/mocks/toss/`)를 읽기 전용으로 공유하므로 승인·조회·취소·없는 결제 조회(404 `NOT_FOUND_PAYMENT`)·시나리오 키가 모두 동일하게 동작한다. 컨테이너가 분리돼 있어 결제 상태와 런타임 장애 스텁은 서로 섞이지 않는다.

- Payment 설정 키: `payment.pg.mock2.base-url`, `payment.pg.mock2.secret-key` (Backend #452 / PR #459). `local` 프로필이 `localhost:59081`을 자동으로 호출하지 않으므로, MOCK_2 빈을 활성화하려면 두 값을 **모두** 명시해야 한다(한쪽만 설정하면 기동 실패). `local/.env`는 Compose 전용이라 Payment에 자동 전달되지 않으므로, Payment 실행 셸에서 `export`(또는 실행 명령 앞에 함께 지정)로 전달한다. WireMock은 `Authorization` 헤더 값을 검증하지 않으므로 토스 Mock과 같은 비어 있지 않은 테스트 키 문자열(예: `local-mock-secret`)을 넣는다.
  ```sh
  export PAYMENT_PG_MOCK2_BASE_URL=http://localhost:59081
  export PAYMENT_PG_MOCK2_SECRET_KEY=local-mock-secret
  ```
- 요청 기록: `curl localhost:59081/__admin/requests` / 초기화: `curl -X DELETE localhost:59081/__admin/requests`
- 매핑 변경 반영: `docker compose -f local/docker-compose.yml restart toss-mock pg-mock2`
- 회귀 검사: `TOSS_MOCK_URL=http://127.0.0.1:59081 python3 tests/local/toss-state-smoke.py`

#### 한쪽 PG에만 장애(503) 주입·해제

WireMock admin API에 우선순위 1(`priority: 1`) 스텁을 추가하면 `toss.json`의 모든 매핑(우선순위 3~20)보다 먼저 맞아 `/v1/payments/*` 요청(승인·조회·취소·시험 조회)에만 503을 돌려준다. `/__admin/*` 경로는 영향받지 않는다. 아래 예시는 토스 Mock(`59080`)에만 장애를 주입하고 `pg-mock2`(`59081`)는 정상으로 두는 절차다. MOCK_2에만 주입하려면 포트를 `59081`로 바꾼다. 지연된 오류를 재현하려면 `response`에 `"fixedDelayMilliseconds":12000`을 추가한다.

```sh
# 1. 토스 Mock(59080)에만 503 장애 주입 (MOCK_2 59081은 영향 없음)
FAULT_ID=$(curl -sS -X POST http://localhost:59080/__admin/mappings \
  -H 'Content-Type: application/json' \
  -d '{"priority":1,"request":{"method":"ANY","urlPathPattern":"/v1/payments/.*"},"response":{"status":503,"headers":{"Content-Type":"application/json"},"jsonBody":{"code":"SERVICE_UNAVAILABLE","message":"fault injected"}}}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')

# 2. 주입한 스텁만 삭제해 장애 해제
curl -sS -X DELETE "http://localhost:59080/__admin/mappings/${FAULT_ID}"

# (선택) 런타임에 추가한 매핑 전체를 파일 매핑(toss.json) 상태로 초기화
curl -sS -X POST http://localhost:59080/__admin/mappings/reset
```

## 확인용 관리 UI (`tools` 프로필)

기본 `up` 에는 포함되지 않는다. Kafka 토픽이나 Redis 키를 눈으로 볼 때만 띄운다.

```sh
docker compose -f local/docker-compose.yml --profile tools up -d
```

| 도구 | 이미지 | 주소 |
|---|---|---|
| Kafka UI | `kafbat/kafka-ui:v1.5.0` | http://localhost:8090 |
| Redis Insight | `redis/redisinsight:3.8.0` | http://localhost:5540 |

- Kafka UI 는 `shoppinglive-local` 클러스터로 자동 연결된다.
- Redis Insight 는 처음 한 번 "Add Redis database" 에서 **Host `redis`, Port `6379`** 로 등록한다. `localhost` 가 아니다. 등록 정보는 볼륨에 남는다.
- 인증을 켜지 않았으므로 로컬에서만 쓴다.

내릴 때 `--profile tools` 를 빼고 `down` 하면 이 두 컨테이너는 남는다. 같이 내리려면 `--profile tools down`.

## 비즈니스 지표 (`analytics` 프로필)

기본 `up` 에는 포함되지 않는다. Kafka 이벤트를 ClickHouse에 쌓아 Grafana와 Backend analytics-service의 판매자 지표로 볼 때 띄운다.

```sh
docker compose --env-file local/.env -f local/docker-compose.yml --profile analytics up -d --wait
# 테이블, Kafka 적재, 지표 뷰, 읽기 계정을 만든다. 정의를 바꿨을 때도 다시 실행한다.
ANALYTICS_CATALOG_SERVICE_TOKEN="$(jq -r .env.ANALYTICS_CATALOG_SERVICE_TOKEN <Backend>/build/local/msa-auth/env.json)" \
  python3 analytics/clickhouse/apply.py --local --apply
```

| 컴포넌트 | 이미지 | 주소 |
|---|---|---|
| ClickHouse | `clickhouse/clickhouse-server:26.8` | http://localhost:8123 (loopback) |
| Grafana | `grafana/grafana:12.1.1` + ClickHouse 플러그인 | http://localhost:3300 (loopback) |

- `local/.env`에 `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_GRAFANA_PASSWORD`, `CLICKHOUSE_API_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`를 채운다. 읽기 계정 비밀번호를 바꿨으면 컨테이너를 다시 만들고 `apply.py`를 다시 실행한다.
- Grafana는 로그인 없이 볼 수 있고(Viewer) `ShoppingLive` 폴더에 비즈니스 대시보드 9개가 있다. 플러그인은 처음 뜰 때 grafana.com에서 받는다.
- analytics-service는 `analytics_api_reader`와 `CLICKHOUSE_API_PASSWORD`로 붙는다. 연결값은 Backend 로컬 안내를 따른다.
- 상품 분류는 호스트에서 실행한 Catalog(8082)를 읽는다. 토큰 없이 적용했거나 Catalog가 꺼져 있으면 카테고리 패널만 오류가 난다.
- raw는 `clickhouse-data` 볼륨에 남는다. 기본 Kafka는 컨테이너를 다시 만들면 메시지를 잃으므로 raw를 Kafka에서 다시 채울 수 없다.
- Kafka 컨테이너를 다시 만들면 ClickHouse의 Kafka 소비자가 사라진 파티션을 기다리며 멈춘다. 적재가 멈췄으면 `docker restart shoppinglive-clickhouse`로 다시 붙인다. 적재는 발행 뒤 10~15초쯤 걸린다.
- 뷰 정의와 확인 쿼리는 [ClickHouse 적재](../analytics/clickhouse/README.md)에 있다.

## 로컬 통합 환경 실행 절차

한 번에 띄우려면 `local/demo.sh up`을 쓴다. 아래는 같은 환경을 단계별로 직접 띄우는 방법이다.

한 PC에서 쇼핑 → 결제 → 환불 → 판매자 매출 분석을 이어서 확인하는 절차다. 미들웨어는 Compose, Backend 앱과 Frontend(Vite)는 호스트에서 실행한다. `local/team`(kind)은 쓰지 않는다. 빈 환경(새 볼륨)에서 아래 순서로 실행해 확인했다.

1. 미들웨어와 ClickHouse. `clickhouse`는 `kafka-init`이 토픽을 만든 뒤에 뜬다.

   ```sh
   docker compose --env-file local/.env -f local/docker-compose.yml --profile analytics up -d --wait
   ANALYTICS_CATALOG_SERVICE_TOKEN="$(jq -r .env.ANALYTICS_CATALOG_SERVICE_TOKEN <Backend>/build/local/msa-auth/env.json)" \
     python3 analytics/clickhouse/apply.py --local --apply
   ```

2. Backend 앱 6개(Member 8081, Catalog 8082, CommerceCore 8083, Notification 8085, Payment 8086, Analytics 8087)를 [Backend 로컬 안내](https://github.com/2026-2-rising-sun/Backend/blob/dev/scripts/local/README.md)대로 실행하되 아래 값을 맞춘다. Live(8084)는 쇼핑·결제·매출 분석에 필요 없다.

   | 환경 변수 | 값 | 이유 |
   |---|---|---|
   | `CLICKHOUSE_API_PASSWORD` | `local/.env`의 같은 이름 값. 비워 두면 Compose 기본 `changeme` | Backend 기본값은 빈 값이라 다르면 매출 분석이 503이다 |
   | `MEMBER_LOCAL_TEST_ACCOUNTS_ENABLED` | `true` (Member 기본값) | 구매자 `user@local.test`와 판매자 `seller@local.test`~`seller10@local.test` 10명(로그인 ID가 곧 비밀번호). 판매자 이름이 브랜드명이다 |
   | `CATALOG_RANKING_CRON` | `0 * * * * *` | 랭킹 재계산을 매시 5분에서 매분으로 줄인다(환경 변수로 바뀌는 것을 로그로 확인했다). 조회수 집계(flush)는 기본 1분 |
   | `PAYMENT_PG_MOCK2_BASE_URL`, `PAYMENT_PG_MOCK2_SECRET_KEY` | `http://localhost:59081`, `local-mock-secret` | 토스 장애 때 고르는 2차 가짜 PG(MOCK_2). 없으면 대체 결제를 확인할 수 없다 |

   이미 쓰던 로컬 DB라면 Member DB(`members` 테이블)를 초기화하거나 새 DB로 시작해야 판매자 이름(=브랜드명)이 반영된다. 기존 회원 이름은 바뀌지 않는다. 이전 Core·Catalog 볼륨도 그대로 쓰지 말고 새 볼륨(`docker compose -p <새 이름> ...`)으로 시작한다. 컨테이너 이름이 고정돼 있어 기존 스택을 `docker compose -f local/docker-compose.yml --profile '*' down`으로 먼저 내려야 한다(볼륨은 남는다).

3. Frontend: `VITE_TRACKING_ENABLED=true VITE_PG_AUTH_DOUBLE_URL=http://127.0.0.1:59080 npm run dev:api`. 행동 기록 전송을 켜야 랭킹이 쌓인다(Backend#533). `VITE_PG_AUTH_DOUBLE_URL`은 결제창 대신 가짜 토스의 결제 인증 대역(`POST /fixture/authentications`, `mocks/toss/mappings/auth-double.json`)을 쓰게 해서, 브라우저에서 결제하기를 누르면 바로 인증·승인까지 끝난다(항상 성공, 결제 키 `pk-ok-<uuid>`). 이 값이 없으면 결제 단계에서 "테스트 인증 대역에 연결하지 못했어요"가 난다.
4. 샘플 데이터: `python3 local/sample/seed.py`. 판매자 10곳의 상품 42개([표](sample/products.md), 사진은 Unsplash·Pexels 무료 사진이고 출처를 표에 적었다), 쿠폰 4개, 결제 완료 주문 6건을 공개 API로 넣는다. 사진 URL을 받아 올리므로 인터넷이 필요하다. 상품이 ON_SALE이 될 때까지 기다린다. 서버 목록을 이름으로 대조하고 멱등 키는 `uuid5`라서 다시 실행해도 상품·쿠폰·주문이 늘지 않는다(상세 조회만 더 쌓인다). 주소는 `MEMBER_URL`·`CATALOG_URL`·`CORE_URL`로 바꾼다. 이미 등록된 상품의 설명은 바뀌지 않는다. 새 설명을 반영하려면 볼륨을 초기화하고 다시 시드한다.
5. 확인: 랭킹은 시드 1~2분 뒤 `curl 'localhost:8082/v1/products?sort=RANKING'`에 반영된다. 매출 분석은 판매자로 로그인해 `localhost:8087/v1/seller/sales-summary?from=<오늘>&to=<오늘>`이 200이면 된다(`sku-rankings`, `coupon-performance`도 같다). 주문은 Kafka로 ClickHouse에 쌓여 몇 초 뒤 보인다.

## Backend 연결 정보

아래 포트·계정은 Backend local 프로필의 기본 연결값과 맞춘다. Infra `local/.env`를 변경했다면 앱을 실행할 셸에도 같은 값을 전달한다. Compose의 `.env`는 호스트에서 실행한 Java 앱의 환경변수를 자동으로 설정하지 않는다. Backend 앱·인증 실행 명령은 [Backend 로컬 안내](https://github.com/2026-2-rising-sun/Backend/blob/dev/scripts/local/README.md)를 따른다.

| 서비스 | DB 이름 | 로컬 실행 포트 |
|---|---|---|
| member-service | `member` | 8081 |
| catalog-service | `catalog` | 8082 |
| commercecore-service | `commercecore` | 8083 |
| live-service | `live` | 8084 |
| notification-service | `notification` | 8085 |
| payment-service | `payment` | 8086 |
| analytics-service | 없음 (Kafka와 ClickHouse만 사용) | 8087 |

`shopping`·`commerce`는 서비스 분리 전 Backend 커밋(shopping-service·commerce-service)용으로 남겨 둔다.

- JDBC URL: `jdbc:postgresql://localhost:5432/<db>` (계정은 모든 DB 공통, `.env` 의 `POSTGRES_USER`/`POSTGRES_PASSWORD`)
- Redis: `localhost:6379`
- Kafka bootstrap servers: `localhost:29092`
  컨테이너 **안에서** 붙을 때는 `kafka:9092` 다. 리스너가 둘로 나뉘어 있다.
- Elasticsearch: `http://localhost:9200` (아이디, 비밀번호 없음)
  catalog-service는 `CATALOG_ELASTICSEARCH_URIS`로 이 주소를 받으며 기본값이 같다. Backend ES 테스트는 `CATALOG_TEST_ES_URL=http://localhost:9200 ./gradlew :services:catalog-service:elasticsearchTest`로 돌린다. 이 테스트는 `products_*` 인덱스를 지우므로 로컬에서 색인한 데이터도 사라진다.

Nori가 설치됐는지는 아래처럼 확인한다.

```sh
curl -s 'localhost:9200/_cat/plugins?v'          # analysis-nori 가 보여야 한다
curl -s -H 'Content-Type: application/json' localhost:9200/_analyze \
  -d '{"analyzer":"nori","text":"무선 블루투스 이어폰을 할인합니다"}'
```

> 서비스별 포트 8081~8087 은 여러 서비스를 한 호스트에 동시에 띄울 때 충돌을 피하기 위한 것이다.
> 쿠버네티스에서는 파드마다 주소가 달라 전부 8080 을 쓴다 (`k8s/README.md` 참고).

## 서비스별 DB 생성

`init/postgres/01-create-databases.sh`는 `POSTGRES_MULTIPLE_DATABASES` 목록을 읽어 빠진 DB만 만든다. 이미 있는 DB·소유자·테이블은 바꾸지 않는다. 새 볼륨에서는 PostgreSQL entrypoint가 자동 실행하며, 기존 볼륨은 아래처럼 수동 실행한다.

기존 `local/.env`의 `POSTGRES_MULTIPLE_DATABASES`를 최신 `local/.env.example`의 목록과 맞춘다. 기존 업무 DB 이름을 제거하지 않고 필요한 서비스·테스트 DB를 추가한다. 컨테이너 설정을 반영할 때 project 이름·기존 볼륨·계정은 유지한다.

```bash
docker compose --env-file local/.env -f local/docker-compose.yml up -d --wait postgres
docker compose --env-file local/.env -f local/docker-compose.yml exec -T postgres \
  bash /docker-entrypoint-initdb.d/01-create-databases.sh
```

이 명령은 반복 실행할 수 있다. 기존 계정을 `.env`에서 바꾸는 것만으로 PostgreSQL의 실제 계정·비밀번호가 바뀌지는 않는다. DB를 추가하려고 `down -v`를 사용하지 않는다.

## PostgreSQL·Redis 회귀 환경

업무 DB와 별개로 `member_test`, `catalog_test`, `commercecore_test`, `payment_test`, `live_test`, `notification_test`를 초기화한다. 병렬 작업은 `catalog_product_test`, `commercecore_product_test`, `commercecore_payment_test`, `payment_execution_test` 등 서로 다른 DB를 지정한다. 같은 DB를 대상으로 초기화하는 테스트를 동시에 실행하지 않는다.

Backend 테스트에는 서비스별 테스트 DB URL·사용자·비밀번호를 넘긴다. 예를 들어 Core는 `COMMERCECORE_TEST_POSTGRES_URL=jdbc:postgresql://localhost:5432/commercecore_test`와 `COMMERCECORE_TEST_POSTGRES_USER`, `COMMERCECORE_TEST_POSTGRES_PASSWORD`를 사용한다. 계정·포트는 `local/.env`와 맞추며 업무 DB를 테스트 URL로 사용하지 않는다. 다른 서비스의 실행 조건은 [Backend 도구 안내](https://github.com/2026-2-rising-sun/Backend/blob/dev/docs/guides/tooling.md#postgresqlredis-환경)에 있다.

Redis 회귀는 앱과 다른 인스턴스를 사용한다.

```sh
# Infra 저장소 루트
docker compose --env-file local/.env -f local/docker-compose.yml --profile tests up -d --wait redis-test
```

Backend 루트에서는 `LIVE_REDIS_TEST=1 LIVE_REDIS_PORT=56379 ./gradlew :services:live-service:redisTest`를 실행한다. 포트를 바꾸면 `REDIS_TEST_PORT`와 `LIVE_REDIS_PORT`를 함께 맞춘다. 테스트 Redis에는 업무 키를 저장하지 않는다.

## 기존 Backend 스택에서 전환

기존 Backend 격리 스택을 사용했다면 연결된 앱을 중지하고 DB URL·계정·Kafka·Redis 환경변수를 위 연결값으로 바꾼다. Payment의 `.env`도 확인한다. 기존 Backend 볼륨의 데이터는 자동 이전하지 않으며, 필요한 데이터 확인·백업 후 별도로 이행한다. 이전 스택·볼륨을 이 절차에서 자동 삭제하지 않는다.

테스트를 별도 환경에서 반복할 때도 미들웨어 원본은 Infra 구성을 사용한다. [CDC 독립 검증](cdc/README.md)의 project·포트·DB·브로커는 기본 앱 환경과 구분한다. CDC smoke fixture 전달과 실제 Core 앱 → CDC → Catalog 반영 성공은 서로 다른 검증이다.
