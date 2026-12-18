#!/usr/bin/env python3
"""ClickHouse 분석 스키마(raw, DLQ), 토픽별 Kafka 적재 객체, 상품 분류 딕셔너리, 지표 뷰(views.sql)를 만든다.

기본은 실행할 SQL 을 출력만 한다. --apply 를 주면 kind 의 ClickHouse 파드에, --local 을 함께 주면 로컬 Compose 컨테이너에 실행한다.
테이블은 IF NOT EXISTS, 딕셔너리와 지표 뷰는 CREATE OR REPLACE 라 다시 실행해도 같다. 더는 쓰지 않는 객체는 cleanup.sql 이 지운다.
"""
import argparse
import os
from pathlib import Path
import re
from string import Template
import subprocess
import sys

HERE = Path(__file__).resolve().parent
TOPIC = re.compile(r'[a-z0-9][a-z0-9._-]*')
# SQL 문자열 안에 들어가므로 따옴표 등이 섞이지 않게 막는다. 쉼표는 브로커 여러 개를 줄 때 쓴다.
BROKER = re.compile(r'[A-Za-z0-9._:,-]+')
URL = re.compile(r'https?://[A-Za-z0-9._:/-]+')
TOKEN = re.compile(r'[A-Za-z0-9_-]*')
# 계정과 비밀번호는 컨테이너의 환경 변수에서 읽는다. 로컬 명령행·셸 기록에 비밀번호를 남기지 않는다.
CLIENT = 'exec clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" --multiquery'
LOCAL_CLIENT = CLIENT + ' --param_grafana_password "$CLICKHOUSE_GRAFANA_PASSWORD" --param_api_password "$CLICKHOUSE_API_PASSWORD"'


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


def render(topics, broker, catalog_url, catalog_token=''):
    if not BROKER.fullmatch(broker):
        raise ValueError(f'브로커 주소 형식이 아니다: {broker}')
    if not URL.fullmatch(catalog_url):
        raise ValueError(f'Catalog 주소 형식이 아니다: {catalog_url}')
    if not TOKEN.fullmatch(catalog_token):
        raise ValueError('Catalog 서비스 토큰은 영문·숫자·_·- 만 쓸 수 있다')
    parts = [(HERE / 'schema.sql').read_text()]
    template = Template((HERE / 'ingest.sql.tmpl').read_text())
    for topic in topics:
        parts.append(template.substitute(
            topic=topic, table=table_name(topic), broker=broker, group=f'clickhouse-analytics.{topic}'))
    # 토큰이 비어 있으면 딕셔너리를 읽을 때 Catalog 가 401 을 주고, 분류를 쓰는 뷰만 실패한다.
    parts.append(Template((HERE / 'categories.sql.tmpl').read_text()).substitute(url=catalog_url, token=catalog_token))
    # 지표 뷰는 raw 와 딕셔너리만 읽으므로 토픽 객체와 순서가 상관없다. 뷰는 매번 다시 만들어 정의 변경을 반영한다.
    parts.append((HERE / 'views.sql').read_text())
    parts.append((HERE / 'cleanup.sql').read_text())
    return '\n'.join(parts)


def apply(sql, context, namespace, pod):
    subprocess.run(['kubectl', '--context', context, '-n', namespace, 'exec', '-i', pod,
                    '--', 'sh', '-c', CLIENT], input=sql, text=True, check=True)


def apply_local(sql, container):
    # 로컬에는 관측 스택 배포(deploy.py)가 없으므로 읽기 계정도 여기서 만든다.
    sql += '\n' + (HERE / 'readers.sql').read_text()
    subprocess.run(['docker', 'exec', '-i', container, 'sh', '-c', LOCAL_CLIENT], input=sql, text=True, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--topics', default=HERE / 'topics.txt')
    parser.add_argument('--local', action='store_true', help='kind 대신 로컬 Compose(analytics 프로필)의 ClickHouse 컨테이너에 적용한다')
    parser.add_argument('--container', default='shoppinglive-clickhouse', help='--local 일 때 적용할 컨테이너')
    parser.add_argument('--broker', help='ClickHouse 에서 본 Kafka 주소 (kind: kafka-kafka-bootstrap:9092, 로컬: kafka:9092)')
    parser.add_argument('--catalog-url', help='ClickHouse 에서 본 Catalog 주소 (kind: http://catalog-service:8080, 로컬: http://host.docker.internal:8082)')
    parser.add_argument('--context', default='kind-shoppinglive-dev')
    parser.add_argument('--namespace', default='shoppinglive-dev')
    parser.add_argument('--pod', default='clickhouse-0')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()

    topics = read_topics(args.topics)
    broker = args.broker or ('kafka:9092' if args.local else 'kafka-kafka-bootstrap:9092')
    catalog = args.catalog_url or ('http://host.docker.internal:8082' if args.local else 'http://catalog-service:8080')
    # 토큰은 Backend 의 ANALYTICS_CATALOG_SERVICE_TOKEN 과 같은 값이다. 명령행에 남지 않게 환경 변수로만 받는다.
    sql = render(topics, broker, catalog + '/v1/internal/product-categories', os.environ.get('ANALYTICS_CATALOG_SERVICE_TOKEN', ''))
    if not args.apply:
        print(sql)
        return
    if args.local:
        apply_local(sql, args.container)
    else:
        apply(sql, args.context, args.namespace, args.pod)
    print(f'적용 완료: 토픽 {len(topics)}개', file=sys.stderr)


if __name__ == '__main__':
    main()
