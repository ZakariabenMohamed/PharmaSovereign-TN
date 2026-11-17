"""
Strawberry GraphQL gateway with DataLoader batching (no N+1) - Track 2.
One request can fetch:  Facility -> Nodes -> latest 10 anomalies -> agent executions -> ZK receipt,
and Batch -> multi-hop custody lineage, using one SQL query per level (4 DataLoaders).
Requires a Bearer JWT; results are scoped to the caller's governorate (same RBAC as REST).
"""
from collections import defaultdict
from datetime import date, datetime
from typing import List, Optional

import strawberry
from asgiref.sync import sync_to_async
from django.db.models import F, Window
from django.db.models.functions import RowNumber
from rest_framework_simplejwt.authentication import JWTAuthentication
from strawberry.dataloader import DataLoader
from strawberry.django.views import AsyncGraphQLView
from strawberry.permission import BasePermission

from .models import (
    AgentLoopExecution, AnomalyEvent, BatchCustodyEvent, ColdChainNode, HealthFacility,
    MedicineBatch, OnChainZKReceipt,
)
from .permissions import scope_queryset


# ------------------------------------------------------------------ permission
class IsAuthenticated(BasePermission):
    message = "Authentication required (send 'Authorization: Bearer <access JWT>')."

    async def has_permission(self, source, info, **kwargs) -> bool:
        return info.context["user"] is not None


# ------------------------------------------------------------------ types
@strawberry.type
class ZKReceiptType:
    zk_commitment_hash: str
    tx_hash: str
    block_number: int
    network_name: str
    is_verified_on_chain: bool


@strawberry.type
class AgentExecutionType:
    thread_id: str
    trigger_source: str
    darja_transcript: str
    final_recommendation: str
    confidence_score: float
    created_at: datetime
    _id: strawberry.Private[int]

    @strawberry.field
    async def zk_receipt(self, info: strawberry.Info) -> Optional[ZKReceiptType]:
        return await info.context["loaders"].receipt_by_execution.load(self._id)


@strawberry.type
class AnomalyType:
    anomaly_type: str
    severity: str
    detection_method: str
    occurred_at: datetime
    isolation_forest_score: float


@strawberry.type
class NodeType:
    node_code: str
    node_type: str
    min_temp_c: float
    max_temp_c: float
    is_active: bool
    _id: strawberry.Private[int]

    @strawberry.field
    async def latest_anomalies(self, info: strawberry.Info) -> List[AnomalyType]:
        return await info.context["loaders"].anomalies_by_node.load(self._id)

    @strawberry.field
    async def agent_executions(self, info: strawberry.Info) -> List[AgentExecutionType]:
        return await info.context["loaders"].executions_by_node.load(self._id)


@strawberry.type
class FacilityType:
    id: str
    name: str
    facility_type: str
    governorate: str
    authorized_stock_limit: int
    _pk: strawberry.Private[object]

    @strawberry.field
    async def nodes(self, info: strawberry.Info) -> List[NodeType]:
        return await info.context["loaders"].nodes_by_facility.load(self._pk)


@strawberry.type
class CustodyEventType:
    scan_governorate: str
    scanned_at: datetime
    is_within_assigned_zone: bool
    to_node_code: str
    from_node_code: Optional[str]


@strawberry.type
class BatchType:
    gs1_gtin: str
    lot_number: str
    medicine_name: str
    expiry_date: date
    quantity: int
    status: str
    assigned_governorate: str
    _pk: strawberry.Private[object]

    @strawberry.field
    async def custody_lineage(self, info: strawberry.Info) -> List[CustodyEventType]:
        return await info.context["loaders"].custody_by_batch.load(self._pk)


# ------------------------------------------------------------------ converters
def _facility(f): return FacilityType(id=str(f.id), name=f.name, facility_type=f.facility_type, governorate=f.governorate,
                                      authorized_stock_limit=f.authorized_stock_limit, _pk=f.id)
def _node(n): return NodeType(node_code=n.node_code, node_type=n.node_type, min_temp_c=n.min_temp_c,
                              max_temp_c=n.max_temp_c, is_active=n.is_active, _id=n.id)
def _anomaly(a): return AnomalyType(anomaly_type=a.anomaly_type, severity=a.severity, detection_method=a.detection_method,
                                    occurred_at=a.occurred_at, isolation_forest_score=a.isolation_forest_score)
def _execution(e): return AgentExecutionType(thread_id=e.thread_id, trigger_source=e.trigger_source,
                                             darja_transcript=e.darja_transcript, final_recommendation=e.final_recommendation,
                                             confidence_score=e.confidence_score, created_at=e.created_at, _id=e.id)
def _receipt(r): return ZKReceiptType(zk_commitment_hash=r.zk_commitment_hash, tx_hash=r.tx_hash, block_number=r.block_number,
                                      network_name=r.network_name, is_verified_on_chain=r.is_verified_on_chain)
