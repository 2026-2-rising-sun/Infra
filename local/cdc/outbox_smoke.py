#!/usr/bin/env python3
"""outbox.py로 만든 서비스별 CDC가 Core가 아닌 DB에서도 동작하는지 독립 스택에서 확인한다.

새 project 이름(kafka-cdc-smoke-<고유 접미사>)에서만 실행한다. 스택과 데이터는 확인용으로 남긴다.
Backend 앱, 실제 서비스 DB는 쓰지 않는다.
"""
import argparse
import json
from pathlib import Path
import uuid

from outbox import connector_config, prepare_sql
from register import request
from smoke import ROOT, run, until

DATABASE = "cdc_smoke"  # Core(commercecore)가 아닌 DB
OTHER = "infra.cdc-other.v1"
PASSWORD = "cdc_replication_local"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--connect-url", default="http://127.0.0.1:18083")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--name", default="infra-smoke-outbox")
    parser.add_argument("--role", default="infra_smoke_cdc")
    parser.add_argument("--topic", default="infra.cdc-smoke.v1")
    parser.add_argument("--schema", type=Path, default=ROOT / "smoke-schema.sql",
                        help="event_outbox 를 만드는 SQL. 서비스의 실제 Flyway 마이그레이션을 줄 수 있다")
    args = parser.parse_args()
    NAME, ROLE, TARGET = args.name, args.role, args.topic
    if not args.project.startswith("kafka-cdc-smoke-"):
        parser.error("새 project 이름 kafka-cdc-smoke-<고유 접미사>를 쓴다")
    compose = ["docker", "compose", "-p", args.project, "-f", str(ROOT / "docker-compose.yml")]
    checks = []

    def checked(name, detail=None):
        checks.append({"name": name, "detail": detail})
        print("PASS", name, flush=True)

    def dc(*command, **kwargs):
        return run(compose + list(command), **kwargs)

    def sql(statement, *env):
        extra = [arg for pair in env for arg in ("-e", pair)]
        return dc("exec", "-T", *extra, "postgres", "psql", "-X", "-v", "ON_ERROR_STOP=1",
                  "-U", "cdc_smoke", "-d", DATABASE, "-At", data=statement)

    def kafka(script, *arguments):
        return dc("exec", "-T", "kafka", "/opt/kafka/bin/" + script, "--bootstrap-server", "kafka:9092", *arguments)

    def offsets(topic):
        rows = kafka("kafka-get-offsets.sh", "--topic", topic).splitlines()
        return sum(int(line.rsplit(":", 1)[1]) for line in rows if line.startswith(topic + ":"))

    def running():
        state = request(args.connect_url, "/connectors/" + NAME + "/status")
        if state["connector"]["state"] == "FAILED" or any(t["state"] == "FAILED" for t in state["tasks"]):
            raise RuntimeError(json.dumps(state))
        return state["connector"]["state"] == "RUNNING" and state["tasks"] and all(t["state"] == "RUNNING" for t in state["tasks"])

    expected = []

    def insert(topic):
        event_id, key = str(uuid.uuid4()), "smoke:" + uuid.uuid4().hex[:8]
        payload = json.dumps({"eventId": event_id, "eventType": "InfraOutboxSmoke", "payload": {"label": "한글"}},
                             ensure_ascii=False, separators=(", ", ": "))
        values = ",".join("'" + v.replace("'", "''") + "'" for v in [event_id, "InfraOutboxSmoke", topic, key, payload])
        sql(f"INSERT INTO public.event_outbox(event_id,event_type,topic,message_key,payload,created_at) VALUES ({values},now());")
        if topic == TARGET:
            expected.append((event_id, key, payload))

    dc("config", "--quiet")
    assert not dc("ps", "-q", "postgres").strip(), "이미 실행 중인 project다. 새 이름을 쓴다"
    dc("up", "-d", "--build", "--wait", "postgres", "kafka", "connect", timeout=900)
    checked("독립 Compose 스택 시작")

    sql(args.schema.read_text())
    sql(prepare_sql(NAME, ROLE), "CDC_DATABASE_PASSWORD=" + PASSWORD)
    publication = sql(f"SHOW wal_level; SELECT puballtables,pubinsert,pubupdate,pubdelete FROM pg_publication WHERE pubname='{NAME.replace('-', '_')}';")
    assert publication.split() == ["logical", "f|t|f|f"], publication
    checked("Core가 아닌 DB에 전용 역할과 INSERT만 보내는 단일 테이블 publication 준비", publication)

    for topic in (TARGET, OTHER):
        kafka("kafka-topics.sh", "--create", "--if-not-exists", "--topic", topic, "--partitions", "1", "--replication-factor", "1")
    insert(TARGET)  # 등록 전 행은 최초 snapshot으로 나가야 한다
    insert(OTHER)

    config = connector_config(NAME, DATABASE, ROLE, [TARGET])
    config["database.password"] = PASSWORD
    until(lambda: request(args.connect_url, "/connector-plugins"), timeout=300)
    result = request(args.connect_url, "/connector-plugins/" + config["connector.class"] + "/config/validate", "PUT", config)
    assert result["error_count"] == 0, {c["definition"]["name"]: c["value"]["errors"] for c in result["configs"] if c["value"]["errors"]}
    request(args.connect_url, "/connectors/" + NAME + "/config", "PUT", config)
    until(running)
    until(lambda: offsets(TARGET) == 1)
    checked("등록과 최초 snapshot이 대상 행 1건만 보냄")

    insert(TARGET)
    insert(OTHER)
    sql("UPDATE event_outbox SET attempts = attempts + 1; DELETE FROM event_outbox WHERE topic = '" + OTHER + "';")
    insert(TARGET)  # 뒤따르는 대상 행을 WAL 경계로 삼아, 시간만 기다리는 검사가 되지 않게 한다
    until(lambda: offsets(TARGET) == 3)
    assert offsets(OTHER) == 0
    checked("테스트 테이블 INSERT가 대상 토픽에 도착하고, 다른 토픽 행과 UPDATE, DELETE는 나가지 않음")

    messages = kafka("kafka-console-consumer.sh", "--topic", TARGET, "--from-beginning",
                     "--group", args.project + "-verify-" + uuid.uuid4().hex, "--max-messages", "3",
                     "--timeout-ms", "30000", "--property", "print.headers=true", "--property", "print.key=true")
    records = {}
    for line in messages.splitlines():
        if "InfraOutboxSmoke" in line:
            headers, key, value = line.split("\t", 2)
            records[json.loads(value)["eventId"]] = (headers, key, value)
    assert len(records) == 3, messages
    for event_id, key, payload in expected:
        headers, actual_key, actual_payload = records[event_id]
        assert actual_key == key and actual_payload == payload, (actual_key, actual_payload)
        assert "eventId:" + event_id in headers and "eventType:InfraOutboxSmoke" in headers, headers
    checked("key, 봉투 원문(UTF-8), eventId와 eventType 헤더가 그대로 전달됨", {"records": len(records)})

    summary = {"project": args.project, "checks_passed": len(checks), "failed": 0, "skipped": 0, "checks": checks,
               "scope": "Infra 독립 스택의 테스트 테이블만. Backend 앱과 실제 서비스 DB는 검증하지 않음"}
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
