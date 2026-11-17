"""
gRPC telemetry ingestion server (proto3 + grpcio) - Track 2: PharmaSovereign-TN.

Fixes vs the original template: the servicer is now REGISTERED on the server
(add_TelemetryIngestServiceServicer_to_server), RPCs return real protobuf messages,
packets are HMAC-verified and persisted through the Django ORM, and anomalies are detected.

Run (inside the container):  python grpc_service/server.py
Needs the generated stubs:   python -m grpc_tools.protoc -I./protos --python_out=./grpc_service --grpc_python_out=./grpc_service ./protos/tunisovereign.proto
"""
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


class TelemetryIngestServicer(pb_grpc.TelemetryIngestServiceServicer):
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
                    # Week 3: start the LangGraph agent loop here with result.thread_id / result.anomaly
                    thread_id = result.thread_id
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
        # Week 3: LangGraph + ZK proof + on-chain anchoring will fill tx_hash.
        return pb.AuditResponse(status="AUDIT_QUEUED", tx_hash="")


def serve(port: int = 50051):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
    pb_grpc.add_TelemetryIngestServiceServicer_to_server(TelemetryIngestServicer(), server)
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
