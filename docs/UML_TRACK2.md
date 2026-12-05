# UML - PharmaSovereign-TN (Track 2)

Colle chaque bloc dans https://mermaid.live (ou l'extension "Markdown Preview Mermaid Support" de VS Code),
puis exporte en PNG/SVG pour les slides.

## 1. Diagramme de classes (correspond exactement à `models.py`)

```mermaid
classDiagram
direction LR

class StakeholderUser {
  +Role role
  +Governorate governorate
  +str wallet_address
  +str preferred_dialect
}
class Role {
  <<enumeration>>
  PHARMACIST
  REGIONAL_AUDITOR
  NATIONAL_ADMIN
  AGENT_SERVICE
}
class HealthFacility {
  +UUID id
  +str name
  +FacilityType facility_type
  +Governorate governorate
  +int authorized_stock_limit
  +str contract_address
}
class ColdChainNode {
  +str node_code
  +NodeType node_type
  +float min_temp_c
  +float max_temp_c
  +bool is_active
}
class MedicineBatch {
  +UUID id
  +str gs1_gtin
  +str lot_number
  +str medicine_name
  +date expiry_date
  +int quantity
  +Governorate assigned_governorate
  +Status status
}
class BatchCustodyEvent {
  +Governorate scan_governorate
  +datetime scanned_at
  +bool is_within_assigned_zone
}
class ColdChainReading {
  +datetime timestamp
  +MetricType metric_type
  +float value
  +Protocol ingestion_protocol
}
class AnomalyEvent {
  +AnomalyType anomaly_type
  +Severity severity
  +Method detection_method
  +float isolation_forest_score
  +datetime occurred_at
}
class AgentLoopExecution {
  +str thread_id
  +str trigger_source
  +str darja_transcript
  +json parsed_intent_json
  +json mcp_tools_invoked
  +json skills_executed
  +float confidence_score
}
class OnChainZKReceipt {
  +str zk_commitment_hash
  +str tx_hash
  +int block_number
  +str network_name
  +bool is_verified_on_chain
}

StakeholderUser --> Role
StakeholderUser "1" --> "*" ColdChainNode : owns
HealthFacility "1" *-- "*" ColdChainNode : hosts
ColdChainNode "1" o-- "*" MedicineBatch : current_node
ColdChainNode "1" --> "*" ColdChainReading : emits
MedicineBatch "0..1" <-- "*" ColdChainReading : concerns
MedicineBatch "1" *-- "*" BatchCustodyEvent : lineage
ColdChainNode "1" <-- "*" BatchCustodyEvent : to_node
StakeholderUser "0..1" --> "*" BatchCustodyEvent : scanned_by
ColdChainNode "1" *-- "*" AnomalyEvent : raises
MedicineBatch "0..1" <-- "*" AnomalyEvent : concerns
ColdChainNode "0..1" --> "*" AgentLoopExecution : triggers
AgentLoopExecution "1" -- "0..1" OnChainZKReceipt : anchored by
```

## 2. Diagramme de séquence - ingestion gRPC, détection, agent, ancrage on-chain

```mermaid
sequenceDiagram
autonumber
participant SIM as Simulator
participant GRPC as gRPC Server
participant DJ as Django ORM and Rules
participant ML as IsolationForest (week 2)
participant AG as LangGraph Agent (week 3)
participant MCP as FastMCP PCTInventoryMCP (week 2)
participant CH as Anvil Smart Contract (week 3)
participant N8N as n8n (week 4)

SIM->>GRPC: StreamTelemetry(TelemetryPacket stream, HMAC signed)
GRPC->>GRPC: verify HMAC-SHA256 signature
alt invalid signature or unknown node
  GRPC-->>SIM: counted in rejected_count
else valid packet
  GRPC->>DJ: save ColdChainReading
  DJ->>DJ: temp above 8.5 C for 30 min? or scan outside assigned governorate?
  DJ-->>GRPC: AnomalyEvent (CRITICAL) + thread_id
end
GRPC-->>SIM: IngestAck(accepted, rejected, anomaly_triggered, thread_id)
GRPC->>ML: score reading window (week 2)
GRPC->>AG: start loop with thread_id (week 3)
AG->>MCP: read pct://medicines/critical-shortages
MCP-->>AG: national stock and rebalancing options
AG->>AG: policy gate and ZK batch-authenticity commitment
AG->>CH: anchor commitment via Web3.py
CH-->>AG: tx_hash and block_number
AG->>DJ: save AgentLoopExecution and OnChainZKReceipt
DJ->>N8N: outbound webhook (alert pharmacist and auditor) (week 4)
```

