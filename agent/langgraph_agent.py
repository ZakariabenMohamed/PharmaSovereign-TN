"""
Stateful cyclic LangGraph agent - Track 2: PharmaSovereign-TN            (Week 3 deliverable)

A real ``langgraph.graph.StateGraph`` (typed state, conditional routing, a self-correction cycle,
a human-approval interrupt and persistent checkpoints) replacing the Week 2 sequential function.

                                    +-------------------------------------------+
                                    |            (self-correction cycle)        |
                                    v                                           |
 START -> intake -> mcp_context -> ml_verification -> planner -> mcp_tool -> policy_gate
                                                     (Plan-and-Solve)  (ReAct "Act")     |
                                                                        COMPLIANT -------+--> approval -> zk_prover
          OVER_QUOTA (attempts left) -> replan --------------------------^                     |         -> smart_contract
          REJECT / attempts exhausted -------------------------------------------> finalize <-+---------------+
                                                                                       |
                                                                                      END

* ReAct          : planner (Thought) -> mcp_tool (Action) -> policy_gate (Observation) -> replan (new Thought)
* Plan-and-Solve : the planner drafts the plan (LLM: Groq / Ollama / deterministic fallback), nodes execute it
* Contract gate  : policy_gate (Python) + the Solidity `require(allocated <= maxQuota)` on-chain
* Human gate     : CRITICAL cases above HUMAN_GATE_UNITS pause with ``interrupt()`` until a regional auditor
                   approves/rejects; the run resumes from its PostgreSQL checkpoint (``resume_sovereign_agent_loop``)
* Persistence    : checkpoint after every node (agent/checkpointing.py: PostgresSaver / SqliteSaver / MemorySaver)

Public API (backward compatible with Week 2): ``run_sovereign_agent_loop(initial_state) -> dict``.
"""
from __future__ import annotations

import logging
import operator
import os
import sys
from datetime import datetime, timezone
from typing import Annotated, Any, Callable, Dict, List, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agent import llm as llm_mod
from agent.checkpointing import get_checkpointer
from agent.skills.tunisovereign_skills import (
    ColdChainThermalDriftSkill,
    GS1BarcodeAndLotVerifierSkill,
    ZKBatchCustodyProverSkill,
)
from mcp_server.tunisovereign_mcp import (
    calculate_emergency_rebalancing_plan,
    calculate_sovereign_quota_allocation,
    get_governorate_cold_chain_policy,
)

log = logging.getLogger("tunisovereign.agent")

MAX_REPLANS = int(os.getenv("AGENT_MAX_REPLANS", "2"))
HUMAN_GATE_UNITS = int(os.getenv("HUMAN_GATE_UNITS", "1000"))

# Terminal statuses
SETTLED = "SETTLED"
REJECTED = "REJECTED"
CHAIN_UNAVAILABLE = "CHAIN_UNAVAILABLE"
CONTRACT_REJECTED = "CONTRACT_REJECTED"
AWAITING_APPROVAL = "AWAITING_APPROVAL"


class SovereignAgentState(TypedDict, total=False):
    # ---- inputs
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
    requested_units: int
    human_gate: str                     # "auto" (default) | "always" | "never"
    # ---- working memory
    governorate: str
    parsed_intent: Dict[str, Any]
    policy_context: Dict[str, Any]
    anomaly_report: Dict[str, Any]
    plan: Dict[str, Any]
    mcp_allocation: Dict[str, Any]
    gate: Dict[str, Any]
    replan_count: int
    approval: Dict[str, Any]
    zk_receipt: Dict[str, Any]
    zk_private_opening: Dict[str, Any]  # off-chain only (never goes on-chain nor to the public API)
    # ---- outputs
    status: str
    llm_provider: str
    llm_summary: str
    final_explanation: str
    skills_trace: Annotated[List[str], operator.add]
    node_trace: Annotated[List[Dict[str, Any]], operator.add]


def _t(node: str, note: str = "") -> List[Dict[str, Any]]:
    return [{"node": node, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "note": note}]


def _max_quota(state: SovereignAgentState) -> int:
    mcp = state.get("mcp_allocation") or {}
    return int(mcp.get("max_authorized_quota", mcp.get("max_daily_quota",
               (state.get("policy_context") or {}).get("max_authorized_stock", 5000))))


