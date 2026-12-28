#!/usr/bin/env bash
# 샘플 데이터가 들어간 로컬 쇼핑몰 전체(미들웨어 + Backend 앱 6개 + 샘플 데이터 + Frontend)를 한 번에 띄우고 내린다.
#   local/demo.sh up      # 띄우기 (처음 실행은 빌드·이미지 받기로 10분 이상 걸린다)
#   local/demo.sh down    # 앱과 컨테이너 내리기 (데이터 볼륨은 남긴다)
#   local/demo.sh reset   # 볼륨까지 지우기. 다음 up 에서 샘플 데이터를 처음부터 다시 넣는다
# 세 저장소를 같은 폴더에 clone 했다고 가정한다(Backend·Frontend·Infra). 다르면 BACKEND_DIR·FRONTEND_DIR 로 지정한다.
set -euo pipefail

INFRA_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND_DIR="$(cd "${BACKEND_DIR:-$INFRA_DIR/../Backend}" && pwd)"
FRONTEND_DIR="$(cd "${FRONTEND_DIR:-$INFRA_DIR/../Frontend}" && pwd)"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
STATE="$INFRA_DIR/local/.demo"
APPS=(member catalog commercecore payment notification analytics)
PORTS=(8081 8082 8083 8086 8085 8087)
# 개발용 로컬 볼륨과 섞이지 않게 별도 Compose 프로젝트(볼륨)를 쓴다. 기존 볼륨의 비밀번호가 달라 앱이 DB 인증에 실패하는 것을 막는다
COMPOSE=(docker compose -p shoppinglive-demo --env-file "$INFRA_DIR/local/.env" -f "$INFRA_DIR/local/docker-compose.yml" --profile analytics)