## 3. Diagramme de séquence - authentification JWT et scan de custody (REST)

```mermaid
sequenceDiagram
autonumber
actor PH as Pharmacist
participant API as DRF REST API
participant DB as PostgreSQL
actor AU as Regional Auditor

PH->>API: POST /api/auth/login/ (username, password)
API->>DB: check credentials
API-->>PH: access JWT (claims role, governorate, wallet_address) + refresh JWT
PH->>API: POST /api/v1/custody-events/ (batch, to_node) with Bearer JWT
API->>API: check role and governorate scope of to_node
API->>DB: save BatchCustodyEvent
alt batch scanned outside assigned governorate
  API->>DB: create AnomalyEvent OUT_OF_ZONE_SCAN CRITICAL
  API-->>PH: 201 with is_within_assigned_zone false
else in zone
  API->>DB: move batch to to_node
  API-->>PH: 201 with is_within_assigned_zone true
end
AU->>API: GET /api/v1/anomalies/ with Bearer JWT
API-->>AU: anomalies of the auditor governorate only
PH->>API: GET /api/v1/anomalies/
API-->>PH: 403 Forbidden
```

## 4. Semaine 3 - Graphe d'états de l'agent LangGraph (`agent/langgraph_agent.py`)

```mermaid
flowchart TD
    S([START]) --> intake["intake<br/>GS1BarcodeAndLotVerifierSkill (Darja + GS1)"]
    intake --> ctx["mcp_context<br/>FastMCP resource pct://governorate/{gov}/cold-chain-policy"]
    ctx --> ml["ml_verification<br/>ColdChainThermalDriftSkill (MKT, Z-score)"]
    ml --> plan["planner<br/>Plan-and-Solve (Groq / Ollama / déterministe)"]
    plan --> tool["mcp_tool<br/>ReAct Action: rebalancing ou quota allocation"]
    tool --> gate{"policy_gate<br/>(Python déterministe)"}
    gate -- "OVER_QUOTA et essais restants" --> replan["replan<br/>plafonne la demande au quota"]
    replan --> tool
    gate -- "REJECT (GTIN contrefait, 0 unité) ou essais épuisés" --> fin
    gate -- COMPLIANT --> appr{"approval<br/>CRITICAL et >= HUMAN_GATE_UNITS ?"}
    appr -- "interrupt() : attente auditeur régional" --> appr
    appr -- refusé --> fin
    appr -- approuvé / non requis --> zk["zk_prover<br/>ZKBatchCustodyProverSkill (sel aléatoire)"]
    zk --> sc["smart_contract<br/>Web3.py -> anchorZKSettlement()"]
    sc --> fin["finalize<br/>explication + statut"]
    fin --> E([END])
```

Un checkpoint est écrit dans PostgreSQL après chaque nœud (`PostgresSaver`) : la reprise après `interrupt()` (ou après un crash) relit l'état par `thread_id`.

## 5. Semaine 3 - Séquence : anomalie gRPC -> agent -> ancrage on-chain -> approbation humaine

```mermaid
sequenceDiagram
    autonumber
    participant SIM as Simulateur
    participant GRPC as gRPC server
    participant DJ as Django (ORM)
    participant AG as LangGraph agent
    participant MCP as FastMCP (fonctions)
    participant LLM as Groq / Ollama
    participant PG as PostgreSQL (checkpoints)
    participant EVM as Anvil + TuniSovereignLedger
    participant AUD as Auditeur régional (REST)

    SIM->>GRPC: StreamTelemetry (paquets signés HMAC)
    GRPC->>DJ: ingest_packet -> AnomalyEvent CRITICAL
    GRPC-)AG: thread pool : run_execution(thread_id)
    AG->>MCP: resource cold-chain-policy
    AG->>LLM: plan JSON (validé Pydantic, repli déterministe)
    AG->>MCP: tool calculate_emergency_rebalancing_plan
    AG->>AG: policy_gate (quota) / replan si dépassement
    AG->>PG: checkpoint après chaque nœud
    alt CRITICAL et >= 1000 unités
        AG-->>DJ: status = AWAITING_APPROVAL (interrupt)
        AUD->>DJ: POST /api/v1/agent-executions/{id}/approve/
        DJ->>AG: resume (Command) depuis le checkpoint
    end
    AG->>AG: engagement C = SHA256(witness || sel aléatoire)
    AG->>EVM: anchorZKSettlement(C, gouvernorat, thread, unités, quota)
    EVM-->>AG: tx_hash, block, event SettlementAnchored
    AG->>EVM: settlements(C) (relecture / vérification)
    AG->>DJ: OnChainZKReceipt + ZKOpeningSecret (hors-chaîne)
```
