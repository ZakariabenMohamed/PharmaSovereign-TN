import base64
import json
from datetime import datetime, timedelta, timezone as dt_tz
from types import SimpleNamespace

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from . import rules, tests_env  # noqa: F401  (isolates agent/blockchain/LLM for tests)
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

    def test_darja_intent_runs_agent_and_settles(self):
        r = self.client.post("/api/v1/darja-intent/", {"darja_input": "el frigo fi Charles Nicolle skhoun barcha",
                             "node_code": "CN-TUN-FRIDGE-01"}, content_type="application/json",
                             **self.auth("pharma_tunis"))
        # Week 3: the LangGraph agent now runs inside the webhook and settles on-chain (201)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["status"], "SETTLED")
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


class Week2MLAnomalyTests(TestCase):
    """Week 2: ML Anomaly Detection & Forecasting Engine tests."""

    def setUp(self):
        from .ml_anomaly import PharmaColdChainAnomalyEngine
        self.engine = PharmaColdChainAnomalyEngine(contamination=0.08, random_state=42)

    def test_synthetic_benchmark_achieves_high_f1_score(self):
        metrics = self.engine.fit_and_evaluate_synthetic_benchmark(n_samples=500, n_anomalies=40)
        self.assertEqual(metrics["samples"], 500)
        self.assertEqual(metrics["injected_anomalies"], 40)
        self.assertGreaterEqual(metrics["precision"], 0.85)
        self.assertGreaterEqual(metrics["recall"], 0.85)
        self.assertGreaterEqual(metrics["f1_score"], 0.85)

    def test_rolling_z_score_detects_sudden_thermal_spike(self):
        normal_series = [4.8, 5.0, 5.1, 4.9, 5.2, 5.0]
        z_norm, mu, sigma = self.engine.compute_rolling_z_score(normal_series)
        self.assertLess(abs(z_norm), 1.5)

        spike_series = [4.8, 5.0, 5.1, 4.9, 5.2, 10.5]
        z_spike, _, _ = self.engine.compute_rolling_z_score(spike_series)
        self.assertGreater(z_spike, 2.0)

    def test_24h_stock_deficit_forecaster(self):
        # Facility with authorized stock 2000, current stock 300, depleting at 20 units/hour
        forecast = self.engine.forecast_stock_deficit_24h(
            current_stock=300.0,
            hourly_depletion_rate=20.0,
            authorized_limit=2000.0,
            safety_buffer_pct=0.20,
        )
        self.assertTrue(forecast["is_stockout_risk"])
        self.assertGreater(forecast["forecasted_deficit_24h"], 0.0)
        self.assertLess(forecast["runway_days"], 2.0)

    def test_score_telemetry_critical_thermal_and_diversion(self):
        res_norm = self.engine.score_telemetry(temp_c=5.2)
        self.assertFalse(res_norm["is_anomaly"])
        self.assertEqual(res_norm["severity"], "LOW")

        res_thermal = self.engine.score_telemetry(temp_c=10.2, dt_rate=0.2)
        self.assertTrue(res_thermal["is_anomaly"])
        self.assertEqual(res_thermal["severity"], "CRITICAL")
        self.assertEqual(res_thermal["anomaly_type"], "THERMAL_EXCURSION")

        res_diversion = self.engine.score_telemetry(temp_c=5.0, is_out_of_zone=True)
        self.assertTrue(res_diversion["is_anomaly"])
        self.assertEqual(res_diversion["severity"], "CRITICAL")
        self.assertEqual(res_diversion["anomaly_type"], "OUT_OF_ZONE_SCAN")