# =============================================================================================
# Graph factory
# =============================================================================================
def build_graph(checkpointer=None, ledger_factory: Optional[Callable[[], Any]] = None,
                llm: Optional[llm_mod.LLMProvider] = None):
    """Build and compile the StateGraph. Dependencies are injectable so tests can use an embedded EVM / fake LLM."""
    llm = llm or llm_mod.get_llm()
    if ledger_factory is None:
        from contracts.web3_zk_client import get_ledger_client as ledger_factory  # noqa: N813

    # ------------------------------------------------------------------ 1. intake
    def intake(state: SovereignAgentState):
        s1 = GS1BarcodeAndLotVerifierSkill()
        gtin = state.get("gtin", "06190001000018")
        lot = state.get("lot_number", "INS-2026-A01")
        assigned = state.get("assigned_governorate", "Tunis")
        scanned = state.get("scanned_governorate", "Tunis")
        if state.get("darja_input"):
            intent = s1.parse_darja_intent(state["darja_input"], default_gov=scanned)
            gov = intent["governorate"]
        else:
            gov = scanned
            intent = {"skill": s1.skill_name, "governorate": gov, "intent_type": "AUTOMATED_TELEMETRY_TRIGGER",
                      "requested_units": 500}
        if state.get("requested_units"):
            intent["requested_units"] = int(state["requested_units"])
        gs1 = s1.verify_gs1_barcode(gtin=gtin, lot_number=lot, assigned_governorate=assigned,
                                    scanned_governorate=gov)
        intent["gs1_verification"] = gs1
        return {"governorate": gov, "parsed_intent": intent, "replan_count": 0, "status": "RUNNING",
                "skills_trace": [s1.skill_name], "node_trace": _t("intake", f"gov={gov} gs1={gs1['status']}")}

    # ------------------------------------------------------------------ 2. MCP context (Resource)
    def mcp_context(state: SovereignAgentState):
        gov = state["governorate"]
        policy = get_governorate_cold_chain_policy(gov)
        return {"policy_context": policy,
                "skills_trace": [f"FastMCP::resource:pct://governorate/{gov}/cold-chain-policy"],
                "node_trace": _t("mcp_context", f"quota={policy['max_authorized_stock']} tier={policy['priority_tier']}")}

    # ------------------------------------------------------------------ 3. ML verification
    def ml_verification(state: SovereignAgentState):
        s2 = ColdChainThermalDriftSkill()
        temp_c = state.get("temp_c", 5.0)
        hist = state.get("temperatures_history") or [temp_c]
        # (Week 2 fell back to s2.execute(moisture_pct=50, ...) when no history existed, which read the
        #  moisture default as a 50 degC temperature and flagged every such run CRITICAL.)
        report = s2.execute_thermal_analysis(node_code=state.get("node_code", "CN-TUN-FRIDGE-01"),
                                             temperatures_c=list(hist))
        gs1 = state["parsed_intent"]["gs1_verification"]
        if not gs1["is_in_assigned_zone"]:
            report.update(is_anomaly=True, severity="CRITICAL", anomaly_type="OUT_OF_ZONE_SCAN",
                          diagnosis=gs1["audit_notes"])
        return {"anomaly_report": report, "skills_trace": [s2.skill_name],
                "node_trace": _t("ml_verification", f"severity={report['severity']} anomaly={report['is_anomaly']}")}

    # ------------------------------------------------------------------ 4. planner (Plan-and-Solve / ReAct Thought)
    def planner(state: SovereignAgentState):
        rep = state["anomaly_report"]
        ctx = {"severity": rep["severity"], "anomaly_type": rep.get("anomaly_type", "THERMAL"),
               "governorate": state["governorate"], "requested_units": state["parsed_intent"]["requested_units"],
               "quota": state["policy_context"]["max_authorized_stock"],
               "gs1_status": state["parsed_intent"]["gs1_verification"]["status"]}
        plan, provider = llm_mod.make_plan(llm, ctx)
        return {"plan": plan.model_dump(), "llm_provider": provider,
                "node_trace": _t("planner", f"{provider}: {len(plan.steps)} steps, risk={plan.risk_level}")}

    # ------------------------------------------------------------------ 5. MCP tool call (ReAct Action)
    def mcp_tool(state: SovereignAgentState):
        intent, rep, gov = state["parsed_intent"], state["anomaly_report"], state["governorate"]
        req = int(intent["requested_units"])
        gtin = state.get("gtin", "06190001000018")
        if rep["is_anomaly"] and rep["severity"] == "CRITICAL":
            res = calculate_emergency_rebalancing_plan(medicine_gtin=gtin, deficit_governorate=gov, required_units=req)
            tool = "FastMCP::calculate_emergency_rebalancing_plan"
        else:
            res = calculate_sovereign_quota_allocation(governorate=gov, temp_c=state.get("temp_c", 5.0),
                                                       requested_units=float(req))
            tool = "FastMCP::calculate_sovereign_quota_allocation"
        return {"mcp_allocation": res, "skills_trace": [tool],
                "node_trace": _t("mcp_tool", f"{tool.split('::')[1]} requested={req} approved={res.get('approved_units')}")}

    # ------------------------------------------------------------------ 6. policy gate (deterministic)
    def policy_gate(state: SovereignAgentState):
        intent, mcp = state["parsed_intent"], state["mcp_allocation"]
        quota = _max_quota(state)
        requested, approved = int(intent["requested_units"]), int(mcp.get("approved_units", 0))
        reasons: List[str] = []
        if intent["gs1_verification"]["status"] == "INVALID_GS1_CHECKSUM":
            verdict, reasons = "REJECT", ["Counterfeit risk: GTIN failed GS1 Mod-10 validation."]
        elif mcp.get("transfer_approved") is False or approved <= 0:
            verdict, reasons = "REJECT", [mcp.get("reason", "MCP tool approved 0 units.")]
        elif requested > quota or approved > quota or mcp.get("within_quota") is False:
            verdict = "OVER_QUOTA"
            reasons = [f"Requested {requested} / approved {approved} exceeds authorized quota {quota}."]
        else:
            verdict = "COMPLIANT"
        return {"gate": {"verdict": verdict, "reasons": reasons, "quota": quota, "approved_units": approved},
                "node_trace": _t("policy_gate", f"{verdict} approved={approved} quota={quota}")}

    def route_after_gate(state: SovereignAgentState) -> str:
        v = state["gate"]["verdict"]
        if v == "COMPLIANT":
            return "approval"
        if v == "OVER_QUOTA" and state.get("replan_count", 0) < MAX_REPLANS:
            return "replan"
        return "finalize"

    # ------------------------------------------------------------------ 7. replan (self-correction loop)
    def replan(state: SovereignAgentState):
        quota = state["gate"]["quota"]
        intent = dict(state["parsed_intent"])
        old = int(intent["requested_units"])
        intent["requested_units"] = min(old, quota)
        return {"parsed_intent": intent, "replan_count": state.get("replan_count", 0) + 1,
                "node_trace": _t("replan", f"cap request {old} -> {intent['requested_units']} (re-query MCP)")}

    # ------------------------------------------------------------------ 8. human approval gate (interrupt)
    def approval(state: SovereignAgentState):
        units = int(state["gate"]["approved_units"])
        mode = state.get("human_gate", "auto")
        severity = state["anomaly_report"]["severity"]
        needed = mode == "always" or (mode == "auto" and severity == "CRITICAL" and units >= HUMAN_GATE_UNITS)
        if not needed:
            return {"approval": {"required": False, "approved": True, "reviewer": "policy-auto"},
                    "node_trace": _t("approval", "not required")}
        decision = interrupt({
            "type": "REGIONAL_AUDITOR_APPROVAL", "thread_id": state.get("thread_id"),
            "governorate": state["governorate"], "node_code": state.get("node_code"),
            "approved_units": units, "severity": severity,
            "diagnosis": state["anomaly_report"].get("diagnosis", ""),
        })
        ok = bool((decision or {}).get("approved"))
        return {"approval": {"required": True, "approved": ok, "reviewer": (decision or {}).get("reviewer", "unknown"),
                             "comment": (decision or {}).get("comment", "")},
                "node_trace": _t("approval", f"human decision approved={ok}")}

    def route_after_approval(state: SovereignAgentState) -> str:
        return "zk_prover" if state["approval"]["approved"] else "finalize"

    # ------------------------------------------------------------------ 9. ZK prover
    def zk_prover(state: SovereignAgentState):
        from contracts.web3_zk_client import new_salt
        s3 = ZKBatchCustodyProverSkill()
        lot = state.get("lot_number", "INS-2026-A01")
        units, quota = int(state["gate"]["approved_units"]), int(state["gate"]["quota"])
        proof = s3.generate_custody_proof(
            batch_id=f"batch-{lot}", lot_number=lot, from_node="PCT-TUN-COLD-01",
            to_node=state.get("node_code", "CN-TUN-FRIDGE-01"), transferred_units=units, authorized_quota=quota,
            governorate=state["governorate"], thread_id=state.get("thread_id", "pharma-default-001"), salt=new_salt())
        opening = proof.pop("private_opening")
        proof.update(tx_hash="", block_number=0, network="pending", contract_address="")
        return {"zk_receipt": proof, "zk_private_opening": opening, "skills_trace": [s3.skill_name],
                "node_trace": _t("zk_prover", f"commitment={proof['zk_commitment_hash'][:14]}...")}

    # ------------------------------------------------------------------ 10. smart contract execution (Web3.py)
    def smart_contract(state: SovereignAgentState):
        from contracts.web3_zk_client import ChainUnavailable, LedgerRejected
        receipt = dict(state["zk_receipt"])
        pub = receipt["public_inputs"]
        try:
            client = ledger_factory()
            res = client.anchor(receipt["zk_commitment_hash"], state["governorate"], state.get("thread_id", ""),
                                int(pub["approved_units"]), int(pub["max_quota"]))
            onchain = client.verify(receipt["zk_commitment_hash"])
        except ChainUnavailable as exc:
            return {"status": CHAIN_UNAVAILABLE, "zk_receipt": {**receipt, "error": str(exc)},
                    "node_trace": _t("smart_contract", f"chain unavailable: {exc}")}
        except LedgerRejected as exc:
            return {"status": CONTRACT_REJECTED, "zk_receipt": {**receipt, "error": str(exc)},
                    "node_trace": _t("smart_contract", f"contract reverted: {exc}")}
        receipt.update(tx_hash=res["tx_hash"], block_number=res["block_number"], network=res["network"],
                       contract_address=res["contract_address"], chain_id=res["chain_id"],
                       gas_used=res.get("gas_used"), is_embedded_evm=res["is_embedded_evm"],
                       is_verified_on_chain=bool(onchain["anchored"] and onchain["quota_respected"]))
        return {"status": SETTLED if receipt["is_verified_on_chain"] else CONTRACT_REJECTED, "zk_receipt": receipt,
                "skills_trace": ["Web3.py::TuniSovereignLedger.anchorZKSettlement"],
                "node_trace": _t("smart_contract", f"tx={res['tx_hash'][:14]}... block={res['block_number']} {res['network']}")}

    # ------------------------------------------------------------------ 11. finalize
    def finalize(state: SovereignAgentState):
        rep, gate, gov = state["anomaly_report"], state["gate"], state["governorate"]
        status = state.get("status", "RUNNING")
        if status == "RUNNING":  # reached through a rejection edge
            status = REJECTED
        lot, gtin = state.get("lot_number", "INS-2026-A01"), state.get("gtin", "06190001000018")
        zk = state.get("zk_receipt") or {}
        head = (f"[TuniSovereign-AI Agent | Thread {state.get('thread_id')}] Audited batch {lot} ({gtin}) for {gov} "
                f"(Node {state.get('node_code')}). Anomaly status: {rep.get('severity', 'LOW')} "
                f"(confidence={rep.get('anomaly_confidence', 0.85):.3f}). ")
        if status == SETTLED:
            body = (f"MCP approved {gate['approved_units']} units (<= {gate['quota']} authorized quota, "
                    f"{state.get('replan_count', 0)} self-correction loop(s)). "
                    f"Anchored ZK Commitment {zk['zk_commitment_hash'][:18]}... in Tx {zk['tx_hash'][:18]}... "
                    f"(block {zk['block_number']}, {zk['network']}). ")
        elif status == REJECTED:
            why = "; ".join(gate.get("reasons", [])) or (state.get("approval", {}).get("comment") or "rejected by auditor")
            body = f"Settlement REJECTED: {why} Nothing was anchored on-chain. "
        else:
            body = f"Settlement not completed ({status}): {zk.get('error', 'see node trace')}. "
        template = f"{head}{body}Verdict: {str(rep.get('diagnosis', 'Compliant')).rstrip('.')}."
        facts = {"status": status, "governorate": gov, "severity": rep.get("severity"),
                 "diagnosis": rep.get("diagnosis"), "approved_units": gate.get("approved_units"),
                 "quota": gate.get("quota"), "tx_hash": zk.get("tx_hash")}
        summary, provider = llm_mod.explain(llm, facts, template)
        return {"status": status, "final_explanation": template,
                "llm_summary": "" if summary == template else summary,
                "llm_provider": state.get("llm_provider", provider),
                "node_trace": _t("finalize", status)}

    # ------------------------------------------------------------------ wiring
    g = StateGraph(SovereignAgentState)
    for name, fn in [("intake", intake), ("mcp_context", mcp_context), ("ml_verification", ml_verification),
                     ("planner", planner), ("mcp_tool", mcp_tool), ("policy_gate", policy_gate), ("replan", replan),
                     ("approval", approval), ("zk_prover", zk_prover), ("smart_contract", smart_contract),
                     ("finalize", finalize)]:
        g.add_node(name, fn)
    g.add_edge(START, "intake")
    g.add_edge("intake", "mcp_context")
    g.add_edge("mcp_context", "ml_verification")
    g.add_edge("ml_verification", "planner")
    g.add_edge("planner", "mcp_tool")
    g.add_edge("mcp_tool", "policy_gate")
    g.add_conditional_edges("policy_gate", route_after_gate,
                            {"approval": "approval", "replan": "replan", "finalize": "finalize"})
    g.add_edge("replan", "mcp_tool")                       # <- the cycle
    g.add_conditional_edges("approval", route_after_approval, {"zk_prover": "zk_prover", "finalize": "finalize"})
    g.add_edge("zk_prover", "smart_contract")
    g.add_edge("smart_contract", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer or get_checkpointer()[0])


