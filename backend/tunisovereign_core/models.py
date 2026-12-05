"""
Django 6 domain models - Track 2: PharmaSovereign-TN
(Autonomous ZK Drug Authenticity, PCT Cold-Chain & Anti-Leakage Protocol)
"""
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class Governorate(models.TextChoices):
    TUNIS = "Tunis", "Tunis"
    ARIANA = "Ariana", "Ariana"
    BEN_AROUS = "Ben_Arous", "Ben Arous"
    MANOUBA = "Manouba", "Manouba"
    NABEUL = "Nabeul", "Nabeul"
    ZAGHOUAN = "Zaghouan", "Zaghouan"
    BIZERTE = "Bizerte", "Bizerte"
    BEJA = "Beja", "Beja"
    JENDOUBA = "Jendouba", "Jendouba"
    KEF = "Kef", "Le Kef"
    SILIANA = "Siliana", "Siliana"
    SOUSSE = "Sousse", "Sousse"
    MONASTIR = "Monastir", "Monastir"
    MAHDIA = "Mahdia", "Mahdia"
    SFAX = "Sfax", "Sfax"
    KAIROUAN = "Kairouan", "Kairouan"
    KASSERINE = "Kasserine", "Kasserine"
    SIDI_BOUZID = "Sidi_Bouzid", "Sidi Bouzid"
    GABES = "Gabes", "Gabes"
    MEDENINE = "Medenine", "Medenine"
    TATAOUINE = "Tataouine", "Tataouine"
    GAFSA = "Gafsa", "Gafsa"
    TOZEUR = "Tozeur", "Tozeur"
    KEBILI = "Kebili", "Kebili"


wallet_validator = RegexValidator(r"^0x[a-fA-F0-9]{40}$", "Must be a valid 0x EVM address (42 chars).")


class StakeholderUser(AbstractUser):
    class Role(models.TextChoices):
        PHARMACIST = "PHARMACIST", "Hospital / PCT Pharmacist"
        REGIONAL_AUDITOR = "REGIONAL_AUDITOR", "Regional PCT / Hospital Auditor"
        NATIONAL_ADMIN = "NATIONAL_ADMIN", "National Ministry / PCT Admin"
        AGENT_SERVICE = "AGENT_SERVICE", "Autonomous AI Agent & MCP Service Account"

    role = models.CharField(max_length=24, choices=Role.choices, default=Role.PHARMACIST, db_index=True)
    governorate = models.CharField(max_length=32, choices=Governorate.choices,
                                   default=Governorate.TUNIS, db_index=True)
    wallet_address = models.CharField(max_length=42, blank=True, default="", validators=[wallet_validator])
    preferred_dialect = models.CharField(max_length=16, default="ar-TN")

    def __str__(self):
        return f"{self.username} ({self.role}, {self.governorate})"


