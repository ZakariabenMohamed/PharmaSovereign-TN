# 🇹🇳 Semaine 3 - PharmaSovereign-TN (Track 2) : Agent LangGraph stateful & Smart Contract ZK

> **Projet :** TuniSovereign-AI - Track 2 : PharmaSovereign-TN  
> **Cohorte :** 3-BI & 3-BIS - ISG Tunis (2026-2027)  
> **Période :** Semaine 3 (25 novembre - 1er décembre 2026)  
> **Sujet (Section 6) :** *Build the cyclic LangGraph StateGraph (Intake → MCP Context → ML Verification → Policy Gate → ZK Prover → Smart Contract Execution) using Groq / Ollama, persisting state in PostgreSQL. Compile and deploy `TuniSovereignLedger.sol` (Anvil / Amoy / Sepolia) via Web3.py, anchoring ZK/commitment hashes and storing the resulting `OnChainZKReceipt` in Django.*

---

## 1. Ce qui a changé par rapport à la Semaine 2

| Avant (Semaine 2) | Maintenant (Semaine 3) |
|---|---|
| `run_sovereign_agent_loop` = une **fonction séquentielle** (5 étapes en dur, aucun cycle) | Vrai **`langgraph.graph.StateGraph`** : état typé, arêtes conditionnelles, **cycle d'auto-correction**, **interruption humaine**, **checkpoints** |
| Pas de LLM | Couche LLM **Groq → Ollama → déterministe** (sorties validées par Pydantic, repli automatique) |
| `tx_hash` **simulé** (SHA-256 d'une chaîne) | **Vraie transaction** Web3.py : déploiement + `anchorZKSettlement()` + relecture on-chain |
| Sel ZK constant dans le code (commitment devinable) | **Sel aléatoire 256 bits** par reçu, gardé hors-chaîne (`ZKOpeningSecret`), ouverture par un auditeur |
| `/api/v1/darja-intent/` renvoyait `202 QUEUED` sans rien faire | Lance l'agent, renvoie l'exécution + le **reçu on-chain** |
| `TriggerUrgentAudit` renvoyait `tx_hash=""` | Lance l'agent et renvoie le **vrai `tx_hash`** |
| Anomalie gRPC : TODO | L'anomalie **démarre l'agent** en arrière-plan (thread pool) |

## 2. Livrables et fichiers

| Livrable | Fichier(s) | Détail |
|---|---|---|
| **StateGraph LangGraph** | `agent/langgraph_agent.py` | 11 nœuds : `intake → mcp_context → ml_verification → planner → mcp_tool → policy_gate → (replan ↺ mcp_tool) → approval → zk_prover → smart_contract → finalize` |
| **Couche LLM** | `agent/llm.py` | `GroqProvider` (openai/gpt-oss-120b), `OllamaProvider`, `DeterministicProvider` ; `make_plan()` valide un `AgentPlan` Pydantic ; `explain()` |
| **Checkpoints PostgreSQL** | `agent/checkpointing.py` | `PostgresSaver` (tables `checkpoints*`), repli `SqliteSaver` puis `MemorySaver` |
| **Smart contract** | `contracts/TuniSovereignLedger.sol` | Contrat du sujet + `settlementCount()` et `isAnchored()` ; compilé avec solc 0.8.24 → `contracts/artifacts/TuniSovereignLedger.json` |
| **Client Web3.py** | `contracts/web3_zk_client.py` | `LedgerClient` : connexion (Anvil / Amoy / Sepolia), déploiement, `anchor()` idempotent, `verify()`, engagements salés |
| **Compilation / déploiement** | `contracts/compile_contract.py`, `scripts/deploy_contract.py` | `py-solc-x` ; déploiement avec attente du nœud |
| **Persistance Django** | `backend/tunisovereign_core/agent_service.py`, `models.py`, migration `0002_week3_agent_onchain.py` | `AgentLoopExecution` (+`status`, `node_trace_json`…), `OnChainZKReceipt` (+`contract_address`, `chain_id`, `gas_used`), nouveau `ZKOpeningSecret` |
| **API** | `api_rest.py`, `permissions.py`, `grpc_service/server.py` | Webhook Darja → agent ; `POST /api/v1/agent-executions/{id}/approve/` ; gRPC → agent |
| **Tests** | `tests_week3.py` (27), `backend/tunisovereign_core/tests_week3.py` (11) | voir § 6 |
| **Docker** | `docker-compose.yml`, `scripts/bootstrap.sh` | `docker compose up` : migrate → seed → déploiement du contrat → gRPC → API |

## 3. Le graphe (ReAct + Plan-and-Solve + Contract/Human gate)

```text
START → intake → mcp_context → ml_verification → planner → mcp_tool → policy_gate
                                                              ▲            │
                                                   replan ────┘◄ OVER_QUOTA│(≤ 2 boucles)
                                         COMPLIANT ◄──────────────────────┤
                                  approval (interrupt humain) → zk_prover → smart_contract → finalize → END
                         REJECT / essais épuisés / refus humain ─────────────────────────────────▲
```

* **Plan-and-Solve** : `planner` demande au LLM un plan JSON ; les nœuds suivants l'exécutent.
* **ReAct** : *Thought* (`planner`/`replan`) → *Action* (`mcp_tool` : outil FastMCP) → *Observation* (`policy_gate`).
* **Cycle d'auto-correction** : si la demande dépasse le quota autorisé, `replan` la plafonne puis `mcp_tool` est ré-exécuté (arête `replan → mcp_tool`).
* **Porte humaine** : un cas `CRITICAL` d'au moins `HUMAN_GATE_UNITS` (1000) unités met l'agent en pause via `interrupt()` ; un **auditeur régional** (ou admin national) du même gouvernorat approuve/refuse par REST ; l'exécution reprend depuis le checkpoint. Le compte `AGENT_SERVICE` ne peut **pas** s'auto-approuver.
* **Porte contrat** : `policy_gate` (Python) puis `require(_allocatedUnits <= _maxQuotaUnits)` dans Solidity.
* **Règle de sûreté « le LLM conseille, le code décide »** : quotas, rejets et ancrage sont déterministes ; une sortie LLM invalide/hostile ne change rien (test `test_llm_cannot_override_policy_gate`).

Statuts : `SETTLED`, `REJECTED`, `AWAITING_APPROVAL`, `CONTRACT_REJECTED`, `CHAIN_UNAVAILABLE`, `FAILED`.

## 4. Zero-Knowledge / confidentialité

* **On-chain** : uniquement `C = SHA-256(batch | lot | from | to | unités | sel)`, le gouvernorat, les unités allouées, le quota et l'identifiant de thread.
* **Hors-chaîne** : le témoin (lot, nœuds) et le **sel aléatoire** → table `ZKOpeningSecret`, **jamais exposée** par REST/GraphQL (testé). Un auditeur qui détient `(témoin, sel)` prouve ce que l'engagement cache : `verify_opening()`.
* Le contrat rejette tout dépassement de quota et tout engagement déjà ancré.
* ⚠️ Il s'agit d'un **engagement cryptographique salé + contrôle de plage dans le contrat**, pas d'un SNARK Circom/Groth16 (le sujet accepte les deux : « Circom/SnarkJS **or** deterministic Python ZK hash commitments »).

## 5. Exécution

```bash
# --- Docker (recommandé pour la démo) ---
cp .env.example .env            # mettre GROQ_API_KEY (gratuit) ou laisser vide -> repli déterministe/Ollama
docker compose up --build       # app: migrate + seed + déploiement du contrat + gRPC + API :8000

# --- Local ---
pip install -r requirements.txt
python agent/langgraph_agent.py                    # démo de bout en bout (affiche le tx_hash)
python scripts/deploy_contract.py                  # déploie le contrat (Anvil: 0x5FbDB231...0aa3)
python tests_week3.py                              # 27 tests autonomes
USE_SQLITE=1 python backend/manage.py test tunisovereign_core   # 48 tests Django
```

Démo REST complète :

```bash
TOKEN=$(curl -s localhost:8000/api/auth/login/ -H 'Content-Type: application/json' \
  -d '{"username":"pharma_sfax","password":"ChangeMe123!"}' | python -c 'import sys,json;print(json.load(sys.stdin)["access"])')
curl -s localhost:8000/api/v1/darja-intent/ -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"darja_input":"Ya docteur fi Sfax el frigo skhoun urgent","node_code":"HC-SFX-FRIDGE-01","requested_units":2000}'
# -> 202 AWAITING_APPROVAL ; puis, avec le JWT de auditor_sfax :
curl -s -X POST localhost:8000/api/v1/agent-executions/<id>/approve/ -H "Authorization: Bearer $AUDITOR" \
  -H 'Content-Type: application/json' -d '{"approved":true,"comment":"OK"}'
# -> status SETTLED + zk_receipt.tx_hash
```

Variables : `LLM_PROVIDER` (auto/groq/ollama/offline), `CHECKPOINTER` (auto/postgres/sqlite/memory), `WEB3_RPC_URL`, `CONTRACT_ADDRESS`, `AGENT_PRIVATE_KEY`, `HUMAN_GATE_UNITS`, `AGENT_MAX_REPLANS`, `WEB3_ALLOW_EMBEDDED_EVM`.

**Testnet public (Polygon Amoy / Arbitrum Sepolia)** : `WEB3_RPC_URL=<rpc>`, `AGENT_PRIVATE_KEY=<clé d'un wallet de TEST financé par faucet>`, puis `python scripts/deploy_contract.py` (l'adresse est écrite dans `contracts/deployment.json`). La clé Anvil du `.env.example` est publique : ne jamais l'utiliser hors réseau local.

## 6. Résultats de validation

| Suite | Résultat |
|---|---|
| `python tests_week3.py` (ledger, ZK, graphe, cycle, porte humaine, reprise après redémarrage, LLM/fallback) | **27 tests** (26 + test PostgreSQL optionnel `TEST_POSTGRES=1`) |
| `python backend/manage.py test tunisovereign_core` | **48 tests** (37 des semaines 1-2 + 11 nouveaux) sur PostgreSQL 16 et sur SQLite |
| `python tests_week2.py` | **15 tests** (compatibilité ascendante) |
| Boucle réelle : simulateur → gRPC → anomalie → agent → contrat → reçu | `status=SETTLED`, 1 `OnChainZKReceipt`, 24 lignes dans la table `checkpoints` de PostgreSQL |
| **Pile Docker réelle (captures ci-dessous)** : `docker compose up` → déploiement du contrat sur Anvil → REST → agent → reçu on-chain | **`status=SETTLED`, `network_name=Foundry-Anvil-31337`, `is_verified_on_chain=true`** |

> Les tests ont été relancés sur la machine de démonstration (Windows, Python 3.14) : `python tests_week3.py` → OK (27 tests, 1 ignoré : test PostgreSQL optionnel) et `python backend/manage.py test tunisovereign_core` → 48 tests OK.

### 6.1 Preuve sur un vrai nœud Foundry Anvil (captures Semaine 3)

**Capture 1 - `docs/captures/week3_anvil_contract_deployment.png`** (logs `docker compose up`) :

* Le service `app` exécute `scripts/deploy_contract.py` et affiche  
  `[deploy] network=Foundry-Anvil-31337 chain_id=31337 contract=0x5FbDB2315678afecb367f032d93F642f64180aa3 settlements=0`.  
  L'adresse est bien celle attendue pour le premier déploiement du compte #0 d'une instance Anvil neuve (= `CONTRACT_ADDRESS` de `.env.example`).
* Le conteneur `anvil-blockchain` répond aux appels `eth_chainId` / `eth_call` et mine un bloc toutes les 2 s (`--block-time 2` : blocs 5, 6, 7 ...).
* Le serveur gRPC démarre : `[PharmaSovereign-TN gRPC] listening on :50051 (proto3 binary, HMAC-verified)`.
* Le conteneur `n8n-boundary` (v2.49.8) est démarré, éditeur sur `http://localhost:5678`.

**Capture 2 - `docs/captures/week3_agent_settlement_receipt.png`** (appel REST de bout en bout) :

```bash
TOKEN=$(curl -s localhost:8000/api/auth/login/ ... | python -c "...['access']")   # JWT de 351 caractères
curl -s localhost:8000/api/v1/darja-intent/ -H "Authorization: Bearer $TOKEN" \
  -d '{"darja_input":"el frigo skhoun barcha","node_code":"CN-TUN-FRIDGE-01"}'
```

Réponse observée :

| Champ | Valeur |
|---|---|
| `status` | **`SETTLED`** (`thread_id` = `darja-29f9cc515902`, `execution_id` = 2) |
| `zk_receipt.network_name` / `chain_id` | **`Foundry-Anvil-31337`** / `31337` (et non `Embedded-EVM-1337` : c'est bien le nœud Anvil Docker) |
| `zk_receipt.tx_hash` | `0xa61ec0e6d0414dfa...` (transaction réelle) |
| `zk_receipt.block_number` | `309` |
| `zk_receipt.contract_address` | `0x5FbDB2315678afecb367f032d93F642f64180aa3` (même adresse que le déploiement de la capture 1) |
| `zk_receipt.gas_used` | `228028` |
| `zk_receipt.zk_commitment_hash` | `0xe9c466bdd4da89ec...` |
| `zk_receipt.is_verified_on_chain` | `true` (relecture `verify()` : ancré **et** quota respecté) |
| `public_inputs_json` | `governorate=Tunis`, `approved_units=500.0`, `max_quota=50000.0`, `quota_compliance_verified=true`, `authenticity_proven=true` - **aucune donnée privée** (lot, nœuds, sel) |
| `gs1_verification` | GTIN `06190001000018`, lot `INS-2026-A01`, `VERIFIED_AUTHENTIC`, checksum GS1 valide, dans la zone assignée |
| `anomaly` | `severity=LOW`, chaîne du froid dans la plage 2,0 °C - 8,0 °C |
| `mcp_tools_invoked` | `FastMCP::resource:pct://governorate/Tunis/cold-chain-policy`, `FastMCP::calculate_sovereign_quota_allocation`, `Web3.py::...anchorZKSettlement` |

Ce que cette preuve établit : le JWT multi-rôle, le webhook Darja, le graphe LangGraph (intake → MCP → ML → plan → outil MCP → porte de politique → approbation automatique → preuve ZK → contrat), la **vraie transaction Web3.py sur Anvil**, et la persistance Django de l'`OnChainZKReceipt` fonctionnent ensemble dans la pile Docker.

### 6.2 Groq (LLM)

* La clé `GROQ_API_KEY` est maintenant renseignée dans `.env` (format `gsk_...` valide, plus de valeur factice). `get_llm()` choisit donc `GroqProvider` (modèle `openai/gpt-oss-120b`, surchargeable par `GROQ_MODEL`) pour le nœud `planner` (plan Plan-and-Solve en JSON validé par Pydantic) et pour `finalize` (résumé d'audit). Si l'appel échoue (clé invalide, quota, modèle retiré, réseau), l'agent bascule sur le fournisseur déterministe sans interrompre le graphe, et `llm_provider` l'indique : `deterministic-offline (fallback from groq)`.
* Pour que la preuve soit explicite, relancer une exécution **après un redémarrage du conteneur** (`docker compose up -d --force-recreate app`, pour que la nouvelle clé soit lue) puis relever le champ :

```bash
curl -s localhost:8000/api/v1/darja-intent/ -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"darja_input":"el frigo skhoun barcha","node_code":"CN-TUN-FRIDGE-01"}' \
  | python -c "import sys,json; d=json.load(sys.stdin)['execution']; print(d['llm_provider']); print(d['final_recommendation'])"
```

  Résultat attendu : `groq`, et `final_recommendation` terminé par `LLM summary: ...` (texte rédigé par le modèle). Un repli apparaît dans les logs : `docker compose logs app | grep "LLM plan failed"`.
* **Comment savoir quel LLM a été utilisé** : chaque exécution enregistre le fournisseur dans le champ `llm_provider` (base de données + API). Trois façons de le lire :
  1. **API** (la plus simple) - dernière exécution :
     ```bash
     curl -s localhost:8000/api/v1/agent-executions/ -H "Authorization: Bearer $TOKEN_ADMIN" \
       | python -c "import sys,json; r=json.load(sys.stdin); r=r.get('results',r); [print(e['id'], e['llm_provider']) for e in r]"
     ```
     (`TOKEN_ADMIN` = login `admin_pct`, mot de passe `ChangeMe123!`.) Valeurs possibles : `groq` = Groq a répondu ; `deterministic-offline (fallback from groq)` = clé lue mais appel échoué (clé/quota/modèle/réseau) ; `deterministic-offline` = aucune clé détectée.
  2. **Logs** : `docker compose logs app | grep "LLM"` - une ligne `LLM plan failed ...` ou `LLM explain failed ...` signifie un repli.
  3. **Console Groq** (console.groq.com → Usage/Logs) : les requêtes `openai/gpt-oss-120b` y apparaissent.
  Indice déjà visible dans la capture 2 : le champ `plan` contient des étapes rédigées en langage naturel (« Validate GS1 authentication », « Notify regional health authority »...), qui ne correspondent pas aux gabarits du fournisseur déterministe (« Verify GS1 GTIN checksum and custody zone »...). C'est donc très probablement la sortie de Groq, mais la valeur exacte de `llm_provider` doit être relevée avec la commande ci-dessus.
* **Résultat relevé :** exécution locale de `python agent/langgraph_agent.py` : `llm=groq` (modèle `openai/gpt-oss-120b`, aucun message `LLM plan failed` ni `LLM explain failed`). Le premier essai avait affiché `deterministic-offline (fallback from groq)` avec une erreur 404 parce que l'ancien modèle `llama-3.3-70b-versatile` avait été retiré par Groq ; le modèle a été remplacé.
* 🔒 **Sécurité de la clé** : `.env` contient désormais une vraie clé. Il est ignoré par `.gitignore` mais **pas par une archive `.zip`/`.rar`**. Avant l'envoi à `homework.isg@gmail.com` : retirer `.env` et `.env.local` de l'archive (ne livrer que `.env.example`, clé vide), et ne jamais coller la clé dans une capture d'écran ou un README. Si une archive contenant la clé a déjà été partagée, la révoquer et en créer une nouvelle sur console.groq.com.

### 6.3 Ce qui a été testé et ce qui reste à faire

* ✅ **Testé en réel** : contrat compilé (solc 0.8.24) ; déploiement et transaction `anchorZKSettlement` sur **Foundry Anvil (Docker, ChainID 31337)** ; PostgreSQL 16 (checkpoints + ORM) ; gRPC et n8n démarrés dans la pile Docker.
* ✅ L'agent n'a pas basculé sur l'EVM en-processus : le reçu porte `Foundry-Anvil-31337`. Dans Docker, `WEB3_ALLOW_EMBEDDED_EVM=0` : en cas de nœud injoignable l'agent échoue franchement (`CHAIN_UNAVAILABLE`) plutôt que de simuler.
* ⚠️ **À prouver / capturer avant la démo** (chemins non couverts par les captures actuelles, qui montrent le cas nominal de 500 unités) :
  1. une demande **au-dessus du quota** déclenchant le cycle `replan → mcp_tool` (afficher `node_trace`) ;
  2. une demande **CRITICAL ≥ 1000 unités** : statut `AWAITING_APPROVAL`, puis `POST /api/v1/agent-executions/<id>/approve/` avec le JWT d'un auditeur régional → `SETTLED` ;
  3. un **revert du contrat** (`Quota breach rejected by smart contract`) et un engagement déjà ancré ;
  4. des lignes dans les tables `checkpoints*` de PostgreSQL (`docker compose exec db psql -U postgres -d tunisovereign_db -c "select count(*) from checkpoints;"`) ;
  5. ✅ la sortie verte de `python tests_week3.py` et de `python backend/manage.py test tunisovereign_core` (obtenue, voir ci-dessus).
* ✅ **Corrigé** : `env_loader` ignorait mal `.env.local` dans Docker (le dossier est monté via `.:/app`, donc `USE_SQLITE=1` pouvait s'appliquer et Django utiliser SQLite au lieu de PostgreSQL). Désormais `.env.local` est ignoré dans un conteneur (`/.dockerenv`) et `docker-compose.yml` force `USE_SQLITE: "0"`. Après `docker compose up --build`, vérifier qu'aucun `backend/db.sqlite3` n'apparaît sur l'hôte.
* ℹ️ Choix de conception : la preuve de custody est ancrée dans `TuniSovereignLedger.sol` (engagement salé + contrôle de quota dans le contrat). Le transfert de custody ERC-1155 mentionné dans la description du Track 2 n'est pas implémenté ; il peut être ajouté comme extension.

### 6.4 Commandes (vérifiées) pour capturer les scénarios manquants

Définir d'abord les jetons (Git Bash) : `tok(){ curl -s localhost:8000/api/auth/login/ -H "Content-Type: application/json" -d "{\"username\":\"$1\",\"password\":\"ChangeMe123!\"}" | python -c "import sys,json;print(json.load(sys.stdin)['access'])"; }` puis `TT=$(tok pharma_tunis); TA=$(tok admin_pct)`.

**A. Cycle d'auto-correction (`replan → mcp_tool`)** - demande de 99 999 unités, quota 50 000 :
```bash
curl -s localhost:8000/api/v1/darja-intent/ -H "Authorization: Bearer $TT" -H "Content-Type: application/json" \
  -d '{"darja_input":"el frigo skhoun barcha","node_code":"CN-TUN-FRIDGE-01","requested_units":99999}' \
  | python -c "import sys,json;e=json.load(sys.stdin)['execution'];print(' > '.join(t['node'] for t in e['node_trace_json']))"
```
Résultat attendu : `... policy_gate > replan > mcp_tool > policy_gate > approval > ...`, `status=SETTLED`, 50 000 unités approuvées.

**B. Porte humaine** - un nœud de Tunis scanné « à Sfax » (hors zone ⇒ CRITICAL) avec 2 000 unités (≥ 1 000) :
```bash
curl -s -w "\nHTTP %{http_code}\n" localhost:8000/api/v1/darja-intent/ -H "Authorization: Bearer $TT" -H "Content-Type: application/json" \
  -d '{"darja_input":"Ya docteur fi Sfax el frigo skhoun urgent","node_code":"CN-TUN-FRIDGE-01","requested_units":2000}'
# -> HTTP 202, status AWAITING_APPROVAL, id=<N>, rien d'ancré on-chain
curl -s -o /dev/null -w "%{http_code}\n" -X POST localhost:8000/api/v1/agent-executions/<N>/approve/ -H "Authorization: Bearer $TT" -H "Content-Type: application/json" -d '{"approved":true}'   # 403 : le pharmacien ne peut pas approuver
curl -s -X POST localhost:8000/api/v1/agent-executions/<N>/approve/ -H "Authorization: Bearer $TA" -H "Content-Type: application/json" -d '{"approved":true,"comment":"verified"}'   # -> SETTLED + tx_hash
```
(L'approbation est faite ici par `admin_pct` ; `auditor_sfax` ne peut décider que pour le gouvernorat de Sfax.)

**C. Revert du contrat / idempotence** : ces cas sont couverts par les tests automatisés (`test_contract_rejects_quota_breach`, `test_anchor_is_idempotent` dans `python tests_week3.py`) - la porte de politique empêche d'envoyer un dépassement de quota au contrat via l'API.

**D. Checkpoints PostgreSQL** : `docker compose exec db psql -U postgres -d tunisovereign_db -c "select count(*) from checkpoints;"`

## 7. Correction d'un défaut de la Semaine 2

Sans historique de température, l'ancien repli appelait `ColdChainThermalDriftSkill.execute(moisture_pct=50, …)` qui lisait ce 50 comme une **température de 50 °C** et marquait tout CRITICAL. L'agent utilise maintenant toujours `execute_thermal_analysis()` (une lecture suffit).

## 8. Alignement avec le barème DS2 (Tableau 3)

| Critère | Pts | Réalisation Semaine 3 |
|---|:---:|---|
| **4.1** Stateful cyclic LangGraph (ReAct/Plan-and-Solve, routage conditionnel, checkpointing, Groq/Ollama) | 1.75 | `StateGraph` 11 nœuds, cycle `replan → mcp_tool`, `interrupt()`, `PostgresSaver`, `llm.py` |
| **4.2** Serveur FastMCP appelé par l'agent | 1.25 | Ressource `cold-chain-policy` + 2 outils appelés par les nœuds `mcp_context` / `mcp_tool` |
| **4.3** Skills modulaires | 1.00 | 3 skills réutilisés par les nœuds ; `ZKBatchCustodyProverSkill` accepte un sel aléatoire |
| **5.1** Solidity + Web3.py, `tx_hash` stocké dans Django | 1.00 | déploiement + `anchorZKSettlement` réels ; `OnChainZKReceipt` (tx, bloc, contrat, gas, chain_id) |
| **5.2** Confidentialité ZK / engagement | 0.50 | engagement salé aléatoire, témoin hors-chaîne, `verify_opening()`, rejet de quota on-chain |
| **6.2** Reproductibilité Docker | 0.50 | `scripts/bootstrap.sh`, healthcheck PostgreSQL |

## 9. Pistes pour la Semaine 4

Le tableau de bord Streamlit (`dashboard/streamlit_command_center.py`) fonctionne toujours (API `run_sovereign_agent_loop` inchangée) mais n'affiche pas encore : la **trace des nœuds** (`node_trace_json`), le **vérificateur on-chain** (`LedgerClient.verify`) ni la file d'**approbation** - ce sont les ajouts naturels du panneau de la Semaine 4, avec le webhook n8n sortant sur `status=SETTLED`.
