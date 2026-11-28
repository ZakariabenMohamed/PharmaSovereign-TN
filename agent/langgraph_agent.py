"""
Stateful Agent Loop (LangGraph State Machine) - Track 2: PharmaSovereign-TN
(Autonomous ZK Drug Authenticity, PCT Cold-Chain & Anti-Leakage Protocol)

Orchestrates 5-node cyclic loop:
1. Intake & Darja/GS1 Node (GS1BarcodeAndLotVerifierSkill / DarjaDialectParserSkill)
2. ML Telemetry Anomaly & Thermal Drift Verification (ColdChainThermalDriftSkill / TelemetryAnomalySkill)
3. Custom FastMCP Server Tool Query (calculate_emergency_rebalancing_plan & calculate_sovereign_quota_allocation)
4. Policy Self-Correction & Quota Gate (ensures transfer <= authorized facility quota)
5. Zero-Knowledge Cryptographic Prover & On-Chain Settlement (ZKBatchCustodyProverSkill)
"""
import os
import sys
from typing import Any, Dict, List, Optional, TypedDict

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agent.skills.tunisovereign_skills import (
    ColdChainThermalDriftSkill,
    DarjaDialectParserSkill,
    GS1BarcodeAndLotVerifierSkill,
    TelemetryAnomalySkill,
    ZKBatchCustodyProverSkill,
    ZKContractSettlementSkill,
)
from mcp_server.tunisovereign_mcp import (
    calculate_emergency_rebalancing_plan,
    calculate_sovereign_quota_allocation,
    evaluate_cold_chain_thermal_integrity,
)


class SovereignAgentState(TypedDict, total=False):
    thread_id: str
    node_code: str
    darja_input: str
    gtin: str
    lot_number: str
    assigned_governorate: str
    scanned_governorate: str
    temp_c: float
    temperatures_history: List[float]
    moisture_pct: float
    flow_l_min: float
    parsed_intent: Dict[str, Any]
    anomaly_report: Dict[str, Any]
    mcp_allocation: Dict[str, Any]
    zk_receipt: Dict[str, Any]
    skills_trace: List[str]
    final_explanation: str