stop_processes() {
  for pid_file in "$STATE"/*.pid; do
    [ -e "$pid_file" ] || continue
    pkill -P "$(cat "$pid_file")" 2>/dev/null || true  # npm·인증 래퍼 아래의 vite·java 까지 끈다
    kill "$(cat "$pid_file")" 2>/dev/null || true
    rm -f "$pid_file"
  done
}

case "${1:-}" in
  down) stop_processes; "${COMPOSE[@]}" down; exit 0 ;;
  reset) stop_processes; "${COMPOSE[@]}" down -v; exit 0 ;;
  up) ;;
  *) echo "사용법: local/demo.sh up|down|reset"; exit 1 ;;
esac

for tool in docker java node npm python3 curl; do
  command -v "$tool" >/dev/null || { echo "필요한 도구가 없습니다: $tool (Docker, Java 21, Node, Python 3)"; exit 1; }
done
# 컨테이너 이름이 고정돼 있어, 다른 Compose 프로젝트로 띄운 같은 스택이 남아 있으면(멈춰 있어도) 이름이 겹친다
conflict="$(docker ps -a --format '{{.Label "com.docker.compose.project"}} {{.Names}}' \
  | grep -E ' shoppinglive-(postgres|redis|kafka|toss-mock|pg-mock2|elasticsearch|clickhouse|grafana)$' | grep -v '^shoppinglive-demo ' || true)"
if [ -n "$conflict" ]; then
  printf '이미 있는 로컬 스택과 컨테이너 이름이 겹칩니다(프로젝트, 컨테이너):\n%s\n' "$conflict"
  echo "먼저 내린 뒤 다시 실행하세요. 볼륨은 남습니다: docker compose -p <프로젝트> -f local/docker-compose.yml --profile '*' down"
  exit 1
fi
mkdir -p "$STATE"

# 1. 로컬 설정 파일: 없으면 예시에서 만들고 비밀번호 자리에 로컬 전용 값을 넣는다
if [ ! -f "$INFRA_DIR/local/.env" ]; then
  sed 's/<set-a-local-password>/localdemo/' "$INFRA_DIR/local/.env.example" > "$INFRA_DIR/local/.env"
  echo "local/.env 를 만들었습니다(로컬 전용 비밀번호 localdemo)."
fi
if grep -q '^[^#]*=<set-a-local-password>' "$INFRA_DIR/local/.env"; then
  echo "local/.env 의 <set-a-local-password> 자리에 로컬 전용 비밀번호를 채운 뒤 다시 실행하세요."; exit 1
fi
set -a; . "$INFRA_DIR/local/.env"; set +a

# 앱 포트를 다른 프로세스가 쓰고 있으면 앱은 뜨지 못하는데 기동 대기는 그쪽 응답을 보고 넘어간다.
# 오래 걸리는 빌드 전에 먼저 확인한다. 이미 떠 있는 demo 앱(up 을 다시 실행한 경우)은 건너뛴다
require_free_port() {  # <앱> <포트>
  if [ -f "$STATE/$1.pid" ] && kill -0 "$(cat "$STATE/$1.pid")" 2>/dev/null; then return 0; fi
  (exec 3<>"/dev/tcp/127.0.0.1/$2") 2>/dev/null || return 0
  echo "$1 앱이 쓸 $2 포트를 다른 프로세스가 쓰고 있습니다. 그 프로세스를 끝낸 뒤 다시 실행하세요(확인: lsof -nP -iTCP:$2 -sTCP:LISTEN)."
  exit 1
}
for i in "${!APPS[@]}"; do require_free_port "${APPS[$i]}" "${PORTS[$i]}"; done
require_free_port frontend "$FRONTEND_PORT"

# 2. 미들웨어(PostgreSQL·Kafka·Redis·Elasticsearch·가짜 PG·ClickHouse)
# 처음 기동하는 ClickHouse 는 초기화가 길어 상태 검사 한도를 넘길 수 있어 한 번 더 기다린다
"${COMPOSE[@]}" up -d --wait || "${COMPOSE[@]}" up -d --wait

# 3. Backend 서비스 간 인증 정보와 실행 파일
cd "$BACKEND_DIR"
[ -f build/local/msa-auth/env.json ] || node scripts/local/auth-env.cjs create --access-ttl PT4H --refresh-ttl P1D --out build/local/msa-auth
./gradlew -q $(printf ':services:%s-service:bootJar ' "${APPS[@]}")

# 4. 매출 분석용 ClickHouse 테이블·계정 (다시 실행해도 같다)
ANALYTICS_CATALOG_SERVICE_TOKEN="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["env"]["ANALYTICS_CATALOG_SERVICE_TOKEN"])' build/local/msa-auth/env.json)" \
  python3 "$INFRA_DIR/analytics/clickhouse/apply.py" --local --apply

# 5. Backend 앱 6개. 로그는 local/.demo/<앱>.log
CLICKHOUSE_API_PASSWORD="${CLICKHOUSE_API_PASSWORD:-changeme}"  # 예전 .env 에 없으면 Compose 와 같은 기본값
export POSTGRES_PORT REDIS_PORT KAFKA_PORT POSTGRES_USER POSTGRES_PASSWORD CLICKHOUSE_API_PASSWORD
export PAYMENT_PG_MOCK2_BASE_URL="http://localhost:${PG_MOCK2_PORT:-59081}" PAYMENT_PG_MOCK2_SECRET_KEY=local-mock-secret
export CATALOG_RANKING_CRON='0 * * * * *'
# .env 에서 검색·가짜 토스 포트를 바꾸면 컨테이너만 바뀌므로 앱에도 같은 주소를 넘긴다
export CATALOG_ELASTICSEARCH_URIS="http://localhost:${ELASTICSEARCH_PORT:-9200}"
for i in "${!APPS[@]}"; do
  app="${APPS[$i]}"
  [ -f "$STATE/$app.pid" ] && kill -0 "$(cat "$STATE/$app.pid")" 2>/dev/null && continue
  require_free_port "$app" "${PORTS[$i]}"  # 빌드하는 사이에 잡혔을 수 있어 띄우기 직전에 다시 본다
  args=(--spring.profiles.active=local)
  # Payment local 프로필은 가짜 토스 주소를 localhost:59080 으로 고정해 둔다. 실행 인자로 덮어쓴다
  if [ "$app" = payment ]; then args+=("--payment.toss.base-url=http://localhost:${TOSS_MOCK_PORT:-59080}"); fi
  nohup node scripts/local/auth-env.cjs exec "$app" --env build/local/msa-auth/env.json -- \
    java -jar "services/$app-service/build/libs/$app-service-0.0.1-SNAPSHOT.jar" "${args[@]}" \
    > "$STATE/$app.log" 2>&1 &
  echo $! > "$STATE/$app.pid"
done
for i in "${!APPS[@]}"; do
  app="${APPS[$i]}"; ready=
  printf '%s 기동 대기' "$app"
  for _ in $(seq 1 90); do
    kill -0 "$(cat "$STATE/$app.pid")" 2>/dev/null || break
    # /actuator/health 는 앱에 따라 인증이 필요해 떠 있어도 401·403 이다. 모든 앱이 공개하는 readiness 로 확인한다
    [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORTS[$i]}/actuator/health/readiness")" = 200 ] && { ready=1; break; }
    printf '.'; sleep 2
  done
  echo
  [ -n "$ready" ] || { echo "${app} 앱이 뜨지 않았습니다. 로그를 확인하세요: local/.demo/$app.log"; exit 1; }
done

# 6. 샘플 데이터(판매자 10곳·상품 42개·쿠폰·주문). 이미 있으면 늘지 않는다
python3 "$INFRA_DIR/local/sample/seed.py"

# 7. Frontend. 결제창 대신 가짜 토스의 결제 인증 대역(59080)을 쓴다
cd "$FRONTEND_DIR"
[ -d node_modules ] || npm ci
if ! [ -f "$STATE/frontend.pid" ] || ! kill -0 "$(cat "$STATE/frontend.pid")" 2>/dev/null; then
  require_free_port frontend "$FRONTEND_PORT"
  VITE_TRACKING_ENABLED=true VITE_PG_AUTH_DOUBLE_URL="http://127.0.0.1:${TOSS_MOCK_PORT:-59080}" \
    nohup npm run dev:api -- --host 127.0.0.1 --port "$FRONTEND_PORT" --strictPort > "$STATE/frontend.log" 2>&1 &
  echo $! > "$STATE/frontend.pid"
fi

cat <<EOF

준비됐습니다: http://127.0.0.1:$FRONTEND_PORT
  구매자  user@local.test / user
  판매자  seller@local.test / seller   (seller2 ~ seller10 도 같은 규칙, 판매자 이름 = 브랜드)
결제는 결제창 없이 바로 승인됩니다(가짜 토스). 랭킹은 1~2분 뒤 채워집니다.
내리기: local/demo.sh down    처음부터 다시: local/demo.sh reset && local/demo.sh up
EOF
