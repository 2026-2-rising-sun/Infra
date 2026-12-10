#!/usr/bin/env python3
"""서비스 DB의 event_outbox에서 정한 토픽의 INSERT만 Kafka로 보내는 CDC 설정을 만든다.

Core Catalog 커넥터(connector.json)와 같은 Filter → EventRouter 구성을 쓰고,
서비스마다 커넥터 이름, DB, 전용 역할, slot, publication, 보낼 토픽만 바꾼다.

  python3 local/cdc/outbox.py sql --name catalog-behavior-outbox --role catalog_behavior_cdc
  python3 local/cdc/outbox.py register --name catalog-behavior-outbox --database catalog \
      --role catalog_behavior_cdc --topic catalog.behavior.v1 --validate-only
"""
import argparse
import json
import os
from pathlib import Path
import re

from register import request

ROOT = Path(__file__).resolve().parent
NAME = re.compile(r"^[a-z][a-z0-9-]{2,40}$")
IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
TOPIC = re.compile(r"^[a-z][a-z0-9.-]{2,120}$")
BASE_NAME = "core-catalog-outbox"


def _underscored(name):
    return name.replace("-", "_")


def _check(name, role, topics):
    if not NAME.match(name):
        raise ValueError(f"커넥터 이름은 소문자, 숫자, '-'만 쓴다: {name}")
    if not IDENTIFIER.match(role):
        raise ValueError(f"역할 이름은 소문자, 숫자, '_'만 쓴다: {role}")
    if not topics:
        raise ValueError("보낼 토픽을 하나 이상 정한다(모든 토픽을 보내지 않는다)")
    for topic in topics:
        if not TOPIC.match(topic):
            raise ValueError(f"토픽 이름이 올바르지 않다: {topic}")


def connector_config(name, database, role, topics):
    """connector.json을 바탕으로 한 서비스용 설정. 비밀번호는 넣지 않는다."""
    _check(name, role, topics)
    config = json.loads((ROOT / "connector.json").read_text())
    prefix = _underscored(name).removesuffix("_outbox") + "_cdc"
    allowed = ", ".join("'" + topic + "'" for topic in topics)
    config.update({
        "name": name,
        "database.dbname": database,
        "database.user": role,
        "topic.prefix": prefix,
        "slot.name": _underscored(name),
        "publication.name": _underscored(name),
        "predicates.outboxTable.pattern": re.escape(prefix) + "\\.public\\.event_outbox",
        "transforms.catalogOnly.condition":
            "value != null && (value.op == 'c' || value.op == 'r') && value.after != null"
            f" && [{allowed}].contains(value.after.topic)",
    })
    return config


def prepare_sql(name, role):
    """prepare.sql과 같은 권한, publication 준비를 이 서비스 이름으로 바꾼다."""
    _check(name, role, ["placeholder.topic"])
    text = (ROOT / "prepare.sql").read_text()
    for old in ("catalog_cdc", _underscored(BASE_NAME)):
        if old not in text:
            raise RuntimeError(f"prepare.sql에서 {old}를 찾지 못했다")
    return text.replace(_underscored(BASE_NAME), _underscored(name)).replace("catalog_cdc", role)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sql = sub.add_parser("sql", help="해당 DB의 테이블 소유자로 실행할 준비 SQL을 출력한다")
    reg = sub.add_parser("register", help="설정을 검사하고 Connect에 등록한다(같은 이름은 덮어쓴다)")
    for each in (sql, reg):
        each.add_argument("--name", required=True)
        each.add_argument("--role", required=True)
    reg.add_argument("--database", required=True)
    reg.add_argument("--topic", action="append", required=True)
    reg.add_argument("--host", default=os.getenv("CDC_DATABASE_HOST", "postgres"))
    reg.add_argument("--url", default=os.getenv("CONNECT_URL", "http://127.0.0.1:18083"))
    reg.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    if args.command == "sql":
        print(prepare_sql(args.name, args.role), end="")
        return
    config = connector_config(args.name, args.database, args.role, args.topic)
    config["database.hostname"] = args.host
    config["database.password"] = os.environ["CDC_DATABASE_PASSWORD"]
    result = request(args.url, "/connector-plugins/" + config["connector.class"] + "/config/validate", "PUT", config)
    if result["error_count"]:
        errors = {c["definition"]["name"]: c["value"]["errors"] for c in result["configs"] if c["value"]["errors"]}
        raise SystemExit(json.dumps(errors, ensure_ascii=False))
    print("Connector config validation: 0 errors")
    if not args.validate_only:
        request(args.url, "/connectors/" + args.name + "/config", "PUT", config)
        print("Registered connector:", args.name)


if __name__ == "__main__":
    main()
