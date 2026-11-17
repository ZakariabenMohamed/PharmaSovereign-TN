"""
Track 2 telemetry & event simulator: PCT cold chain + GS1 custody scans.
Diurnal temperature curve, reproducible anomaly injection (fixed seed):
  (1) sustained thermal excursion at CN-TUN-FRIDGE-01 (14:00-15:50, 9.0-10.5 C)  -> CRITICAL after 30 min
  (2) a Tataouine-assigned batch scanned in Sfax at 17:00                        -> OUT_OF_ZONE_SCAN
Usage:
  python simulator/tunisian_simulator.py                     # print a summary
  python simulator/tunisian_simulator.py --mode grpc --target localhost:50051
"""
import argparse
import hashlib
import hmac
import math
import os
import random
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))
from tunisovereign_core import sample_data as sd  # noqa: E402  (pure python, no Django needed)

SECRET = os.environ.get("TELEMETRY_HMAC_SECRET", "tunisovereign-hmac")
INTERVAL_MIN = 10


def sign(node_code, governorate, metric, value, iso_ts, secret=SECRET):
    payload = f"{node_code}|{governorate}|{metric}|{value:.2f}|{iso_ts}"
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def _packet(node, metric, value, ts, lot="", gtin="", gov=None, secret=SECRET):
    value = round(value, 2)
    iso = ts.isoformat()
    gov = gov or node["governorate"]
    return {"node_code": node["node_code"], "governorate": gov, "metric_type": metric, "value": value,
            "iso_timestamp": iso, "signature_hmac": sign(node["node_code"], gov, metric, value, iso, secret),
            "lot_number": lot, "gs1_gtin": gtin}


def generate_packets(start=None, hours=24, inject_anomalies=True, seed=42, secret=SECRET):
    rng = random.Random(seed)
    start = start or datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    nodes = {n["node_code"]: n for n in sd.NODES}
    packets = []
    steps = hours * 60 // INTERVAL_MIN
    for i in range(steps):
        ts = start + timedelta(minutes=INTERVAL_MIN * i)
        hour = ts.hour + ts.minute / 60
        for node in sd.NODES:
            # diurnal: door openings / ambient heat make the fridge drift slightly during the day
            temp = 5.0 + 0.9 * math.sin(2 * math.pi * (hour - 8) / 24) + rng.uniform(-0.35, 0.35)
            if inject_anomalies and node["node_code"] == "CN-TUN-FRIDGE-01" and 14 <= hour < 16:
                temp = rng.uniform(9.0, 10.5)
            packets.append(_packet(node, "TEMP", temp, ts, secret=secret))

    day = start
    def scan(node_code, batch, hour, gov=None):
        ts = day.replace(hour=hour, minute=0)
        return _packet(nodes[node_code], "SCAN", 1.0, ts, batch["lot"], batch["gtin"], gov, secret)

    packets.append(scan("CN-TUN-FRIDGE-01", sd.BATCHES[0], 8))           # normal: Tunis batch in Tunis
    packets.append(scan("HC-SFX-FRIDGE-01", sd.BATCHES[2], 9))           # normal: Sfax batch in Sfax
    if inject_anomalies:
        packets.append(scan("HC-SFX-FRIDGE-01", sd.BATCHES[4], 17))      # ANOMALY: Tataouine batch in Sfax
    packets.append(_packet(nodes["PCT-TUN-COLD-01"], "TEMP", 4.2, day.replace(hour=23, minute=59), secret=secret))
    packets.sort(key=lambda p: p["iso_timestamp"])
    return packets


def stream_over_grpc(packets, target):
    import grpc
    sys.path.insert(0, os.path.join(ROOT, "grpc_service"))
    import tunisovereign_pb2 as pb
    import tunisovereign_pb2_grpc as pb_grpc
    with grpc.insecure_channel(target) as channel:
        stub = pb_grpc.TelemetryIngestServiceStub(channel)
        return stub.StreamTelemetry(iter(pb.TelemetryPacket(**p) for p in packets))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["print", "grpc"], default="print")
    ap.add_argument("--target", default="localhost:50051")
    ap.add_argument("--hours", type=int, default=24)
    args = ap.parse_args()

    data = generate_packets(hours=args.hours)
    hot = [p for p in data if p["metric_type"] == "TEMP" and p["value"] > 8.5]
    print(f"Generated {len(data)} signed packets across {len(sd.NODES)} cold-chain nodes "
          f"({len(hot)} TEMP readings > 8.5 C, 1 out-of-zone scan injected).")
    if args.mode == "grpc":
        ack = stream_over_grpc(data, args.target)
        print(f"gRPC ack -> accepted={ack.accepted_count} rejected={ack.rejected_count} "
              f"anomaly_triggered={ack.anomaly_triggered} thread={ack.agent_thread_id}")
