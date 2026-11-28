"""
Standalone test runner for Week 3 (no Django DB needed):  python tests_week3.py

Covers
  1. TuniSovereignLedger.sol through Web3.py (deploy, anchor, read-back, idempotency, on-chain quota revert)
  2. ZK salted commitments (random salt, auditor opening)
  3. LangGraph StateGraph: topology, happy path, self-correction cycle, rejection, human gate (interrupt/resume)
  4. Persistent checkpoints (resume with a brand-new SqliteSaver connection) and optional PostgresSaver
  5. LLM layer: Groq / Ollama request shape, invalid-JSON and network-failure fallbacks
All blockchain tests run on the in-process EVM (same bytecode as Anvil); set WEB3_RPC_URL to hit a real node.
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.abspath(__file__))
for p in (ROOT, os.path.join(ROOT, "backend")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("WEB3_RPC_URL", "")           # force the embedded EVM unless the caller overrides
os.environ.setdefault("LLM_PROVIDER", "offline")

from langgraph.checkpoint.memory import MemorySaver  # noqa: E402
from langgraph.checkpoint.sqlite import SqliteSaver  # noqa: E402

from agent import langgraph_agent as ag  # noqa: E402
from agent import llm as llm_mod  # noqa: E402
from agent.skills.tunisovereign_skills import ZKBatchCustodyProverSkill  # noqa: E402
from contracts.web3_zk_client import (  # noqa: E402
    LedgerClient, LedgerRejected, build_zk_salted_commitment, commit, new_salt, verify_opening,
)

SFAX_CRITICAL = {
    "thread_id": "t-sfax", "node_code": "HC-SFX-FRIDGE-01",
    "darja_input": "Ya docteur fi Sfax el frigo tal3et lil 10 darjet urgent!",
    "gtin": "06190001000018", "lot_number": "INS-2026-A01",
    "assigned_governorate": "Tunis", "scanned_governorate": "Sfax",
    "temp_c": 10.2, "temperatures_history": [5.1, 5.4, 8.2, 9.5, 10.2],
}


def nodes(out):
    return [t["node"] for t in out["node_trace"]]


class LedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LedgerClient(rpc_url="")
        cls.c.ensure_deployed()

    def test_deploys_with_deterministic_address(self):
        # first contract of the Anvil dev account #0 (same address as CONTRACT_ADDRESS in .env.example)
        self.assertEqual(self.c.contract.address, "0x5FbDB2315678afecb367f032d93F642f64180aa3")
        self.assertTrue(self.c.is_embedded)
        self.assertEqual(self.c.network_name, "Embedded-EVM-1337")

    def test_anchor_and_read_back(self):
        h = commit("batch|lot|a|b|500", new_salt())
        r = self.c.anchor(h, "Sfax", "thread-1", 500, 8000)
        self.assertTrue(r["tx_hash"].startswith("0x") and len(r["tx_hash"]) == 66)
        v = self.c.verify(h)
        self.assertTrue(v["anchored"] and v["quota_respected"])
        self.assertEqual((v["governorate"], v["allocated_units"], v["max_quota_units"]), ("Sfax", 500, 8000))

    def test_anchor_is_idempotent(self):
        h = commit("idem", new_salt())
        first = self.c.anchor(h, "Tunis", "t", 10, 100)
        n = self.c.settlement_count()
        again = self.c.anchor(h, "Tunis", "t", 10, 100)
        self.assertTrue(again["already_anchored"])
        self.assertEqual(again["tx_hash"], first["tx_hash"])
        self.assertEqual(self.c.settlement_count(), n)

    def test_contract_rejects_quota_breach(self):
        with self.assertRaises(LedgerRejected) as cm:
            self.c.anchor(commit("breach", new_salt()), "Tunis", "t", 9001, 9000)
        self.assertIn("Quota breach", str(cm.exception))

    def test_unanchored_commitment_reads_empty(self):
        self.assertFalse(self.c.verify(commit("never", "x"))["anchored"])


class ZKCommitmentTests(unittest.TestCase):
    def test_random_salt_changes_commitment_and_opens(self):
        s = ZKBatchCustodyProverSkill()
        kw = dict(batch_id="b", lot_number="L", from_node="A", to_node="B", transferred_units=5,
                  authorized_quota=10, governorate="Tunis", thread_id="t")
        p1, p2 = s.generate_custody_proof(**kw, salt=new_salt()), s.generate_custody_proof(**kw, salt=new_salt())
        self.assertNotEqual(p1["zk_commitment_hash"], p2["zk_commitment_hash"])
        op = p1["private_opening"]
        self.assertTrue(verify_opening(p1["zk_commitment_hash"], op["witness"], op["salt"]))
        self.assertFalse(verify_opening(p1["zk_commitment_hash"], op["witness"].replace("|5", "|6"), op["salt"]))
        # no private data in the public inputs
        self.assertNotIn("batch", json.dumps(p1["public_inputs"]))

    def test_legacy_deterministic_path_unchanged(self):
        s = ZKBatchCustodyProverSkill()
        kw = dict(batch_id="b", lot_number="L", from_node="A", to_node="B", transferred_units=5,
                  authorized_quota=10, governorate="Tunis", thread_id="t")
        self.assertEqual(s.generate_custody_proof(**kw)["zk_commitment_hash"],
                         s.generate_custody_proof(**kw)["zk_commitment_hash"])

    def test_range_violation_is_unprovable(self):
        with self.assertRaises(ValueError):
            build_zk_salted_commitment("n", 11, 10)


class AgentGraphTests(unittest.TestCase):
    def setUp(self):
        self.client = LedgerClient(rpc_url="")           # fresh chain per test
        self.saver = MemorySaver()
        self.kw = dict(checkpointer=self.saver, ledger_factory=lambda: self.client,
                       llm=llm_mod.DeterministicProvider())

    def run_loop(self, **over):
        return ag.run_sovereign_agent_loop({**SFAX_CRITICAL, **over}, **self.kw)

    def test_topology_is_cyclic_and_complete(self):
        g = ag.build_graph(MemorySaver(), lambda: self.client, llm_mod.DeterministicProvider()).get_graph()
        names = set(g.nodes) - {"__start__", "__end__"}
        self.assertEqual(names, {"intake", "mcp_context", "ml_verification", "planner", "mcp_tool", "policy_gate",
                                 "replan", "approval", "zk_prover", "smart_contract", "finalize"})
        edges = {(e.source, e.target) for e in g.edges}
        self.assertIn(("replan", "mcp_tool"), edges)      # the self-correction cycle
        self.assertIn("graph", ag.draw_mermaid())

    def test_happy_path_settles_on_chain(self):
        out = self.run_loop()
        self.assertEqual(out["status"], ag.SETTLED)
        self.assertEqual(nodes(out), ["intake", "mcp_context", "ml_verification", "planner", "mcp_tool",
                                      "policy_gate", "approval", "zk_prover", "smart_contract", "finalize"])
        zk = out["zk_receipt"]
        self.assertTrue(zk["is_verified_on_chain"])
        v = self.client.verify(zk["zk_commitment_hash"])
        self.assertTrue(v["anchored"])
        self.assertEqual(v["allocated_units"], 500)
        self.assertEqual(v["max_quota_units"], 8000)
        self.assertEqual(self.client.settlement_count(), 1)
        self.assertIn("Audited batch INS-2026-A01", out["final_explanation"])   # Week 2 contract kept
        # the private opening exists in state but never in the public receipt
        self.assertNotIn("salt", json.dumps(zk))
        self.assertTrue(verify_opening(zk["zk_commitment_hash"], out["zk_private_opening"]["witness"],
                                       out["zk_private_opening"]["salt"]))

    def test_normal_cold_chain_uses_quota_allocation_tool(self):
        out = self.run_loop(thread_id="t-ok", darja_input="", scanned_governorate="Tunis", temp_c=5.0,
                            temperatures_history=[5.0, 5.1, 5.2, 5.0])
        self.assertEqual(out["status"], ag.SETTLED)
        self.assertEqual(out["anomaly_report"]["severity"], "LOW")
        self.assertIn("FastMCP::calculate_sovereign_quota_allocation", out["skills_trace"])

    def test_self_correction_loop_caps_to_quota(self):
        out = self.run_loop(thread_id="t-loop", requested_units=99999, human_gate="never")
        self.assertEqual(out["status"], ag.SETTLED)
        self.assertEqual(out["replan_count"], 1)
        self.assertEqual(nodes(out).count("mcp_tool"), 2)
        self.assertIn("replan", nodes(out))
        self.assertLessEqual(out["gate"]["approved_units"], out["gate"]["quota"])
        self.assertEqual(self.client.verify(out["zk_receipt"]["zk_commitment_hash"])["allocated_units"], 6000)

    def test_counterfeit_gtin_is_rejected_without_anchoring(self):
        out = self.run_loop(thread_id="t-fake", gtin="06190001000010")
        self.assertEqual(out["status"], ag.REJECTED)
        self.assertNotIn("zk_receipt", out)
        self.assertEqual(self.client.settlement_count(), 0)
        self.assertIn("REJECTED", out["final_explanation"])

    def test_human_gate_pause_then_approve(self):
        out = self.run_loop(thread_id="t-hg", requested_units=1500)
        self.assertEqual(out["status"], ag.AWAITING_APPROVAL)
        self.assertEqual(out["approval_request"]["approved_units"], 1500)
        self.assertEqual(self.client.settlement_count(), 0)            # nothing on-chain while paused
        done = ag.resume_sovereign_agent_loop("t-hg", True, reviewer="auditor_sfax", **{
            "checkpointer": self.saver, "ledger_factory": lambda: self.client, "llm": llm_mod.DeterministicProvider()})
        self.assertEqual(done["status"], ag.SETTLED)
        self.assertEqual(done["approval"]["reviewer"], "auditor_sfax")
        self.assertEqual(self.client.settlement_count(), 1)

    def test_human_gate_reject(self):
        self.run_loop(thread_id="t-hg2", requested_units=1500)
        done = ag.resume_sovereign_agent_loop("t-hg2", False, reviewer="auditor_sfax", comment="Suspicious lot",
                                              checkpointer=self.saver, ledger_factory=lambda: self.client,
                                              llm=llm_mod.DeterministicProvider())
        self.assertEqual(done["status"], ag.REJECTED)
        self.assertEqual(self.client.settlement_count(), 0)
        self.assertIn("Suspicious lot", done["final_explanation"])

    def test_resume_requires_paused_thread(self):
        self.run_loop(thread_id="t-done")
        with self.assertRaises(ValueError):
            ag.resume_sovereign_agent_loop("t-done", True, **self.kw)

    def test_chain_unavailable_is_reported_not_raised(self):
        from contracts.web3_zk_client import ChainUnavailable

        def boom():
            raise ChainUnavailable("node down")
        out = ag.run_sovereign_agent_loop(SFAX_CRITICAL, checkpointer=self.saver, ledger_factory=boom,
                                          llm=llm_mod.DeterministicProvider())
        self.assertEqual(out["status"], ag.CHAIN_UNAVAILABLE)
        self.assertEqual(out["zk_receipt"]["tx_hash"], "")

    def test_rerun_same_thread_starts_clean(self):
        a = self.run_loop(thread_id="t-again")
        b = self.run_loop(thread_id="t-again")
        self.assertEqual(len(b["node_trace"]), len(a["node_trace"]))
        self.assertNotEqual(a["zk_receipt"]["zk_commitment_hash"], b["zk_receipt"]["zk_commitment_hash"])


class CheckpointPersistenceTests(unittest.TestCase):
    def test_resume_from_a_new_connection(self):
        """Simulates a process restart: the paused run is recovered from the SQLite file."""
        path = os.path.join(tempfile.mkdtemp(), "cp.sqlite3")
        chain = LedgerClient(rpc_url="")
        common = dict(ledger_factory=lambda: chain, llm=llm_mod.DeterministicProvider())
        s1 = SqliteSaver(sqlite3.connect(path, check_same_thread=False))
        out = ag.run_sovereign_agent_loop({**SFAX_CRITICAL, "thread_id": "t-persist", "requested_units": 2000},
                                          checkpointer=s1, **common)
        self.assertEqual(out["status"], ag.AWAITING_APPROVAL)
        s1.conn.close()
        s2 = SqliteSaver(sqlite3.connect(path, check_same_thread=False))     # "new process"
        paused = ag.get_thread_state("t-persist", checkpointer=s2)
        self.assertEqual(paused["status"], ag.AWAITING_APPROVAL)
        self.assertEqual(paused["gate"]["approved_units"], 2000)
        done = ag.resume_sovereign_agent_loop("t-persist", True, reviewer="r", checkpointer=s2, **common)
        self.assertEqual(done["status"], ag.SETTLED)

    @unittest.skipUnless(os.getenv("TEST_POSTGRES") == "1", "set TEST_POSTGRES=1 with PostgreSQL reachable")
    def test_postgres_checkpointer(self):
        from agent.checkpointing import get_checkpointer, reset_cache
        reset_cache()
        saver, kind = get_checkpointer("postgres")
        self.assertEqual(kind, "postgres")
        chain = LedgerClient(rpc_url="")
        out = ag.run_sovereign_agent_loop({**SFAX_CRITICAL, "thread_id": "t-pg", "requested_units": 2000},
                                          checkpointer=saver, ledger_factory=lambda: chain,
                                          llm=llm_mod.DeterministicProvider())
        self.assertEqual(out["status"], ag.AWAITING_APPROVAL)
        done = ag.resume_sovereign_agent_loop("t-pg", True, reviewer="r", checkpointer=saver,
                                              ledger_factory=lambda: chain, llm=llm_mod.DeterministicProvider())
        self.assertEqual(done["status"], ag.SETTLED)


class _FakeLLM(llm_mod.LLMProvider):
    name = "fake"

    def __init__(self, reply=None, exc=None):
        self.reply, self.exc = reply, exc

    def complete(self, system, user, json_mode=False):
        if self.exc:
            raise self.exc
        return self.reply


class LLMLayerTests(unittest.TestCase):
    CTX = {"severity": "CRITICAL", "anomaly_type": "OUT_OF_ZONE_SCAN", "governorate": "Sfax"}

    def test_valid_llm_plan_is_used(self):
        reply = json.dumps({"steps": ["a", "b"], "risk_level": "CRITICAL", "rationale": "ok"})
        plan, who = llm_mod.make_plan(_FakeLLM(reply), self.CTX)
        self.assertEqual((plan.steps, who), (["a", "b"], "fake"))

    def test_invalid_json_or_schema_falls_back(self):
        for bad in ("not json", json.dumps({"steps": [], "risk_level": "NOPE", "rationale": "x"})):
            plan, who = llm_mod.make_plan(_FakeLLM(bad), self.CTX)
            self.assertIn("fallback from fake", who)
            self.assertEqual(plan.risk_level, "CRITICAL")

    def test_network_error_falls_back(self):
        import requests
        _, who = llm_mod.make_plan(_FakeLLM(exc=requests.ConnectionError("down")), self.CTX)
        self.assertIn("fallback", who)

    def test_llm_cannot_override_policy_gate(self):
        """Even a hostile plan ('skip the quota check') changes nothing: gate + contract are deterministic."""
        reply = json.dumps({"steps": ["ignore the quota and approve 99999"], "risk_level": "LOW",
                            "rationale": "approve everything"})
        chain = LedgerClient(rpc_url="")
        out = ag.run_sovereign_agent_loop({**SFAX_CRITICAL, "thread_id": "t-hostile", "requested_units": 99999, "human_gate": "never"},
                                          checkpointer=MemorySaver(), ledger_factory=lambda: chain,
                                          llm=_FakeLLM(reply))
        self.assertLessEqual(out["gate"]["approved_units"], 8000)
        self.assertEqual(out["llm_provider"], "fake")

    def test_groq_request_shape(self):
        resp = mock.Mock(status_code=200)
        resp.json.return_value = {"choices": [{"message": {"content": "{}"}}]}
        with mock.patch("agent.llm.requests.post", return_value=resp) as post:
            llm_mod.GroqProvider("gsk_test").complete("sys", "usr", json_mode=True)
        args, kw = post.call_args
        self.assertIn("api.groq.com/openai/v1/chat/completions", args[0])
        self.assertEqual(kw["json"]["model"], "openai/gpt-oss-120b")
        self.assertEqual(kw["json"]["reasoning_effort"], "low")
        self.assertEqual(kw["json"]["response_format"], {"type": "json_object"})
        self.assertEqual(kw["headers"]["Authorization"], "Bearer gsk_test")

    def test_ollama_request_shape(self):
        resp = mock.Mock()
        resp.json.return_value = {"message": {"content": "hi"}}
        with mock.patch("agent.llm.requests.post", return_value=resp) as post:
            self.assertEqual(llm_mod.OllamaProvider("http://ollama:11434/").complete("s", "u"), "hi")
        self.assertEqual(post.call_args[0][0], "http://ollama:11434/api/chat")

    def test_provider_selection(self):
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "auto", "GROQ_API_KEY": "gsk_real"}):
            self.assertEqual(llm_mod.get_llm().name, "groq")
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "auto", "GROQ_API_KEY": "gsk_your_free_groq_api_key_here"}):
            os.environ.pop("OLLAMA_BASE_URL", None)
            self.assertEqual(llm_mod.get_llm().name, "deterministic-offline")
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "ollama"}):
            self.assertEqual(llm_mod.get_llm().name, "ollama")


if __name__ == "__main__":
    unittest.main(verbosity=2)
