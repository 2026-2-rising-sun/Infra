"""서비스별 Outbox CDC 설정 생성 검사. 클러스터와 DB에 쓰지 않는다."""
import json
from pathlib import Path
import unittest

from outbox import connector_config, prepare_sql

ROOT = Path(__file__).resolve().parent


class OutboxConfigTest(unittest.TestCase):
    def test_service_config_changes_only_names_database_and_topics(self):
        base = json.loads((ROOT / "connector.json").read_text())
        config = connector_config("catalog-behavior-outbox", "catalog", "catalog_behavior_cdc", ["catalog.behavior.v1"])
        changed = {key for key in base if base[key] != config[key]}
        self.assertEqual({"name", "database.dbname", "database.user", "topic.prefix", "slot.name",
                          "publication.name", "predicates.outboxTable.pattern",
                          "transforms.catalogOnly.condition"}, changed)
        self.assertEqual("catalog_behavior_outbox", config["slot.name"])
        self.assertEqual("catalog_behavior_outbox", config["publication.name"])
        self.assertEqual("catalog_behavior_cdc", config["topic.prefix"])
        self.assertEqual("catalog_behavior_cdc\\.public\\.event_outbox", config["predicates.outboxTable.pattern"])
        self.assertIn("['catalog.behavior.v1'].contains(value.after.topic)", config["transforms.catalogOnly.condition"])
        self.assertNotIn("database.password", config)

    def test_safety_settings_are_kept(self):
        config = connector_config("test-outbox", "cdc_smoke", "test_cdc", ["infra.cdc-smoke.v1", "infra.other.v1"])
        self.assertEqual("public.event_outbox", config["table.include.list"])
        self.assertEqual("disabled", config["publication.autocreate.mode"])
        self.assertEqual("false", config["slot.drop.on.stop"])
        self.assertEqual("catalogOnly,outbox", config["transforms"])
        self.assertIn("(value.op == 'c' || value.op == 'r')", config["transforms.catalogOnly.condition"])
        self.assertIn("['infra.cdc-smoke.v1', 'infra.other.v1']", config["transforms.catalogOnly.condition"])

    def test_names_and_topics_are_checked(self):
        for args in [("Bad_Name", "db", "role_ok", ["a.b.v1"]),
                     ("good-name", "db", "bad-role", ["a.b.v1"]),
                     ("good-name", "db", "role_ok", []),
                     ("good-name", "db", "role_ok", ["x'); drop"])]:
            with self.assertRaises(ValueError, msg=args):
                connector_config(*args)

    def test_prepare_sql_uses_own_role_and_insert_only_publication(self):
        text = prepare_sql("catalog-behavior-outbox", "catalog_behavior_cdc")
        self.assertNotIn("catalog_cdc", text.replace("catalog_behavior_cdc", ""))
        self.assertNotIn("core_catalog_outbox", text)
        self.assertIn("CREATE PUBLICATION catalog_behavior_outbox FOR TABLE public.event_outbox WITH (publish = ''insert'')", text)
        self.assertIn("GRANT SELECT ON public.event_outbox TO catalog_behavior_cdc;", text)
        self.assertIn("\\getenv cdc_password CDC_DATABASE_PASSWORD", text)


if __name__ == "__main__":
    unittest.main()
