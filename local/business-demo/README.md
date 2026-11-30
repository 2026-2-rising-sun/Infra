# business-demo

실사용자가 없는 상태에서 **전체 서비스 Grafana**(`06 · 비즈니스 지표`)와 **판매자 콘솔 방송통계**를 대규모 합성 데이터로 보는 **격리된 데모 스택**이다.

> **모든 데이터는 합성(synthetic)이다.** 실제 회원·주문·결제가 아니다. 합성 회원은 로그인할 수 없다. 비율의 절대값으로 실제 서비스를 판단하지 않는다.

## 구성

| 파일 | 역할 |
|---|---|
| `generate.py` | 결정적 합성 데이터 생성기(표준 라이브러리만). 테이블별 COPY 파일, `--emit <db>`로 적재 SQL |
| `banners.sql` | 홈 광고 배너(브랜드 광고 상단·하단, Today's Brand 기획전 배너) 노출·클릭 테이블. 서비스에 수집이 없어 데모만 만든다 |
| `Migrate.java` | 서비스 bootJar의 Flyway로 서비스 마이그레이션 적용(서비스 기동 시 validate 통과) |
| `docker-compose.yml` | project `shoppinglive-business-demo`: Postgres 16 + Grafana 12.1.1, profile `web`의 Redis·Kafka |
| `run.sh` | 적재·확인·웹 실행 |
| `check.py` | 불변식(방송 소유자 포함) + KPI 요약 |
| `panels.py` | Grafana HTTP API로 모든 패널 쿼리 실행·시간 측정(변수 치환 포함, 선택 4가지) |
| `web_check.py` | 웹 실행 뒤 비로그인 화면 API, 회원 장바구니 → 주문 직전, 판매자 API, 남의 방송 접근 404·목록 제외 확인 |
| `web_data.py` | `web` 실행 직전: 상품·쿠폰 스냅샷, 앞으로 7일 예정 방송 14개(멱등) |
| `web-mock.mjs` | Backend 에 없는 화면 API 모의 서버(`Frontend/scripts` 모의 모듈 재사용) |
| `test_generate.py` | 단위 테스트(DB 불필요, 약 30초) |
| `grafana/` | 데모 데이터소스(`pg-live`·`pg-commercecore`·`pg-payment`)와 대시보드 프로비저닝 |

대시보드 JSON과 롤업 SQL은 `observability/local/` 원본을 그대로 쓴다.

## 필요한 것

| 항목 | 조건 |
|---|---|
| Docker | 메모리 8GB 권장 |
| 디스크 | 약 12GB 여유(DB 약 3.8GB, WAL 포함 데이터 볼륨 약 8GB, 적재 중 임시 파일 약 2GB) |
| 메모리(생성기) | 최대 약 1.7GB |
| Python | 3.9 이상 |
| Java 21 | `JAVA_HOME`(없으면 `/usr/libexec/java_home -v 21`) |
| Node(`web`) | 22.18 이상(`Frontend/scripts`의 TypeScript를 바로 실행) |
| Backend | `../../../Backend`(`BACKEND_DIR`로 지정). Live `V12__broadcast_owner.sql`(`broadcast.seller_id`) 필요 |
| Frontend(`web`) | `../../../Frontend`(`FRONTEND_DIR`), `npm ci` 완료 상태 |

## 실행

`local/business-demo/`에서 실행한다.

| 명령 | 동작 |
|---|---|
| `./run.sh up` | Postgres·Grafana 기동 + 마이그레이션 + 생성·적재 + 롤업(약 3~4분) |
| `./run.sh load` | DB를 지우고 다시 적재. `SEED`·`MEMBERS`·`START`·`END` |
| `MEMBERS=20000 ./run.sh load` | 10% 규모(시청 규모도 회원 수에 비례) |
| `./run.sh rollup` | 롤업과 읽기 전용 권한만 다시 만들기 |
| `./run.sh check` | 불변식·KPI(실패 시 종료 코드 1) |
| `./run.sh panels` | 패널 쿼리 전부(오류·빈 결과 시 종료 코드 1) |
| `./run.sh web` | 웹 실행. `SKIP_BUILD=1`이면 jar 재빌드 생략 |
| `./run.sh web-check` | 화면 API(비로그인·회원·판매자)·방송 소유자 접근 확인 |
| `./run.sh web-down` | 웹 프로세스·Redis·Kafka 정리(Postgres·Grafana 유지) |
| `./run.sh down` / `purge` / `reset` | 컨테이너 제거 / 볼륨까지 제거 / 제거 후 `up` |
| `python3 -m unittest test_generate` | 단위 테스트 |

| 화면 | 주소 |
|---|---|
| Grafana | `http://127.0.0.1:13300/d/business` (익명 Viewer, 관리자 `admin` / `demo-admin`) |
| 웹 | `http://127.0.0.1:5183` → `seller@local.test`(Member 로컬 테스트 계정) → 판매자 콘솔 > 방송통계. 일반 회원은 `user@local.test` |

판매자 페르소나: `seller@local.test` 는 스킨케어 브랜드 **수분결** 담당자다. 뷰티 상품 24종을 팔고, 기간 동안 라이브를 11번 했다(약 2주 간격 저녁 정기 라이브 8번, 11/21 브랜드 데이 대형 1번, 11/26·11/28). 홈 브랜드 광고의 수분결과 같은 브랜드다.

대시보드 기본 구간은 `now-30d`다. 데이터 기간(2026-08-01~11-28) 밖의 날짜에 열면 시간 범위를 데이터 기간으로 옮긴다.

## 격리

| 항목 | 데모 | 팀 스택(건드리지 않음) |
|---|---|---|
| compose project | `shoppinglive-business-demo` | `shoppinglive-local`, kind `shoppinglive-dev` |
| Postgres | `127.0.0.1:55432` (`DEMO_PG_PORT`) | 5432 |
| Grafana | `127.0.0.1:13300` (`DEMO_GRAFANA_PORT`) | kind 안 |
| Redis / Kafka | `127.0.0.1:56390` / `39192` | 6379 / 29092 |
| Frontend dev | `127.0.0.1:5183` (`DEMO_WEB_PORT`) | 5173·5174 |
| 모의 서버 | `127.0.0.1:18082`(catalog)·`18083`(commercecore 앞단)·`18085`(notification) | |
| 서비스 | **8081·8083·8084**(프론트 프록시 기본값). 점유돼 있으면 `web`이 실패하고 알려 준다 | 같은 포트라 동시에 띄울 수 없다 |
| 인증정보 | `Backend/build/local/business-demo-auth/`(git ignore) | |
| 가드 | SQL은 이 project의 postgres(라벨 `shoppinglive.demo=business`, 포트 일치)에만 | |

## 웹에서 무엇이 모의인지

Vite 프록시의 `catalog`·`commercecore`·`notification`만 모의 서버로 돌린다. `member`·`live`는 실제 서비스에 바로 붙는다.
실제 catalog+Elasticsearch는 띄우지 않는다(main 화면이 쓰는 기획전·선착순 쿠폰·브랜드·세부분류·만족도가 Backend에 없다).

| 화면 기능 | 실제/모의 | 내용 |
|---|---|---|
| 로그인·회원 | 실제 member | |
| 방송·채팅·시청 수집·판매자 콘솔 통계 | 실제 live | 예정 방송 14개는 `web_data.py`가 넣은 합성 행 |
| 장바구니·주문서·내 쿠폰·주문 내역·판매자 상품·상품 이미지 | 실제 commercecore | 앞단 모의 서버가 그대로 전달 |
| 상품 목록·검색·상세·purchase-check | **모의 catalog** | 상품 ID·이름·가격·재고·판매상태·분류·이미지는 Core DB 스냅샷. 검색은 부분 문자열 |
| 브랜드·세부분류·정가·만족도·무료배송·배송 종류·조회 수 | **꾸민 값** | 상품 ID·이름으로 정한 값. 옵션·라이브 할인은 넣지 않는다(주문 금액과 같게) |
| 랭킹순(정렬 생략) | **모의** | 판매 수량(실제)·만족도(꾸밈)를 섞은 점수. 계약의 기본값(최신순)과 다르고 Frontend 모의 서버와 같다 |
| 상품 쿠폰 | **모의 catalog** | Core `coupon_definition` 스냅샷 중 지금 발급 기간인 것. 합성 데이터의 쿠폰은 모두 끝나 비어 있다(세일 화면도 비어 있음) |
| 기획전 | **모의** | 문구는 Frontend 모의 정의, 상품은 실제. 채울 수 없는 묶음·기획전은 뺀다 |
| 선착순 쿠폰 | **모의** | 목록과 그 쿠폰(9001~9003) 받기만. 받은 쿠폰은 내 쿠폰·주문서에 나오지 않는다. 다른 쿠폰 받기는 실제 |
| 알림(안 읽음·신청·목록) | **모의 notification** | 신청 상태는 모의 서버가 켜진 동안만. 알림은 오지 않는다 |
| 결제 | 없음 | payment 서비스를 띄우지 않는다. 주문서 확인까지 |

| 스냅샷·예정 방송 규칙 | 내용 |
|---|---|
| 상품 변경 반영 | 가격·재고·상품 등록은 다음 `web` 실행에 반영(주문 금액 검증은 항상 실제 Core) |
| 예정 방송 | `request_key` `syn-up-1..14`. 실행할 때마다 앞으로 7일(12·20시)로 일정 갱신, `seller@local.test` 2개 |
| 통계 영향 | 시작 전 방송이라 판매자 통계·롤업·Grafana·`check.py` 수치에 들어가지 않는다 |

## 규모(seed 42, 회원 200,000)

| 항목 | 값 |
|---|---|
| 회원 / 판매자 / 상품 | 200,000(+비회원 브라우저) / 30 / 600(7 카테고리) |
| 방송 | 188개(`seller@local.test` 11), 대형 7개(월 1~2회) |
| 시청 세션(방송×브라우저) | 888,618 |
| 최대 동시 시청자 | 37,230(대형 방송 7개 모두 3만 이상) |
| `viewer_watch_minute` / `broadcast_interaction` | 약 1,240만 / 520만 |
| 채팅 / 좋아요 행 | 약 46만 / 11만 |
| 결제 묶음 / 주문 항목 | 약 9.7만 / 10.5만 |
| DB 크기 | Live 약 3.3GB, 그 외 약 0.4GB |
| 시간(Apple Silicon, Docker 10 CPU·8GB) | 생성 30초, 적재 1.5~2분, 롤업 15초, 전체 2분 20초~3분 |

## 시나리오

| 페르소나 | 행동 |
|---|---|
| 알림 충성 고객 | 알림 신청(일부 해제·재신청) → 시작 2분 안 입장 → 길게 시청, 채팅·좋아요 많음 |
| 지나가는 비회원 | 1분 안에 이탈 |
| 쿠폰 대기형 | 쿠폰이 열리기 직전 입장 → 발급 → 쿠폰 대상 상품 2개 담기 |
| 채팅·좋아요 참여형 | 채팅·좋아요·공유 많음 |
| 비교 구매형 | 여러 상품 상세를 본 뒤 구매 |
| 결제 실패 후 재시도 | 거절의 45%(장애일 60%)가 새 주문서 |
| 늦은 구매 | 구매의 16%는 1~23시간 뒤(귀속), 6%는 24시간 뒤(귀속 안 됨) |
| 시청 없이 방송 시간 구매 | 방송 상품을 시청 없이 결제(상품 총 거래에만) |

| 드러나는 관계 | 확인 |
|---|---|
| 오래 볼수록, 채팅할수록, 알림 신청자일수록 전환 높음 | `check.py`, 관계 분석 패널 |
| 쿠폰 사용 주문의 객단가가 큼 | 〃 |
| 요일·시작 시각(11·14·17·20·21시)별 전환·시청 차이 | 요일 × 시각 패널 |
| 월 +12.5% 성장, 토요일 +30%, 10/15 "프리미엄 집중" 캠페인, 11/10 카드사 장애 | 기존 패널 |

## 합성 표식

| 대상 | 표식 |
|---|---|
| 회원·판매자·브라우저·쿠폰 UUID | `5e5e5e5e-` 접두. 예외: `user@local.test`·`seller@local.test`의 고정 ID |
| 결제 묶음 번호 / Payment `order_ref` | `SYN-PG-<uuid>` |
| 주문 번호 | `SYN-OD-yyyyMMdd-NNNNNN` |
| 방송·프로모션 `request_key` | `syn-b-N`, `syn-p-N` |
| 방송 제목·상품명·쿠폰명·닉네임 | 표식 없음(화면에 그대로 보여 실제 쇼핑몰처럼 쓴다) |
| 회원 이메일 | `syn-N@synthetic.invalid`, 비밀번호 해시 `!synthetic-no-login` |

## 알려진 한계

| 한계 | 내용 |
|---|---|
| 적재 범위 | 지표·화면이 읽는 테이블만 채운다. outbox·원장·장바구니·`payment_delivery_request`·Catalog·Notification은 비운다 |
| 웹에서 안 되는 것 | 결제(payment 서비스 없음), 실제 검색 색인, 알림 발송 |
| 예정 방송 조작 | 데모 웹에서 예정 방송을 시작하거나 알림을 누르면 롤업과 원본이 어긋나 `check`가 실패할 수 있다(`rollup` 또는 `load`) |
| 웹 실행 중 변화 | commercecore 스케줄러가 처리 기한이 지난 결과 불명 결제 2건을 `COMPENSATION_PENDING`으로 바꾼다(`check`는 이 전이를 허용). 그 밖에 `check`가 깨지면 `load` |
| 영상 | 방송 영상 URL은 가짜, IVS는 stub |
| 시각 기준 | 2026-11-28 23:59 KST 스냅숏 |
| 방송 편성 | 모든 방송에 소유 판매자(`broadcast.seller_id`)가 있고 연결 상품은 모두 소유자 것(공동 방송·소유자 없는 기존 방송 없음). LIVE 상태 방송 없음(모두 ENDED) |
| 쿠폰 | 정액만(1,000~10,000원) |
| 늦은 승인 보상·PG 부분 취소 | 생성하지 않는다 |
| DB 설정 | 데모 Postgres는 `shared_buffers=512MB`, `work_mem=16MB`, `shm_size=512MB`. 조회 시간은 운영 DB 성능을 뜻하지 않는다 |
| 규모 축소 | `MEMBERS`를 줄이면 시청 규모가 비례해 줄고 "3만 명" 검사는 비율로 바뀐다 |
