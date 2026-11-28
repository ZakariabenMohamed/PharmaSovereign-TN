"""
Standalone Test Runner for Week 2: PharmaSovereign-TN
Evaluates:
1. Dual ML Anomaly & Forecasting Engine (IsolationForest + Rolling Z-Score + 24h Deficit Forecaster)
2. Custom Python FastMCP Server (Resources & Tools)
3. 3 Modular Python Agent Skills (GS1Barcode, ColdChainDrift, ZKBatchCustody)
4. Stateful LangGraph Agent Loop End-to-End Orchestration
"""
import sys
import unittest

# Ensure repo root and backend/ are in sys.path
import os
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from backend.tunisovereign_core.ml_anomaly import PharmaColdChainAnomalyEngine
from mcp_server.tunisovereign_mcp import (
    calculate_emergency_rebalancing_plan,
    calculate_sovereign_quota_allocation,
    evaluate_cold_chain_thermal_integrity,
    get_critical_medicine_shortages,
    get_facilities_catalog,
    get_governorate_cold_chain_policy,
    pct_coldchain_auditor_system_prompt,
)
from agent.skills.tunisovereign_skills import (
    ColdChainThermalDriftSkill,
    DarjaDialectParserSkill,
    GS1BarcodeAndLotVerifierSkill,
    TelemetryAnomalySkill,
    ZKBatchCustodyProverSkill,
    ZKContractSettlementSkill,
    is_valid_gtin,
)
from agent.langgraph_agent import run_sovereign_agent_loop


class TestWeek2MLAnomaly(unittest.TestCase):
    def setUp(self):
        self.engine = PharmaColdChainAnomalyEngine(contamination=0.08, random_state=42)

    def test_synthetic_benchmark_f1_score(self):
        metrics = self.engine.fit_and_evaluate_synthetic_benchmark(n_samples=600, n_anomalies=48)
        self.assertEqual(metrics["samples"], 600)
        self.assertEqual(metrics["injected_anomalies"], 48)
        self.assertGreaterEqual(metrics["precision"], 0.85)
        self.assertGreaterEqual(metrics["recall"], 0.85)
        self.assertGreaterEqual(metrics["f1_score"], 0.85)

    def test_rolling_z_score_detection(self):
        normal_series = [4.9, 5.1, 5.0, 5.2, 4.8, 5.1]
        z_norm, mu, sigma = self.engine.compute_rolling_z_score(normal_series)
        self.assertLess(abs(z_norm), 1.5)

        spike_series = [4.9, 5.1, 5.0, 5.2, 4.8, 10.2]
        z_spike, _, _ = self.engine.compute_rolling_z_score(spike_series)
        self.assertGreater(z_spike, 2.0)

    def test_forecast_stock_deficit_24h(self):
        forecast = self.engine.forecast_stock_deficit_24h(
            current_stock=250.0,
            hourly_depletion_rate=20.0,
            authorized_limit=2000.0,
            safety_buffer_pct=0.20,
        )
        self.assertTrue(forecast["is_stockout_risk"])
        self.assertGreater(forecast["forecasted_deficit_24h"], 0.0)
        self.assertLess(forecast["runway_days"], 2.0)

    def test_score_telemetry_modes(self):
        # 1. Normal
        normal = self.engine.score_telemetry(temp_c=5.1)
        self.assertFalse(normal["is_anomaly"])
        self.assertEqual(normal["severity"], "LOW")

        # 2. Excursion
        excursion = self.engine.score_telemetry(temp_c=10.5, dt_rate=0.2)
        self.assertTrue(excursion["is_anomaly"])
        self.assertEqual(excursion["severity"], "CRITICAL")
        self.assertEqual(excursion["anomaly_type"], "THERMAL_EXCURSION")

        # 3. Out of zone diversion
        diversion = self.engine.score_telemetry(temp_c=5.0, is_out_of_zone=True)
        self.assertTrue(diversion["is_anomaly"])
        self.assertEqual(diversion["severity"], "CRITICAL")
        self.assertEqual(diversion["anomaly_type"], "OUT_OF_ZONE_SCAN")


