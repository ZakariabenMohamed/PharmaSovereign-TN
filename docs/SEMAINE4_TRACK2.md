# Semaine 4 - Track 2 PharmaSovereign-TN : tableau de bord, temps réel, n8n, vérification on-chain

Groupe BIS2-G8 - ISG Tunis - DS2 TuniSovereign-AI. Cette page décrit ce qui a été construit en semaine 4, comment le lancer,
comment le tester, et **ce qui a réellement été vérifié** (et ce qui ne l'a pas été).

## 1. Objectif

Rendre le système visible et surveillable de bout en bout :

| Besoin | Réalisation | Fichier |
|---|---|---|
| Voir l'état par gouvernorat | Écran 1 : carte Plotly (taille = nb de critiques, couleur = pire sévérité) | `dashboard/streamlit_command_center.py`, `dashboard/geo.py` |
| Suivre la température en direct | Écran 2 : courbe + seuil 8,5 °C + flux SSE | idem + `backend/tunisovereign_core/realtime.py` |
| Piloter l'agent LangGraph | Écran 3 : message darja/français, inspecteur de trace, Approuver / Refuser | idem |
| Prouver on-chain | Écran 4 : lecture du contrat, ouverture d'engagement (audit), test n8n | idem + `api_rest.py` |
| Alerter automatiquement | Django -> webhook n8n après chaque exécution | `alerts.py`, `workflows/*.json` |

## 2. Architecture (ajouts de la semaine 4)

```
 Streamlit (8501) --HTTP/JWT--> Django API (8000) --> PostgreSQL / Anvil
        ^                         |   |  SSE  /api/v1/stream/events/
        |  flux SSE               |   +--> alerts.py --POST--> n8n (5678) --> alerte FR
        +-------------------------+
```

Règle de conception : **le dashboard ne touche jamais la base**. Tout passe par l'API, donc les rôles et le filtrage par
gouvernorat s'appliquent exactement comme pour n'importe quel client.

### Nouveaux points d'accès

| Méthode | URL | Rôle requis | Rôle de l'endpoint |
|---|---|---|---|
| GET | `/api/v1/stream/events/?max_seconds=30&poll=1&from_start=0` | JWT (en-tête ou `?token=`) | Flux SSE : `hello`, `reading`, `anomaly`, `execution`, `bye` |
| GET | `/api/v1/zk-receipts/{id}/verify/` | pharmacien et plus | Relit le contrat et compare avec l'enregistrement Django (`matches_django_record`) ; 503 si chaîne injoignable |
| POST | `/api/v1/zk-receipts/{id}/audit-open/` | auditeur humain ou admin | Vérifie que le témoin privé ouvre l'engagement ; renvoie seulement vrai/faux |

### Décisions de conception (à savoir expliquer)

- **SSE plutôt que WebSocket** : le flux est à sens unique (serveur vers client), SSE est du HTTP simple, sans bibliothèque
  ni serveur ASGI supplémentaire. Limite : une connexion ouverte par client, d'où `max_seconds` plafonné à 300 s.
- **Curseur** : chaque poll ne renvoie que les lignes plus récentes que le curseur (id pour mesures/anomalies,
  `updated_at` pour les exécutions), donc pas de doublon. Lot maximal de 50 événements par type et par poll.
- **n8n en « meilleur effort »** : l'appel part dans un thread avec 3 s de délai maximum et ne lève jamais d'exception.
  Un n8n arrêté ne bloque pas l'agent (testé). Désactivé par défaut (`N8N_WEBHOOK_URL` vide).
- **Données minimales vers n8n** : statut, sévérité, diagnostic machine, code capteur, gouvernorat, unités, hash de
  transaction. Jamais le texte du pharmacien, ni le témoin, ni le sel (testé).
- **`audit-open` ne renvoie jamais le témoin ni le sel** : seulement `opens_commitment` (vrai/faux). Réservé aux auditeurs
  humains ; le compte agent reçoit 403 (testé).

## 3. Lancer la démonstration

### A. Avec Docker (recommandé sous Windows, Smart App Control bloque les bibliothèques natives)

```powershell
copy .env.example .env
docker compose up --build
```

Puis : dashboard `http://localhost:8501` (utilisateur `admin_pct`, mot de passe `ChangeMe123!`, compte de démonstration créé
par `seed_track2`), API `http://localhost:8000/api/v1/`, n8n `http://localhost:5678`.

Importer le workflow n8n : **Workflows > Import from file** > `workflows/tunisovereign_n8n_boundary_workflow.json`, puis
cliquer **Active** (sans cela l'URL de production du webhook répond 404).

Envoyer des mesures (dans un second terminal, avec le service `app` lancé) :

```powershell
docker compose exec app python simulator/tunisian_simulator.py --mode grpc --target localhost:50051
```

### B. Sans Docker (SQLite, blockchain EVM embarquée) - ce qui a servi aux tests de cette semaine

```powershell
cd backend
$env:USE_SQLITE="1"
python manage.py migrate
python manage.py seed_track2
python manage.py runserver 127.0.0.1:8000
# autre terminal, racine du projet :
streamlit run dashboard/streamlit_command_center.py
```

## 4. Tests

```powershell
python tests_week4_dashboard.py                                   # 16 tests, aucun serveur nécessaire
cd backend
$env:USE_SQLITE="1"; $env:DJANGO_SETTINGS_MODULE="config.settings"
python manage.py test tunisovereign_core.tests_week4              # 22 tests
python manage.py test tunisovereign_core                          # suite Django complète
```

Résultats **réellement obtenus** (environnement de développement, SQLite, EVM embarquée, LLM hors-ligne) :

| Suite | Résultat |
|---|---|
| `tests_week4_dashboard.py` | 16 tests OK |
| `tunisovereign_core.tests_week4` | 22 tests OK |
| Django complet (`tunisovereign_core`) | 70 tests OK |
| `tests_week2.py` | 15 tests OK |
| `tests_week3.py` | 27 tests OK, 1 ignoré |

Scénarios couverts par les tests de la semaine 4 :

| Scénario | Donnée | Résultat attendu |
|---|---|---|
| Nouvelles mesures après le curseur | 1 mesure 9,1 °C + 1 anomalie CRITICAL | `reading` puis `anomaly`, aucun doublon au poll suivant |
| Filtrage par gouvernorat | pharmacien de Sfax, mesures Tunis et Sfax | seul le capteur de Sfax apparaît |
| Sans jeton / jeton invalide | `?token=not-a-jwt` | 401 |
| Paramètres absurdes | `max_seconds=99999&poll=abc` | plafonné / valeurs par défaut, pas de plantage |
| Alerte n8n | exécution réglée | événement sans transcript, sel ni témoin |
| n8n injoignable | URL vers un port fermé | l'agent termine quand même en `SETTLED` |
| Vérification on-chain | reçu d'une exécution réglée | `anchored`, `quota_respected`, `matches_django_record` vrais |
| Audit avec bon secret stocké | compte admin | `opens_commitment` vrai, aucun sel dans la réponse |
| Audit avec mauvais sel | `salt = 00..00` | `opens_commitment` faux |
| Audit interdit | pharmacien, compte agent | 403 |
| Ouverture partielle | seulement `witness` | 400 |

### Vérifications manuelles (serveur réel + navigateur)

Faites une fois, en local, sur SQLite avec 483 paquets du simulateur injectés (anomalie thermique de 15:30 à 15:50) :

- Connexion du dashboard, 4 onglets chargés sans exception (Streamlit `AppTest` + captures Playwright).
- Message avec 1500 unités : `CRITICAL` -> `AWAITING_APPROVAL` -> clic **Approuver** -> `SETTLED` avec reçu.
- **Lire sur la chaîne** : « Ancré on-chain, quota respecté, identique à Django ».
- Récepteur HTTP local à la place de n8n : 2 événements reçus (`AWAITING_APPROVAL` puis `SETTLED`, avec `tx_hash`).
- Logique JavaScript des deux nœuds Code du workflow n8n exécutée avec Node (alerte FR et drapeau chaleur).

Captures : `docs/captures/week4_01_carte.png` à `week4_04_blockchain.png`.

## 5. Ce qui n'a PAS été vérifié (à faire sur votre machine)

- **Docker Compose complet** (PostgreSQL 16, vrai Anvil, n8n) : non exécuté dans l'environnement de développement.
  `docker-compose.yml` a seulement été vérifié comme YAML valide.
- **Import et exécution du workflow dans n8n** : le JSON est structurellement valide (8 nœuds, 5 liaisons, noms de nœuds
  cohérents) mais n'a jamais été importé dans un vrai n8n. Si l'import se plaint d'un type de nœud, recréer le nœud à la main.
- **Fond de carte** : la capture 1 n'a pas de fond car l'environnement de test n'a pas accès à Internet ; sur votre PC la carte
  OpenStreetMap s'affiche. Refaire cette capture chez vous.
- **Appels Groq réels** : les tests utilisent le planificateur déterministe hors-ligne.
- **Comportement sous PostgreSQL et sur Anvil** : les tests tournent sur SQLite et EVM embarquée.

## 6. Limites connues

- L'API vérifie l'ancrage on-chain mais le témoin privé est stocké côté serveur (`ZKOpeningSecret`) : c'est un engagement
  salé SHA-256 vérifié par le contrat, pas une preuve zk-SNARK.
- Le flux SSE interroge la base toutes les secondes ; à grande échelle il faudrait Redis pub/sub.
- Coordonnées de la carte : centre approximatif de la ville principale de chaque gouvernorat.
- Le mot de passe de démonstration `ChangeMe123!` ne doit jamais servir hors démonstration.

## 7. Questions probables de la soutenance (réponses courtes)

- **Pourquoi SSE et pas WebSocket ?** Flux à sens unique, HTTP simple, pas de serveur ASGI en plus ; WebSocket serait utile si le client devait aussi envoyer des messages sur le même canal.
- **Pourquoi le dashboard passe-t-il par l'API ?** Un seul endroit applique authentification, rôles et filtrage par gouvernorat ; le dashboard ne peut pas contourner ces règles.
- **Que se passe-t-il si n8n est arrêté ?** Rien de visible : l'appel est asynchrone, limité à 3 s, et les erreurs sont seulement journalisées.
- **Que contient l'événement envoyé à n8n ?** Statut, sévérité, diagnostic machine, capteur, gouvernorat, unités, hash de transaction. Pas de texte du pharmacien, pas de secret.
- **Comment prouvez-vous que le reçu est authentique ?** `verify` relit le contrat (`anchored`, `quota_respected`) et compare avec la base ; `audit-open` prouve que le témoin privé ouvre l'engagement sans le divulguer.
- **Pourquoi un humain approuve-t-il ?** Cas CRITICAL avec au moins 1000 unités : `interrupt()` met la boucle LangGraph en pause, l'état est dans le checkpoint, un auditeur reprend la boucle.
