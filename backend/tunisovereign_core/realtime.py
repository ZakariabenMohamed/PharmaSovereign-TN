"""
Week 4 - real-time streaming (Server-Sent Events).

  GET /api/v1/stream/events/?max_seconds=30&poll=1&from_start=0

The dashboard (or any HTTP client) keeps ONE connection open and receives new telemetry readings, anomalies and
agent executions as they are written by the gRPC ingestion and the LangGraph agent. SSE is plain HTTP with
`Content-Type: text/event-stream`: each message is `event: <name>` + `data: <json>` + a blank line.

Authentication reuses the SimpleJWT access token (`Authorization: Bearer <access>`). Browsers' EventSource cannot
set headers, so `?token=<access>` is accepted as well. Data is scoped to the user's governorate exactly like REST.
"""
import json
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

from django.http import HttpRequest, JsonResponse, StreamingHttpResponse
from django.views.decorators.http import require_GET
from rest_framework_simplejwt.authentication import JWTAuthentication

from .models import AgentLoopExecution, AnomalyEvent, ColdChainReading
from .permissions import scope_queryset

MAX_BATCH = 50          # never push more than this many events of one kind per poll
MAX_SECONDS_CAP = 300   # a single connection never lives longer than 5 minutes


def _authenticate(request: HttpRequest):
    """Return the user for a valid JWT (header or ?token=), else None."""
    auth = JWTAuthentication()
    try:
        result = auth.authenticate(request)  # header based
        if result:
            return result[0]
        token = request.GET.get("token")
        if token:
            return auth.get_user(auth.get_validated_token(token))
    except Exception:  # noqa: BLE001 - any failure (bad/expired token, unknown user) means "not authenticated"
        return None
    return None


Cursor = Dict[str, Any]


def initial_cursor(user, from_start: bool = False) -> Cursor:
    """Start after the newest existing rows (stream only NEW events), or from the beginning for a replay."""
    if from_start:
        return {"reading": 0, "anomaly": 0, "execution": None}
    last_reading = ColdChainReading.objects.order_by("-id").values_list("id", flat=True).first() or 0
    last_anomaly = AnomalyEvent.objects.order_by("-id").values_list("id", flat=True).first() or 0
    last_exec = AgentLoopExecution.objects.order_by("-updated_at").values_list("updated_at", flat=True).first()
    return {"reading": last_reading, "anomaly": last_anomaly, "execution": last_exec}


def collect_events(user, cursor: Cursor) -> Tuple[List[Tuple[str, Dict[str, Any]]], Cursor]:
    """
    One poll: return ([(event_name, payload), ...], new_cursor). Pure DB logic, no HTTP, so it is unit-testable.
    """
    events: List[Tuple[str, Dict[str, Any]]] = []
    new = dict(cursor)

    readings = scope_queryset(ColdChainReading.objects.select_related("node"), user, "node__facility__governorate")
    for r in readings.filter(id__gt=cursor["reading"]).order_by("id")[:MAX_BATCH]:
        events.append(("reading", {"id": r.id, "node": r.node.node_code, "metric": r.metric_type,
                                   "value": r.value, "timestamp": r.timestamp.isoformat()}))
        new["reading"] = r.id

    anomalies = scope_queryset(AnomalyEvent.objects.select_related("node"), user, "node__facility__governorate")
    for a in anomalies.filter(id__gt=cursor["anomaly"]).order_by("id")[:MAX_BATCH]:
        events.append(("anomaly", {"id": a.id, "node": a.node.node_code, "severity": a.severity,
                                   "type": a.anomaly_type, "method": a.detection_method,
                                   "score": a.isolation_forest_score,
                                   "forecasted_deficit_24h": a.forecasted_deficit_24h,
                                   "occurred_at": a.occurred_at.isoformat()}))
        new["anomaly"] = a.id

    execs = scope_queryset(AgentLoopExecution.objects.select_related("node"), user, "node__facility__governorate")
    if cursor["execution"] is not None:
        execs = execs.filter(updated_at__gt=cursor["execution"])
    for e in execs.order_by("updated_at")[:MAX_BATCH]:
        events.append(("execution", {"id": e.id, "thread_id": e.thread_id, "status": e.status,
                                     "node": e.node.node_code if e.node_id else None,
                                     "updated_at": e.updated_at.isoformat()}))
        new["execution"] = e.updated_at
    return events, new


def format_sse(event: str, payload: Dict[str, Any]) -> str:
    """Serialise one SSE message."""
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def event_stream(user, max_seconds: float, poll: float, from_start: bool,
                 sleep=time.sleep, clock=time.monotonic) -> Iterator[str]:
    """Generator behind the HTTP response: hello, then new events every `poll` seconds, heartbeat when idle."""
    cursor = initial_cursor(user, from_start)
    yield format_sse("hello", {"user": user.username, "role": user.role, "governorate": user.governorate})
    deadline = clock() + max_seconds
    while True:
        events, cursor = collect_events(user, cursor)
        for name, payload in events:
            yield format_sse(name, payload)
        if not events:
            yield ": heartbeat\n\n"
        if clock() >= deadline:
            break
        sleep(poll)
    yield format_sse("bye", {"reason": "max_seconds reached"})


@require_GET
def stream_events(request: HttpRequest):
    user = _authenticate(request)
    if user is None:
        return JsonResponse({"detail": "Authentication credentials were not provided or are invalid."}, status=401)

    def _num(name: str, default: float, low: float, high: float) -> float:
        try:
            return min(max(float(request.GET.get(name, default)), low), high)
        except (TypeError, ValueError):
            return default

    max_seconds = _num("max_seconds", 30, 0, MAX_SECONDS_CAP)
    poll = _num("poll", 1, 0.2, 10)
    from_start = request.GET.get("from_start", "0") in ("1", "true", "yes")
    response = StreamingHttpResponse(event_stream(user, max_seconds, poll, from_start),
                                     content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"   # tell nginx-like proxies not to buffer the stream
    return response
