"""Week 3 Django tests: LangGraph agent <-> ORM <-> REST/GraphQL/gRPC <-> on-chain receipt."""
import importlib
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from . import tests_env  # noqa: F401
from .models import (
    AgentLoopExecution, ColdChainNode, ColdChainReading, OnChainZKReceipt, StakeholderUser, ZKOpeningSecret,
)
from .seed import seed_demo_data
from .tests import ApiBase, PWD
from contracts.web3_zk_client import verify_opening

URL = "/api/v1/darja-intent/"


def post(client, url, body, headers):
    return client.post(url, body, content_type="application/json", **headers)


def heat_node(code, temps=(5.0, 5.5, 8.6, 9.5, 10.0, 10.4)):
    node = ColdChainNode.objects.get(node_code=code)
    now = timezone.now()
    for i, t in enumerate(temps):
        ColdChainReading.objects.create(node=node, timestamp=now - timedelta(minutes=10 * (len(temps) - i)),
                                        metric_type="TEMP", value=t)


class AgentWebhookTests(ApiBase):
    def test_webhook_settles_and_persists_receipt(self):
        r = post(self.client, URL, {"darja_input": "el frigo fi Charles Nicolle skhoun barcha",
                                    "node_code": "CN-TUN-FRIDGE-01"}, self.auth("pharma_tunis"))
        self.assertEqual(r.status_code, 201, r.content)
        ex = AgentLoopExecution.objects.get()
        self.assertEqual(ex.status, "SETTLED")
        self.assertIn("planner", [t["node"] for t in ex.node_trace_json])
        self.assertTrue(ex.skills_executed and ex.mcp_tools_invoked)
        rc = ex.zk_receipt
        self.assertEqual(len(rc.tx_hash), 66)
        self.assertTrue(rc.is_verified_on_chain)
        self.assertEqual(rc.contract_address, "0x5FbDB2315678afecb367f032d93F642f64180aa3")
        self.assertEqual(rc.network_name, "Embedded-EVM-1337")
        # the commitment can be opened by an auditor who holds the off-chain secret ...
        sec = ZKOpeningSecret.objects.get(receipt=rc)
        self.assertTrue(verify_opening(rc.zk_commitment_hash, sec.witness, sec.salt_hex))
        # ... and the secret never leaks through the API
        self.assertNotIn(sec.salt_hex, r.content.decode())
        listing = self.client.get("/api/v1/zk-receipts/", **self.auth("admin_pct")).content.decode()
        self.assertNotIn(sec.salt_hex, listing)
        self.assertNotIn("witness", listing)

    def test_counterfeit_gtin_rejected_nothing_anchored(self):
        r = post(self.client, URL, {"darja_input": "frigo skhoun", "node_code": "CN-TUN-FRIDGE-01",
                                    "gtin": "06190001000010", "lot_number": "FAKE-1"}, self.auth("pharma_tunis"))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "REJECTED")
        self.assertEqual(OnChainZKReceipt.objects.count(), 0)

    def test_agent_crash_returns_502_and_failed_status(self):
        with mock.patch("agent.langgraph_agent.run_sovereign_agent_loop", side_effect=RuntimeError("boom")):
            r = post(self.client, URL, {"darja_input": "frigo", "node_code": "CN-TUN-FRIDGE-01"},
                     self.auth("pharma_tunis"))
        self.assertEqual(r.status_code, 502)
        self.assertEqual(AgentLoopExecution.objects.get().status, "FAILED")

    def test_input_validation(self):
        h = self.auth("pharma_tunis")
        self.assertEqual(post(self.client, URL, {"darja_input": "x", "requested_units": 0}, h).status_code, 400)
        self.assertEqual(post(self.client, URL, {"darja_input": "x", "gtin": "abc"}, h).status_code, 400)

    def test_graphql_exposes_onchain_receipt(self):
        post(self.client, URL, {"darja_input": "frigo skhoun", "node_code": "CN-TUN-FRIDGE-01"},
             self.auth("pharma_tunis"))
        q = "{ facilities { nodes { agentExecutions { threadId zkReceipt { txHash networkName } } } } }"
        r = post(self.client, "/graphql/", {"query": q}, self.auth("admin_pct")).json()
        execs = [e for f in r["data"]["facilities"] for n in f["nodes"] for e in n["agentExecutions"]]
        self.assertEqual(len(execs), 1)
        self.assertEqual(len(execs[0]["zkReceipt"]["txHash"]), 66)


