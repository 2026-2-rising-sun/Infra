"""Strimzi 전환 후에도 환경별 Kafka exporter 주소를 보존한다."""
import argparse
import base64
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import deploy  # noqa: E402


class KafkaExporterTest(unittest.TestCase):
    def broker(self, *args):
        manifest = json.loads(subprocess.check_output([sys.executable, str(Path(__file__).with_name("deploy.py")), *args]))
        deployment = next(x for x in manifest["items"] if x["kind"] == "Deployment" and x["metadata"]["name"] == "kafka-exporter")
        return deployment["spec"]["template"]["spec"]["containers"][0]["args"][0]

    def test_dev_uses_strimzi_bootstrap(self):
        self.assertEqual(self.broker("--app-namespace", "shoppinglive-dev"), "--kafka.server=kafka-kafka-bootstrap.shoppinglive-dev.svc.cluster.local:9092")

    def test_existing_environment_keeps_broker(self):
        self.assertEqual(self.broker(), "--kafka.server=kafka.shoppinglive-fe-dev-integration.svc.cluster.local:9092")

    def test_explicit_service_override(self):
        self.assertEqual(self.broker("--kafka-service", "custom"), "--kafka.server=custom.shoppinglive-fe-dev-integration.svc.cluster.local:9092")


class GrafanaClickHouseTest(unittest.TestCase):
    def manifest(self, *args):
        return json.loads(subprocess.check_output([sys.executable, str(Path(__file__).with_name("deploy.py")), *args]))

    def grafana_env(self, manifest):
        deployment = next(x for x in manifest["items"] if x["kind"] == "Deployment" and x["metadata"]["name"] == "grafana")
        return {e["name"]: e for e in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}

    def test_plugin_is_pinned_and_does_not_block_start(self):
        # 동기 설치는 grafana.com 에 닿지 못하면 Grafana 가 뜨지 않으므로 백그라운드 설치만 쓴다.
        env = self.grafana_env(self.manifest())
        self.assertNotIn("GF_PLUGINS_PREINSTALL_SYNC", env)
        self.assertRegex(env["GF_PLUGINS_PREINSTALL"]["value"], r"^grafana-clickhouse-datasource@\d+\.\d+\.\d+$")

    def test_password_comes_from_optional_secret(self):
        # ClickHouse 가 없는 환경에서도 Grafana 가 떠야 하므로 Secret 은 optional 이다.
        ref = self.grafana_env(self.manifest())["CLICKHOUSE_GRAFANA_PASSWORD"]["valueFrom"]["secretKeyRef"]
        self.assertEqual((ref["name"], ref["key"], ref["optional"]), ("grafana-clickhouse", "password", True))

    def test_datasource_points_to_app_namespace(self):
        manifest = self.manifest("--app-namespace", "shoppinglive-dev")
        config = "\n".join(v for x in manifest["items"] if x["kind"] == "ConfigMap" and x["metadata"]["name"].startswith("grafana-")
                           for v in x.get("data", {}).values())
        self.assertIn("host: clickhouse.shoppinglive-dev.svc.cluster.local", config)
        self.assertIn("password: $CLICKHOUSE_GRAFANA_PASSWORD", config)
        self.assertIn('"uid": "business"', config)


class ClickHouseReaderTest(unittest.TestCase):
    """kubectl 호출을 기록하는 가짜 run 으로 계정 생성 흐름만 확인한다."""

    def call(self, clickhouse=True, secret=b"", fail=False):
        calls = []

        def fake(args, *command, data=None, namespace=None):
            calls.append((command, data))
            if command[:2] == ("get", "statefulset"):
                return b"statefulset.apps/clickhouse" if clickhouse else b""
            if command[:2] == ("get", "secret"):
                return secret
            if fail and command[0] == "exec":
                raise subprocess.CalledProcessError(1, "kubectl", stderr=b"pod not ready")
            return b""

        args = argparse.Namespace(context="kind-x", namespace="obs", app_namespace="app")
        with mock.patch.object(deploy, "run", side_effect=fake), mock.patch("builtins.print"):
            return deploy.clickhouse_reader(args), calls

    def verbs(self, calls):
        return [command[0] for command, _ in calls]

    def test_no_clickhouse_skips_account(self):
        password, calls = self.call(clickhouse=False)
        self.assertIsNone(password)
        self.assertEqual(self.verbs(calls), ["get"])

    def test_existing_secret_is_reused_and_password_only_on_stdin(self):
        password, calls = self.call(secret=base64.b64encode(b"abc123"))
        self.assertEqual(password, "abc123")
        self.assertNotIn("apply", self.verbs(calls))
        command, data = next(c for c in calls if c[0][0] == "exec")
        self.assertIn(b"BY 'abc123'", data)
        self.assertNotIn("abc123", " ".join(command))

    def test_new_secret_is_created_before_account(self):
        password, calls = self.call()
        self.assertRegex(password, r"^[0-9a-f]{48}$")
        self.assertEqual(self.verbs(calls), ["get", "get", "apply", "wait", "exec"])

    def test_clickhouse_failure_does_not_stop_deploy(self):
        password, _ = self.call(fail=True)
        self.assertIsNone(password)

    def test_rejects_password_that_could_break_sql(self):
        with self.assertRaises(SystemExit):
            self.call(secret=base64.b64encode(b"a'b"))


