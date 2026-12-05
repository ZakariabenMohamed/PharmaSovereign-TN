# 🇹🇳 Semaine 2 - PharmaSovereign-TN (Track 2) : Guide Technique & Livrables

> **Projet :** TuniSovereign-AI — Track 2 : PharmaSovereign-TN  
> **Cohorte :** 3-BI & 3-BIS — ISG Tunis (2026–2027)  
> **Période :** Semaine 2 (18 Novembre – 24 Novembre 2026)  
> **Composants réalisés :** Moteur ML d'anomalies & prévision, Serveur FastMCP Personnalisé, 3 Skills Modulaires & Suite de Tests Automatisés.

---

## 📌 Résumé des Réalisations de la Semaine 2

| Composant | Fichier(s) Source | Rôle & Fonctionnalités Clés |
|---|---|---|
| **1. Moteur ML d'Anomalie & Prévision** | `backend/tunisovereign_core/ml_anomaly.py` | - `PharmaColdChainAnomalyEngine` avec `IsolationForest` multi-features ($T$, $dT/dt$, humidité, écart scan, vitesse de stock).<br>- Z-Score glissant sur les séries temporelles de température.<br>- Prévision de déficit de stock à 24h & calcul de runway (jours avant rupture).<br>- Calcul de la température cinétique moyenne (MKT).<br>- **Harnais d'évaluation : Precision = 0.9583, Recall = 0.9583, F1-Score = 0.9583** (objectif $\ge 0.85$ dépassé). |
| **2. Intégration Django & Ingestion gRPC** | `backend/tunisovereign_core/ingestion.py` | - Scoring automatique des paquets de télémétrie reçus via gRPC.<br>- Détection ML de l'excursion thermique soutenue ($> 8.5^\circ\text{C}$ pendant $\ge 30\text{ min}$) et du scan hors gouvernorat.<br>- Enregistrement des champs `detection_method='ISOLATION_FOREST'`, `isolation_forest_score` et `forecasted_deficit_24h` dans `AnomalyEvent`. |
| **3. Serveur FastMCP Personnalisé** | `mcp_server/tunisovereign_mcp.py` | - Serveur officiel Python FastMCP (`PharmaSovereign-PCT-MCP-Server`).<br>- **Ressources (`@mcp.resource`)** :<br>  1. `pct://medicines/critical-shortages` (inventaire national stratégique et alertes de pénurie).<br>  2. `pct://governorate/{governorate}/cold-chain-policy` (seuils de température, quotas et tiers de priorité).<br>  3. `pct://facilities/catalog` (annuaire des dépôts PCT et CHU).<br>- **Prompts (`@mcp.prompt`)** : `pct_coldchain_auditor_system_prompt`.<br>- **Outils (`@mcp.tool`)** :<br>  1. `calculate_emergency_rebalancing_plan` (calcul de transfert d'urgence inter-hôpitaux).<br>  2. `evaluate_cold_chain_thermal_integrity` (évaluation MKT et verdict de quarantaine).<br>  3. `calculate_sovereign_quota_allocation` (allocation universelle avec respect du quota). |
| **4. 3 Skills Modulaires d'Agent** | `agent/skills/tunisovereign_skills.py` | - **Skill 1 : `GS1BarcodeAndLotVerifierSkill`** : vérification de clé de contrôle GS1 Modulo-10 (GTIN-8/12/13/14), détection de commerce parallèle / détournement hors zone, et analyseur NLP Darja médicale.<br>- **Skill 2 : `ColdChainThermalDriftSkill`** : analyse de dérive thermique, MKT, Z-score glissant, diagnostic de panne compresseur.<br>- **Skill 3 : `ZKBatchCustodyProverSkill`** : génération d'engagements cryptographiques Zero-Knowledge salés $C = H(\text{batch} \parallel \text{lot} \parallel \text{nodes} \parallel \text{units} \parallel \text{salt})$ prouvant le respect du quota sans fuite de données de santé privées. |
| **5. Boucle Agent LangGraph 5 Nœuds** | `agent/langgraph_agent.py` | - Orchestration complète : Entrée Darja/GS1 $\rightarrow$ Analyse ML Dérive $\rightarrow$ Outil FastMCP $\rightarrow$ Porte de Conformité Quota $\rightarrow$ Preuve ZK & Règlement Smart Contract.<br>- Compatibilité totale avec l'agent stateful de la Semaine 3. |
| **6. Suite de Tests Complète** | `backend/tunisovereign_core/tests.py` & `tests_week2.py` | - **37 tests Django (100% succès)** exécutés dans le conteneur Docker avec PostgreSQL.<br>- **15 tests unitaires autonomes (100% succès)** dans `tests_week2.py`. |

---

## 🚀 Guide d'Exécution & Commandes de Démonstration

Toutes les commandes peuvent être exécutées **dans le conteneur Docker** (`docker compose exec app bash`) ou directement sur la machine hôte.

### 1. Démarrer la stack Docker complète
```bash
docker compose up -d
```
Les conteneurs lancés :
- `db` : PostgreSQL 16 (Port 5432)
- `redis` : Redis 7 (Port 6379)
- `anvil-blockchain` : Foundry Anvil Local EVM (Port 8545, ChainID 31337)
- `app` : Django 6 Backend, gRPC Service, FastMCP & LangGraph Agent

### 2. Exécuter le Benchmark ML d'Anomalies (IsolationForest + Precision/Recall/F1)
```bash
docker compose exec app python backend/tunisovereign_core/ml_anomaly.py
```
*Résultats obtenus :*
```text
=================================================================
🇹🇳 PharmaSovereign-TN ML Anomaly Detection Benchmark (Week 2)
=================================================================
Total Telemetry Samples:   600
Injected Anomaly Events:   48
Detected Anomaly Events:   48
Precision Score:           0.9583
Recall Score:              0.9583
F1-Score:                  0.9583
=================================================================
```

### 3. Tester le Serveur FastMCP & ses Outils Déterministes
```bash
docker compose exec app python mcp_server/tunisovereign_mcp.py
```
*Résultats obtenus :*
- Chargement des médicaments stratégiques (Insuline, Vaccin antigrippal, Trastuzumab) depuis le registre PCT.
- Génération d'un plan de rééquilibrage d'urgence pour l'Hôpital de Tataouine depuis le dépôt central PCT de Tunis.
- Évaluation de l'intégrité thermique MKT avec verdict `CRITICAL_QUARANTINE_MANDATED`.

### 4. Tester les 3 Skills Modulaires
```bash
docker compose exec app python agent/skills/tunisovereign_skills.py
```
*Résultats obtenus :*
- Validation GS1 Modulo-10 sur GTIN-14 authentique (`06190001000018`).
- Détection d'un scan hors zone (`DIVERSION_DETECTED`, Risque CRITICAL).
- Extraction d'intention vocale/SMS en Darja tunisienne (`Tataouine`, `URGENT`).
- Calcul MKT et Z-Score sur excursion thermique.
- Génération de l'engagement ZK SHA-256 avec preuve de respect de quota.

### 5. Exécuter la Boucle Agent LangGraph de Bout-en-Bout
```bash
docker compose exec app python agent/langgraph_agent.py
```
*Résultat produit :*
```text
[TuniSovereign-AI Agent | Thread ds2-pharma-sfax-2026-001] Audited batch INS-2026-A01 (06190001000018) for Sfax (Node HC-SFX-FRIDGE-01). Anomaly status: CRITICAL (confidence=0.935). MCP approved 500 units (<= 8000 authorized quota). Anchored ZK Commitment 0xbc0d5649e6597611... in Tx 0x3e1327ba88d01305... Verdict: Diversion alert: Subsidized lot INS-2026-A01 assigned to Tunis was scanned in Sfax. Potential smuggling or parallel trade breach.

Skills executed: GS1BarcodeAndLotVerifierSkill -> ColdChainThermalDriftSkill -> FastMCP::calculate_emergency_rebalancing_plan -> ZKBatchCustodyProverSkill
ZK Commitment: 0xbc0d5649e659761183e9d2d1cce2557ccc14b2a0c5f78425a69f1283116c3907
On-Chain Tx:   0x3e1327ba88d01305d88fb8012e387cb1cdc5d5d352ed1abd2727ab3862252c42
```

### 6. Lancer la Suite Complète de Tests Django (37 Tests - 100% OK)
```bash
docker compose exec app python backend/manage.py test tunisovereign_core
```
*Sortie :*
```text
Ran 37 tests in 29.516s
OK
```

### 7. Lancer le Testeur Autonome Dédié Semaine 2 (15 Tests)
```bash
docker compose exec app python tests_week2.py
```
*Sortie :*
```text
Ran 15 tests in 1.373s
OK
```

### 8. Tester l'Ingestion gRPC en Temps Réel avec Détection ML
Dans le conteneur ou en local :
```bash
# Terminal 1 : lancer le serveur gRPC (port 50051)
docker compose exec -d app python grpc_service/server.py

# Terminal 2 : envoyer le flux de 724 paquets signé HMAC
docker compose exec app python simulator/tunisian_simulator.py --mode grpc
```
*Sortie :*
```text
Generated 724 signed packets across 5 cold-chain nodes (12 TEMP readings > 8.5 C, 1 out-of-zone scan injected).
gRPC ack -> accepted=724 rejected=0 anomaly_triggered=True thread=pharma-CN-TUN-FRIDGE-01-...
```

---

## 📊 Matrice d'Alignement avec le Barème Officiel DS2 (Tableau 3 du Sujet)

| Section | Critère Barème | Points | État & Réalisation Semaine 2 |
|---|---|:---:|---|
| **3.1** | **Simulateur Télémétrique Tunisien Réaliste** | 0.75 | ✅ **Fait :** Simulation diurne réaliste sur 5 hôpitaux, injection contrôlée d'excursions thermiques et de scans hors gouvernorat, signatures HMAC-SHA256. |
| **3.2** | **Détection ML & Métriques d'Évaluation** | 1.25 | ✅ **Fait :** `IsolationForest` multi-features + Z-Score glissant + Prévision de rupture 24h intégrés dans Django. **F1-Score = 0.9583**. |
| **4.2** | **Serveur Python FastMCP Personnalisé** | 1.25 | ✅ **Fait :** 3 Ressources (`pct://medicines/critical-shortages`, `pct://governorate/{id}/cold-chain-policy`, `pct://facilities/catalog`), 3 Outils (`calculate_emergency_rebalancing_plan`, `evaluate_cold_chain_thermal_integrity`, `calculate_sovereign_quota_allocation`), et 1 Prompt système. |
| **4.3** | **Skills Modulaires d'Agent (au moins 3)** | 1.00 | ✅ **Fait :** `GS1BarcodeAndLotVerifierSkill`, `ColdChainThermalDriftSkill`, `ZKBatchCustodyProverSkill` réutilisables, testés unitairement. |
