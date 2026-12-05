"""
Django <-> LangGraph bridge (Week 3).

Builds the agent's initial state from the ORM (node, batch, last temperature readings), runs the StateGraph with
the execution's thread_id, and persists the outcome: AgentLoopExecution (+ node trace), OnChainZKReceipt
(real tx hash / block / contract address) and the off-chain ZKOpeningSecret.
"""
import logging
from typing import Any, Dict, Optional

from django.db import transaction

from .models import (
    AgentLoopExecution, ColdChainNode, ColdChainReading, MedicineBatch, OnChainZKReceipt, ZKOpeningSecret,
)

log = logging.getLogger("tunisovereign.agent_service")
S = AgentLoopExecution.Status


def _batch_for(execution: AgentLoopExecution, gtin: str = "", lot: str = "") -> Optional[MedicineBatch]:
    if execution.batch_id:
        return execution.batch
    if gtin and lot:
        return MedicineBatch.objects.filter(gs1_gtin=gtin, lot_number=lot).first()
    if execution.node_id:
        return execution.node.batches.exclude(status=MedicineBatch.Status.EXPIRED).first()
    return None


def build_initial_state(execution: AgentLoopExecution, requested_units: Optional[int] = None,
                        gtin: str = "", lot: str = "") -> Dict[str, Any]:
    state: Dict[str, Any] = {"thread_id": execution.thread_id, "darja_input": execution.darja_transcript}
    node: Optional[ColdChainNode] = execution.node
    batch = _batch_for(execution, gtin, lot)
    if node:
        state["node_code"] = node.node_code
        state["scanned_governorate"] = node.facility.governorate
        temps = list(ColdChainReading.objects.filter(node=node, metric_type=ColdChainReading.MetricType.TEMPERATURE)
                     .order_by("-timestamp").values_list("value", flat=True)[:12])
        if temps:
            temps.reverse()
            state["temperatures_history"] = temps
            state["temp_c"] = temps[-1]
    if batch:
        state.update(gtin=batch.gs1_gtin, lot_number=batch.lot_number,
                     assigned_governorate=batch.assigned_governorate)
    else:
        if gtin:
            state["gtin"] = gtin
        if lot:
            state["lot_number"] = lot
    if requested_units:
        state["requested_units"] = int(requested_units)
    return state


@transaction.atomic
def persist_state(execution: AgentLoopExecution, state: Dict[str, Any]) -> AgentLoopExecution:
    intent = dict(state.get("parsed_intent") or {})
    report = state.get("anomaly_report") or {}
    mcp = state.get("mcp_allocation") or {}
    execution.status = state.get("status", S.FAILED)
    execution.parsed_intent_json = {**intent, "anomaly": {k: report.get(k) for k in
                                    ("severity", "anomaly_type", "is_anomaly", "mkt_c", "diagnosis")},
                                    "mcp": mcp, "plan": state.get("plan", {}), "gate": state.get("gate", {})}
    trace = state.get("skills_trace", [])
    execution.skills_executed = [t for t in trace if "Skill" in t]
    execution.mcp_tools_invoked = [t for t in trace if t.startswith("FastMCP::") or t.startswith("Web3.py::")]
    execution.final_recommendation = state.get("final_explanation", "")
    if state.get("llm_summary"):
        execution.final_recommendation += f"\n\nLLM summary: {state['llm_summary']}"
    execution.confidence_score = float(report.get("anomaly_confidence", 0.0) or 0.0)
    execution.llm_provider = state.get("llm_provider", "")[:80]
    execution.node_trace_json = state.get("node_trace", [])
    execution.approval_json = state.get("approval_request") or state.get("approval") or {}
    execution.save()

    zk = state.get("zk_receipt") or {}
    if execution.status == S.SETTLED and zk.get("tx_hash"):
        receipt, _ = OnChainZKReceipt.objects.update_or_create(
            agent_execution=execution,
            defaults=dict(zk_commitment_hash=zk["zk_commitment_hash"], public_inputs_json=zk["public_inputs"],
                          tx_hash=zk["tx_hash"], block_number=zk["block_number"], network_name=zk["network"][:32],
                          is_verified_on_chain=bool(zk.get("is_verified_on_chain")),
                          contract_address=zk.get("contract_address", ""), chain_id=zk.get("chain_id"),
                          gas_used=zk.get("gas_used")))
        opening = state.get("zk_private_opening")
        if opening:
            ZKOpeningSecret.objects.update_or_create(
                receipt=receipt, defaults={"witness": opening["witness"], "salt_hex": opening["salt"]})
    # Week 4: tell n8n (boundary automation) once the run reached a state a human must know about.
    # Best effort, background thread, no-op when N8N_WEBHOOK_URL is empty.
    from .alerts import notify_n8n
    notify_n8n(execution)
    return execution


def run_execution(execution: AgentLoopExecution, requested_units: Optional[int] = None,
                  gtin: str = "", lot: str = "") -> AgentLoopExecution:
    """Run the LangGraph loop for an execution row and persist the result. Never raises (status=FAILED instead)."""
    from agent.langgraph_agent import run_sovereign_agent_loop
    execution.status = S.RUNNING
    execution.save(update_fields=["status", "updated_at"])
    try:
        state = run_sovereign_agent_loop(build_initial_state(execution, requested_units, gtin, lot))
        return persist_state(execution, state)
    except Exception as exc:  # noqa: BLE001 - surface as FAILED, keep the API alive
        log.exception("Agent loop failed for %s", execution.thread_id)
        execution.status = S.FAILED
        execution.final_recommendation = f"Agent error: {type(exc).__name__}: {exc}"
        execution.save()
        return execution


def resume_execution(execution: AgentLoopExecution, approved: bool, reviewer: str, comment: str = "") -> AgentLoopExecution:
    from agent.langgraph_agent import resume_sovereign_agent_loop
    try:
        state = resume_sovereign_agent_loop(execution.thread_id, approved, reviewer=reviewer, comment=comment)
        return persist_state(execution, state)
    except Exception as exc:  # noqa: BLE001
        log.exception("Resume failed for %s", execution.thread_id)
        execution.status = S.FAILED
        execution.final_recommendation = f"Agent error on resume: {type(exc).__name__}: {exc}"
        execution.save()
        return execution
