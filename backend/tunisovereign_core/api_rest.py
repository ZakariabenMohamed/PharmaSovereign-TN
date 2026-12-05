"""
Django 6 REST API (DRF + SimpleJWT) - Track 2: PharmaSovereign-TN

  POST /api/auth/register/ | /api/auth/login/ | /api/auth/refresh/
  /api/v1/facilities/ nodes/ batches/ custody-events/ telemetry/ anomalies/ zk-receipts/ agent-executions/
  POST /api/v1/darja-intent/
"""
import uuid

from django.utils import timezone
from django.contrib.auth.password_validation import validate_password
from rest_framework import mixins, permissions, serializers, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.generics import CreateAPIView
from rest_framework.response import Response
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from . import agent_service, rules
from .models import (
    AgentLoopExecution, AnomalyEvent, BatchCustodyEvent, ColdChainNode, ColdChainReading,
    HealthFacility, MedicineBatch, OnChainZKReceipt, StakeholderUser,
)
from .permissions import (
    IsAgentOrAdmin, IsHumanAuditor, IsNationalAdmin, IsPharmacist, IsRegionalAuditor, is_in_scope,
    scope_queryset,
)


# ---------------------------------------------------------------- 1. Auth / JWT
class SovereignTokenObtainPairSerializer(TokenObtainPairSerializer):
    """JWT embeds role, governorate and wallet_address as custom claims."""
    @classmethod
    def get_token(cls, user: StakeholderUser):
        token = super().get_token(user)
        token["role"] = user.role
        token["governorate"] = user.governorate
        token["wallet_address"] = user.wallet_address or ""
        token["preferred_dialect"] = user.preferred_dialect
        return token


class SovereignTokenObtainPairView(TokenObtainPairView):
    serializer_class = SovereignTokenObtainPairSerializer


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8, style={"input_type": "password"})

    class Meta:
        model = StakeholderUser
        fields = ("id", "username", "email", "password", "governorate", "wallet_address", "preferred_dialect")
        read_only_fields = ("id",)

    def validate_password(self, value):
        validate_password(value)
        return value

    def create(self, validated_data):
        # Security: self-registration ALWAYS yields the lowest role. Higher roles are granted by an admin.
        return StakeholderUser.objects.create_user(role=StakeholderUser.Role.PHARMACIST, **validated_data)


class RegisterView(CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]
    authentication_classes = []


# ---------------------------------------------------------------- 2. Serializers
class HealthFacilitySerializer(serializers.ModelSerializer):
    class Meta:
        model = HealthFacility
        fields = "__all__"


class ColdChainNodeSerializer(serializers.ModelSerializer):
    class Meta:
        model = ColdChainNode
        fields = "__all__"

    def validate(self, attrs):
        lo = attrs.get("min_temp_c", getattr(self.instance, "min_temp_c", 2.0))
        hi = attrs.get("max_temp_c", getattr(self.instance, "max_temp_c", 8.0))
        if lo >= hi:
            raise serializers.ValidationError("min_temp_c must be lower than max_temp_c.")
        return attrs


class MedicineBatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = MedicineBatch
        fields = "__all__"

    def validate_gs1_gtin(self, value):
        if not rules.is_valid_gtin(value):
            raise serializers.ValidationError("Invalid GS1 GTIN (length or check digit).")
        return value


class ColdChainReadingSerializer(serializers.ModelSerializer):
    class Meta:
        model = ColdChainReading
        fields = "__all__"
        read_only_fields = ("ingestion_protocol",)

    def validate_node(self, node):
        user = self.context["request"].user
        if not is_in_scope(user, node.facility.governorate):
            raise serializers.ValidationError("This node belongs to another governorate.")
        return node

    def validate(self, attrs):
        if attrs["metric_type"] == ColdChainReading.MetricType.TEMPERATURE and not -80 <= attrs["value"] <= 60:
            raise serializers.ValidationError({"value": "Implausible temperature (expected -80..60 C)."})
        return attrs


class BatchCustodyEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = BatchCustodyEvent
        fields = "__all__"
        read_only_fields = ("from_node", "scanned_by", "scan_governorate", "scanned_at", "is_within_assigned_zone")

    def validate_to_node(self, node):
        user = self.context["request"].user
        if not is_in_scope(user, node.facility.governorate):
            raise serializers.ValidationError("You can only scan batches into nodes of your own governorate.")
        return node


class AnomalyEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnomalyEvent
        fields = "__all__"


class OnChainZKReceiptSerializer(serializers.ModelSerializer):
    class Meta:
        model = OnChainZKReceipt
        fields = "__all__"


class AgentLoopExecutionSerializer(serializers.ModelSerializer):
    zk_receipt = OnChainZKReceiptSerializer(read_only=True)

    class Meta:
        model = AgentLoopExecution
        fields = "__all__"


# ---------------------------------------------------------------- 3. ViewSets
class ScopedViewSetMixin:
    """Per-action role permissions + governorate scoping + simple query-param filters."""
    read_permission = IsPharmacist
    write_permission = IsPharmacist
    scope_field = None          # ORM lookup path to a governorate
    filter_map: dict = {}       # ?query_param=value -> ORM lookup

    def get_permissions(self):
        cls = self.read_permission if self.action in ("list", "retrieve") else self.write_permission
        return [cls()]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.scope_field:
            qs = scope_queryset(qs, self.request.user, self.scope_field)
        for param, lookup in self.filter_map.items():
            value = self.request.query_params.get(param)
            if value:
                qs = qs.filter(**{lookup: value})
        return qs


class HealthFacilityViewSet(ScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = HealthFacility.objects.all()
    serializer_class = HealthFacilitySerializer
    write_permission = IsNationalAdmin
    scope_field = "governorate"
    filter_map = {"governorate": "governorate", "facility_type": "facility_type"}
    search_fields = ["name"]
    ordering_fields = ["name", "created_at"]


class ColdChainNodeViewSet(ScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = ColdChainNode.objects.select_related("facility")
    serializer_class = ColdChainNodeSerializer
    write_permission = IsNationalAdmin
    scope_field = "facility__governorate"
    filter_map = {"facility": "facility_id", "node_type": "node_type", "is_active": "is_active"}
    search_fields = ["node_code"]


class MedicineBatchViewSet(ScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = MedicineBatch.objects.select_related("current_node")
    serializer_class = MedicineBatchSerializer
    write_permission = IsRegionalAuditor
    scope_field = "assigned_governorate"
    filter_map = {"status": "status", "gtin": "gs1_gtin", "lot_number": "lot_number",
                  "governorate": "assigned_governorate"}
    search_fields = ["medicine_name", "lot_number", "gs1_gtin"]
    ordering_fields = ["expiry_date", "created_at", "quantity"]


class BatchCustodyEventViewSet(ScopedViewSetMixin, mixins.CreateModelMixin, mixins.ListModelMixin,
                               mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Append-only custody trail (no update/delete) = audit-friendly lineage."""
    queryset = BatchCustodyEvent.objects.select_related("batch", "to_node", "from_node")
    serializer_class = BatchCustodyEventSerializer
    scope_field = "scan_governorate"
    filter_map = {"batch": "batch_id", "within_zone": "is_within_assigned_zone"}

    def perform_create(self, serializer):
        batch = serializer.validated_data["batch"]
        to_node = serializer.validated_data["to_node"]
        scan_gov = to_node.facility.governorate
        in_zone = scan_gov == batch.assigned_governorate
        event = serializer.save(
            scanned_by=self.request.user, from_node=batch.current_node,
            scan_governorate=scan_gov, scanned_at=timezone.now(), is_within_assigned_zone=in_zone,
        )
        if in_zone:
            batch.current_node = to_node
            batch.save(update_fields=["current_node"])
        else:  # diversion signal: batch scanned outside its assigned governorate
            AnomalyEvent.objects.create(
                node=to_node, batch=batch, occurred_at=event.scanned_at,
                anomaly_type=AnomalyEvent.AnomalyType.OUT_OF_ZONE_SCAN,
                severity=AnomalyEvent.Severity.CRITICAL,
            )


class ColdChainReadingViewSet(ScopedViewSetMixin, mixins.CreateModelMixin, mixins.ListModelMixin,
                              mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    queryset = ColdChainReading.objects.select_related("node")
    serializer_class = ColdChainReadingSerializer
    scope_field = "node__facility__governorate"
    filter_map = {"node": "node__node_code", "metric_type": "metric_type",
                  "since": "timestamp__gte", "until": "timestamp__lte"}
    ordering = ["-timestamp"]
    ordering_fields = ["timestamp", "value"]

    def perform_create(self, serializer):
        serializer.save(ingestion_protocol=ColdChainReading.Protocol.REST)


class AnomalyEventViewSet(ScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = AnomalyEvent.objects.select_related("node", "batch")
    serializer_class = AnomalyEventSerializer
    read_permission = IsRegionalAuditor
    write_permission = IsAgentOrAdmin
    scope_field = "node__facility__governorate"
    filter_map = {"severity": "severity", "anomaly_type": "anomaly_type", "node": "node__node_code"}
    ordering = ["-occurred_at"]


class OpeningSerializer(serializers.Serializer):
    witness = serializers.CharField(required=False, allow_blank=False)
    salt = serializers.CharField(required=False, allow_blank=False, max_length=64)

    def validate(self, attrs):
        if bool(attrs.get("witness")) != bool(attrs.get("salt")):
            raise serializers.ValidationError("Send witness and salt together, or neither (stored opening).")
        return attrs


class OnChainZKReceiptViewSet(ScopedViewSetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = OnChainZKReceipt.objects.select_related("agent_execution")
    serializer_class = OnChainZKReceiptSerializer
    scope_field = "agent_execution__node__facility__governorate"
    ordering = ["-block_number"]

    def get_permissions(self):
        # reads and the on-chain `verify` are open to every stakeholder; the audit opening is for human auditors only
        if self.action == "audit_open":
            return [IsHumanAuditor()]
        return [IsPharmacist()]

    @action(detail=True, methods=["get"], url_path="verify")
    def verify(self, request, pk=None):
        """
        Week 4 (dashboard ZK verifier): read the settlement back FROM THE CHAIN and compare it with what Django
        stored. Only public data is returned; the private witness and salt are never exposed here.
        """
        from contracts.web3_zk_client import ChainUnavailable, get_ledger_client
        receipt = self.get_object()
        try:
            on_chain = get_ledger_client().verify(receipt.zk_commitment_hash)  # same client as the agent
        except ChainUnavailable as exc:
            return Response({"detail": f"Blockchain node unavailable: {exc}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        public = receipt.public_inputs_json or {}
        matches_db = bool(on_chain.get("anchored")
                          and on_chain.get("allocated_units") == public.get("approved_units")
                          and on_chain.get("max_quota_units") == public.get("max_quota"))
        return Response({"receipt_id": receipt.id, "commitment": receipt.zk_commitment_hash,
                         "tx_hash": receipt.tx_hash, "on_chain": on_chain, "matches_django_record": matches_db})

    @action(detail=True, methods=["post"], url_path="audit-open")
    def audit_open(self, request, pk=None):
        """
        Audit procedure: does (witness, salt) open the on-chain commitment? With an empty body the server uses the
        opening it keeps off-chain. The answer is only true/false: the witness and salt are never returned.
        """
        from contracts.web3_zk_client import verify_opening
        receipt = self.get_object()
        ser = OpeningSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        witness, salt = ser.validated_data.get("witness"), ser.validated_data.get("salt")
        source = "supplied"
        if not witness:
            secret = getattr(receipt, "opening_secret", None)
            if secret is None:
                return Response({"detail": "No private opening is stored for this receipt."},
                                status=status.HTTP_404_NOT_FOUND)
            witness, salt, source = secret.witness, secret.salt_hex, "stored"
        return Response({"receipt_id": receipt.id, "commitment": receipt.zk_commitment_hash, "opening_source": source,
                         "opens_commitment": verify_opening(receipt.zk_commitment_hash, witness, salt)})


class ApprovalSerializer(serializers.Serializer):
    approved = serializers.BooleanField()
    comment = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class AgentLoopExecutionViewSet(ScopedViewSetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = AgentLoopExecution.objects.select_related("zk_receipt")
    serializer_class = AgentLoopExecutionSerializer
    read_permission = IsRegionalAuditor
    write_permission = IsHumanAuditor      # only the approve action is a write here
    scope_field = "node__facility__governorate"
    filter_map = {"status": "status", "thread_id": "thread_id"}
    ordering = ["-created_at"]

    @action(detail=True, methods=["post"], url_path="approve")
    def approve(self, request, pk=None):
        """
        Human gate of the LangGraph loop: a REGIONAL_AUDITOR (own governorate) or NATIONAL_ADMIN approves or
        rejects a CRITICAL settlement. The paused run resumes from its PostgreSQL checkpoint.
        """
        execution = self.get_object()
        if execution.status != AgentLoopExecution.Status.AWAITING_APPROVAL:
            return Response({"detail": f"Execution is {execution.status}, not awaiting approval."},
                            status=status.HTTP_409_CONFLICT)
        ser = ApprovalSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        execution = agent_service.resume_execution(execution, ser.validated_data["approved"],
                                                   reviewer=request.user.username,
                                                   comment=ser.validated_data["comment"])
        return Response(AgentLoopExecutionSerializer(execution).data)


router = DefaultRouter()
router.register("facilities", HealthFacilityViewSet, basename="facility")
router.register("nodes", ColdChainNodeViewSet, basename="node")
router.register("batches", MedicineBatchViewSet, basename="batch")
router.register("custody-events", BatchCustodyEventViewSet, basename="custody-event")
router.register("telemetry", ColdChainReadingViewSet, basename="telemetry")
router.register("anomalies", AnomalyEventViewSet, basename="anomaly")
router.register("zk-receipts", OnChainZKReceiptViewSet, basename="zk-receipt")
router.register("agent-executions", AgentLoopExecutionViewSet, basename="agent-execution")


# ---------------------------------------------------------------- 4. Darja intent webhook
class DarjaIntentSerializer(serializers.Serializer):
    darja_input = serializers.CharField(max_length=2000)
    node_code = serializers.CharField(max_length=32, required=False, allow_blank=True)
    thread_id = serializers.CharField(max_length=64, required=False)
    requested_units = serializers.IntegerField(min_value=1, max_value=1_000_000, required=False)
    gtin = serializers.RegexField(r"^\d{8,14}$", required=False)
    lot_number = serializers.CharField(max_length=20, required=False)


@api_view(["POST"])
@permission_classes([IsPharmacist])
def darja_intent_webhook(request):
    """
    POST /api/v1/darja-intent/  (called by the pharmacist app or by n8n with an AGENT_SERVICE JWT)
    Week 3: validates + persists the request, runs the LangGraph loop (Darja -> MCP -> ML -> policy gate ->
    ZK proof -> Web3.py settlement) and returns the execution with its on-chain receipt.
      201 SETTLED | 202 AWAITING_APPROVAL (human gate) | 200 REJECTED/CONTRACT_REJECTED/CHAIN_UNAVAILABLE | 502 FAILED
    """
    ser = DarjaIntentSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    data = ser.validated_data

    node = None
    if data.get("node_code"):
        node = scope_queryset(ColdChainNode.objects.select_related("facility"), request.user,
                              "facility__governorate").filter(node_code=data["node_code"]).first()
        if node is None:
            return Response({"node_code": "Unknown node or outside your governorate."},
                            status=status.HTTP_404_NOT_FOUND)

    execution = AgentLoopExecution.objects.create(
        node=node,
        thread_id=data.get("thread_id") or f"darja-{uuid.uuid4().hex[:12]}",
        trigger_source="Darja_Voice",
        darja_transcript=data["darja_input"],
        parsed_intent_json={"status": "QUEUED"},
    )
    execution = agent_service.run_execution(execution, requested_units=data.get("requested_units"),
                                            gtin=data.get("gtin", ""), lot=data.get("lot_number", ""))
    S = AgentLoopExecution.Status
    code = {S.SETTLED: 201, S.AWAITING_APPROVAL: 202, S.FAILED: 502}.get(execution.status, 200)
    body = AgentLoopExecutionSerializer(execution).data
    return Response({"thread_id": execution.thread_id, "execution_id": execution.id, "status": execution.status,
                     "execution": body}, status=code)