def run_sovereign_agent_loop(initial_state: SovereignAgentState) -> SovereignAgentState:
    """
    Executes the 5-node Stateful Agent Loop integrating FastMCP tools and modular skills.
    """
    state: SovereignAgentState = dict(initial_state)
    state["skills_trace"] = []

    # -------------------------------------------------------------------------
    # Node 1: Intake & Darja / GS1 Verification
    # -------------------------------------------------------------------------
    s1 = GS1BarcodeAndLotVerifierSkill()
    darja_text = state.get("darja_input", "")
    gtin = state.get("gtin", "06190001000018")
    lot_number = state.get("lot_number", "INS-2026-A01")
    assigned_gov = state.get("assigned_governorate", "Tunis")
    scanned_gov = state.get("scanned_governorate", "Tunis")

    # If text input is provided, parse Darja intent
    if darja_text:
        parsed_intent = s1.parse_darja_intent(darja_text, default_gov=scanned_gov)
        gov = parsed_intent["governorate"]
    else:
        gov = scanned_gov
        parsed_intent = {
            "skill": s1.skill_name,
            "governorate": gov,
            "intent_type": "AUTOMATED_TELEMETRY_TRIGGER",
            "requested_units": 500,
        }

    # Cross-verify GS1 barcode and custody zone
    gs1_check = s1.verify_gs1_barcode(
        gtin=gtin,
        lot_number=lot_number,
        assigned_governorate=assigned_gov,
        scanned_governorate=gov,
    )
    parsed_intent["gs1_verification"] = gs1_check

    state["parsed_intent"] = parsed_intent
    state["skills_trace"].append(s1.skill_name)

    # -------------------------------------------------------------------------
    # Node 2: ML Telemetry Anomaly & Thermal Drift Verification
    # -------------------------------------------------------------------------
    s2 = ColdChainThermalDriftSkill()
    temp_c = state.get("temp_c", 5.0)
    temp_hist = state.get("temperatures_history", [temp_c])

    if len(temp_hist) >= 2 or "temperatures_history" in state:
        anomaly_report = s2.execute_thermal_analysis(
            node_code=state.get("node_code", "CN-TUN-FRIDGE-01"),
            temperatures_c=temp_hist,
        )
    else:
        # Fallback to universal execute hook
        moisture = state.get("moisture_pct", 50.0)
        flow = state.get("flow_l_min", 0.0)
        anomaly_report = s2.execute(moisture_pct_or_temp=moisture, temp_c=temp_c, flow_or_rate=flow)

    # Flag out-of-zone scanning as critical anomaly
    if not gs1_check["is_in_assigned_zone"]:
        anomaly_report["is_anomaly"] = True
        anomaly_report["severity"] = "CRITICAL"
        anomaly_report["anomaly_type"] = "OUT_OF_ZONE_SCAN"
        anomaly_report["diagnosis"] = gs1_check["audit_notes"]

    state["anomaly_report"] = anomaly_report
    state["skills_trace"].append(s2.skill_name)

    # -------------------------------------------------------------------------
    # Node 3: FastMCP Tool Query (Emergency Rebalancing & Quota Allocation)
    # -------------------------------------------------------------------------
    req_units = int(parsed_intent.get("requested_units", 500))

    if anomaly_report["is_anomaly"] and anomaly_report["severity"] == "CRITICAL":
        # Emergency transfer rebalancing needed from donor facility
        mcp_res = calculate_emergency_rebalancing_plan(
            medicine_gtin=gtin,
            deficit_governorate=gov,
            required_units=req_units,
        )
        state["skills_trace"].append("FastMCP::calculate_emergency_rebalancing_plan")
    else:
        # Standard quota allocation
        mcp_res = calculate_sovereign_quota_allocation(
            governorate=gov,
            temp_c=temp_c,
            requested_units=float(req_units),
        )
        state["skills_trace"].append("FastMCP::calculate_sovereign_quota_allocation")

    state["mcp_allocation"] = mcp_res

    # -------------------------------------------------------------------------
    # Node 4 & 5: Policy Gate + ZK Smart Contract Settlement
    # -------------------------------------------------------------------------
    s3 = ZKBatchCustodyProverSkill()
    approved_units = int(mcp_res.get("approved_units", req_units))
    max_quota = int(mcp_res.get("max_authorized_quota", mcp_res.get("max_daily_quota", 5000)))

    # Self-correction check
    if approved_units > max_quota:
        approved_units = max_quota  # Cap at authorized quota

    zk_receipt = s3.generate_custody_proof(
        batch_id=f"batch-{lot_number}",
        lot_number=lot_number,
        from_node="PCT-TUN-COLD-01",
        to_node=state.get("node_code", "CN-TUN-FRIDGE-01"),
        transferred_units=approved_units,
        authorized_quota=max_quota,
        governorate=gov,
        thread_id=state.get("thread_id", "pharma-default-001"),
    )

    state["zk_receipt"] = zk_receipt
    state["skills_trace"].append(s3.skill_name)

    # Final human-readable explanation
    state["final_explanation"] = (
        f"[TuniSovereign-AI Agent | Thread {state['thread_id']}] "
        f"Audited batch {lot_number} ({gtin}) for {gov} (Node {state['node_code']}). "
        f"Anomaly status: {anomaly_report.get('severity', 'LOW')} "
        f"(confidence={anomaly_report.get('anomaly_confidence', 0.85):.3f}). "
        f"MCP approved {approved_units} units (<= {max_quota} authorized quota). "
        f"Anchored ZK Commitment {zk_receipt['zk_commitment_hash'][:18]}... "
        f"in Tx {zk_receipt['tx_hash'][:18]}... "
        f"Verdict: {anomaly_report.get('diagnosis', 'Compliant')}."
    )

    return state


if __name__ == "__main__":
    sample_state: SovereignAgentState = {
        "thread_id": "ds2-pharma-sfax-2026-001",
        "node_code": "HC-SFX-FRIDGE-01",
        "darja_input": "Ya docteur fi Sfax el frigo tal3et lil 10 darjet w el insuline bech tfassed, ab3thoulna lot jdid urgent!",
        "gtin": "06190001000018",
        "lot_number": "INS-2026-A01",
        "assigned_governorate": "Tunis",
        "scanned_governorate": "Sfax",
        "temp_c": 10.2,
        "temperatures_history": [5.1, 5.4, 8.2, 9.5, 10.2],
        "moisture_pct": 50.0,
        "flow_l_min": 0.0,
    }
    out = run_sovereign_agent_loop(sample_state)
    print("=================================================================")
    print("🇹🇳 PharmaSovereign-TN Agent Loop Output (Week 2)")
    print("=================================================================")
    print(out["final_explanation"])
    print("\nSkills executed:", " -> ".join(out["skills_trace"]))
    print("ZK Commitment:", out["zk_receipt"]["zk_commitment_hash"])
    print("On-Chain Tx:   ", out["zk_receipt"]["tx_hash"])
    print("=================================================================")
