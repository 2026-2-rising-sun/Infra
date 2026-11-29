"""deploy.py manifest 와 Secret·DB 계정 준비 동작을 kubectl 없이 확인한다."""
import argparse
import base64
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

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


class GrafanaReaderTest(unittest.TestCase):
    """비즈니스 대시보드는 앱 쓰기 계정이 아닌 읽기 전용 계정으로 업무 DB 를 읽는다."""

    def setUp(self):
        sys.path.insert(0, str(Path(__file__).parent))
        import deploy
        self.deploy = deploy
        self.args = argparse.Namespace(context="kind-test", namespace="obs", app_namespace="app")

    def manifest(self):
        return json.loads(subprocess.check_output([sys.executable, str(Path(__file__).with_name("deploy.py")), "--app-namespace", "app"]))

    def test_grafana_reads_reader_password_from_secret(self):
        grafana = next(x for x in self.manifest()["items"] if x["kind"] == "Deployment" and x["metadata"]["name"] == "grafana")
        env = {e["name"]: e for e in grafana["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual(env["GRAFANA_DB_READER_PASSWORD"]["valueFrom"]["secretKeyRef"], {"name": "grafana-db-reader", "key": "password"})

    def test_postgres_datasources_use_reader_and_app_namespace(self):
        configs = [x for x in self.manifest()["items"] if x["kind"] == "ConfigMap" and "datasources.yml" in x.get("data", {})]
        text = configs[0]["data"]["datasources.yml"]
        for uid in ["pg-live", "pg-commercecore", "pg-payment"]:
            self.assertIn("uid: " + uid, text)
        self.assertIn("url: postgres.app.svc.cluster.local:5432", text)
        self.assertEqual(text.count("user: sl_grafana_reader"), 3)
        self.assertEqual(text.count("password: $GRAFANA_DB_READER_PASSWORD"), 3)

    def run_reader(self, existing):
        calls = []
        def fake_run(args, *command, data=None, namespace=None):
            calls.append((command, data, namespace))
            if command[:2] == ("get", "secret"):
                return base64.b64encode(existing.encode()) if existing else b""
            return b""
        with mock.patch.object(self.deploy, "run", fake_run):
            self.deploy.ensure_grafana_reader(self.args)
        return calls

    def test_new_password_is_applied_then_stored(self):
        calls = self.run_reader(None)
        psql = next(c for c in calls if c[0][0] == "exec")
        self.assertEqual(psql[2], "app")
        sql = psql[1].decode()
        password = sql.splitlines()[0].split("'")[1]
        self.assertEqual(len(password), 48)
        self.assertIn("CREATE ROLE sl_grafana_reader", sql)
        self.assertIn("ALTER DEFAULT PRIVILEGES FOR ROLE", sql)
        secret = json.loads(next(c for c in calls if c[0][:1] == ("apply",))[1])
        self.assertEqual(secret["metadata"]["name"], "grafana-db-reader")
        self.assertEqual(secret["stringData"], {"password": password})

    def test_existing_password_is_reused_and_grants_reapplied(self):
        calls = self.run_reader("kept-secret")
        sql = next(c for c in calls if c[0][0] == "exec")[1].decode()
        self.assertTrue(sql.startswith("\\set reader_password 'kept-secret'\n"))


class BiRollupTest(unittest.TestCase):
    """Live 롤업은 배포 때 만들고 CronJob 이 전용 계정으로 갱신한다."""

    def setUp(self):
        sys.path.insert(0, str(Path(__file__).parent))
        import deploy
        self.deploy = deploy
        self.args = argparse.Namespace(context="kind-test", namespace="obs", app_namespace="app")

    def run_rollup(self, existing):
        calls = []
        def fake_run(args, *command, data=None, namespace=None):
            calls.append((command, data, namespace))
            if command[:2] == ("get", "secret"):
                return base64.b64encode(existing.encode()) if existing else b""
            return b""
        with mock.patch.object(self.deploy, "run", fake_run):
            self.deploy.ensure_bi_rollup(self.args)
        return calls

    def test_rollup_is_applied_then_connection_secret_stored(self):
        calls = self.run_rollup(None)
        psql = next(c for c in calls if c[0][0] == "exec")
        self.assertEqual(psql[2], "app")
        sql = psql[1].decode()
        self.assertIn("CREATE TABLE bi.viewer", sql)
        password = sql.rstrip().rsplit("'", 2)[1]
        self.assertEqual(len(password), 48)
        self.assertTrue(sql.rstrip().endswith(f"ALTER ROLE sl_bi_refresher PASSWORD '{password}';"))
        secret = json.loads(next(c for c in calls if c[0][:1] == ("apply",))[1])
        self.assertEqual(secret["metadata"]["name"], "bi-refresh")
        self.assertEqual(secret["stringData"]["dsn"],
                         f"postgresql://sl_bi_refresher:{password}@postgres.app.svc.cluster.local:5432/live?sslmode=disable")

    def test_existing_password_is_reused(self):
        calls = self.run_rollup("kept-secret")
        sql = next(c for c in calls if c[0][0] == "exec")[1].decode()
        self.assertIn("PASSWORD 'kept-secret'", sql)

    def test_cronjob_refreshes_every_five_minutes_with_the_secret(self):
        items = json.loads(subprocess.check_output([sys.executable, str(Path(__file__).with_name("deploy.py"))]))["items"]
        job = next(x for x in items if x["kind"] == "CronJob" and x["metadata"]["name"] == "bi-refresh")
        self.assertEqual(job["spec"]["schedule"], "*/5 * * * *")
        self.assertEqual(job["spec"]["concurrencyPolicy"], "Forbid")
        container = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["env"][0]["valueFrom"]["secretKeyRef"], {"name": "bi-refresh", "key": "dsn"})
        self.assertIn("bi.refresh()", container["command"][-1])
        self.assertNotIn("$$", container["command"][-1])  # Kubernetes 는 $$ 를 $ 로 바꾼다

    def test_rollup_has_no_dependency_that_blocks_migrations(self):
        sql = Path(__file__).with_name("grafana-rollup.sql").read_text()
        code = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
        self.assertNotIn("MATERIALIZED VIEW", code)
        self.assertNotIn("CREATE VIEW", code)


class DashboardTest(unittest.TestCase):
    def test_dashboards_are_valid_and_unique(self):
        dashboards = [json.loads(p.read_text()) for p in Path(__file__).parent.glob("dashboard-*.json")]
        self.assertEqual(len({d["uid"] for d in dashboards}), len(dashboards))

    def test_config_maps_fit_client_side_apply(self):
        # kubectl apply 는 원본을 annotation(한도 262144 바이트)에 남긴다. Go JSON 은 < > & 를 6바이트로 쓴다.
        items = json.loads(subprocess.check_output([sys.executable, str(Path(__file__).with_name("deploy.py"))]))["items"]
        for item in (x for x in items if x["kind"] == "ConfigMap"):
            text = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
            size = len(text.encode()) + 5 * sum(text.count(c) for c in "<>&")
            self.assertLess(size, 262144, item["metadata"]["name"])

    def test_business_variables_scope_live_panels_by_product(self):
        dashboard = json.loads(Path(__file__).with_name("dashboard-business.json").read_text())
        variables = {v["name"]: v for v in dashboard["templating"]["list"]}
        self.assertEqual(list(variables), ["seller", "category", "product_ids", "category_ids", "broadcast", "viewer"])
        for name in ["product_ids", "category_ids"]:
            self.assertEqual(variables[name]["hide"], 2)
            self.assertEqual(variables[name]["datasource"]["uid"], "pg-commercecore")
        self.assertNotIn("${seller", variables["category_ids"]["query"])
        self.assertIn("seller_id IN (${seller:sqlstring})", variables["broadcast"]["query"])
        self.assertNotIn("${product_ids", variables["broadcast"]["query"])
        self.assertTrue(variables["seller"]["multi"] and variables["category"]["multi"])
        ids = [p["id"] for p in dashboard["panels"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_seller_filter_uses_broadcast_owner_for_live_panels(self):
        dashboard = json.loads(Path(__file__).with_name("dashboard-business.json").read_text())
        owner = "FROM broadcast WHERE seller_id IN (${seller:sqlstring})"
        live = {(p["id"], t["refId"]): t["rawSql"] for p in dashboard["panels"] for t in p.get("targets", [])
                if t["datasource"]["uid"] == "pg-live"}
        # 롤업 갱신 시각(#127)만 판매자와 무관하다.
        self.assertEqual([key for key, sql in live.items() if owner not in sql], [(127, "A")])
        # 거래액 패널은 방송 소유자에 더해 판매자 상품만 센다. 참여·시청 패널은 상품 소유로 좁히지 않는다.
        revenue = sorted({key[0] for key, sql in live.items() if "${product_ids" in sql})
        self.assertEqual(revenue, [2, 17, 19, 21, 110, 111, 112, 116])
        # 주문·결제 계열은 주문의 판매자 기준을 유지한다.
        others = [t["rawSql"] for p in dashboard["panels"] for t in p.get("targets", []) if t["datasource"]["uid"] != "pg-live"]
        self.assertTrue(any("seller_id_snapshot IN (${seller:sqlstring})" in sql for sql in others))
        self.assertFalse(any("broadcast" in sql for sql in others))

    def test_business_queries_use_provisioned_postgres(self):
        dashboard = json.loads(Path(__file__).with_name("dashboard-business.json").read_text())
        uids = {t["datasource"]["uid"] for p in dashboard["panels"] for t in p.get("targets", [])}
        self.assertEqual(uids, {"pg-live", "pg-commercecore", "pg-payment"})
