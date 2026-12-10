#!/usr/bin/env python3
"""행동 로그 도착 확인(L6): 구매자 화면 → Catalog 수집 API → event_outbox → CDC → Kafka → ClickHouse raw.

독립 project(kafka-cdc-behavior-<고유 접미사>)에 PostgreSQL(catalog DB), Kafka, Connect, ClickHouse 를 띄운다.
Catalog 앱과 Frontend 는 호스트에서 직접 띄운다(README '행동 로그 도착 확인').

  up    스택 시작
  wire  Catalog Flyway 가 event_outbox 를 만든 뒤: CDC 역할, publication, 커넥터 등록, ClickHouse 스키마 적용
  wait  한 방문자의 기록이 raw 에 모두 도착할 때까지 기다리고, 행동 시각 → raw 도착까지 걸린 시간을 출력
  dup   같은 기록을 수집 API 로 다시 보내고, Kafka 에도 같은 메시지를 한 번 더 넣은 뒤 정제 뷰에서 1건인지 확인
  down  이 project 의 컨테이너와 볼륨 삭제
"""
import argparse
import json
from pathlib import Path
import sys
import time
import urllib.request

from outbox import connector_config, prepare_sql
from register import request
from smoke import ROOT, run, until

sys.path.insert(0, str(ROOT.parent.parent / "analytics" / "clickhouse"))
import apply as clickhouse  # noqa: E402

