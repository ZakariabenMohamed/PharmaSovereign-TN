"""
HTTP client used by the Streamlit dashboard to talk to the Django API (REST + SSE). No Streamlit import here, so it
is unit-testable with a fake `requests` session.
"""
import json
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import requests


class ApiError(RuntimeError):
    """The API answered with an error status (message carries status code and body)."""

    def __init__(self, status: int, body: Any):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


def parse_sse(lines: Iterable[str]) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """
    Parse a Server-Sent Events text stream into (event, payload) tuples.
    Comment lines (": heartbeat") and blank separators are handled per the SSE format.
    """
    event, data = "message", []
    for raw in lines:
        line = raw.rstrip("\r\n") if isinstance(raw, str) else raw.decode("utf-8").rstrip("\r\n")
        if line == "":
            if data:
                try:
                    yield event, json.loads("\n".join(data))
                except json.JSONDecodeError:
                    yield "error", {"raw": "\n".join(data)}
            event, data = "message", []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


class SovereignAPI:
    def __init__(self, base_url: str, session: Optional[requests.Session] = None, timeout: float = 20.0):
        self.base = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.timeout = timeout
        self.access: Optional[str] = None
        self.user: Dict[str, Any] = {}
        self._creds: Optional[Tuple[str, str]] = None   # kept in memory only, to renew an expired access token

    # -- plumbing ---------------------------------------------------------------------------------
    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.access}"} if self.access else {}

    def _check(self, resp) -> Any:
        if resp.status_code >= 400:
            try:
                body = resp.json()
            except ValueError:
                body = resp.text[:300]
            raise ApiError(resp.status_code, body)
        return resp.json() if resp.content else {}

    def _send(self, do):
        """Run `do()`; on a 401 with stored credentials, log in again once and retry (access tokens are short-lived)."""
        resp = do()
        if resp.status_code == 401 and self._creds and self.access:
            self.login(*self._creds)
            resp = do()
        return resp

    def get(self, path: str, **params) -> Any:
        return self._check(self._send(lambda: self.session.get(
            f"{self.base}{path}", params=params or None, headers=self._headers(), timeout=self.timeout)))

    def post(self, path: str, body: Optional[dict] = None, timeout: Optional[float] = None) -> Any:
        return self._check(self._send(lambda: self.session.post(
            f"{self.base}{path}", json=body or {}, headers=self._headers(), timeout=timeout or self.timeout)))

    def get_all(self, path: str, max_pages: int = 20, **params) -> List[Dict[str, Any]]:
        """Follow DRF pagination (`next`) and return every row."""
        rows: List[Dict[str, Any]] = []
        data = self.get(path, **params)
        for _ in range(max_pages):
            rows.extend(data["results"] if isinstance(data, dict) and "results" in data else data)
            nxt = data.get("next") if isinstance(data, dict) else None
            if not nxt:
                break
            data = self._check(self.session.get(nxt, headers=self._headers(), timeout=self.timeout))
        return rows

    # -- auth -------------------------------------------------------------------------------------
    def login(self, username: str, password: str) -> Dict[str, Any]:
        data = self._check(self.session.post(f"{self.base}/api/auth/login/",
                                             json={"username": username, "password": password},
                                             timeout=self.timeout))
        self.access = data["access"]
        self._creds = (username, password)
        self.user = {"username": username, **_jwt_claims(self.access)}
        return self.user

    # -- domain calls -----------------------------------------------------------------------------
    def facilities(self): return self.get_all("/api/v1/facilities/")
    def nodes(self): return self.get_all("/api/v1/nodes/")
    def anomalies(self, **p): return self.get_all("/api/v1/anomalies/", **p)
    def receipts(self): return self.get_all("/api/v1/zk-receipts/")
    def executions(self, **p): return self.get_all("/api/v1/agent-executions/", **p)

    def telemetry(self, node_code: str, metric: str = "TEMP", limit: int = 400) -> List[Dict[str, Any]]:
        data = self.get("/api/v1/telemetry/", node=node_code, metric_type=metric, ordering="-timestamp")
        rows = data["results"] if isinstance(data, dict) else data
        return list(reversed(rows[:limit]))

    def run_darja(self, text: str, node_code: str = "", units: Optional[int] = None,
                  gtin: str = "", lot: str = "") -> Dict[str, Any]:
        body: Dict[str, Any] = {"darja_input": text}
        if node_code:
            body["node_code"] = node_code
        if units:
            body["requested_units"] = int(units)
        if gtin and lot:
            body.update(gtin=gtin, lot_number=lot)
        resp = self.session.post(f"{self.base}/api/v1/darja-intent/", json=body, headers=self._headers(),
                                 timeout=120)
        # 201 settled / 202 awaiting approval / 200 rejected are all "valid outcomes" for the console
        if resp.status_code in (200, 201, 202):
            return resp.json()
        return self._check(resp)

    def approve(self, execution_id: int, approved: bool, comment: str = "") -> Dict[str, Any]:
        return self.post(f"/api/v1/agent-executions/{execution_id}/approve/",
                         {"approved": approved, "comment": comment}, timeout=120)

    def verify_receipt(self, receipt_id: int): return self.get(f"/api/v1/zk-receipts/{receipt_id}/verify/")
    def audit_open(self, receipt_id: int): return self.post(f"/api/v1/zk-receipts/{receipt_id}/audit-open/")

    def stream_events(self, max_seconds: int = 20, poll: float = 1.0, from_start: bool = False
                      ) -> Iterator[Tuple[str, Dict[str, Any]]]:
        """Open the SSE stream and yield (event, payload) until the server closes it."""
        params = {"max_seconds": max_seconds, "poll": poll, "from_start": int(from_start)}
        def open_stream():
            return self.session.get(f"{self.base}/api/v1/stream/events/", params=params, headers=self._headers(),
                                    stream=True, timeout=(5, max_seconds + 15))
        with self._send(open_stream) as resp:
            if resp.status_code >= 400:
                raise ApiError(resp.status_code, resp.text[:200])
            yield from parse_sse(resp.iter_lines(decode_unicode=True))


def _jwt_claims(token: str) -> Dict[str, Any]:
    """Read (not verify) the public claims of a JWT, only to show role/governorate in the UI."""
    import base64
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return {"role": claims.get("role", ""), "governorate": claims.get("governorate", "")}
    except Exception:  # noqa: BLE001
        return {"role": "", "governorate": ""}
