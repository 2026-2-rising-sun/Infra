#!/usr/bin/env bash
# 비즈니스 지표 합성 데이터 데모 스택 실행기. 데모 compose project(shoppinglive-business-demo)만 다룬다.
#   ./run.sh up        스택 기동 → DB 재생성 → Flyway 마이그레이션 → 합성 데이터 생성·적재 → 롤업·읽기 전용 계정 → URL 출력
#   ./run.sh load      DB 재생성부터 다시(스택은 그대로). SEED·START·END·MEMBERS 환경변수로 생성 옵션 변경
#   ./run.sh schema    DB 재생성 → 마이그레이션까지만(데이터 없음)
#   ./run.sh rollup    Grafana 롤업(bi 스키마)과 읽기 전용 권한만 다시 만든다
#   ./run.sh check     불변식·KPI 확인 (check.py)
#   ./run.sh panels    Grafana API 로 대시보드 패널 쿼리 전부 실행·시간 측정 (panels.py)
#   ./run.sh web       데모 DB 위에 redis·kafka·member·commercecore·live·모의 서버(catalog·쿠폰드롭·알림)·Frontend 를 띄운다
#                      (예정 방송을 넣고 상품 스냅샷을 뜬다. SKIP_BUILD=1 이면 jar 재빌드 생략)
#   ./run.sh web-check 홈·카테고리·상품·기획전·예정 방송·장바구니, 판매자 API·방송 소유자 확인 (web_check.py)
#   ./run.sh web-down  web 으로 띄운 프로세스와 redis·kafka 정리(Postgres·Grafana 는 유지)
#   ./run.sh down      데모 컨테이너 제거(볼륨 유지)
#   ./run.sh reset     데모 컨테이너·볼륨 제거 후 up
#   ./run.sh purge     데모 컨테이너·볼륨 제거
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
PROJECT=shoppinglive-business-demo
COMPOSE=(docker compose -p "$PROJECT" -f "$HERE/docker-compose.yml")
BACKEND_DIR="${BACKEND_DIR:-$HERE/../../../Backend}"
FRONTEND_DIR="${FRONTEND_DIR:-$HERE/../../../Frontend}"
DASHBOARD="$HERE/../../observability/local/dashboard-business.json"
READER_SQL="$HERE/../../observability/local/grafana-reader.sql"
ROLLUP_SQL="$HERE/../../observability/local/grafana-rollup.sql"
OUT="$HERE/out"
WEB="$OUT/web"
DBS=(member live commercecore payment)
export DEMO_PG_PORT="${DEMO_PG_PORT:-55432}" DEMO_GRAFANA_PORT="${DEMO_GRAFANA_PORT:-13300}"
export DEMO_PG_PASSWORD="${DEMO_PG_PASSWORD:-demo-only-password}"
export DEMO_READER_PASSWORD="${DEMO_READER_PASSWORD:-demo-reader-password}"
export DEMO_REDIS_PORT="${DEMO_REDIS_PORT:-56390}" DEMO_KAFKA_PORT="${DEMO_KAFKA_PORT:-39192}"
DEMO_WEB_PORT="${DEMO_WEB_PORT:-5183}"
# 모의 서버(web-mock.mjs) 포트. Vite 프록시를 이쪽으로 돌린다.
MOCK_CATALOG_PORT="${DEMO_CATALOG_PORT:-18082}" MOCK_GATEWAY_PORT="${DEMO_GATEWAY_PORT:-18083}" MOCK_NOTIFICATION_PORT="${DEMO_NOTIFICATION_PORT:-18085}"
# 프론트 dev 프록시(Frontend/scripts/services.ts)가 쓰는 서비스 기본 포트
SERVICES=(member:8081 commercecore:8083 live:8084)
MARKER=-Dshoppinglive.demo=business

die() { echo "오류: $*" >&2; exit 1; }