NAME, ROLE, DATABASE, TOPIC = "catalog-behavior-outbox", "catalog_behavior_cdc", "catalog", "catalog.behavior.v1"
PASSWORD = "cdc_replication_local"  # 이 독립 스택에서만 쓰는 로컬 값
LIMIT_MS = 5 * 60 * 1000  # L6 완료 기준: 화면 조작 뒤 5분 안에 raw


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["up", "wire", "wait", "dup", "down"])
    parser.add_argument("--project", required=True)
    parser.add_argument("--connect-url", default="http://127.0.0.1:18083")
    parser.add_argument("--catalog-url", default="http://127.0.0.1:8082", help="dup 에서 다시 보낼 Catalog 주소")
    parser.add_argument("--visitor-id", help="wait, dup 대상 방문자")
    parser.add_argument("--types", default="PAGE_VIEW,PRODUCT_DETAIL_VIEW,PURCHASE_CLICK", help="wait 가 기다릴 eventType")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--report", type=Path, help="결과 JSON 을 저장할 파일")
    args = parser.parse_args()
    if not args.project.startswith("kafka-cdc-behavior-"):
        parser.error("새 project 이름 kafka-cdc-behavior-<고유 접미사>를 쓴다")
    if args.command in ("wait", "dup") and not args.visitor_id:
        parser.error("--visitor-id 가 필요하다")
    compose = ["docker", "compose", "-p", args.project,
               "-f", str(ROOT / "docker-compose.yml"), "-f", str(ROOT / "behavior-e2e.compose.yml")]

    def dc(*command, **kwargs):
        return run(compose + list(command), **kwargs)

    def sql(statement, *env):
        extra = [arg for pair in env for arg in ("-e", pair)]
        return dc("exec", "-T", *extra, "postgres", "psql", "-X", "-v", "ON_ERROR_STOP=1",
                  "-U", "cdc_smoke", "-d", DATABASE, "-At", data=statement).strip()

    def ch(query):
        return dc("exec", "-T", "clickhouse", "clickhouse-client", "--multiquery", data=query).strip()

    def rows(query):
        return [json.loads(line) for line in ch(query + " FORMAT JSONEachRow").splitlines()]

    def quoted(value):
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"

    result = {"project": args.project, "command": args.command}
    if args.command == "up":
        dc("up", "-d", "--wait", "postgres", "kafka", "connect", "clickhouse", timeout=900)
        result["catalog_env"] = {
            "CATALOG_DATASOURCE_URL": "jdbc:postgresql://localhost:${CDC_POSTGRES_PORT:-15432}/catalog",
            "POSTGRES_USER": "cdc_smoke", "POSTGRES_PASSWORD": "cdc_smoke_local", "KAFKA_PORT": "${CDC_KAFKA_PORT:-39092}"}
    elif args.command == "wire":
        until(lambda: sql("SELECT to_regclass('public.event_outbox')") == "event_outbox", timeout=args.timeout)
        sql(prepare_sql(NAME, ROLE), "CDC_DATABASE_PASSWORD=" + PASSWORD)
        config = connector_config(NAME, DATABASE, ROLE, [TOPIC])
        config["database.password"] = PASSWORD
        until(lambda: request(args.connect_url, "/connector-plugins"), timeout=300)
        check = request(args.connect_url, "/connector-plugins/" + config["connector.class"] + "/config/validate", "PUT", config)
        assert check["error_count"] == 0, {c["definition"]["name"]: c["value"]["errors"] for c in check["configs"] if c["value"]["errors"]}
        request(args.connect_url, "/connectors/" + NAME + "/config", "PUT", config)

        def running():
            state = request(args.connect_url, "/connectors/" + NAME + "/status")
            if state["connector"]["state"] == "FAILED" or any(t["state"] == "FAILED" for t in state["tasks"]):
                raise SystemExit(json.dumps(state))
            return state["connector"]["state"] == "RUNNING" and state["tasks"] and all(t["state"] == "RUNNING" for t in state["tasks"])
        until(running)
        topics = clickhouse.read_topics(clickhouse.HERE / "topics.txt")
        assert TOPIC in topics, "analytics/clickhouse/topics.txt 에 " + TOPIC + " 이 없다"
        ch(clickhouse.render(topics, "kafka:9092"))
        result.update(connector="RUNNING", clickhouse_topics=topics)
    elif args.command == "wait":
        visitor, wanted = quoted(args.visitor_id), set(args.types.split(","))
        where = f"topic = '{TOPIC}' AND kafka_key = {visitor}"
        until(lambda: wanted <= {r["event_type"] for r in rows(f"SELECT DISTINCT event_type FROM analytics.events_raw WHERE {where}")},
              timeout=args.timeout)
        outbox = int(sql(f"SELECT count(*) FROM event_outbox WHERE topic = '{TOPIC}' AND message_key = {quoted(args.visitor_id)}"))
        until(lambda: int(ch(f"SELECT uniqExact(event_id) FROM analytics.events_raw WHERE {where}")) >= outbox, timeout=args.timeout)
        arrived = rows(f"SELECT event_id, event_type, JSONExtractString(message, 'payload', 'screen') AS screen, "
                       f"toString(occurred_at) AS acted, toString(received_at) AS arrived, "
                       f"dateDiff('millisecond', occurred_at, received_at) AS latency_ms "
                       f"FROM analytics.events_raw WHERE {where} ORDER BY occurred_at")
        slowest = max(r["latency_ms"] for r in arrived)
        dlq = int(ch(f"SELECT count() FROM analytics.events_dlq WHERE topic = '{TOPIC}'"))
        result.update(outbox_rows=outbox, raw_rows=len(arrived), max_latency_ms=slowest, dlq_rows=dlq, events=arrived)
        assert slowest <= LIMIT_MS and dlq == 0, result
    elif args.command == "dup":
        visitor = quoted(args.visitor_id)
        where = f"topic = '{TOPIC}' AND kafka_key = {visitor}"
        messages = [r["message"] for r in rows(f"SELECT any(message) AS message FROM analytics.events_raw WHERE {where} GROUP BY event_id")]
        assert messages, "raw 에 이 방문자의 기록이 없다. wait 를 먼저 실행한다"
        before = int(sql(f"SELECT count(*) FROM event_outbox WHERE message_key = {visitor}"))
        # 1) 앱 경로 중복: Frontend 재전송처럼 같은 eventId 묶음을 수집 API 로 다시 보낸다. 서버는 받은 것으로 세고 저장하지 않는다.
        events = []
        for message in messages:
            envelope = json.loads(message)
            fields = {k: v for k, v in envelope["payload"].items() if k not in ("memberId", "receivedAt") and v is not None}
            events.append({"eventId": envelope["eventId"], "eventType": envelope["eventType"],
                           "occurredAt": envelope["occurredAt"], **fields})
        body = json.dumps({"events": events}).encode()
        req = urllib.request.Request(args.catalog_url.rstrip("/") + "/v1/behavior-events", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as response:
            resend = {"status": response.status, "body": json.load(response)}
        after = int(sql(f"SELECT count(*) FROM event_outbox WHERE message_key = {visitor}"))
        # 2) 전달 경로 중복: Kafka 최소 한 번 전달을 흉내 내 같은 key, 같은 본문을 한 번 더 넣는다.
        target = json.loads(messages[0])["eventId"]
        dc("exec", "-T", "kafka", "/opt/kafka/bin/kafka-console-producer.sh", "--bootstrap-server", "kafka:9092",
           "--topic", TOPIC, "--property", "parse.key=true", "--property", "key.separator=\t",
           data=args.visitor_id + "\t" + messages[0] + "\n")
        until(lambda: int(ch(f"SELECT count() FROM analytics.events_raw WHERE event_id = {quoted(target)}")) == 2, timeout=args.timeout)
        time.sleep(10)  # 늦게 온 중복이 더 없는지 한 번 더 본다(수집 API 재전송이 새 행을 만들었다면 이때 보인다)
        raw_total = int(ch(f"SELECT count() FROM analytics.events_raw WHERE {where}"))
        clean = rows(f"SELECT event_id, count() AS rows FROM analytics.v_behavior_events "
                     f"WHERE visitor_id = {visitor} GROUP BY event_id ORDER BY event_id")
        result.update(resend=resend, outbox_before=before, outbox_after=after, kafka_duplicate_event_id=target,
                      raw_rows_for_event=int(ch(f"SELECT count() FROM analytics.events_raw WHERE event_id = {quoted(target)}")),
                      view_rows_for_event=int(ch(f"SELECT count() FROM analytics.v_behavior_events WHERE event_id = {quoted(target)}")),
                      raw_rows_for_visitor=raw_total, view_rows_for_visitor=len(clean),
                      view_max_rows_per_event=max(r["rows"] for r in clean))
        assert resend["status"] == 202 and resend["body"]["data"] == {"accepted": len(events), "rejected": 0}, result
        assert before == after == len(events), result
        assert result["raw_rows_for_event"] == 2 and result["view_rows_for_event"] == 1, result
        assert raw_total == len(events) + 1 and len(clean) == len(events) and result["view_max_rows_per_event"] == 1, result
    else:
        dc("down", "-v", "--remove-orphans", timeout=300)  # 이 project 가 만든 컨테이너, 네트워크, 볼륨만 지운다

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