class HumanApprovalGateTests(ApiBase):
    def setUp(self):
        heat_node("HC-SFX-FRIDGE-01")
        StakeholderUser.objects.create_user("auditor_tunis", password=PWD, role="REGIONAL_AUDITOR",
                                            governorate="Tunis")
        r = post(self.client, URL, {"darja_input": "Ya docteur fi Sfax el frigo skhoun urgent",
                                    "node_code": "HC-SFX-FRIDGE-01", "requested_units": 2000},
                 self.auth("pharma_sfax"))
        self.assertEqual(r.status_code, 202, r.content)
        self.ex = AgentLoopExecution.objects.get()
        self.url = f"/api/v1/agent-executions/{self.ex.id}/approve/"

    def test_pauses_without_anything_on_chain(self):
        self.assertEqual(self.ex.status, "AWAITING_APPROVAL")
        self.assertEqual(self.ex.approval_json["approved_units"], 2000)
        self.assertFalse(OnChainZKReceipt.objects.exists())

    def test_only_human_auditor_of_that_governorate_can_decide(self):
        body = {"approved": True}
        self.assertEqual(post(self.client, self.url, body, self.auth("pharma_sfax")).status_code, 403)
        self.assertEqual(post(self.client, self.url, body, self.auth("agent_langgraph")).status_code, 403)
        self.assertEqual(post(self.client, self.url, body, self.auth("auditor_tunis")).status_code, 404)
        self.ex.refresh_from_db()
        self.assertEqual(self.ex.status, "AWAITING_APPROVAL")

    def test_approve_resumes_from_checkpoint_and_settles(self):
        r = post(self.client, self.url, {"approved": True, "comment": "ok"}, self.auth("auditor_sfax"))
        self.assertEqual(r.status_code, 200, r.content)
        self.ex.refresh_from_db()
        self.assertEqual(self.ex.status, "SETTLED")
        self.assertEqual(self.ex.approval_json["reviewer"], "auditor_sfax")
        self.assertEqual(len(self.ex.zk_receipt.tx_hash), 66)
        self.assertEqual(post(self.client, self.url, {"approved": True}, self.auth("auditor_sfax")).status_code, 409)

    def test_reject_blocks_settlement(self):
        r = post(self.client, self.url, {"approved": False, "comment": "diversion suspected"},
                 self.auth("auditor_sfax"))
        self.assertEqual(r.status_code, 200)
        self.ex.refresh_from_db()
        self.assertEqual(self.ex.status, "REJECTED")
        self.assertIn("diversion suspected", self.ex.final_recommendation)
        self.assertFalse(OnChainZKReceipt.objects.exists())


class GrpcAuditTriggerTests(TestCase):
    def setUp(self):
        # the servicer recycles DB connections per RPC; inside TestCase's transaction that must be a no-op
        p = mock.patch("grpc_service.server.close_old_connections")
        importlib.import_module("grpc_service.server")
        p.start()
        self.addCleanup(p.stop)

    @classmethod
    def setUpTestData(cls):
        seed_demo_data(PWD)

    def test_trigger_urgent_audit_returns_real_tx_hash(self):
        server = importlib.import_module("grpc_service.server")
        resp = server.TelemetryIngestServicer().TriggerUrgentAudit(
            SimpleNamespace(node_code="CN-TUN-FRIDGE-01", reason="manual audit"), None)
        self.assertEqual(resp.status, "AUDIT_SETTLED")
        self.assertEqual(len(resp.tx_hash), 66)
        ex = AgentLoopExecution.objects.get(trigger_source="gRPC_Anomaly")
        self.assertEqual(ex.zk_receipt.tx_hash, resp.tx_hash)

    def test_unknown_node(self):
        server = importlib.import_module("grpc_service.server")
        resp = server.TelemetryIngestServicer().TriggerUrgentAudit(SimpleNamespace(node_code="NOPE", reason=""), None)
        self.assertEqual(resp.status, "UNKNOWN_NODE")
