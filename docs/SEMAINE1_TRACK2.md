# Semaine 1 - PharmaSovereign-TN (Track 2) : mode d'emploi

Toutes les commandes se tapent **dans le conteneur** : `docker compose exec app bash`

## 0. Une seule fois : dépendance PostgreSQL
```bash
pip install "psycopg[binary]>=3.2"
```
(`requirements.txt` est déjà mis à jour pour les prochains builds.)

## 1. Générer les stubs gRPC (le .proto a changé)
```bash
python -m grpc_tools.protoc -I./protos --python_out=./grpc_service --grpc_python_out=./grpc_service ./protos/tunisovereign.proto
```

## 2. Base de données + données de démo
```bash
python backend/manage.py migrate
python backend/manage.py seed_track2        # 5 utilisateurs (4 rôles), PCT, hôpitaux, noeuds, lots GS1
```
Comptes (mot de passe `ChangeMe123!`) : `admin_pct`, `auditor_sfax`, `pharma_tunis`, `pharma_sfax`, `agent_langgraph`.

## 3. Tests automatiques (21 tests)
```bash
python backend/manage.py test tunisovereign_core
```

## 4. API REST + GraphQL
```bash
python backend/manage.py runserver 0.0.0.0:8000
```
Depuis Windows (`cmd`, un 2e terminal) :
```bat
curl -X POST http://localhost:8000/api/auth/login/ -H "Content-Type: application/json" -d "{\"username\":\"pharma_tunis\",\"password\":\"ChangeMe123!\"}"
```
Puis `curl http://localhost:8000/api/v1/batches/ -H "Authorization: Bearer <access>"`.
GraphQL : http://localhost:8000/graphql/ (en-tête `Authorization: Bearer <access>`).

## 5. gRPC + simulateur
Terminal A (conteneur) : `python grpc_service/server.py`
Terminal B (autre `docker compose exec app bash`) : `python simulator/tunisian_simulator.py --mode grpc`

Résultat attendu : `accepted=724 rejected=0 anomaly_triggered=True`, puis dans `/api/v1/anomalies/`
(avec `admin_pct`) : une excursion thermique MEDIUM puis CRITICAL au CHU Charles Nicolle, et un scan hors zone CRITICAL à Sfax.

## Ce qui est fait / pas encore fait
| Fait (Semaine 1) | Plus tard |
|---|---|
| Modèles Track 2, JWT 4 rôles, RBAC + périmètre par gouvernorat | IsolationForest (Semaine 2) |
| REST DRF, GraphQL + DataLoader, gRPC + simulateur signé HMAC | MCP + 3 skills (Semaine 2) |
| Détection par règles (>8,5 °C pendant 30 min, scan hors zone) | Agent LangGraph, contrat Solidity (Semaine 3) |
| Diagrammes UML (`docs/UML_TRACK2.md`) | Dashboard, n8n (Semaine 4) |
