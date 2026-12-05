# PharmaSovereign-TN

**Cold-chain monitoring and drug-batch traceability for Tunisian pharmacies: a multi-protocol Django API, ML anomaly detection, an autonomous agent with human approval, and on-chain proof anchoring.**

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-6-092E20?logo=django&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green)

> University project (ISG Tunis, Service-Oriented Architecture / AI Engineering, 2026). Built by a team of four. **All data is simulated.** See [Honest limits](#honest-limits).

## The problem

Vaccines and insulin must stay between 2 °C and 8 °C. A fridge that drifts above 8.5 °C for 30 minutes can ruin a batch, and counterfeit or diverted batches are hard to detect. This system ingests sensor readings, flags anomalies, and, when a large batch is at stake, makes an AI agent **stop and ask a human** before anchoring a proof on a blockchain.

## What it does

| Capability | Implementation |
|---|---|
| Ingestion | gRPC (HMAC-signed) from sensors; REST and GraphQL for apps |
| Access control | JWT (SimpleJWT) with 4 roles and filtering by governorate |
| Anomaly detection | IsolationForest + rolling Z-score + business rules (8.5 °C, GS1 check digit); **F1 = 0.958** on 600 synthetic samples |
| Agent | LangGraph state machine (11 nodes), up to 2 re-plans, human approval for CRITICAL batches of 1000 units or more |
| Tooling for the agent | FastMCP server (resources, prompts, tools) and 3 skills (GS1 verification, thermal drift, batch custody proof) |
| Proof | Solidity contract on Anvil, Web3.py, salted SHA-256 commitment |
| Real time | Server-Sent Events stream |
| Dashboard | Streamlit + Plotly: governorate map, live temperature, agent console, on-chain verifier |
| Alerts | n8n workflow triggered by Django webhooks (best effort, privacy-minimal payload) |

## Architecture

```mermaid
flowchart LR
  S[Sensors / simulator] -- gRPC --> D[Django API<br/>REST + GraphQL + SSE]
  D --> DB[(PostgreSQL)]
  D --> ML[ML engine<br/>IsolationForest + Z-score]
  D --> AG[LangGraph agent]
  AG -- MCP --> M[FastMCP server<br/>quotas and skills]
  AG -- human approval --> H[Auditor]
  AG --> C[Solidity contract<br/>Anvil]
  D -- webhook --> N[n8n alerts]
  UI[Streamlit dashboard] -- JWT --> D
```

Design rule: the dashboard never touches the database; everything goes through the API, so roles and governorate filtering always apply.

## Screenshots

| Governorate map | Live telemetry |
|---|---|
| ![Map](docs/captures/week4_01_carte.png) | ![Telemetry](docs/captures/week4_02_telemetrie.png) |

| Agent paused for approval | On-chain verification |
|---|---|
| ![Agent](docs/captures/week4_03a_agent_pause.png) | ![Blockchain](docs/captures/week4_04_blockchain.png) |

## Quick start (Windows, Docker)

```bat
copy .env.example .env
docker compose up --build
```

- Dashboard: http://localhost:8501 (demo account `admin_pct`, password in `docs/`, **demo only**)
- API: http://localhost:8000/api/v1/
- n8n: http://localhost:5678, import `workflows/tunisovereign_n8n_boundary_workflow.json` and activate it

Send simulated readings:

```bat
docker compose exec app python simulator/tunisian_simulator.py --mode grpc --target localhost:50051
```

The LLM key (Groq) is optional: without it the agent uses a deterministic offline planner.

## Tests

```bat
docker compose exec app python tests_week4_dashboard.py
docker compose exec app python backend/manage.py test tunisovereign_core
```

Last run in a development environment (SQLite, embedded EVM): 70 Django tests and 16 dashboard tests passed. The full Docker stack (PostgreSQL, Anvil, n8n) was verified manually end to end: CRITICAL pause, human approval, settlement, on-chain read, n8n execution.

## Repository layout

```
backend/     Django project: models, REST, GraphQL, SSE, alerts, ML, tests
agent/       LangGraph agent, LLM adapter, skills
mcp_server/  FastMCP server
grpc_service/, protos/   sensor ingestion
contracts/   Solidity ledger and Web3 client
dashboard/   Streamlit command center
workflows/   n8n workflow
simulator/   Tunisian sensor simulator
docs/        UML, weekly notes, screenshots
```

## Honest limits

- The "zero-knowledge" layer is a **salted SHA-256 commitment checked by the contract, not a zk-SNARK**.
- Sensor data is synthetic; the F1 score measures detection on synthetic anomalies, not real fridges.
- The local Anvil chain resets on restart, so old receipts become unreadable.
- SSE polls the database every second; at scale this should move to Redis pub/sub.
- Map coordinates are approximate city centers.

## What I would do next

A real zk-SNARK circuit, a public testnet deployment, Redis pub/sub for streaming, and real IoT sensors.

## Team

Zakaria ben Mohamed, Feryel Ben Yahia, Aziz Sdiri, Koussay Moujahed. Supervised by Chaouki Bayoudhi (ISG Tunis).

## License

MIT