# 데모 project 가 아닌 곳에 쓰지 않도록 막는다. SQL 은 이 project 의 postgres 컨테이너(또는 그 컨테이너가 연 포트)에만 실행한다.
guard() {
  local name
  name="$("${COMPOSE[@]}" config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')"
  [ "$name" = "$PROJECT" ] || die "compose project 이름이 $PROJECT 가 아니다($name). 실행을 거부한다."
  local cid
  cid="$("${COMPOSE[@]}" ps -q postgres)"
  [ -n "$cid" ] || die "데모 postgres 컨테이너가 없다. ./run.sh up 으로 먼저 띄운다."
  local label
  label="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project" }}/{{ index .Config.Labels "shoppinglive.demo" }}' "$cid")"
  [ "$label" = "$PROJECT/business" ] || die "대상 컨테이너가 데모 스택이 아니다($label). 실행을 거부한다."
  local mapped
  mapped="$("${COMPOSE[@]}" port postgres 5432)"
  [ "$mapped" = "127.0.0.1:$DEMO_PG_PORT" ] || die "데모 postgres 포트가 다르다($mapped != 127.0.0.1:$DEMO_PG_PORT)."
}

psql_demo() { "${COMPOSE[@]}" exec -T postgres psql -X -q -U demo -v ON_ERROR_STOP=1 "$@"; }

wait_healthy() {
  for _ in $(seq 1 60); do
    if "${COMPOSE[@]}" exec -T postgres pg_isready -U demo -d demo >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  die "데모 postgres 가 준비되지 않았다."
}

find_java() {
  if [ -z "${JAVA_HOME:-}" ]; then
    JAVA_HOME="$(/usr/libexec/java_home -v 21 2>/dev/null || true)"
    [ -n "$JAVA_HOME" ] || JAVA_HOME="$(ls -d "$HOME"/Library/Java/JavaVirtualMachines/*21*/Contents/Home 2>/dev/null | head -1 || true)"
  fi
  [ -x "$JAVA_HOME/bin/java" ] || die "Java 21 을 찾지 못했다. JAVA_HOME 을 지정한다."
  export JAVA_HOME
}

build_jars() {
  find_java
  local tasks=()
  for service in "$@"; do tasks+=(":services:$service-service:bootJar"); done
  (cd "$BACKEND_DIR" && ./gradlew -q "${tasks[@]}")
}

jar_of() { echo "$BACKEND_DIR/services/$1-service/build/libs/$1-service-0.0.1-SNAPSHOT.jar"; }

recreate_dbs() {
  guard
  for db in "${DBS[@]}"; do
    psql_demo -d demo -c "DROP DATABASE IF EXISTS $db WITH (FORCE)" -c "CREATE DATABASE $db"
  done
}

# 서비스 jar 안의 Flyway 로 마이그레이션한다. 같은 DB 에 서비스를 띄워도 Flyway validate 가 통과한다.
apply_migrations() {
  guard
  [ -d "$BACKEND_DIR/services" ] || die "Backend 경로가 없다: $BACKEND_DIR (BACKEND_DIR 로 지정)"
  find_java
  local jar lib="$OUT/flyway-lib"
  jar="$(jar_of live)"
  [ -f "$jar" ] || build_jars live
  rm -rf "$lib" && mkdir -p "$lib"
  unzip -q -j "$jar" 'BOOT-INF/lib/*.jar' -d "$lib"
  local pairs=(
    "member:services/member-service/src/main/resources/db/migration"
    "live:services/live-service/src/main/resources/db/migration"
    "commercecore:services/commercecore-service/src/main/resources/db/migration"
    "payment:services/payment-service/src/main/resources/db/payment-migration"
  )
  ls "$BACKEND_DIR/services/live-service/src/main/resources/db/migration/" | grep -q '^V12__' \
    || die "Live V12(방송 소유자) 마이그레이션이 없다. broadcast.seller_id 가 있는 Backend 가 필요하다."
  for pair in "${pairs[@]}"; do
    local db="${pair%%:*}" dir="$BACKEND_DIR/${pair#*:}"
    "$JAVA_HOME/bin/java" -cp "$lib/*" "$HERE/Migrate.java" "jdbc:postgresql://127.0.0.1:${DEMO_PG_PORT}/$db" demo "$dir" \
      >"$OUT/flyway-$db.log" 2>&1 || { cat "$OUT/flyway-$db.log" >&2; die "$db 마이그레이션 실패"; }
    grep "^  " "$OUT/flyway-$db.log"
  done
  # 홈 광고 배너 테이블은 서비스 마이그레이션에 없는 데모 전용이다.
  psql_demo -d commercecore -f - < "$HERE/banners.sql" >/dev/null
  echo "  commercecore: 홈 광고 배너 테이블(데모 전용)"
}