class HealthFacility(models.Model):
    """A PCT depot or a hospital pharmacy that holds subsidized medicines."""
    class FacilityType(models.TextChoices):
        PCT_DEPOT = "PCT_DEPOT", "PCT Central Depot"
        HOSPITAL_PHARMACY = "HOSPITAL_PHARMACY", "Hospital Pharmacy"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120, unique=True)
    facility_type = models.CharField(max_length=24, choices=FacilityType.choices)
    governorate = models.CharField(max_length=32, choices=Governorate.choices, db_index=True)
    authorized_stock_limit = models.PositiveIntegerField(help_text="Max authorized stock units (quota enforced on-chain)")
    contract_address = models.CharField(max_length=42, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "health facilities"

    def __str__(self):
        return self.name


class ColdChainNode(models.Model):
    """A monitored storage unit (fridge, cold room, reefer truck) with a temperature probe."""
    class NodeType(models.TextChoices):
        FRIDGE = "FRIDGE", "Pharmacy Fridge"
        COLD_ROOM = "COLD_ROOM", "Cold Room"
        REEFER_TRUCK = "REEFER_TRUCK", "Refrigerated Truck"

    facility = models.ForeignKey(HealthFacility, on_delete=models.CASCADE, related_name="nodes")
    owner = models.ForeignKey("StakeholderUser", on_delete=models.PROTECT, related_name="owned_nodes")
    node_code = models.CharField(max_length=32, unique=True)
    node_type = models.CharField(max_length=16, choices=NodeType.choices, default=NodeType.FRIDGE)
    min_temp_c = models.FloatField(default=2.0)
    max_temp_c = models.FloatField(default=8.0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["node_code"]
        constraints = [
            models.CheckConstraint(condition=Q(min_temp_c__lt=F("max_temp_c")), name="node_min_temp_lt_max_temp"),
        ]

    def __str__(self):
        return self.node_code


class MedicineBatch(models.Model):
    """A subsidized medicine lot identified by its GS1 GTIN + lot number."""
    class Status(models.TextChoices):
        IN_TRANSIT = "IN_TRANSIT", "In transit"
        IN_STORAGE = "IN_STORAGE", "In storage"
        DISPENSED = "DISPENSED", "Dispensed"
        QUARANTINED = "QUARANTINED", "Quarantined"
        EXPIRED = "EXPIRED", "Expired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    gs1_gtin = models.CharField(max_length=14)
    lot_number = models.CharField(max_length=20)
    medicine_name = models.CharField(max_length=120)
    expiry_date = models.DateField()
    quantity = models.PositiveIntegerField(default=0)
    is_subsidized = models.BooleanField(default=True)
    assigned_governorate = models.CharField(max_length=32, choices=Governorate.choices)
    current_node = models.ForeignKey(ColdChainNode, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="batches")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.IN_STORAGE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["expiry_date", "gs1_gtin", "lot_number"]
        constraints = [models.UniqueConstraint(fields=["gs1_gtin", "lot_number"], name="uniq_gtin_lot")]
        indexes = [models.Index(fields=["assigned_governorate", "status"])]

    def __str__(self):
        return f"{self.medicine_name} [{self.gs1_gtin}/{self.lot_number}]"


class BatchCustodyEvent(models.Model):
    """Immutable custody/scan trail of a batch (multi-hop lineage)."""
    batch = models.ForeignKey(MedicineBatch, on_delete=models.CASCADE, related_name="custody_events")
    from_node = models.ForeignKey(ColdChainNode, null=True, blank=True,
                                  on_delete=models.SET_NULL, related_name="outgoing_custody")
    to_node = models.ForeignKey(ColdChainNode, on_delete=models.CASCADE, related_name="incoming_custody")
    scanned_by = models.ForeignKey("StakeholderUser", null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="custody_scans")
    scan_governorate = models.CharField(max_length=32, choices=Governorate.choices)
    scanned_at = models.DateTimeField(default=timezone.now)
    is_within_assigned_zone = models.BooleanField(default=True)

    class Meta:
        ordering = ["-scanned_at"]
        indexes = [models.Index(fields=["batch", "-scanned_at"])]


class ColdChainReading(models.Model):
    class MetricType(models.TextChoices):
        TEMPERATURE = "TEMP", "Cold-chain temperature (C)"
        HUMIDITY = "HUMIDITY", "Relative humidity (%)"
        STOCK = "STOCK", "Inventory level (units)"
        SCAN = "SCAN", "GS1 barcode scan event"

    class Protocol(models.TextChoices):
        GRPC = "GRPC", "gRPC"
        REST = "REST", "REST"
        GRAPHQL = "GRAPHQL", "GraphQL"

    node = models.ForeignKey(ColdChainNode, on_delete=models.CASCADE, related_name="readings")
    batch = models.ForeignKey(MedicineBatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="readings")
    timestamp = models.DateTimeField(db_index=True)
    metric_type = models.CharField(max_length=16, choices=MetricType.choices)
    value = models.FloatField()
    ingestion_protocol = models.CharField(max_length=8, choices=Protocol.choices, default=Protocol.GRPC)

    class Meta:
        indexes = [models.Index(fields=["node", "metric_type", "-timestamp"])]


class AnomalyEvent(models.Model):
    class Severity(models.TextChoices):
        LOW = "LOW", "Low"
        MEDIUM = "MEDIUM", "Medium"
        CRITICAL = "CRITICAL", "Critical excursion / diversion"

    class AnomalyType(models.TextChoices):
        THERMAL_EXCURSION = "THERMAL_EXCURSION", "Cold-chain temperature excursion"
        OUT_OF_ZONE_SCAN = "OUT_OF_ZONE_SCAN", "Batch scanned outside assigned governorate"
        STOCKOUT_RISK = "STOCKOUT_RISK", "Regional stockout risk"
        MANUAL_AUDIT = "MANUAL_AUDIT", "Urgent audit requested"

    class Method(models.TextChoices):
        RULE = "RULE", "Deterministic rule"
        ISOLATION_FOREST = "ISOLATION_FOREST", "IsolationForest (ML)"
        ZSCORE = "ZSCORE", "Rolling z-score (ML)"

    node = models.ForeignKey(ColdChainNode, on_delete=models.CASCADE, related_name="anomalies")
    batch = models.ForeignKey(MedicineBatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="anomalies")
    occurred_at = models.DateTimeField(default=timezone.now)
    detected_at = models.DateTimeField(auto_now_add=True)
    anomaly_type = models.CharField(max_length=24, choices=AnomalyType.choices)
    severity = models.CharField(max_length=16, choices=Severity.choices)
    detection_method = models.CharField(max_length=20, choices=Method.choices, default=Method.RULE)
    isolation_forest_score = models.FloatField(default=0.0)
    forecasted_deficit_24h = models.FloatField(default=0.0)

    class Meta:
        indexes = [
            models.Index(fields=["node", "-occurred_at"]),
            models.Index(fields=["severity", "-occurred_at"]),
        ]


class AgentLoopExecution(models.Model):
    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        RUNNING = "RUNNING", "Running"
        AWAITING_APPROVAL = "AWAITING_APPROVAL", "Awaiting regional auditor approval"
        SETTLED = "SETTLED", "Settled on-chain"
        REJECTED = "REJECTED", "Rejected by policy gate / auditor"
        CONTRACT_REJECTED = "CONTRACT_REJECTED", "Reverted by the smart contract"
        CHAIN_UNAVAILABLE = "CHAIN_UNAVAILABLE", "Blockchain node unavailable"
        FAILED = "FAILED", "Agent error"

    node = models.ForeignKey(ColdChainNode, null=True, blank=True, on_delete=models.SET_NULL, related_name="agent_executions")
    batch = models.ForeignKey(MedicineBatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="agent_executions")
    thread_id = models.CharField(max_length=64, db_index=True)
    trigger_source = models.CharField(max_length=64)  # Darja_Voice, gRPC_Anomaly, Scheduled_Audit
    darja_transcript = models.TextField(blank=True)
    parsed_intent_json = models.JSONField(default=dict)
    mcp_tools_invoked = models.JSONField(default=list)
    skills_executed = models.JSONField(default=list)
    final_recommendation = models.TextField(blank=True, default="")
    confidence_score = models.FloatField(default=0.0)
    created_at = models.DateTimeField(auto_now_add=True)
    # Week 3 - LangGraph run bookkeeping
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.QUEUED, db_index=True)
    llm_provider = models.CharField(max_length=80, blank=True, default="")
    node_trace_json = models.JSONField(default=list, help_text="Ordered LangGraph node trace (Loop Trace Inspector)")
    approval_json = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class OnChainZKReceipt(models.Model):
    agent_execution = models.OneToOneField(AgentLoopExecution, on_delete=models.CASCADE, related_name="zk_receipt")
    zk_commitment_hash = models.CharField(max_length=66, unique=True)
    public_inputs_json = models.JSONField(default=dict)
    tx_hash = models.CharField(max_length=66, unique=True)
    block_number = models.PositiveIntegerField()
    network_name = models.CharField(max_length=32, default="Foundry-Anvil-Local")
    is_verified_on_chain = models.BooleanField(default=True)
    # Week 3 - real on-chain data
    contract_address = models.CharField(max_length=42, blank=True, default="")
    chain_id = models.PositiveBigIntegerField(null=True, blank=True)
    gas_used = models.PositiveIntegerField(null=True, blank=True)


class ZKOpeningSecret(models.Model):
    """
    OFF-chain private opening (witness + random salt) of a ZK commitment.  Deliberately NOT exposed by any
    REST/GraphQL serializer: only an audit procedure that knows it can prove what a commitment hides.
    """
    receipt = models.OneToOneField(OnChainZKReceipt, on_delete=models.CASCADE, related_name="opening_secret")
    witness = models.TextField()
    salt_hex = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
