"""
Week 4 Django tests: SSE stream, n8n alerts, on-chain receipt verification, audit opening.

Each test states: the scenario, the data, the expected result.
"""
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from . import alerts, realtime, tests_env  # noqa: F401
from .models import AgentLoopExecution, AnomalyEvent, ColdChainNode, ColdChainReading, StakeholderUser
from .tests import ApiBase

DARJA = "/api/v1/darja-intent/"


def post(client, url, body, headers):
    return client.post(url, body, content_type="application/json", **headers)


def settle(test, user="pharma_tunis", node="CN-TUN-FRIDGE-01"):
    """Run the agent through the webhook and return the persisted execution."""
    r = post(test.client, DARJA, {"darja_input": "el frigo skhoun barcha", "node_code": node}, test.auth(user))
    test.assertEqual(r.status_code, 201, r.content)
    return AgentLoopExecution.objects.latest("id")


class SseCollectEventsTests(ApiBase):
    """collect_events() = the DB logic of the stream (no HTTP)."""

    def test_scenario_new_rows_after_cursor_are_emitted_in_order(self):
        admin = StakeholderUser.objects.get(username="admin_pct")
        cursor = realtime.initial_cursor(admin)                      # nothing exists yet
        node = ColdChainNode.objects.get(node_code="CN-TUN-FRIDGE-01")
        ColdChainReading.objects.create(node=node, timestamp=timezone.now(), metric_type="TEMP", value=9.1)
        AnomalyEvent.objects.create(node=node, anomaly_type="THERMAL_EXCURSION", severity="CRITICAL")
        events, new_cursor = realtime.collect_events(admin, cursor)
        self.assertEqual([name for name, _ in events], ["reading", "anomaly"])
        self.assertEqual(events[0][1]["value"], 9.1)
        self.assertEqual(events[1][1]["severity"], "CRITICAL")
        # a second poll with the new cursor returns nothing: no duplicates
        again, _ = realtime.collect_events(admin, new_cursor)
        self.assertEqual(again, [])

    def test_scenario_governorate_scoping_hides_other_regions(self):
        sfax_pharmacist = StakeholderUser.objects.get(username="pharma_sfax")
        cursor = realtime.initial_cursor(sfax_pharmacist)
        tunis_node = ColdChainNode.objects.get(node_code="CN-TUN-FRIDGE-01")
        sfax_node = ColdChainNode.objects.get(node_code="HC-SFX-FRIDGE-01")
        ColdChainReading.objects.create(node=tunis_node, timestamp=timezone.now(), metric_type="TEMP", value=5.0)
        ColdChainReading.objects.create(node=sfax_node, timestamp=timezone.now(), metric_type="TEMP", value=6.0)
        events, _ = realtime.collect_events(sfax_pharmacist, cursor)
        self.assertEqual([e[1]["node"] for e in events], ["HC-SFX-FRIDGE-01"])

    def test_scenario_from_start_replays_existing_rows(self):
        admin = StakeholderUser.objects.get(username="admin_pct")
        node = ColdChainNode.objects.get(node_code="CN-TUN-FRIDGE-01")
        ColdChainReading.objects.create(node=node, timestamp=timezone.now(), metric_type="TEMP", value=4.4)
        events, _ = realtime.collect_events(admin, realtime.initial_cursor(admin, from_start=True))
        self.assertEqual(len(events), 1)

    def test_format_sse_has_event_data_and_blank_line(self):
        msg = realtime.format_sse("reading", {"a": 1})
        self.assertEqual(msg, 'event: reading\ndata: {"a": 1}\n\n')


class SseHttpTests(ApiBase):
    URL = "/api/v1/stream/events/"

    def test_scenario_no_token_gives_401(self):
        self.assertEqual(self.client.get(self.URL).status_code, 401)

    def test_scenario_garbage_token_gives_401(self):
        self.assertEqual(self.client.get(self.URL + "?token=not-a-jwt").status_code, 401)

    def test_scenario_stream_sends_hello_then_new_event_then_bye(self):
        node = ColdChainNode.objects.get(node_code="CN-TUN-FRIDGE-01")
        r = self.client.get(self.URL + "?max_seconds=0&from_start=1", **self.auth("admin_pct"))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Type"].startswith("text/event-stream"))
        self.assertEqual(r["Cache-Control"], "no-cache")
        ColdChainReading.objects.create(node=node, timestamp=timezone.now(), metric_type="TEMP", value=8.8)
        r2 = self.client.get(self.URL + "?max_seconds=0&from_start=1", **self.auth("admin_pct"))
        body = b"".join(r2.streaming_content).decode()
        self.assertIn("event: hello", body)
        self.assertIn("event: reading", body)
        self.assertIn('"value": 8.8', body)
        self.assertTrue(body.rstrip().endswith('"reason": "max_seconds reached"}'))

    def test_scenario_token_in_query_string_is_accepted(self):
        token = self.login("admin_pct")["access"]
        r = self.client.get(self.URL + f"?max_seconds=0&token={token}")
        self.assertEqual(r.status_code, 200)

    def test_scenario_max_seconds_is_capped(self):
        self.assertEqual(realtime.MAX_SECONDS_CAP, 300)
        r = self.client.get(self.URL + "?max_seconds=99999&poll=abc", **self.auth("admin_pct"))
        self.assertEqual(r.status_code, 200)    # bad numbers fall back to defaults instead of crashing
        r.close()