load_tables() { # db tables(쉼표 구분)
  python3 "$HERE/generate.py" --out "$OUT" --emit "$1" --tables "$2" | psql_demo -d "$1" -f - >/dev/null
}

wait_all() { local pid failed=0; for pid in "$@"; do wait "$pid" || failed=1; done; [ "$failed" = 0 ] || die "적재 실패"; }

all_tables() { python3 -c "import sys; sys.path.insert(0, '$HERE'); import generate as g; print(','.join(g.LOAD_ORDER['$1']))"; }

generate_and_load() {
  guard
  mkdir -p "$OUT"
  local started=$SECONDS
  python3 "$HERE/generate.py" --seed "${SEED:-42}" ${START:+--start "$START"} ${END:+--end "$END"} ${MEMBERS:+--members "$MEMBERS"} --out "$OUT"
  echo "  생성 $((SECONDS - started))초, 파일 $(du -sh "$OUT/data" | cut -f1)"
  started=$SECONDS
  # 부모 행을 먼저 넣고, 큰 테이블은 나눠서 동시에 적재한다.
  load_tables live broadcast_thumbnail,broadcast,broadcast_product,broadcast_promotion
  local pids=()
  load_tables live viewer_watch_minute & pids+=($!)
  load_tables live broadcast_interaction & pids+=($!)
  load_tables live broadcast_chat,broadcast_member_like,broadcast_like_aggregate,broadcast_attributed_order,broadcast_window_order,broadcast_promotion_coupon_use & pids+=($!)
  for db in member commercecore payment; do
    load_tables "$db" "$(all_tables "$db")" & pids+=($!)
  done
  wait_all "${pids[@]}"
  echo "  적재 $((SECONDS - started))초"
  rm -rf "$OUT/data"   # 같은 옵션이면 다시 만들 수 있다. 약 2GB
  started=$SECONDS
  for db in "${DBS[@]}"; do psql_demo -d "$db" -c "VACUUM ANALYZE"; done
  echo "  VACUUM ANALYZE $((SECONDS - started))초"
}

# 읽기 전용 계정 → Grafana 롤업(bi 스키마) 생성·채우기
apply_rollup() {
  guard
  local started=$SECONDS
  { printf '\\set reader_password %s\n' "'$DEMO_READER_PASSWORD'"; cat "$READER_SQL"; } | psql_demo -d demo -f - >/dev/null
  psql_demo -d demo -f - < "$ROLLUP_SQL" >/dev/null
  psql_demo -d live -c "ANALYZE"
  echo "  읽기 전용 계정 sl_grafana_reader · 롤업 bi 적용 $((SECONDS - started))초"
}

print_url() {
  echo
  echo "Grafana : http://127.0.0.1:${DEMO_GRAFANA_PORT}/d/business  (익명 Viewer, 관리자 admin / \${DEMO_GRAFANA_ADMIN_PASSWORD:-demo-admin})"
  echo "대시보드: ShoppingLive Demo 폴더 > 06 · 비즈니스 지표  — 모든 데이터는 합성(synthetic)이다."
  echo "Postgres: 127.0.0.1:${DEMO_PG_PORT} (demo 계정, DB member·live·commercecore·payment)"
}

load_all() {
  local started=$SECONDS
  web_running && die "web 프로세스가 데모 DB 를 쓰고 있다. ./run.sh web-down 후 다시 적재한다."
  recreate_dbs
  apply_migrations
  generate_and_load
  apply_rollup
  echo "  전체 $((SECONDS - started))초"
}

# ---------------------------------------------------------------- web
listener() { lsof -nP -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null | head -1 || true; }

