"""
Week 4 - dashboard tests (pure Python, no server, no Django): SSE parser, API client plumbing, governorate map data.
Run:  python tests_week4_dashboard.py
Each test states its scenario.
"""
import base64
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from dashboard.api_client import ApiError, SovereignAPI, _jwt_claims, parse_sse  # noqa: E402
from dashboard.geo import GOVERNORATE_COORDS, governorate_frame, worst_severity  # noqa: E402


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body
        self.content = b"x" if body is not None else b""
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self.responses.pop(0)

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self.responses.pop(0)


class ParseSseTests(unittest.TestCase):
    def test_scenario_events_comments_and_blank_lines(self):
        lines = ['event: hello', 'data: {"a": 1}', '', ': heartbeat', '', 'event: reading', 'data: {"v": 9.1}', '']
        self.assertEqual(list(parse_sse(lines)), [("hello", {"a": 1}), ("reading", {"v": 9.1})])

    def test_scenario_bytes_lines_are_decoded(self):
        self.assertEqual(list(parse_sse([b"event: bye", b'data: {"r": 1}', b""])), [("bye", {"r": 1})])

    def test_scenario_broken_json_becomes_error_event_not_exception(self):
        out = list(parse_sse(["event: x", "data: {oops", ""]))
        self.assertEqual(out[0][0], "error")

    def test_scenario_message_without_event_name_is_default(self):
        self.assertEqual(list(parse_sse(['data: {"k": 2}', ""])), [("message", {"k": 2})])


class ClientTests(unittest.TestCase):
    def test_scenario_pagination_is_followed_to_the_last_page(self):
        s = FakeSession([FakeResp(200, {"results": [{"id": 1}], "next": "http://x/p2"}),
                         FakeResp(200, {"results": [{"id": 2}], "next": None})])
        api = SovereignAPI("http://x", session=s)
        self.assertEqual(api.get_all("/api/v1/nodes/"), [{"id": 1}, {"id": 2}])

    def test_scenario_http_error_raises_api_error_with_status(self):
        api = SovereignAPI("http://x", session=FakeSession([FakeResp(403, {"detail": "no"})]))
        with self.assertRaises(ApiError) as ctx:
            api.get("/api/v1/anomalies/")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.body, {"detail": "no"})

    def test_scenario_login_stores_token_and_sends_bearer(self):
        payload = base64.urlsafe_b64encode(json.dumps({"role": "NATIONAL_ADMIN", "governorate": "Tunis"}).encode()
                                           ).decode().rstrip("=")
        token = f"h.{payload}.s"
        s = FakeSession([FakeResp(200, {"access": token}), FakeResp(200, {"results": [], "next": None})])
        api = SovereignAPI("http://x/", session=s)
        user = api.login("admin_pct", "pw")
        self.assertEqual(user["role"], "NATIONAL_ADMIN")
        api.facilities()
        self.assertEqual(s.calls[1][2]["headers"]["Authorization"], f"Bearer {token}")
        self.assertEqual(api.base, "http://x")

    def test_scenario_expired_token_401_triggers_one_relogin_and_retry(self):
        s = FakeSession([FakeResp(200, {"access": "h.e30.s"}),                     # first login
                         FakeResp(401, {"code": "token_not_valid"}),                # expired token
                         FakeResp(200, {"access": "h.e30.s2"}),                     # automatic re-login
                         FakeResp(200, {"ok": True})])                              # retried request
        api = SovereignAPI("http://x", session=s)
        api.login("u", "p")
        self.assertEqual(api.post("/api/v1/agent-executions/1/approve/", {}), {"ok": True})
        self.assertEqual(api.access, "h.e30.s2")
        self.assertEqual(len(s.calls), 4)

    def test_scenario_401_without_login_is_not_retried(self):
        s = FakeSession([FakeResp(401, {"detail": "no"})])
        api = SovereignAPI("http://x", session=s)
        with self.assertRaises(ApiError):
            api.get("/api/v1/nodes/")
        self.assertEqual(len(s.calls), 1)

    def test_scenario_garbage_token_gives_empty_claims(self):
        self.assertEqual(_jwt_claims("not-a-jwt"), {"role": "", "governorate": ""})

    def test_scenario_run_darja_accepts_202_awaiting_approval(self):
        body = {"status": "AWAITING_APPROVAL", "execution": {}}
        api = SovereignAPI("http://x", session=FakeSession([FakeResp(202, body)]))
        self.assertEqual(api.run_darja("skhoun", "N1")["status"], "AWAITING_APPROVAL")


class GeoTests(unittest.TestCase):
    def test_scenario_worst_severity_order(self):
        self.assertEqual(worst_severity(["LOW", "CRITICAL", "MEDIUM"]), "CRITICAL")
        self.assertEqual(worst_severity([]), "NONE")

    def test_scenario_counts_per_governorate(self):
        facilities = [{"governorate": "Tunis"}, {"governorate": "Tunis"}, {"governorate": "Sfax"}]
        anomalies = [{"node": 1, "severity": "CRITICAL"}, {"node": 1, "severity": "MEDIUM"},
                     {"node": 2, "severity": "LOW"}, {"node": 99, "severity": "CRITICAL"}]   # node 99 unknown
        df = governorate_frame(facilities, anomalies, {1: "Tunis", 2: "Sfax"}).set_index("governorate")
        self.assertEqual(df.loc["Tunis", "facilities"], 2)
        self.assertEqual(df.loc["Tunis", "anomalies"], 2)
        self.assertEqual(df.loc["Tunis", "critical"], 1)
        self.assertEqual(df.loc["Tunis", "worst_severity"], "CRITICAL")
        self.assertEqual(df.loc["Sfax", "worst_severity"], "LOW")

    def test_scenario_no_anomaly_is_green_none(self):
        df = governorate_frame([{"governorate": "Jendouba"}], [], {})
        self.assertEqual(df.iloc[0]["worst_severity"], "NONE")

    def test_scenario_empty_input_gives_empty_frame_with_columns(self):
        df = governorate_frame([], [], {})
        self.assertTrue(df.empty)
        self.assertIn("lat", df.columns)

    def test_scenario_every_django_governorate_has_coordinates(self):
        import re
        src = open(os.path.join(ROOT, "backend", "tunisovereign_core", "models.py"), encoding="utf-8").read()
        block = src[src.index("class Governorate"):src.index("class", src.index("class Governorate") + 10)]
        names = re.findall(r'= "([A-Za-z_]+)",', block)
        self.assertEqual(len(names), 24)
        self.assertEqual(sorted(set(names) - set(GOVERNORATE_COORDS)), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