class BusinessDashboardTest(unittest.TestCase):
    """비즈니스 지표 대시보드(개요, 매출 상세, 쿠폰 상세)의 정적 규칙."""

    def setUp(self):
        self.dashboards = {p.name: json.loads(p.read_text()) for p in Path(__file__).parent.glob("dashboard-business*.json")}
        self.uids = {d["uid"] for p in Path(__file__).parent.glob("dashboard-*.json") for d in [json.loads(p.read_text())]}

    def panels(self):
        return [p for d in self.dashboards.values() for p in d["panels"]]

    def test_overview_and_details_exist(self):
        self.assertEqual({d["uid"] for d in self.dashboards.values()}, {"business", "business-sales", "business-coupon", "business-products", "business-funnel", "business-payments", "business-customers",
                                                                    "business-banners", "business-copy"})

    def test_queries_read_clickhouse_only(self):
        for p in self.panels():
            for t in p.get("targets", []):
                self.assertEqual(t["datasource"]["uid"], "clickhouse", p["title"])

    def test_metric_panels_read_metric_views(self):
        # 지표 정의는 analytics/clickhouse/views.sql 한 곳에 둔다. 패널이 raw 의 payload 를 직접 읽으면 정의가 갈라진다.
        for p in self.panels():
            for t in p.get("targets", []):
                self.assertNotIn("payload", t["rawSql"], p["title"])

    def test_dates_follow_korean_time_and_default_to_seven_days(self):
        for d in self.dashboards.values():
            self.assertEqual(d["timezone"], "Asia/Seoul", d["uid"])
            self.assertEqual(d["time"], {"from": "now-6d/d", "to": "now/d"}, d["uid"])

    def test_empty_values_follow_common_rule(self):
        # 비율은 분모가 0이면 '-', 합계와 건수는 기간에 기록이 없으면 '데이터 없음'.
        ratio = {"객단가", "쿠폰 사용률", "할인액 비중", "구매전환율", "광고 배너 클릭률", "결제 성공률", "환불률", "재구매율", "구매율 차이", "객단가 차이", "증분 구매자당 쿠폰 비용"}
        for p in self.panels():
            if p["type"] != "stat" or "analytics.v_" not in p["targets"][0]["rawSql"]:
                continue
            expected = "-" if p["title"] in ratio else "데이터 없음"
            self.assertEqual(p["fieldConfig"]["defaults"]["noValue"], expected, p["title"])

    def test_titles_have_no_middle_dot(self):
        for d in self.dashboards.values():
            self.assertNotIn("·", d["title"])
            for p in d["panels"]:
                self.assertNotIn("·", p["title"])

    def test_every_dashboard_shows_data_status(self):
        # O1: 어느 화면에서든 숫자가 언제까지 반영됐는지, 원천과 건수가 맞는지 본다.
        for d in self.dashboards.values():
            sqls = {p["title"]: p["targets"][0]["rawSql"] for p in d["panels"] if p.get("targets")}
            self.assertIn("max(received_at)", sqls.get("마지막 반영 후", ""), d["uid"])
            self.assertIn("analytics.v_ingest_status", sqls.get("원천 토픽과 raw 대조 (최근 29일)", ""), d["uid"])
            self.assertIn("analytics.v_metric_reconcile", sqls.get("원천 이벤트와 지표 반영 대조", ""), d["uid"])

    def test_banner_dashboard_matches_poc_panels(self):
        # B5: 팀원 PoC(Infra feat/#90)의 배너 패널 6개를 실제 행동 기록 뷰로 그린다.
        d = self.dashboards["dashboard-business-banners.json"]
        sqls = [p["targets"][0]["rawSql"] for p in d["panels"] if p["id"] < 100]
        self.assertEqual(len(sqls), 6)
        for sql in sqls:
            self.assertIn("analytics.v_banner_events", sql)
            self.assertIn("analytics.v_banner_clicks", sql)

    def test_copy_dashboard_follows_adr(self):
        # R5: 문구 A/B 패널은 문구 뷰만 읽고, 판정은 ADR 0482 의 1,000명, 95% 신뢰구간 규칙을 따른다.
        d = self.dashboards["dashboard-business-copy.json"]
        sqls = {p["title"]: p["targets"][0]["rawSql"] for p in d["panels"] if p["id"] < 100}
        self.assertEqual(len(sqls), 4)
        for sql in sqls.values():
            self.assertIn("analytics.v_copy_events", sql)
            self.assertIn("analytics.v_copy_clicks", sql)
            self.assertIn("experiment_key = '${experiment}'", sql)
        self.assertIn("least(peopleA, peopleB) < 1000", sqls["판정"])
        self.assertIn("100 * 1.96 * sqrt(", sqls["판정"])
        self.assertIn("cB < cA, 'A 유지'", sqls["판정"])  # 클릭률이 이겨도 구매전환율이 낮으면 B 를 채택하지 않는다
        self.assertEqual(d["templating"]["list"][0]["name"], "experiment")

    def test_coupon_holdout_panels_pass_backend_settings(self):
        # O4: 비교군 키와 비율은 Backend 설정과 같아야 하므로 화면 변수로 드러내고, 따옴표를 막아 인자 뷰에 넘긴다.
        d = self.dashboards["dashboard-business-coupon.json"]
        variables = {v["name"]: v["query"] for v in d["templating"]["list"]}
        self.assertEqual((variables["holdout_key"], variables["holdout_percent"]), ("coupon-holdout-v1", "10"))
        panels = {p["title"]: p for p in d["panels"] if 200 <= p["id"] < 300}
        self.assertIn("서버에서 켠 기간만 의미가 있다", panels["비교군 읽기 전에"]["options"]["content"])
        sqls = [p["targets"][0]["rawSql"] for p in panels.values() if p.get("targets")]
        self.assertEqual(len(sqls), 5)
        for sql in sqls:
            self.assertIn("analytics.v_coupon_holdout_activity(key = ${holdout_key:sqlstring}, percent = ${holdout_percent:sqlstring})", sql)
        judge = panels["비교 판단"]["targets"][0]["rawSql"]
        self.assertIn("'비교군이 꺼져 있었음", judge)
        self.assertIn("hp < 1000, concat('판단 보류", judge)
        self.assertIn("if(hc = 0 AND hp >= 1000 AND inc > 0,", panels["증분 구매자당 쿠폰 비용"]["targets"][0]["rawSql"])

    def test_late_data_turns_card_red(self):
        cards = [p for p in self.panels() if p["title"] == "마지막 반영 후"]
        self.assertEqual(len(cards), 9)
        for p in cards:
            steps = p["fieldConfig"]["defaults"]["thresholds"]["steps"]
            self.assertEqual([s["color"] for s in steps], ["green", "yellow", "red"])
            self.assertEqual([s["value"] for s in steps], [None, 3600, 21600])
            self.assertEqual(p["options"]["colorMode"], "background")

    def test_panels_do_not_overlap(self):
        for d in self.dashboards.values():
            cells = set()
            for p in d["panels"]:
                g = p["gridPos"]
                for x in range(g["x"], g["x"] + g["w"]):
                    for y in range(g["y"], g["y"] + g["h"]):
                        self.assertNotIn((x, y), cells, (d["uid"], p["title"]))
                        cells.add((x, y))

    def test_card_links_point_to_existing_dashboards_and_keep_time(self):
        links = [link["url"] for p in self.panels() for link in p.get("links", [])]
        self.assertTrue(links)
        for url in links:
            self.assertIn(url.split("/d/")[1].split("?")[0], self.uids)
            self.assertIn("${__url_time_range}", url)