class TestWeek2FastMCPServer(unittest.TestCase):
    def test_critical_shortages_resource(self):
        res = get_critical_medicine_shortages()
        self.assertEqual(res["authority"], "Pharmacie Centrale de Tunisie (PCT)")
        self.assertGreaterEqual(res["total_monitored_strategic_medicines"], 2)
        self.assertIn("medicines", res)

    def test_governorate_cold_chain_policy(self):
        pol = get_governorate_cold_chain_policy("Tataouine")
        self.assertEqual(pol["min_temp_c"], 2.0)
        self.assertEqual(pol["max_temp_c"], 8.0)
        self.assertEqual(pol["critical_temp_c"], 8.5)
        self.assertIn("Priority-A", pol["priority_tier"])

    def test_facilities_catalog(self):
        cat = get_facilities_catalog()
        self.assertGreaterEqual(len(cat["facilities"]), 4)

    def test_emergency_rebalancing_plan_tool(self):
        plan = calculate_emergency_rebalancing_plan(
            medicine_gtin="06190001000018",
            deficit_governorate="Tataouine",
            required_units=500,
        )
        self.assertTrue(plan["transfer_approved"])
        self.assertEqual(plan["approved_units"], 500)
        self.assertTrue(plan["within_quota"])
        self.assertIn("PCT Depot Tunis", plan["source_facility"])

    def test_thermal_integrity_tool(self):
        # 4 consecutive readings > 8.5 C at 10-min cadence = 40 min excursion (> 30 min limit)
        eval_res = evaluate_cold_chain_thermal_integrity(
            node_code="CN-TUN-FRIDGE-01",
            temp_readings=[5.0, 5.2, 9.2, 9.5, 9.6, 9.8],
            time_step_minutes=10.0,
        )
        self.assertEqual(eval_res["verdict"], "CRITICAL_QUARANTINE_MANDATED")
        self.assertFalse(eval_res["integrity_preserved"])
        self.assertGreaterEqual(eval_res["excursion_duration_min"], 30.0)

    def test_prompt_generation(self):
        p = pct_coldchain_auditor_system_prompt("Tunis", "CHU Charles Nicolle")
        self.assertIn("CHU Charles Nicolle", p)
        self.assertIn("2.0°C to 8.0°C", p)


class TestWeek2ModularSkills(unittest.TestCase):
    def test_gs1_checksum_and_authenticity(self):
        skill = GS1BarcodeAndLotVerifierSkill()

        # Valid GS1
        v_ok = skill.verify_gs1_barcode(
            gtin="06190001000018",
            lot_number="INS-2026-A01",
            assigned_governorate="Tunis",
            scanned_governorate="Tunis",
        )
        self.assertTrue(v_ok["is_authentic"])
        self.assertEqual(v_ok["status"], "VERIFIED_AUTHENTIC")

        # Invalid GS1 checksum
        v_bad = skill.verify_gs1_barcode(
            gtin="06190001000010",
            lot_number="FAKE-001",
            assigned_governorate="Tunis",
            scanned_governorate="Tunis",
        )
        self.assertFalse(v_bad["is_authentic"])
        self.assertEqual(v_bad["status"], "INVALID_GS1_CHECKSUM")

        # Out-of-zone parallel trade detection
        v_div = skill.verify_gs1_barcode(
            gtin="06190004000015",
            lot_number="INS-2026-A03",
            assigned_governorate="Tataouine",
            scanned_governorate="Sfax",
        )
        self.assertEqual(v_div["status"], "DIVERSION_DETECTED")
        self.assertEqual(v_div["risk_level"], "CRITICAL")

    def test_darja_intent_parser(self):
        skill = GS1BarcodeAndLotVerifierSkill()
        res = skill.parse_darja_intent("urgent ya docteur fi Charles Nicolle el frigo skhoun barcha w l'insuline bech tfassed!")
        self.assertEqual(res["governorate"], "Tunis")
        self.assertTrue(res["is_emergency"])
        self.assertIn("Insuline", res["detected_medicine"])

    def test_cold_chain_thermal_drift_skill(self):
        skill = ColdChainThermalDriftSkill()
        temps = [4.8, 5.0, 5.2, 9.2, 9.5, 9.8, 10.1]
        drift = skill.execute_thermal_analysis("TAT-FRIDGE-01", temps)
        self.assertTrue(drift["is_anomaly"])
        self.assertEqual(drift["severity"], "CRITICAL")
        self.assertGreaterEqual(drift["excursion_duration_min"], 30.0)

    def test_zk_custody_prover_skill(self):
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

        # Quota violation must be rejected
        with self.assertRaises(AssertionError):
            skill.generate_custody_proof(
                batch_id="batch-001",
                lot_number="INS-2026-A01",
                from_node="PCT-TUN-COLD-01",
                to_node="TAT-FRIDGE-01",
                transferred_units=3000,
                authorized_quota=2500,
                governorate="Tataouine",
                thread_id="test-thread-002",
            )


class TestWeek2AgentLoop(unittest.TestCase):
    def test_end_to_end_agent_orchestration(self):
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


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
