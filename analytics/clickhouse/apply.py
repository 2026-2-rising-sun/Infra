#!/usr/bin/env python3
"""ClickHouse 분석 스키마(raw, DLQ), 토픽별 Kafka 적재 객체, 지표 뷰(views.sql)를 만든다.

기본은 실행할 SQL 을 출력만 한다. --apply 를 주면 ClickHouse 파드 안의 clickhouse-client 로 실행한다.
테이블은 IF NOT EXISTS, 지표 뷰는 CREATE OR REPLACE 라 다시 실행해도 같다. 토픽을 목록에서 빼도 이미 만든 객체는 지우지 않는다(README 참고).
"""
import argparse
from pathlib import Path
import re
from string import Template
import subprocess
import sys

HERE = Path(__file__).resolve().parent
TOPIC = re.compile(r'[a-z0-9][a-z0-9._-]*')
# SQL 문자열 안에 들어가므로 따옴표 등이 섞이지 않게 막는다. 쉼표는 브로커 여러 개를 줄 때 쓴다.
BROKER = re.compile(r'[A-Za-z0-9._:,-]+')


def table_name(topic):
    return re.sub(r'[^a-z0-9]', '_', topic)


def read_topics(path):
    topics = []
    for line in Path(path).read_text().splitlines():
        topic = line.split('#', 1)[0].strip()
        if not topic:
            continue
        if not TOPIC.fullmatch(topic):
            raise ValueError(f'토픽 이름 형식이 아니다: {topic}')
        # a.b 와 a_b 는 같은 테이블 이름이 되므로 이름 기준으로 겹침을 막는다.
        if any(table_name(topic) == table_name(seen) for seen in topics):
            raise ValueError(f'테이블 이름이 겹치는 토픽이 있다: {topic}')
        topics.append(topic)
    return topics


def render(topics, broker):
    if not BROKER.fullmatch(broker):
        raise ValueError(f'브로커 주소 형식이 아니다: {broker}')
    parts = [(HERE / 'schema.sql').read_text()]
    template = Template((HERE / 'ingest.sql.tmpl').read_text())
    for topic in topics:
        parts.append(template.substitute(
            topic=topic, table=table_name(topic), broker=broker, group=f'clickhouse-analytics.{topic}'))
    # 지표 뷰는 raw 만 읽으므로 토픽 객체와 순서가 상관없다. 뷰는 매번 다시 만들어 정의 변경을 반영한다.
    parts.append((HERE / 'views.sql').read_text())
    return '\n'.join(parts)


def apply(sql, context, namespace, pod):
    # 계정은 파드의 환경 변수(Secret)에서 읽는다. 로컬 명령행·셸 기록에 비밀번호를 남기지 않는다.
    client = 'exec clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" --multiquery'
    subprocess.run(['kubectl', '--context', context, '-n', namespace, 'exec', '-i', pod,
                    '--', 'sh', '-c', client], input=sql, text=True, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--topics', default=HERE / 'topics.txt')
    parser.add_argument('--broker', default='kafka-kafka-bootstrap:9092', help='클러스터 안에서 본 Kafka 주소')
    parser.add_argument('--context', default='kind-shoppinglive-dev')
    parser.add_argument('--namespace', default='shoppinglive-dev')
    parser.add_argument('--pod', default='clickhouse-0')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()

    topics = read_topics(args.topics)
    sql = render(topics, args.broker)
    if not args.apply:
        print(sql)
        return
    apply(sql, args.context, args.namespace, args.pod)
    print(f'적용 완료: 토픽 {len(topics)}개', file=sys.stderr)


if __name__ == '__main__':
    main()