# =============================================================================================
# Public helpers
# =============================================================================================
def _delete_thread(saver, thread_id: str) -> None:
    try:
        saver.delete_thread(thread_id)
    except Exception:  # older savers / missing tables: harmless
        pass


def _result(graph, config) -> Dict[str, Any]:
    snap = graph.get_state(config)
    out = dict(snap.values)
    if snap.next:  # paused on interrupt()
        payload = next((i.value for t in snap.tasks for i in t.interrupts), {})
        out["status"] = AWAITING_APPROVAL
        out["approval_request"] = payload
    return out


def run_sovereign_agent_loop(initial_state: SovereignAgentState, *, checkpointer=None, ledger_factory=None,
                             llm=None) -> Dict[str, Any]:
    """Start a fresh run on ``initial_state['thread_id']`` (any previous checkpoints of that thread are replaced)."""
    saver = checkpointer or get_checkpointer()[0]
    graph = build_graph(saver, ledger_factory, llm)
    thread_id = initial_state.get("thread_id") or "pharma-default-001"
    _delete_thread(saver, thread_id)
    state = dict(initial_state, thread_id=thread_id)
    config = {"configurable": {"thread_id": thread_id}}
    graph.invoke(state, config)
    return _result(graph, config)


def resume_sovereign_agent_loop(thread_id: str, approved: bool, reviewer: str = "", comment: str = "", *,
                                checkpointer=None, ledger_factory=None, llm=None) -> Dict[str, Any]:
    """Continue a run paused at the human-approval gate (state is read back from the checkpoint store)."""
    saver = checkpointer or get_checkpointer()[0]
    graph = build_graph(saver, ledger_factory, llm)
    config = {"configurable": {"thread_id": thread_id}}
    if not graph.get_state(config).next:
        raise ValueError(f"Thread {thread_id!r} is not waiting for approval.")
    graph.invoke(Command(resume={"approved": approved, "reviewer": reviewer, "comment": comment}), config)
    return _result(graph, config)


