"""
Week 4 - boundary automation: Django -> n8n.

When an agent execution reaches a state a human operator must know about, Django posts a small JSON event to the
n8n webhook (`N8N_WEBHOOK_URL`). n8n then decides what to do (see workflows/tunisovereign_n8n_boundary_workflow.json:
an IF node keeps CRITICAL events and builds the operator / auditor alert).

Design rules:
  * best effort: a down or slow n8n must never break or delay the agent, so the call runs in a daemon thread with a
    short timeout and every error is only logged;
  * no personal or location data leaves Django: only status, severity, node code, governorate, units, tx hash;
  * disabled by default: with `N8N_WEBHOOK_URL` empty (tests, local runs) nothing is sent.
"""
import json
import logging
import os
import threading
import urllib.request
from typing import Any, Dict, Optional

log = logging.getLogger("tunisovereign.alerts")

NOTIFY_STATUSES = {"SETTLED", "AWAITING_APPROVAL", "REJECTED", "CONTRACT_REJECTED", "CHAIN_UNAVAILABLE", "FAILED"}


def webhook_url() -> str:
    return os.getenv("N8N_WEBHOOK_URL", "").strip()


def build_event(execution) -> Dict[str, Any]:
    """Minimal, privacy-preserving event describing an execution (what n8n receives)."""
    intent = execution.parsed_intent_json or {}
    anomaly = intent.get("anomaly") or {}
    receipt = getattr(execution, "zk_receipt", None) if execution.pk else None
    public = (receipt.public_inputs_json if receipt else {}) or {}
    node = execution.node
    return {
        "event": "agent_execution",
        "thread_id": execution.thread_id,
        "status": execution.status,
        "severity": anomaly.get("severity") or "LOW",
        "anomaly_type": anomaly.get("anomaly_type"),
        "diagnosis": (anomaly.get("diagnosis") or "")[:200],   # machine text from the ML/rules engine, no user input
        "node_code": node.node_code if node else None,
        "governorate": node.facility.governorate if node else None,
        "approved_units": public.get("approved_units"),
        "max_quota": public.get("max_quota"),
        "tx_hash": receipt.tx_hash if receipt else None,
    }


def post_event(url: str, event: Dict[str, Any], timeout: float = 3.0) -> Optional[int]:
    """POST the event as JSON. Returns the HTTP status, or None on any error (never raises)."""
    try:
        req = urllib.request.Request(url, data=json.dumps(event).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - URL comes from our own env
            return resp.status
    except Exception as exc:  # noqa: BLE001 - n8n being down must not affect the agent
        log.warning("n8n webhook %s not reachable (%s: %s)", url, type(exc).__name__, exc)
        return None


def notify_n8n(execution, *, background: bool = True) -> bool:
    """Send the execution event to n8n if configured and relevant. Returns True when a send was started."""
    url = webhook_url()
    if not url or execution.status not in NOTIFY_STATUSES:
        return False
    event = build_event(execution)
    if background:
        threading.Thread(target=post_event, args=(url, event), daemon=True, name="n8n-notify").start()
    else:
        post_event(url, event)
    return True