class AlertsTests(ApiBase):
    def test_scenario_disabled_without_url_sends_nothing(self):
        with mock.patch.dict("os.environ", {"N8N_WEBHOOK_URL": ""}), mock.patch.object(alerts, "post_event") as sent:
            settle(self)
        sent.assert_not_called()

    def test_scenario_settled_run_posts_privacy_preserving_event(self):
        with mock.patch.dict("os.environ", {"N8N_WEBHOOK_URL": "http://n8n.test/webhook/x"}), \
                mock.patch.object(alerts, "post_event", return_value=200) as sent:
            execution = settle(self)
            event = alerts.build_event(execution)
        self.assertTrue(sent.called)
        url, payload = sent.call_args[0][:2]
        self.assertEqual(url, "http://n8n.test/webhook/x")
        self.assertEqual(payload["status"], "SETTLED")
        self.assertEqual(payload["node_code"], "CN-TUN-FRIDGE-01")
        self.assertEqual(payload["governorate"], "Tunis")
        self.assertEqual(payload["tx_hash"], execution.zk_receipt.tx_hash)
        # nothing sensitive: no transcript, no salt, no witness
        flat = json.dumps(event)
        self.assertNotIn(execution.darja_transcript, flat)
        self.assertFalse({"witness", "salt", "darja_transcript"} & set(event))

    def test_scenario_unreachable_n8n_never_raises(self):
        status = alerts.post_event("http://127.0.0.1:9/never", {"x": 1}, timeout=0.5)
        self.assertIsNone(status)

    def test_scenario_running_status_is_not_notified(self):
        fake = SimpleNamespace(status="RUNNING")
        with mock.patch.dict("os.environ", {"N8N_WEBHOOK_URL": "http://n8n.test/x"}):
            self.assertFalse(alerts.notify_n8n(fake))

    def test_scenario_agent_survives_a_failing_webhook(self):
        with mock.patch.dict("os.environ", {"N8N_WEBHOOK_URL": "http://127.0.0.1:9/never"}):
            execution = settle(self)
        self.assertEqual(execution.status, "SETTLED")


class ReceiptVerifyTests(ApiBase):
    def test_scenario_verify_reads_the_chain_and_matches_django(self):
        execution = settle(self)
        rid = execution.zk_receipt.id
        r = self.client.get(f"/api/v1/zk-receipts/{rid}/verify/", **self.auth("pharma_tunis"))
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertTrue(body["on_chain"]["anchored"])
        self.assertTrue(body["on_chain"]["quota_respected"])
        self.assertTrue(body["matches_django_record"])
        self.assertEqual(body["tx_hash"], execution.zk_receipt.tx_hash)
        # private opening never appears
        self.assertNotIn(execution.zk_receipt.opening_secret.salt_hex, r.content.decode())

    def test_scenario_verify_requires_authentication(self):
        execution = settle(self)
        r = self.client.get(f"/api/v1/zk-receipts/{execution.zk_receipt.id}/verify/")
        self.assertEqual(r.status_code, 401)

    def test_scenario_audit_open_with_stored_secret_is_true_and_leaks_nothing(self):
        execution = settle(self)
        rid, secret = execution.zk_receipt.id, execution.zk_receipt.opening_secret
        r = self.client.post(f"/api/v1/zk-receipts/{rid}/audit-open/", {}, content_type="application/json",
                             **self.auth("admin_pct"))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["opens_commitment"])
        self.assertEqual(r.json()["opening_source"], "stored")
        self.assertNotIn(secret.salt_hex, r.content.decode())
        self.assertNotIn(secret.witness, r.content.decode())

    def test_scenario_audit_open_with_wrong_salt_is_false(self):
        execution = settle(self)
        rid, secret = execution.zk_receipt.id, execution.zk_receipt.opening_secret
        r = post(self.client, f"/api/v1/zk-receipts/{rid}/audit-open/",
                 {"witness": secret.witness, "salt": "00" * 32}, self.auth("admin_pct"))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["opens_commitment"])
        self.assertEqual(r.json()["opening_source"], "supplied")

    def test_scenario_audit_open_forbidden_for_pharmacist(self):
        execution = settle(self)
        r = post(self.client, f"/api/v1/zk-receipts/{execution.zk_receipt.id}/audit-open/", {},
                 self.auth("pharma_tunis"))
        self.assertEqual(r.status_code, 403)

    def test_scenario_audit_open_forbidden_for_the_agent_account(self):
        execution = settle(self)
        r = post(self.client, f"/api/v1/zk-receipts/{execution.zk_receipt.id}/audit-open/", {},
                 self.auth("agent_langgraph"))
        self.assertEqual(r.status_code, 403)

    def test_scenario_audit_open_rejects_half_an_opening(self):
        execution = settle(self)
        r = post(self.client, f"/api/v1/zk-receipts/{execution.zk_receipt.id}/audit-open/",
                 {"witness": "only-witness"}, self.auth("admin_pct"))
        self.assertEqual(r.status_code, 400)


class AlertDiagnosisTests(ApiBase):
    def test_scenario_event_carries_machine_diagnosis_only(self):
        execution = settle(self)
        execution.parsed_intent_json = {"anomaly": {"severity": "CRITICAL", "diagnosis": "x" * 500}}
        event = alerts.build_event(execution)
        self.assertEqual(len(event["diagnosis"]), 200)       # truncated
        self.assertNotIn("darja_input", json.dumps(event))