def get_thread_state(thread_id: str, *, checkpointer=None) -> Dict[str, Any]:
    saver = checkpointer or get_checkpointer()[0]
    return _result(build_graph(saver), {"configurable": {"thread_id": thread_id}})


def draw_mermaid() -> str:
    """Mermaid source of the compiled graph (used in docs/UML)."""
    from langgraph.checkpoint.memory import MemorySaver
    return build_graph(MemorySaver(), lambda: None, llm_mod.DeterministicProvider()).get_graph().draw_mermaid()


if __name__ == "__main__":
    sample: SovereignAgentState = {
        "thread_id": "ds2-pharma-sfax-2026-001",
        "node_code": "HC-SFX-FRIDGE-01",
        "darja_input": "Ya docteur fi Sfax el frigo tal3et lil 10 darjet w el insuline bech tfassed, ab3thoulna lot jdid urgent!",
        "gtin": "06190001000018", "lot_number": "INS-2026-A01",
        "assigned_governorate": "Tunis", "scanned_governorate": "Sfax",
        "temp_c": 10.2, "temperatures_history": [5.1, 5.4, 8.2, 9.5, 10.2],
    }
    saver, kind = get_checkpointer()
    out = run_sovereign_agent_loop(sample, checkpointer=saver)
    print("=" * 78)
    print(f"PharmaSovereign-TN LangGraph agent (Week 3) | checkpointer={kind} | llm={out.get('llm_provider')}")
    print("=" * 78)
    print(out["final_explanation"])
    print("\nStatus:", out["status"])
    print("Skills:", " -> ".join(out["skills_trace"]))
    print("Node trace:", " > ".join(t["node"] for t in out["node_trace"]))
    zk = out.get("zk_receipt", {})
    print("ZK commitment:", zk.get("zk_commitment_hash"))
    print("On-chain tx:  ", zk.get("tx_hash"), "| block", zk.get("block_number"), "|", zk.get("network"))
