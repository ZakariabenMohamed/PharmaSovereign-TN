"""
Telemetry ingestion logic used by the gRPC server (kept free of grpc/pb2 imports so it is unit-testable).
Week 1 = deterministic rules (thresholds from the spec). Week 2 adds IsolationForest on top of the same hook.
Week 3 starts the LangGraph agent loop when an anomaly is returned.
"""
import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import rules
from .models import (
    AnomalyEvent, BatchCustodyEvent, ColdChainNode, ColdChainReading, MedicineBatch,
)

DEDUP_WINDOW = timedelta(hours=2)


@dataclass
class IngestResult:
    accepted: bool
    reason: str = ""
    anomaly: Optional[AnomalyEvent] = None
    thread_id: str = ""


def expected_signature(packet) -> str:
    payload = f"{packet.node_code}|{packet.governorate}|{packet.metric_type}|{packet.value:.2f}|{packet.iso_timestamp}"
    return hmac.new(settings.TELEMETRY_HMAC_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def verify_signature(packet) -> bool:
    return hmac.compare_digest(expected_signature(packet), packet.signature_hmac or "")


def _create_anomaly_once(node, ts, anomaly_type, severity, batch=None):
    """Create an anomaly unless the same (node, type, severity) was already raised in the last 60 min."""
    exists = AnomalyEvent.objects.filter(
        node=node, anomaly_type=anomaly_type, severity=severity,
        occurred_at__gte=ts - DEDUP_WINDOW, occurred_at__lte=ts,
    ).exists()
    if exists:
        return None
    return AnomalyEvent.objects.create(node=node, batch=batch, occurred_at=ts,
                                       anomaly_type=anomaly_type, severity=severity)


def _check_temperature(node, ts, value):
    if node.min_temp_c <= value <= node.max_temp_c:
        return None
    history = list(
        ColdChainReading.objects.filter(
            node=node, metric_type=ColdChainReading.MetricType.TEMPERATURE,
            timestamp__lte=ts, timestamp__gte=ts - timedelta(hours=2),
        ).order_by("timestamp").values_list("timestamp", "value")
    )
    severity = (AnomalyEvent.Severity.CRITICAL if rules.is_sustained_excursion(history)
                else AnomalyEvent.Severity.MEDIUM)
    return _create_anomaly_once(node, ts, AnomalyEvent.AnomalyType.THERMAL_EXCURSION, severity)


def _check_scan(node, batch, ts, scan_governorate):
    in_zone = scan_governorate == batch.assigned_governorate
    BatchCustodyEvent.objects.create(
        batch=batch, from_node=batch.current_node, to_node=node, scanned_by=None,
        scan_governorate=scan_governorate, scanned_at=ts, is_within_assigned_zone=in_zone)
    if in_zone:
        batch.current_node = node
        batch.save(update_fields=["current_node"])
        return None
    return _create_anomaly_once(node, ts, AnomalyEvent.AnomalyType.OUT_OF_ZONE_SCAN,
                                AnomalyEvent.Severity.CRITICAL, batch=batch)


def ingest_packet(packet, node_cache: dict) -> IngestResult:
    """packet: object with node_code, governorate, metric_type, value, iso_timestamp, signature_hmac, lot_number, gs1_gtin."""
    if not verify_signature(packet):
        return IngestResult(False, "bad_signature")

    ts = parse_datetime(packet.iso_timestamp)
    if ts is None:
        return IngestResult(False, "bad_timestamp")
    if timezone.is_naive(ts):
        ts = timezone.make_aware(ts, timezone.utc)

    if packet.metric_type not in ColdChainReading.MetricType.values:
        return IngestResult(False, "unknown_metric")

    node = node_cache.get(packet.node_code)
    if node is None:
        node = ColdChainNode.objects.select_related("facility").filter(
            node_code=packet.node_code, is_active=True).first()
        if node is None:
            return IngestResult(False, "unknown_node")
        node_cache[packet.node_code] = node

    batch = None
    if packet.lot_number and packet.gs1_gtin:
        batch = MedicineBatch.objects.filter(gs1_gtin=packet.gs1_gtin, lot_number=packet.lot_number).first()

    ColdChainReading.objects.create(
        node=node, batch=batch, timestamp=ts, metric_type=packet.metric_type,
        value=packet.value, ingestion_protocol=ColdChainReading.Protocol.GRPC)

    anomaly = None
    if packet.metric_type == ColdChainReading.MetricType.TEMPERATURE:
        anomaly = _check_temperature(node, ts, packet.value)
    elif packet.metric_type == ColdChainReading.MetricType.SCAN and batch is not None:
        anomaly = _check_scan(node, batch, ts, packet.governorate)

    thread_id = f"pharma-{node.node_code}-{uuid.uuid4().hex[:8]}" if anomaly else ""
    return IngestResult(True, "", anomaly, thread_id)


def queue_urgent_audit(node_code: str, reason: str):
    node = ColdChainNode.objects.filter(node_code=node_code).first()
    if node is None:
        return None
    return AnomalyEvent.objects.create(
        node=node, anomaly_type=AnomalyEvent.AnomalyType.MANUAL_AUDIT,
        severity=AnomalyEvent.Severity.MEDIUM)
