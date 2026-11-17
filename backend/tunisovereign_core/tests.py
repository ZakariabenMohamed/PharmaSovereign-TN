import base64
import json
from datetime import datetime, timedelta, timezone as dt_tz
from types import SimpleNamespace

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from . import rules
from .ingestion import expected_signature, ingest_packet
from .models import (
    AgentLoopExecution, AnomalyEvent, ColdChainNode, MedicineBatch, OnChainZKReceipt, StakeholderUser,
)
from .sample_data import BATCHES
from .seed import seed_demo_data

PWD = "ChangeMe123!"


def jwt_claims(token):
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


class RulesTests(TestCase):
    def test_gtin_check_digit(self):
        self.assertTrue(all(rules.is_valid_gtin(b["gtin"]) for b in BATCHES))
        self.assertFalse(rules.is_valid_gtin("06190001000010"))
        self.assertFalse(rules.is_valid_gtin("abc"))

    def test_sustained_excursion_needs_30_minutes(self):
        t0 = datetime(2026, 11, 17, 14, 0, tzinfo=dt_tz.utc)
        series = [(t0 + timedelta(minutes=10 * i), 9.5) for i in range(4)]  # 30 min
        self.assertTrue(rules.is_sustained_excursion(series))
        self.assertFalse(rules.is_sustained_excursion(series[:3]))          # only 20 min
        series[1] = (series[1][0], 7.0)                                      # run broken
        self.assertFalse(rules.is_sustained_excursion(series))


class ApiBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_demo_data(PWD)

    def login(self, username):
        r = self.client.post("/api/auth/login/", {"username": username, "password": PWD},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def auth(self, username):
        return {"HTTP_AUTHORIZATION": f"Bearer {self.login(username)['access']}"}


class AuthTests(ApiBase):
    def test_register_always_creates_pharmacist(self):
        r = self.client.post("/api/auth/register/", {
            "username": "newbie", "password": "Str0ng!Pass#2026", "governorate": "Sfax",
            "role": "NATIONAL_ADMIN"}, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(StakeholderUser.objects.get(username="newbie").role, "PHARMACIST")

    def test_register_rejects_weak_password_and_bad_wallet(self):
        r = self.client.post("/api/auth/register/", {"username": "x", "password": "12345678"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/auth/register/", {"username": "y", "password": "Str0ng!Pass#2026",
                             "wallet_address": "0x123"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_login_embeds_custom_claims_and_refresh_works(self):
        tokens = self.login("auditor_sfax")
        claims = jwt_claims(tokens["access"])
        self.assertEqual(claims["role"], "REGIONAL_AUDITOR")
        self.assertEqual(claims["governorate"], "Sfax")
        self.assertIn("wallet_address", claims)
        r = self.client.post("/api/auth/refresh/", {"refresh": tokens["refresh"]}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("access", r.json())

    def test_unauthenticated_is_rejected(self):
        self.assertEqual(self.client.get("/api/v1/batches/").status_code, 401)


class RbacAndScopeTests(ApiBase):
    def test_pharmacist_only_sees_own_governorate(self):
        r = self.client.get("/api/v1/batches/", **self.auth("pharma_tunis"))
        govs = {b["assigned_governorate"] for b in r.json()["results"]}
        self.assertEqual(govs, {"Tunis"})

    def test_admin_sees_all_governorates(self):
        r = self.client.get("/api/v1/batches/", **self.auth("admin_pct"))
        self.assertEqual(r.json()["count"], len(BATCHES))

    def test_pharmacist_cannot_read_anomalies_or_write_facilities(self):
        h = self.auth("pharma_tunis")
        self.assertEqual(self.client.get("/api/v1/anomalies/", **h).status_code, 403)
        r = self.client.post("/api/v1/facilities/", {"name": "x", "facility_type": "PCT_DEPOT",
                             "governorate": "Tunis", "authorized_stock_limit": 1},
                             content_type="application/json", **h)
        self.assertEqual(r.status_code, 403)

    def test_admin_can_create_facility_and_gtin_is_validated(self):
        h = self.auth("admin_pct")
        r = self.client.post("/api/v1/facilities/", {"name": "Hopital Test", "facility_type": "HOSPITAL_PHARMACY",
                             "governorate": "Gafsa", "authorized_stock_limit": 100},
                             content_type="application/json", **h)
        self.assertEqual(r.status_code, 201, r.content)
        bad = self.client.post("/api/v1/batches/", {"gs1_gtin": "06190001000010", "lot_number": "X1",
                               "medicine_name": "Test", "expiry_date": "2027-01-01",
                               "assigned_governorate": "Tunis"}, content_type="application/json", **h)
        self.assertEqual(bad.status_code, 400)
        self.assertIn("gs1_gtin", bad.json())

    def test_out_of_zone_custody_scan_raises_critical_anomaly(self):
        h = self.auth("pharma_tunis")
        tataouine_batch = MedicineBatch.objects.get(assigned_governorate="Tataouine")
        tunis_node = ColdChainNode.objects.get(node_code="CN-TUN-FRIDGE-01")
        r = self.client.post("/api/v1/custody-events/", {"batch": str(tataouine_batch.id), "to_node": tunis_node.id},
                             content_type="application/json", **h)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(r.json()["is_within_assigned_zone"])
        a = AnomalyEvent.objects.get()
        self.assertEqual((a.anomaly_type, a.severity), ("OUT_OF_ZONE_SCAN", "CRITICAL"))
        # the batch did NOT move
        tataouine_batch.refresh_from_db()
        self.assertEqual(tataouine_batch.current_node.node_code, "TAT-FRIDGE-01")

    def test_pharmacist_cannot_scan_into_other_governorate_node(self):
        h = self.auth("pharma_tunis")
        batch = MedicineBatch.objects.get(assigned_governorate="Sfax")
        sfax_node = ColdChainNode.objects.get(node_code="HC-SFX-FRIDGE-01")
        r = self.client.post("/api/v1/custody-events/", {"batch": str(batch.id), "to_node": sfax_node.id},
                             content_type="application/json", **h)
        self.assertEqual(r.status_code, 400)

    def test_darja_intent_queues_execution(self):
        r = self.client.post("/api/v1/darja-intent/", {"darja_input": "el frigo fi Charles Nicolle skhoun barcha",
                             "node_code": "CN-TUN-FRIDGE-01"}, content_type="application/json",
                             **self.auth("pharma_tunis"))
        self.assertEqual(r.status_code, 202, r.content)
        self.assertEqual(AgentLoopExecution.objects.count(), 1)

    def test_rest_telemetry_post_is_marked_rest(self):
        node = ColdChainNode.objects.get(node_code="CN-TUN-FRIDGE-01")
        r = self.client.post("/api/v1/telemetry/", {"node": node.id, "timestamp": "2026-11-17T10:00:00Z",
                             "metric_type": "TEMP", "value": 5.2}, content_type="application/json",
                             **self.auth("pharma_tunis"))
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["ingestion_protocol"], "REST")


class GraphQLTests(ApiBase):
    QUERY = """{ facilities { name governorate nodes { nodeCode latestAnomalies { anomalyType severity }
                 agentExecutions { threadId zkReceipt { txHash } } } } }"""

    def gql(self, query, username=None):
        extra = self.auth(username) if username else {}
        return self.client.post("/graphql/", {"query": query}, content_type="application/json", **extra).json()

    def test_requires_jwt(self):
        out = self.gql(self.QUERY)
        self.assertIn("errors", out)

    def test_graphql_post_works_with_csrf_enforced(self):
        """Une API JWT n'utilise pas de cookie CSRF : le POST doit passer même quand le CSRF est vérifié."""
        from django.test import Client
        strict = Client(enforce_csrf_checks=True)
        token = self.login("admin_pct")["access"]
        r = strict.post("/graphql/", {"query": self.QUERY}, content_type="application/json",
                        HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertNotIn("errors", r.json())    

    def test_nested_query_and_scope(self):
        out = self.gql(self.QUERY, "pharma_tunis")
        self.assertNotIn("errors", out, out)
        self.assertEqual({f["governorate"] for f in out["data"]["facilities"]}, {"Tunis"})

    def test_dataloader_prevents_n_plus_1(self):
        node = ColdChainNode.objects.get(node_code="CN-TUN-FRIDGE-01")
        for i in range(5):
            ex = AgentLoopExecution.objects.create(node=node, thread_id=f"t{i}", trigger_source="gRPC_Anomaly")
            OnChainZKReceipt.objects.create(agent_execution=ex, zk_commitment_hash=f"0x{i:064x}",
                                            tx_hash=f"0x{i + 100:064x}", block_number=i)
        headers = self.auth("admin_pct")
        with CaptureQueriesContext(connection) as small:
            self.client.post("/graphql/", {"query": self.QUERY}, content_type="application/json", **headers)
        # add many more facilities/nodes: query count must not grow
        from .models import HealthFacility
        for i in range(8):
            f = HealthFacility.objects.create(name=f"Extra {i}", facility_type="HOSPITAL_PHARMACY",
                                              governorate="Gafsa", authorized_stock_limit=10)
            ColdChainNode.objects.create(facility=f, owner=StakeholderUser.objects.get(username="pharma_tunis"),
                                         node_code=f"EXTRA-{i}")
        with CaptureQueriesContext(connection) as large:
            out = self.client.post("/graphql/", {"query": self.QUERY}, content_type="application/json", **headers).json()
        self.assertNotIn("errors", out, out)
        self.assertGreater(len(small), 3)
        self.assertEqual(len(small), len(large), "N+1 detected: query count grew with data size")


class IngestionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_demo_data(PWD)

    def packet(self, node, gov, metric, value, ts, lot="", gtin=""):
        p = SimpleNamespace(node_code=node, governorate=gov, metric_type=metric, value=value,
                            iso_timestamp=ts.isoformat(), signature_hmac="", lot_number=lot, gs1_gtin=gtin)
        p.signature_hmac = expected_signature(p)
        return p

    def test_bad_signature_and_unknown_node_rejected(self):
        t = datetime(2026, 11, 17, 14, 0, tzinfo=dt_tz.utc)
        p = self.packet("CN-TUN-FRIDGE-01", "Tunis", "TEMP", 5.0, t)
        p.signature_hmac = "00" * 32
        self.assertEqual(ingest_packet(p, {}).reason, "bad_signature")
        self.assertEqual(ingest_packet(self.packet("NOPE", "Tunis", "TEMP", 5.0, t), {}).reason, "unknown_node")

    def test_thermal_excursion_becomes_critical_after_30_minutes(self):
        t0 = datetime(2026, 11, 17, 14, 0, tzinfo=dt_tz.utc)
        cache, results = {}, []
        for i in range(5):  # 10-minute cadence, 9.6 C
            results.append(ingest_packet(self.packet("CN-TUN-FRIDGE-01", "Tunis", "TEMP", 9.6,
                                                     t0 + timedelta(minutes=10 * i)), cache))
        sev = [r.anomaly.severity if r.anomaly else None for r in results]
        self.assertEqual(sev, ["MEDIUM", None, None, "CRITICAL", None])   # dedup within 2 hours
        self.assertTrue(results[3].thread_id.startswith("pharma-CN-TUN-FRIDGE-01-"))

    def test_normal_temperature_creates_no_anomaly(self):
        t = datetime(2026, 11, 17, 9, 0, tzinfo=dt_tz.utc)
        r = ingest_packet(self.packet("CN-TUN-FRIDGE-01", "Tunis", "TEMP", 5.0, t), {})
        self.assertTrue(r.accepted)
        self.assertIsNone(r.anomaly)

    def test_scan_outside_assigned_governorate_is_critical(self):
        b = BATCHES[4]  # assigned to Tataouine
        t = datetime(2026, 11, 17, 17, 0, tzinfo=dt_tz.utc)
        r = ingest_packet(self.packet("HC-SFX-FRIDGE-01", "Sfax", "SCAN", 1.0, t, b["lot"], b["gtin"]), {})
        self.assertEqual(r.anomaly.anomaly_type, "OUT_OF_ZONE_SCAN")
        self.assertEqual(r.anomaly.severity, "CRITICAL")