class Week2FastMCPTests(TestCase):
    """Week 2: Custom Python FastMCP Server resources & tools tests."""

    def test_critical_shortages_resource(self):
        from mcp_server.tunisovereign_mcp import get_critical_medicine_shortages
        data = get_critical_medicine_shortages()
        self.assertEqual(data["authority"], "Pharmacie Centrale de Tunisie (PCT)")
        self.assertGreaterEqual(data["total_monitored_strategic_medicines"], 2)
        self.assertIn("medicines", data)

    def test_governorate_cold_chain_policy_resource(self):
        from mcp_server.tunisovereign_mcp import get_governorate_cold_chain_policy
        pol = get_governorate_cold_chain_policy("Tataouine")
        self.assertEqual(pol["min_temp_c"], 2.0)
        self.assertEqual(pol["max_temp_c"], 8.0)
        self.assertEqual(pol["critical_temp_c"], 8.5)
        self.assertIn("Priority-A", pol["priority_tier"])

    def test_emergency_rebalancing_tool(self):
        from mcp_server.tunisovereign_mcp import calculate_emergency_rebalancing_plan
        plan = calculate_emergency_rebalancing_plan(
            medicine_gtin="06190001000018",
            deficit_governorate="Tataouine",
            required_units=400,
        )
        self.assertTrue(plan["transfer_approved"])
        self.assertEqual(plan["approved_units"], 400)
        self.assertTrue(plan["within_quota"])
        self.assertIn("PCT Depot Tunis", plan["source_facility"])

    def test_thermal_integrity_tool_quarantine(self):
        from mcp_server.tunisovereign_mcp import evaluate_cold_chain_thermal_integrity
        # 4 consecutive readings > 8.5 C at 10-min cadence = 40 min excursion (> 30 min limit)
        eval_res = evaluate_cold_chain_thermal_integrity(
            node_code="CN-TUN-FRIDGE-01",
            temp_readings=[5.0, 5.2, 9.2, 9.5, 9.6, 9.8],
            time_step_minutes=10.0,
        )
        self.assertEqual(eval_res["verdict"], "CRITICAL_QUARANTINE_MANDATED")
        self.assertFalse(eval_res["integrity_preserved"])
        self.assertGreaterEqual(eval_res["excursion_duration_min"], 30.0)


class Week2ModularSkillsTests(TestCase):
    """Week 2: 3 Modular Python Agent Skills tests."""

    def test_gs1_skill_authenticity_and_diversion(self):
        from agent.skills.tunisovereign_skills import GS1BarcodeAndLotVerifierSkill
        skill = GS1BarcodeAndLotVerifierSkill()

        # Valid in-zone
        v_ok = skill.verify_gs1_barcode(
            gtin="06190001000018",
            lot_number="INS-2026-A01",
            assigned_governorate="Tunis",
            scanned_governorate="Tunis",
        )
        self.assertTrue(v_ok["is_authentic"])
        self.assertEqual(v_ok["status"], "VERIFIED_AUTHENTIC")

        # Invalid checksum
        v_bad = skill.verify_gs1_barcode(
            gtin="06190001000010",  # bad check digit
            lot_number="FAKE-001",
            assigned_governorate="Tunis",
            scanned_governorate="Tunis",
        )
        self.assertFalse(v_bad["is_authentic"])
        self.assertEqual(v_bad["status"], "INVALID_GS1_CHECKSUM")

        # Out-of-zone diversion
        v_div = skill.verify_gs1_barcode(
            gtin="06190004000015",
            lot_number="INS-2026-A03",
            assigned_governorate="Tataouine",
            scanned_governorate="Sfax",
        )
        self.assertEqual(v_div["status"], "DIVERSION_DETECTED")
        self.assertEqual(v_div["risk_level"], "CRITICAL")

    def test_darja_intent_parsing(self):
        from agent.skills.tunisovereign_skills import GS1BarcodeAndLotVerifierSkill
        skill = GS1BarcodeAndLotVerifierSkill()
        res = skill.parse_darja_intent("urgent fi Tataouine el frigo fesed wel insuline bech tfassed!")
        self.assertEqual(res["governorate"], "Tataouine")
        self.assertTrue(res["is_emergency"])
        self.assertIn("Insuline", res["detected_medicine"])

    def test_cold_chain_thermal_drift_skill(self):
        from agent.skills.tunisovereign_skills import ColdChainThermalDriftSkill
        skill = ColdChainThermalDriftSkill()
        temps = [4.8, 5.0, 5.1, 9.2, 9.5, 9.8, 10.1]
        res = skill.execute_thermal_analysis("TAT-FRIDGE-01", temps)
        self.assertTrue(res["is_anomaly"])
        self.assertEqual(res["severity"], "CRITICAL")
        self.assertGreaterEqual(res["excursion_duration_min"], 30.0)

    def test_zk_custody_prover_skill(self):
        from agent.skills.tunisovereign_skills import ZKBatchCustodyProverSkill
        skill = ZKBatchCustodyProverSkill()
        zk_res = skill.generate_custody_proof(
            batch_id="batch-001",
            lot_number="INS-2026-A01",
            from_node="PCT-TUN-COLD-01",
            to_node="TAT-FRIDGE-01",
            transferred_units=500,
            authorized_quota=2500,
            governorate="Tataouine",
            thread_id="test-thread-001",
        )
        self.assertTrue(zk_res["zk_commitment_hash"].startswith("0x"))
        self.assertEqual(len(zk_res["zk_commitment_hash"]), 66)
        self.assertTrue(zk_res["public_inputs"]["quota_compliance_verified"])

        # Quota violation should raise AssertionError
        with self.assertRaises(AssertionError):
            skill.generate_custody_proof(
                batch_id="batch-001",
                lot_number="INS-2026-A01",
                from_node="PCT-TUN-COLD-01",
                to_node="TAT-FRIDGE-01",
                transferred_units=3000,
                authorized_quota=2500,  # 3000 > 2500!
                governorate="Tataouine",
                thread_id="test-thread-002",
            )