# PID 파일의 프로세스 그룹이 아직 이 데모가 띄운 것인지(재사용된 PID 가 아닌지) 명령행으로 확인한다.
owned_group() {
  local pgid="$1" commands
  commands="$(ps -A -o pgid= -o command= | awk -v g="$pgid" '$1 == g')"
  echo "$commands" | grep -q -e "shoppinglive.demo=business" -e "vite --host 127.0.0.1 --port $DEMO_WEB_PORT"
}

web_running() {
  local file
  for file in "$WEB"/*.pid; do
    [ -f "$file" ] || continue
    owned_group "$(cat "$file")" && return 0
  done
  return 1
}

wait_url() { # url 이름 pid 로그
  for _ in $(seq 1 180); do
    curl -fsS -m 2 "$1" >/dev/null 2>&1 && return 0
    kill -0 "$3" 2>/dev/null || { tail -40 "$4" >&2; die "$2 가 종료됐다. 로그: $4"; }
    sleep 1
  done
  tail -40 "$4" >&2
  die "$2 가 준비되지 않았다. 로그: $4"
}

web_up() {
  guard
  [ "$(psql_demo -d live -At -c 'SELECT COUNT(*) FROM broadcast')" -gt 0 ] || die "데모 데이터가 없다. ./run.sh up 을 먼저 실행한다."
  web_running && die "이미 떠 있다. ./run.sh web-down 후 다시 실행한다."
  [ -x "$FRONTEND_DIR/node_modules/.bin/vite" ] || die "Frontend 의존성이 없다: $FRONTEND_DIR 에서 npm ci 를 먼저 실행한다."
  local entry
  for entry in "${SERVICES[@]}" "frontend:$DEMO_WEB_PORT" "mock-catalog:$MOCK_CATALOG_PORT" "mock-gateway:$MOCK_GATEWAY_PORT" \
    "mock-notification:$MOCK_NOTIFICATION_PORT"; do
    [ -z "$(listener "${entry#*:}")" ] \
      || die "포트 ${entry#*:}(${entry%%:*})를 다른 프로세스가 쓰고 있다: $(ps -o command= -p "$(listener "${entry#*:}")" | cut -c1-160)"
  done
  find_java
  if [ "${SKIP_BUILD:-0}" != 1 ]; then
    echo "  Backend jar 빌드"
    build_jars member commercecore live
  fi
  "${COMPOSE[@]}" --profile web up -d redis kafka
  "${COMPOSE[@]}" --profile web up --exit-code-from kafka-init kafka-init >/dev/null 2>&1 || die "Kafka 토픽 생성 실패"
  local auth="$BACKEND_DIR/build/local/business-demo-auth"
  if [ ! -f "$auth/env.json" ]; then
    (cd "$BACKEND_DIR" && node scripts/local/auth-env.cjs create --access-ttl PT1H --refresh-ttl P1D --out "$auth" >/dev/null)
  fi
  mkdir -p "$WEB/logs"
  # 예정 방송 갱신과 상품 스냅샷(모의 서버 입력). 재고·가격 변경은 다음 web 실행에 반영된다.
  python3 "$HERE/web_data.py" --out "$WEB/catalog.json"
  local name port pid
  set -m   # 서비스마다 프로세스 그룹을 따로 만들어 web-down 이 그룹째 끝낸다.
  for entry in "${SERVICES[@]}"; do
    name="${entry%%:*}" port="${entry#*:}"
    (
      cd "$BACKEND_DIR"
      export POSTGRES_PORT="$DEMO_PG_PORT" POSTGRES_USER=demo POSTGRES_PASSWORD="$DEMO_PG_PASSWORD"
      export KAFKA_PORT="$DEMO_KAFKA_PORT" REDIS_PORT="$DEMO_REDIS_PORT" COMMERCECORE_IMAGE_DIR="$OUT/images"
      exec node scripts/local/auth-env.cjs exec "$name" --env "$auth/env.json" -- \
        "$JAVA_HOME/bin/java" "$MARKER" -Xmx768m -jar "$(jar_of "$name")" --spring.profiles.active=local --server.address=127.0.0.1
    ) >"$WEB/logs/$name.log" 2>&1 </dev/null &
    pid=$!
    echo "$pid" >"$WEB/$name.pid"
  done
  node "$HERE/web-mock.mjs" "$MARKER" --frontend="$FRONTEND_DIR" --catalog="$WEB/catalog.json" --core-port=8083 \
    --catalog-port="$MOCK_CATALOG_PORT" --gateway-port="$MOCK_GATEWAY_PORT" --notification-port="$MOCK_NOTIFICATION_PORT" \
    >"$WEB/logs/mock.log" 2>&1 </dev/null &
  echo $! >"$WEB/mock.pid"
  (
    cd "$FRONTEND_DIR"
    export CATALOG_URL="http://127.0.0.1:$MOCK_CATALOG_PORT" COMMERCECORE_URL="http://127.0.0.1:$MOCK_GATEWAY_PORT"
    export NOTIFICATION_URL="http://127.0.0.1:$MOCK_NOTIFICATION_PORT"
    exec ./node_modules/.bin/vite --host 127.0.0.1 --port "$DEMO_WEB_PORT" --strictPort
  ) >"$WEB/logs/frontend.log" 2>&1 </dev/null &
  echo $! >"$WEB/frontend.pid"
  set +m
  for entry in "${SERVICES[@]}"; do
    name="${entry%%:*}" port="${entry#*:}"
    wait_url "http://127.0.0.1:$port/actuator/health/readiness" "$name" "$(cat "$WEB/$name.pid")" "$WEB/logs/$name.log"
    echo "  $name: 127.0.0.1:$port 준비"
  done
  wait_url "http://127.0.0.1:$MOCK_CATALOG_PORT/health" mock "$(cat "$WEB/mock.pid")" "$WEB/logs/mock.log"
  wait_url "http://127.0.0.1:$DEMO_WEB_PORT/" frontend "$(cat "$WEB/frontend.pid")" "$WEB/logs/frontend.log"
  echo
  echo "웹      : http://127.0.0.1:${DEMO_WEB_PORT}  — 로컬 테스트 판매자 seller@local.test (비밀번호는 Member LocalTestAccounts 규칙) → 판매자 콘솔 > 방송통계"
  echo "로그    : $WEB/logs/   정리: ./run.sh web-down"
}

web_down() {
  local file pgid
  for file in "$WEB"/*.pid; do
    [ -f "$file" ] || continue
    pgid="$(cat "$file")"
    if owned_group "$pgid"; then
      kill -TERM -- "-$pgid" 2>/dev/null || true
      for _ in $(seq 1 30); do owned_group "$pgid" || break; sleep 1; done
      if owned_group "$pgid"; then kill -KILL -- "-$pgid" 2>/dev/null || true; fi
      echo "  $(basename "$file" .pid) 종료"
    fi
    rm -f "$file"
  done
  "${COMPOSE[@]}" --profile web rm -s -f kafka-init kafka redis >/dev/null 2>&1 || true
}

case "${1:-up}" in
  up)
    [ -f "$DASHBOARD" ] || die "대시보드 파일이 없다: $DASHBOARD"
    "${COMPOSE[@]}" up -d postgres grafana
    wait_healthy
    load_all
    print_url
    ;;
  load) wait_healthy; load_all; print_url ;;
  schema) wait_healthy; recreate_dbs; apply_migrations ;;
  rollup) wait_healthy; apply_rollup ;;
  check) guard; python3 "$HERE/check.py" ;;
  panels) guard; shift; python3 "$HERE/panels.py" "$@" ;;
  web) web_up ;;
  web-check) python3 "$HERE/web_check.py" "http://127.0.0.1:$DEMO_WEB_PORT" ;;
  web-down) web_down ;;
  down) web_down; "${COMPOSE[@]}" --profile web down ;;
  purge) web_down; "${COMPOSE[@]}" --profile web down -v ;;
  reset) web_down; "${COMPOSE[@]}" --profile web down -v; "$0" up ;;
  url) print_url ;;
  *) die "알 수 없는 명령: $1 (up|load|schema|rollup|check|panels|web|web-check|web-down|down|reset|purge|url)" ;;
esac
