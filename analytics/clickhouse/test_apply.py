"""토픽 목록 해석과 SQL 생성 규칙을 확인한다. 클러스터에 접속하지 않는다."""
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

import apply

SCHEMA = (apply.HERE / 'schema.sql').read_text()
VIEWS = (apply.HERE / 'views.sql').read_text()


def normalize(text):
    return ' '.join(text.split())


def view(name):
    match = re.search(rf'CREATE MATERIALIZED VIEW IF NOT EXISTS analytics\.{name} .*?;\n', SCHEMA, re.S)
    return match.group(0)


def columns(table):
    body = re.search(rf'CREATE TABLE IF NOT EXISTS analytics\.{table}\n\((.*?)\n\)', SCHEMA, re.S).group(1)
    return [line.split()[0] for line in body.strip().splitlines()]


class ReadTopicsTest(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'topics.txt'
            path.write_text(text)
            return apply.read_topics(path)

    def test_skips_comments_and_blank_lines(self):
        self.assertEqual(self.read('# 설명\n\ncommerce.payment-group.v1  # 결제\n'), ['commerce.payment-group.v1'])

    def test_rejects_names_that_could_break_sql(self):
        with self.assertRaises(ValueError):
            self.read("bad'topic\n")

    def test_rejects_topics_that_map_to_same_table(self):
        with self.assertRaises(ValueError):
            self.read('a.b\na_b\n')

    def test_repository_list_is_valid(self):
        apply.read_topics(apply.HERE / 'topics.txt')


class RenderTest(unittest.TestCase):
    def test_no_topics_creates_only_shared_objects(self):
        sql = apply.render([], 'kafka:9092')
        self.assertIn('analytics.events_raw', sql)
        self.assertIn('analytics.events_dlq', sql)
        self.assertNotIn('ENGINE = Kafka', sql)

    def test_each_topic_gets_own_consumer_group_and_one_view(self):
        sql = apply.render(['commerce.payment-group.v1', 'live.broadcast.v1'], 'kafka:9092')
        for table, topic in [('commerce_payment_group_v1', 'commerce.payment-group.v1'), ('live_broadcast_v1', 'live.broadcast.v1')]:
            self.assertIn(f"kafka_group_name = 'clickhouse-analytics.{topic}'", sql)
            # 토픽 쪽 MV 는 하나뿐이고 분류 전 경유지로만 간다. 반쯤 연결된 상태가 생기지 않게 하는 핵심이다.
            self.assertEqual(sql.count(f'FROM analytics.kafka_{table};'), 1)
            self.assertIn(f'analytics.mv_{table} TO analytics.events_ingest', sql)
        self.assertEqual(sql.count("kafka_broker_list = 'kafka:9092'"), 2)
        self.assertNotIn('$', sql)

    def test_metric_views_come_after_shared_objects(self):
        sql = apply.render(['commerce.payment-group.v1'], 'kafka:9092')
        created = re.findall(r'CREATE (?:OR REPLACE VIEW|TABLE IF NOT EXISTS|MATERIALIZED VIEW IF NOT EXISTS) analytics\.(\w+)', sql)
        self.assertLess(created.index('events_raw'), created.index('v_payments'))
        # 다른 뷰를 읽는 뷰는 그 뷰 다음에 만든다.
        self.assertLess(created.index('v_payments'), created.index('v_refunds_by_order'))
        self.assertLess(created.index('v_payments'), created.index('v_coupon_issues'))
        self.assertLess(created.index('v_refunds'), created.index('v_sales_daily'))
        self.assertLess(created.index('v_behavior_events'), created.index('v_copy_events'))
        self.assertLess(created.index('v_payment_items'), created.index('v_copy_clicks'))

    def test_rejects_broker_that_could_break_sql(self):
        with self.assertRaises(ValueError):
            apply.render([], "kafka:9092'")


class SchemaTest(unittest.TestCase):
    def test_dlq_condition_is_exact_negation_of_raw_condition(self):
        raw = view('mv_ingest_raw').split('\nWHERE ', 1)[1].rstrip(';\n')
        dlq = view('mv_ingest_dlq').split('WHERE NOT (', 1)[1].rsplit(')', 1)[0]
        self.assertEqual(normalize(raw), normalize(dlq))

    def test_every_raw_condition_has_dlq_reason(self):
        reasons = normalize(view('mv_ingest_dlq').split('multiIf(', 1)[1].split(') AS error', 1)[0])
        for check in ["parse_error != ''", "NOT isValidJSON(message)", "JSONExtractString(message, 'eventId') = ''",
                      "JSONExtractString(message, 'eventType') = ''", "JSONExtractUInt(message, 'schemaVersion') = 0"]:
            self.assertIn(check, reasons)

    def test_views_fill_every_target_column(self):
        for name, target in [('mv_ingest_raw', 'events_raw'), ('mv_ingest_dlq', 'events_dlq')]:
            select = view(name).split('SELECT', 1)[1].split('FROM', 1)[0]
            produced = [re.split(r'\s+AS\s+', item.strip())[-1] for item in re.split(r',\n    (?=\S)', select.strip())]
            self.assertEqual(produced, columns(target), name)


    def test_aliases_do_not_shadow_ingest_columns(self):
        # ClickHouse 는 WHERE 에서도 SELECT 별칭을 먼저 찾는다. 경유지 컬럼과 같은 이름의 별칭이 다른 값을 가리키면
        # WHERE 가 그 별칭을 읽어 분류가 뒤집힌다(실제로 모든 메시지가 DLQ 로 갔던 버그).
        ingest = set(columns('events_ingest'))
        for name in ['mv_ingest_raw', 'mv_ingest_dlq']:
            select = view(name).split('SELECT', 1)[1].split('FROM', 1)[0]
            for item in re.split(r',\n    (?=\S)', select.strip()):
                parts = re.split(r'\s+AS\s+', item.strip())
                if len(parts) == 2 and parts[1] in ingest:
                    self.assertEqual(parts[0], parts[1], f'{name}: {parts[1]}')


def metric_views():
    return dict(re.findall(r'CREATE OR REPLACE VIEW analytics\.(\w+) AS\n(.*?);\n', VIEWS, re.S))


class MetricViewTest(unittest.TestCase):
    def test_expected_views_exist(self):
        self.assertEqual(set(metric_views()), {'v_payments', 'v_refunds', 'v_refunds_by_order', 'v_sales_daily', 'v_coupon_issues', 'v_coupons',
                                              'v_ingest_status', 'v_metric_reconcile', 'v_products', 'v_skus', 'v_payment_items',
                                              'v_behavior_events', 'v_visitor_members', 'v_funnel_people', 'v_funnel_daily',
                                              'v_payment_attempts', 'v_refund_items', 'v_member_first_payment',
                                              'v_banner_events', 'v_banner_clicks', 'v_copy_events', 'v_copy_clicks',
                                              'v_coupon_holdout_activity'})

    def test_raw_events_are_counted_once(self):
        # Kafka 엔진은 최소 한 번 전달이다. 이벤트 행을 raw 에서 바로 읽는 뷰는 event_id 로 한 번만 센다.
        # LIMIT 1 BY 는 패널의 기간 조건을 막아 전체 이력을 읽으므로 GROUP BY event_id, occurred_at 을 쓴다.
        for name in ['v_payments', 'v_refunds', 'v_coupon_issues']:
            self.assertIn('GROUP BY event_id, occurred_at', metric_views()[name], name)
        self.assertNotIn('LIMIT 1 BY', ''.join(metric_views().values()))

    def test_coupon_pair_is_one_issue(self):
        self.assertIn('GROUP BY coupon_id, member_id\n) AS i', metric_views()['v_coupon_issues'])

    def test_member_views_drop_excluded_members(self):
        for name in ['v_payments', 'v_refunds', 'v_coupon_issues']:
            self.assertIn('NOT IN (SELECT member_id FROM analytics.excluded_members)', metric_views()[name], name)

    def test_days_are_korean_dates(self):
        for name in ['v_payments', 'v_refunds', 'v_coupon_issues']:
            self.assertIn("'Asia/Seoul')", metric_views()[name], name)

    def test_ingest_status_counts_dlq_as_stored_and_offsets_once(self):
        # DLQ 로 간 메시지는 누락이 아니다. 같은 위치가 두 번 들어와도 한 번으로 센다.
        view = metric_views()['v_ingest_status']
        self.assertIn('FROM analytics.events_dlq', view)
        self.assertIn('uniqExact(offset) AS stored', view)
        self.assertIn('GROUP BY topic, partition', view)

    def test_reconcile_compares_raw_events_with_metric_views(self):
        view = metric_views()['v_metric_reconcile']
        self.assertIn('GROUP BY event_id, occurred_at', view)
        for name in ['v_payments', 'v_refunds', 'v_coupon_issues']:
            self.assertIn(f'FROM analytics.{name}', view, name)

    def test_product_snapshots_pick_latest_by_metadata_version(self):
        # 계약상 스냅샷 순서는 metadataVersion 으로 정한다. occurredAt 으로 고르면 늦게 온 옛 스냅샷이 이긴다.
        for name in ['v_products', 'v_skus']:
            view = metric_views()[name]
            self.assertIn("topic = 'commerce.catalog.snapshots.v1'", view, name)
            self.assertIn('max(version) AS metadata_version', view, name)
            self.assertNotIn('occurred_at)', view.replace('argMax(occurred_at, version)', ''), name)
        self.assertIn('commerce.catalog.snapshots.v1', apply.read_topics(apply.HERE / 'topics.txt'))

    def test_current_price_is_named_as_current(self):
        # 지금 가격을 지난 결제 금액으로 잘못 쓰지 않게 이름에 드러낸다.
        self.assertIn('AS current_price', metric_views()['v_skus'])
        self.assertNotIn('price', metric_views()['v_products'])

    def test_payment_items_keep_category_total_equal_to_gmv(self):
        # 줄마다 결제 금액을 비율로 나누고 나머지는 첫 줄에 붙여야 어떤 기준으로 묶어도 GMV 와 같다.
        view = metric_views()['v_payment_items']
        self.assertIn('if(line_no = 1, paid_amount - arraySum(shares), 0) AS revenue', view)
        self.assertIn('LEFT JOIN analytics.v_products', view)  # 상품 정보가 없어도 줄을 버리지 않는다
        self.assertIn("'알 수 없음'", view)
        self.assertIn("'미분류'", view)
        self.assertIn('GROUP BY event_id, occurred_at', view)
        self.assertIn('NOT IN (SELECT member_id FROM analytics.excluded_members)', view)
        self.assertNotIn('current_price', view)  # 결제 시점 단가만 쓴다

    def test_funnel_counts_people_once_and_attributes_within_24_hours(self):
        views = metric_views()
        self.assertIn('GROUP BY event_id, occurred_at', views['v_behavior_events'])
        self.assertIn('analytics.excluded_members', views['v_behavior_events'])
        self.assertIn('catalog.behavior.v1', apply.read_topics(apply.HERE / 'topics.txt'))  # 뷰가 읽는 토픽을 적재한다
        people = views['v_funnel_people']
        self.assertIn("concat('m:', m.member_id), concat('v:', e.visitor_id)) AS person", people)  # 로그인한 방문자는 회원으로 묶는다
        self.assertIn('c.occurred_at + toIntervalHour(24)', people)
        self.assertIn('p.product_id = c.product_id OR p.product_id = 0', people)
        self.assertIn('toUInt8(visited AND max(', people)  # 닫힌 퍼널
        self.assertIn("toDate(now(), 'Asia/Seoul') - 1) AS counting", people)  # 오늘과 어제는 집계 중
        daily = views['v_funnel_daily']
        self.assertIn('uniqExactIf(person, visited)', daily)
        self.assertIn('nullIf(visitors, 0)', daily)

    def test_payment_attempts_classify_each_group_once(self):
        views = metric_views()
        attempts = views['v_payment_attempts']
        self.assertIn('GROUP BY aggregate_id', attempts)  # 결제 묶음 1개가 1행
        self.assertIn('GROUP BY event_id, occurred_at', attempts)
        self.assertIn("expires_at + toIntervalMinute(10) < now64(3, 'UTC'), '결과 불명'", attempts)
        self.assertIn("'진행 중'", attempts)
        self.assertIn('analytics.excluded_members', attempts)
        refund = views['v_refund_items']
        self.assertIn('sum(share) OVER (PARTITION BY event_id)', refund)  # 나눈 합계가 환불액과 같다
        self.assertIn('i.day AS order_day', refund)

    def test_banner_clicks_follow_poc_definition(self):
        views = metric_views()
        events = views['v_banner_events']
        self.assertIn("intDiv(position + 1, 2)", events)  # 기획전 한 페이지 2장
        clicks = views['v_banner_clicks']
        self.assertIn("c.member_id != '' AND countIf(", clicks)  # 비로그인 클릭은 전환이 아니다
        self.assertIn('c.occurred_at + toIntervalHour(24)', clicks)

    def test_copy_ab_follows_adr(self):
        views = metric_views()
        events = views['v_copy_events']
        self.assertIn("copy_group IN ('A', 'B')", events)
        self.assertIn('HAVING uniqExact(copy_group) > 1', events)  # 두 그룹을 모두 본 방문자는 뺀다
        clicks = views['v_copy_clicks']
        self.assertIn("c.member_id != '' AND countIf(", clicks)  # 비로그인 클릭은 전환이 아니다
        self.assertIn('c.occurred_at + toIntervalHour(24)', clicks)
        self.assertIn('p.product_id = c.product_id OR p.product_id = 0', clicks)  # 그 상품의 결제만, 이전 결제는 퍼널과 같이

    def test_coupon_holdout_matches_backend_rule(self):
        # Backend ADR 0484 와 같은 칸 번호여야 Backend 가 쿠폰을 막은 회원과 화면의 비교군이 같다.
        # 키와 비율은 인자로 받는다. 값을 저장하면 Backend 설정과 어긋나도 뷰에서 보이지 않는다.
        view = metric_views()['v_coupon_holdout_activity']
        self.assertIn("reinterpretAsUInt64(reverse(substring(SHA256(concat({key:String}, ':', member_id)), 1, 8))) % 10000 AS bucket", view)
        self.assertIn('bucket < least({percent:UInt8}, 100) * 100', view)
        for name in ['v_behavior_events', 'v_payments', 'v_coupon_issues']:  # 제외 회원이 빠진 뷰만 읽는다
            self.assertIn(f'FROM analytics.{name}', view, name)
        self.assertNotIn('events_raw', view)

    def test_views_only_read_views_defined_above(self):
        # 새 ClickHouse 에 처음 적용하면 뒤에서 만드는 뷰를 읽는 뷰는 실패한다(다시 적용할 때는 이미 있어서 통과해 버린다).
        defined = set()
        for match in re.finditer(r'CREATE (?:OR REPLACE VIEW|TABLE IF NOT EXISTS) analytics\.(\w+) AS|CREATE TABLE IF NOT EXISTS analytics\.(\w+)|(analytics\.(v_\w+))', VIEWS):
            name = match.group(1) or match.group(2)
            if name:
                defined.add(name)
            elif match.group(4) not in defined:
                self.fail(f'{match.group(4)} 를 정의하기 전에 읽는다')

    def test_views_are_plain_views_and_rerunnable(self):
        # 일반 뷰라 늦게 온 기록이 다음 조회에 바로 들어간다. 저장하는 뷰를 만들면 다시 계산 규칙이 따로 필요하다.
        self.assertNotIn('MATERIALIZED', VIEWS)
        for line in VIEWS.splitlines():
            if line.startswith('CREATE '):
                self.assertTrue(line.startswith(('CREATE OR REPLACE VIEW', 'CREATE TABLE IF NOT EXISTS')), line)


class ApplyTest(unittest.TestCase):
    def test_pipes_sql_to_client_without_password_on_command_line(self):
        with mock.patch.object(apply.subprocess, 'run') as run:
            apply.apply('SELECT 1', 'kind-x', 'ns', 'clickhouse-0')
        argv, kwargs = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(argv[:7], ['kubectl', '--context', 'kind-x', '-n', 'ns', 'exec', '-i'])
        self.assertEqual(kwargs['input'], 'SELECT 1')
        self.assertNotIn('changeme', ' '.join(argv))


if __name__ == '__main__':
    unittest.main()