def _batch(b): return BatchType(gs1_gtin=b.gs1_gtin, lot_number=b.lot_number, medicine_name=b.medicine_name,
                                expiry_date=b.expiry_date, quantity=b.quantity, status=b.status,
                                assigned_governorate=b.assigned_governorate, _pk=b.id)


# ------------------------------------------------------------------ DataLoader batch functions (1 query each)
async def _load_nodes(keys):
    grouped = defaultdict(list)
    async for n in ColdChainNode.objects.filter(facility_id__in=keys).order_by("node_code"):
        grouped[n.facility_id].append(_node(n))
    return [grouped[k] for k in keys]


def _latest_per_group(qs, group_field, order_field, limit):
    """Top-N per group in ONE query using a window function."""
    return (qs.annotate(_rn=Window(RowNumber(), partition_by=F(group_field), order_by=F(order_field).desc()))
              .filter(_rn__lte=limit))


async def _load_anomalies(keys):
    grouped = defaultdict(list)
    qs = _latest_per_group(AnomalyEvent.objects.filter(node_id__in=keys), "node_id", "occurred_at", 10)
    async for a in qs.order_by("node_id", "-occurred_at"):
        grouped[a.node_id].append(_anomaly(a))
    return [grouped[k] for k in keys]


async def _load_executions(keys):
    grouped = defaultdict(list)
    qs = _latest_per_group(AgentLoopExecution.objects.filter(node_id__in=keys), "node_id", "created_at", 5)
    async for e in qs.order_by("node_id", "-created_at"):
        grouped[e.node_id].append(_execution(e))
    return [grouped[k] for k in keys]


async def _load_receipts(keys):
    found = {r.agent_execution_id: _receipt(r) async for r in OnChainZKReceipt.objects.filter(agent_execution_id__in=keys)}
    return [found.get(k) for k in keys]


async def _load_custody(keys):
    grouped = defaultdict(list)
    qs = _latest_per_group(BatchCustodyEvent.objects.filter(batch_id__in=keys), "batch_id", "scanned_at", 20)
    async for c in qs.select_related("to_node", "from_node").order_by("batch_id", "-scanned_at"):
        grouped[c.batch_id].append(CustodyEventType(
            scan_governorate=c.scan_governorate, scanned_at=c.scanned_at,
            is_within_assigned_zone=c.is_within_assigned_zone, to_node_code=c.to_node.node_code,
            from_node_code=c.from_node.node_code if c.from_node else None))
    return [grouped[k] for k in keys]


class Loaders:
    def __init__(self):
        self.nodes_by_facility = DataLoader(load_fn=_load_nodes)
        self.anomalies_by_node = DataLoader(load_fn=_load_anomalies)
        self.executions_by_node = DataLoader(load_fn=_load_executions)
        self.receipt_by_execution = DataLoader(load_fn=_load_receipts)
        self.custody_by_batch = DataLoader(load_fn=_load_custody)


# ------------------------------------------------------------------ Query
@strawberry.type
class Query:
    @strawberry.field(permission_classes=[IsAuthenticated])
    async def facilities(self, info: strawberry.Info, governorate: Optional[str] = None) -> List[FacilityType]:
        qs = scope_queryset(HealthFacility.objects.all(), info.context["user"], "governorate")
        if governorate:
            qs = qs.filter(governorate=governorate)
        return [_facility(f) async for f in qs.order_by("name")]

    @strawberry.field(permission_classes=[IsAuthenticated])
    async def batches(self, info: strawberry.Info, governorate: Optional[str] = None, status: Optional[str] = None) -> List[BatchType]:
        qs = scope_queryset(MedicineBatch.objects.all(), info.context["user"], "assigned_governorate")
        if governorate:
            qs = qs.filter(assigned_governorate=governorate)
        if status:
            qs = qs.filter(status=status)
        return [_batch(b) async for b in qs.order_by("expiry_date")]

    @strawberry.field(permission_classes=[IsAuthenticated])
    async def batch(self, info: strawberry.Info, gs1_gtin: str, lot_number: str) -> Optional[BatchType]:
        qs = scope_queryset(MedicineBatch.objects.all(), info.context["user"], "assigned_governorate")
        b = await qs.filter(gs1_gtin=gs1_gtin, lot_number=lot_number).afirst()
        return _batch(b) if b else None


schema = strawberry.Schema(query=Query)


class SovereignGraphQLView(AsyncGraphQLView):
    async def get_context(self, request, response):
        user = None
        try:
            result = await sync_to_async(JWTAuthentication().authenticate)(request)
            if result:
                user = result[0]
        except Exception:
            user = None
        return {"request": request, "response": response, "user": user, "loaders": Loaders()}