class Week2AgentLoopEndToEndTests(TestCase):
    """Week 2: End-to-end 5-node Agent Loop integration test."""

    def test_end_to_end_agent_loop_execution(self):
        from agent.langgraph_agent import run_sovereign_agent_loop
        initial_state = {
            "thread_id": "test-ds2-sfax-001",
            "node_code": "HC-SFX-FRIDGE-01",
            "darja_input": "Ya docteur fi Sfax el frigo tal3et lil 10 darjet urgent!",
            "gtin": "06190001000018",
            "lot_number": "INS-2026-A01",
            "assigned_governorate": "Tunis",
            "scanned_governorate": "Sfax",
            "temp_c": 10.2,
            "temperatures_history": [5.1, 5.4, 8.2, 9.5, 10.2],
        }
        final_state = run_sovereign_agent_loop(initial_state)
        self.assertIn("GS1BarcodeAndLotVerifierSkill", final_state["skills_trace"])
        self.assertIn("ColdChainThermalDriftSkill", final_state["skills_trace"])
        self.assertIn("ZKBatchCustodyProverSkill", final_state["skills_trace"])
        self.assertEqual(final_state["anomaly_report"]["severity"], "CRITICAL")
        self.assertTrue(final_state["zk_receipt"]["zk_commitment_hash"].startswith("0x"))
        self.assertIn("Audited batch INS-2026-A01", final_state["final_explanation"])


class Week2IngestionIntegrationTests(TestCase):
    """Week 2: ML anomaly score population in Django ingestion."""

    @classmethod
    def setUpTestData(cls):
        seed_demo_data(PWD)

    def packet(self, node, gov, metric, value, ts, lot="", gtin=""):
        p = SimpleNamespace(node_code=node, governorate=gov, metric_type=metric, value=value,
                            iso_timestamp=ts.isoformat(), signature_hmac="", lot_number=lot, gs1_gtin=gtin)
        p.signature_hmac = expected_signature(p)
        return p

    def test_temperature_ingestion_sets_ml_detection_method_and_score(self):
        t0 = datetime(2026, 11, 17, 14, 0, tzinfo=dt_tz.utc)
        cache = {}
        # Ingest a severe excursion
        for i in range(4):
            ingest_packet(self.packet("CN-TUN-FRIDGE-01", "Tunis", "TEMP", 9.8,
                                      t0 + timedelta(minutes=10 * i)), cache)
        crit_anomaly = AnomalyEvent.objects.filter(severity=AnomalyEvent.Severity.CRITICAL).first()
        self.assertIsNotNone(crit_anomaly)
        self.assertEqual(crit_anomaly.detection_method, AnomalyEvent.Method.ISOLATION_FOREST)
        self.assertGreater(crit_anomaly.isolation_forest_score, 0.0)

    def test_stock_ingestion_detects_stockout_risk_and_forecasts_deficit(self):
        t0 = datetime(2026, 11, 17, 12, 0, tzinfo=dt_tz.utc)
        # Facility authorized stock limit is 8000; value=200 has severe deficit
        res = ingest_packet(self.packet("CN-TUN-FRIDGE-01", "Tunis", "STOCK", 200.0, t0), {})
        self.assertTrue(res.accepted)
        stock_anomaly = AnomalyEvent.objects.filter(anomaly_type=AnomalyEvent.AnomalyType.STOCKOUT_RISK).first()
        self.assertIsNotNone(stock_anomaly)
        self.assertGreater(stock_anomaly.forecasted_deficit_24h, 0.0)
        self.assertEqual(stock_anomaly.detection_method, AnomalyEvent.Method.ZSCORE)
