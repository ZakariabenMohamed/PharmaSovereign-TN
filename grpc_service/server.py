"""
gRPC telemetry ingestion server (proto3 + grpcio) - Track 2: PharmaSovereign-TN.

Fixes vs the original template: the servicer is now REGISTERED on the server
(add_TelemetryIngestServiceServicer_to_server), RPCs return real protobuf messages,
packets are HMAC-verified and persisted through the Django ORM, and anomalies are detected.

Run (inside the container):  python grpc_service/server.py
Needs the generated stubs:   python -m grpc_tools.protoc -I./protos --python_out=./grpc_service --grpc_python_out=./grpc_service ./protos/tunisovereign.proto
"""
import logging
import os
import sys
import time
from concurrent import futures

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "backend"), os.path.join(ROOT, "grpc_service")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402
django.setup()

import grpc  # noqa: E402
from django.db import close_old_connections  # noqa: E402

import tunisovereign_pb2 as pb  # noqa: E402
import tunisovereign_pb2_grpc as pb_grpc  # noqa: E402
from tunisovereign_core.ingestion import ingest_packet, queue_urgent_audit  # noqa: E402


log = logging.getLogger("tunisovereign.grpc")
_agent_pool = futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="langgraph-agent")


def _run_agent_in_background(node_id: int, thread_id: str, reason: str) -> None:
    """Week 3: an anomaly detected on the gRPC stream starts the LangGraph agent without blocking ingestion."""
    from tunisovereign_core import agent_service
    from tunisovereign_core.models import AgentLoopExecution, ColdChainNode
    close_old_connections()
    try:
        node = ColdChainNode.objects.select_related("facility").get(pk=node_id)
        execution = AgentLoopExecution.objects.create(
            node=node, thread_id=thread_id, trigger_source="gRPC_Anomaly", darja_transcript=reason,
            parsed_intent_json={"status": "QUEUED"})
        agent_service.run_execution(execution)
    except Exception:  # noqa: BLE001
        log.exception("Background agent run failed (%s)", thread_id)
    finally:
        close_old_connections()


class TelemetryIngestServicer(pb_grpc.TelemetryIngestServiceServicer):
    autostart_agent = False          # serve() turns it on (AGENT_AUTOSTART=1, default)

    def StreamTelemetry(self, request_iterator, context):
        accepted = rejected = 0
        thread_id = ""
        node_cache = {}
        close_old_connections()
        try:
            for packet in request_iterator:
                result = ingest_packet(packet, node_cache)
                if not result.accepted:
                    rejected += 1
                    continue
                accepted += 1
                if result.anomaly and not thread_id:
                    thread_id = result.thread_id
                    if self.autostart_agent:
                        _agent_pool.submit(_run_agent_in_background, result.anomaly.node_id, thread_id,
                                           f"gRPC anomaly {result.anomaly.anomaly_type}")
        finally:
            close_old_connections()
        return pb.IngestAck(accepted_count=accepted, rejected_count=rejected,
                            anomaly_triggered=bool(thread_id), agent_thread_id=thread_id)

    def TriggerUrgentAudit(self, request, context):
        close_old_connections()
        try:
            event = queue_urgent_audit(request.node_code, request.reason)
        finally:
            close_old_connections()
        if event is None:
            return pb.AuditResponse(status="UNKNOWN_NODE", tx_hash="")
        # Week 3: the LangGraph agent runs the audit and anchors the ZK commitment on-chain.
        try:
            from tunisovereign_core import agent_service
            from tunisovereign_core.models import AgentLoopExecution
            execution = AgentLoopExecution.objects.create(
                node=event.node, thread_id=f"grpc-audit-{event.node.node_code}-{event.id}"[:64],
                trigger_source="gRPC_Anomaly", darja_transcript=request.reason or "",
                parsed_intent_json={"status": "QUEUED"})
            execution = agent_service.run_execution(execution)
            receipt = getattr(execution, "zk_receipt", None) if execution.status == "SETTLED" else None
            return pb.AuditResponse(status=f"AUDIT_{execution.status}", tx_hash=receipt.tx_hash if receipt else "")
        except Exception:  # noqa: BLE001 - never break telemetry ingestion because of the agent
            logging.getLogger("tunisovereign.grpc").exception("Urgent audit agent run failed")
            return pb.AuditResponse(status="AUDIT_QUEUED", tx_hash="")
        finally:
            close_old_connections()


def serve(port: int = 50051):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
    servicer = TelemetryIngestServicer()
    servicer.autostart_agent = os.getenv("AGENT_AUTOSTART", "1").lower() in ("1", "true", "yes")
    pb_grpc.add_TelemetryIngestServiceServicer_to_server(servicer, server)
    server.add_insecure_port(f"[::]:{port}")
    server.start()
    print(f"[PharmaSovereign-TN gRPC] listening on :{port} (proto3 binary, HMAC-verified)", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.stop(0)


if __name__ == "__main__":
    serve(int(os.environ.get("GRPC_PORT", "50051")))
