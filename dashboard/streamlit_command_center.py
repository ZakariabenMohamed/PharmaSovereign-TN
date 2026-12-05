"""
TuniSovereign-AI - PharmaSovereign-TN command center (Week 4).

Four screens, all fed by the Django API (REST + SSE) - the dashboard never touches the database directly:
  1. Governorate map      : facilities and anomalies per governorate (Plotly map)
  2. Telemetry & anomalies: temperature time series + live Server-Sent-Events feed
  3. Agent console        : Darja/French message -> LangGraph loop, node trace inspector, human approval
  4. Blockchain & ZK      : on-chain receipt verifier, audit opening, n8n boundary test

Run:  streamlit run dashboard/streamlit_command_center.py     (API_URL defaults to http://localhost:8000)
"""
import os
import sys
import time
from datetime import datetime, timezone

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dashboard.api_client import ApiError, SovereignAPI  # noqa: E402
from dashboard.geo import SEVERITY_COLOR, governorate_frame  # noqa: E402

TEMP_LIMIT_C = 8.5   # same threshold as the ML engine and the thermal skill

st.set_page_config(page_title="TuniSovereign-AI | PharmaSovereign-TN", page_icon="💊", layout="wide")


# ---------------------------------------------------------------------------------------------- session / login
def _api() -> SovereignAPI:
    if "api" not in st.session_state:
        st.session_state.api = SovereignAPI(os.getenv("API_URL", "http://localhost:8000"))
    return st.session_state.api


def sidebar_login() -> bool:
    api = _api()
    st.sidebar.title("PharmaSovereign-TN")
    st.sidebar.caption("ISG Tunis - DS2 - Track 2 - groupe BIS2-G8")
    api.base = st.sidebar.text_input("API URL", value=api.base).rstrip("/")
    if api.access:
        who = api.user
        st.sidebar.success(f"{who.get('username')}  |  {who.get('role')}  |  {who.get('governorate')}")
        if st.sidebar.button("Se déconnecter"):
            api.access, api.user, api._creds = None, {}, None
            st.rerun()
        return True
    username = st.sidebar.text_input("Utilisateur", value=os.getenv("DASHBOARD_USER", "admin_pct"))
    # demo seed password (documented in the README, created by `manage.py seed_track2`): not a secret
    password = st.sidebar.text_input("Mot de passe", type="password",
                                     value=os.getenv("DASHBOARD_PASSWORD", "ChangeMe123!"))
    if st.sidebar.button("Se connecter", type="primary"):
        try:
            api.login(username, password)
            st.rerun()
        except (ApiError, Exception) as exc:  # noqa: BLE001
            st.sidebar.error(f"Connexion impossible : {exc}")
    return False


def safe(fn, *args, default=None, **kwargs):
    """Call the API and show a readable error instead of a stack trace."""
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        if exc.status == 403:   # role without access to this resource: normal, not an error
            st.info("Accès réservé à un autre rôle (contrôle d'accès RBAC) : cette partie n'est pas visible pour ce compte.")
        else:
            st.error(f"API : {exc}")
    except Exception as exc:  # noqa: BLE001 - network down, etc.
        st.error(f"API injoignable ({type(exc).__name__}). Vérifiez `docker compose ps` et l'URL de l'API.")
    return default


# ---------------------------------------------------------------------------------------------- screen 1: map
def screen_map():
    api = _api()
    st.subheader("1. Carte des gouvernorats")
    facilities = safe(api.facilities, default=[])
    nodes = safe(api.nodes, default=[])
    anomalies = safe(api.anomalies, default=[])
    fac_gov = {f["id"]: f["governorate"] for f in facilities}
    node_gov = {n["id"]: fac_gov.get(n["facility"]) for n in nodes}
    df = governorate_frame(facilities, anomalies, node_gov)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Établissements", len(facilities))
    c2.metric("Capteurs / frigos", len(nodes))
    c3.metric("Anomalies", len(anomalies))
    c4.metric("Critiques", int(df["critical"].sum()) if not df.empty else 0)
    if df.empty:
        st.info("Aucune donnée : lancez `seed_track2` puis le simulateur (voir le README).")
        return
    fig = px.scatter_map(df, lat="lat", lon="lon", size=[18 + 10 * min(c, 5) for c in df["critical"]],
                         color="worst_severity", color_discrete_map=SEVERITY_COLOR, hover_name="governorate",
                         hover_data={"facilities": True, "anomalies": True, "critical": True, "lat": False,
                                     "lon": False}, zoom=5.2, center={"lat": 34.2, "lon": 9.5}, height=520,
                         map_style="open-street-map")
    fig.update_layout(margin=dict(l=0, r=0, t=0, b=0), legend_title_text="Pire sévérité")
    st.plotly_chart(fig, width="stretch")
    st.caption("Coordonnées approximatives (centre de la ville principale de chaque gouvernorat). "
               "Vert = aucune anomalie, rouge = au moins une anomalie critique.")
    st.dataframe(df.drop(columns=["color", "lat", "lon"]), width="stretch", hide_index=True)


# ---------------------------------------------------------------------------------------------- screen 2: telemetry
def screen_telemetry():
    api = _api()
    st.subheader("2. Télémétrie et anomalies en direct")
    nodes = safe(api.nodes, default=[])
    if not nodes:
        st.info("Aucun capteur visible pour ce compte.")
        return
    codes = sorted(n["node_code"] for n in nodes)
    left, right = st.columns([2, 1])
    node = left.selectbox("Capteur", codes)
    metric = right.selectbox("Mesure", ["TEMP", "HUMIDITY", "STOCK"], index=0)
    rows = safe(api.telemetry, node, metric, default=[])
    if rows:
        df = pd.DataFrame(rows)
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        fig = px.line(df, x="timestamp", y="value", markers=True, height=380,
                      labels={"value": "°C" if metric == "TEMP" else metric, "timestamp": ""})
        if metric == "TEMP":
            fig.add_hline(y=TEMP_LIMIT_C, line_dash="dash", line_color="#c62828",
                          annotation_text=f"seuil {TEMP_LIMIT_C} °C")
            hot = df[df["value"] > TEMP_LIMIT_C]
            fig.add_trace(go.Scatter(x=hot["timestamp"], y=hot["value"], mode="markers", name="> seuil",
                                     marker=dict(color="#c62828", size=11, symbol="x")))
        st.plotly_chart(fig, width="stretch")
    else:
        st.info("Pas de mesure pour ce capteur : lancez le simulateur.")

    st.markdown("**Anomalies détectées**")
    anomalies = [a for a in safe(api.anomalies, default=[]) if True]
    node_id = next((n["id"] for n in nodes if n["node_code"] == node), None)
    mine = [a for a in anomalies if a["node"] == node_id]
    if mine:
        st.dataframe(pd.DataFrame(mine)[["occurred_at", "anomaly_type", "severity", "detection_method",
                                         "isolation_forest_score", "forecasted_deficit_24h"]],
                     width="stretch", hide_index=True)
    else:
        st.caption("Aucune anomalie pour ce capteur.")

    st.markdown("**Flux temps réel (Server-Sent Events)**")
    c1, c2, c3 = st.columns([1, 1, 2])
    seconds = c1.number_input("Durée d'écoute (s)", 5, 120, 20, step=5)
    replay = c2.checkbox("Rejouer depuis le début", value=False)
    if c3.button("Écouter le flux", type="primary"):
        placeholder, log = st.empty(), []
        status = st.status("Connexion au flux SSE...", expanded=False)
        try:
            for event, payload in api.stream_events(int(seconds), from_start=replay):
                if event in ("hello", "bye"):
                    status.update(label=f"SSE : {event} {payload}")
                    continue
                log.append({"heure": datetime.now(timezone.utc).strftime("%H:%M:%S"), "événement": event,
                            **{k: v for k, v in payload.items() if k in
                               ("node", "metric", "value", "severity", "type", "status", "thread_id")}})
                placeholder.dataframe(pd.DataFrame(log[-25:]), width="stretch", hide_index=True)
            status.update(label=f"Flux terminé ({len(log)} événements)", state="complete")
        except Exception as exc:  # noqa: BLE001
            status.update(label=f"Flux interrompu : {exc}", state="error")
        if not log:
            st.caption("Aucun nouvel événement pendant l'écoute. Lancez le simulateur dans un autre terminal.")


# ---------------------------------------------------------------------------------------------- screen 3: agent
STATUS_ICON = {"SETTLED": "✅", "AWAITING_APPROVAL": "⏸️", "REJECTED": "⛔", "CONTRACT_REJECTED": "⛔",
               "CHAIN_UNAVAILABLE": "🔌", "FAILED": "❌", "RUNNING": "⏳", "QUEUED": "⏳"}


def show_execution(ex: dict):
    icon = STATUS_ICON.get(ex.get("status"), "•")
    st.markdown(f"### {icon} {ex.get('status')}  ·  thread `{ex.get('thread_id')}`")
    if ex.get("final_recommendation"):
        st.info(ex["final_recommendation"])
    trace = ex.get("node_trace_json") or []
    if trace:
        st.markdown("**Inspecteur de trace LangGraph** (ordre d'exécution des nœuds)")
        tdf = pd.DataFrame(trace)
        tdf.insert(0, "#", range(1, len(tdf) + 1))
        st.dataframe(tdf, width="stretch", hide_index=True)
    c1, c2 = st.columns(2)
    c1.markdown("**Skills exécutées**")
    c1.write(ex.get("skills_executed") or "-")
    c2.markdown("**Outils MCP / Web3**")
    c2.write(ex.get("mcp_tools_invoked") or "-")
    rc = ex.get("zk_receipt")
    if rc:
        st.markdown("**Reçu on-chain**")
        st.code(f"tx_hash   {rc['tx_hash']}\nbloc      {rc['block_number']}\nréseau    {rc['network_name']}\n"
                f"contrat   {rc['contract_address']}\nengagement {rc['zk_commitment_hash']}", language="text")


def screen_agent():
    api = _api()
    st.subheader("3. Console de l'agent (Darja / français) et inspecteur de boucle")
    nodes = safe(api.nodes, default=[])
    codes = [""] + sorted(n["node_code"] for n in nodes)
    with st.form("agent_form"):
        text = st.text_input("Message du pharmacien (darja ou français)",
                             "el frigo fi Charles Nicolle skhoun barcha, lazem urgent")
        c1, c2 = st.columns(2)
        node = c1.selectbox("Capteur concerné", codes, index=codes.index("CN-TUN-FRIDGE-01")
                            if "CN-TUN-FRIDGE-01" in codes else 0)
        units = c2.number_input("Unités demandées (0 = laisser l'agent décider)", 0, 100000, 0)
        go_btn = st.form_submit_button("Lancer la boucle LangGraph", type="primary")
    if go_btn:
        with st.spinner("Agent en cours (intake → MCP → ML → plan → politique → ZK → contrat)..."):
            result = safe(api.run_darja, text, node, units or None)
        if result:
            st.session_state.last_execution = result.get("execution", result)
    if st.session_state.get("last_execution"):
        ex = st.session_state.last_execution
        show_execution(ex)
        if ex.get("status") == "AWAITING_APPROVAL":
            st.warning("Cas critique : la boucle est en pause, un auditeur humain doit décider.")
            comment = st.text_input("Commentaire de l'auditeur", "")
            a, b = st.columns(2)
            if a.button("Approuver", type="primary"):
                res = safe(api.approve, ex["id"], True, comment)
                if res:
                    st.session_state.last_execution = res
                    st.rerun()
            if b.button("Refuser"):
                res = safe(api.approve, ex["id"], False, comment)
                if res:
                    st.session_state.last_execution = res
                    st.rerun()
    st.divider()
    st.markdown("**Dernières exécutions**")
    execs = safe(api.executions, default=[])
    if execs:
        st.dataframe(pd.DataFrame(execs)[["id", "created_at", "thread_id", "status", "trigger_source",
                                          "llm_provider", "confidence_score"]].head(15),
                     width="stretch", hide_index=True)
    else:
        st.caption("Aucune exécution visible (rôle auditeur régional ou administrateur requis).")


# ---------------------------------------------------------------------------------------------- screen 4: chain
def screen_chain():
    api = _api()
    st.subheader("4. Blockchain et vérificateur de preuves ZK")
    receipts = safe(api.receipts, default=[])
    if not receipts:
        st.info("Aucun reçu : lancez une exécution de l'agent (écran 3).")
    else:
        df = pd.DataFrame(receipts)[["id", "tx_hash", "block_number", "network_name", "contract_address",
                                     "zk_commitment_hash"]]
        st.dataframe(df, width="stretch", hide_index=True)
        rid = st.selectbox("Reçu à vérifier", [r["id"] for r in receipts])
        c1, c2 = st.columns(2)
        if c1.button("Lire sur la chaîne", type="primary"):
            res = safe(api.verify_receipt, rid)
            if res:
                oc = res["on_chain"]
                if oc.get("anchored"):
                    st.success(f"Ancré on-chain · quota respecté : {oc.get('quota_respected')} · "
                               f"identique à Django : {res['matches_django_record']}")
                else:
                    st.error("Engagement introuvable sur la chaîne.")
                st.json(res)
        if c2.button("Ouvrir l'engagement (audit)"):
            res = safe(api.audit_open, rid)
            if res:
                (st.success if res["opens_commitment"] else st.error)(
                    f"Le témoin privé ouvre l'engagement : {res['opens_commitment']} (source : {res['opening_source']})")
                st.caption("Seul le résultat vrai/faux est renvoyé : le témoin et le sel ne quittent jamais le serveur.")
    st.divider()
    st.markdown("**Automatisation aux frontières (n8n)**")
    url = st.text_input("Webhook n8n",
                        os.getenv("N8N_WEBHOOK_URL", "http://n8n-boundary:5678/webhook/tunisovereign-zk-event"))
    st.caption("Django envoie automatiquement un événement à n8n après chaque exécution de l'agent. "
               "Ce bouton envoie un événement de test.")
    if st.button("Envoyer un événement de test à n8n"):
        import requests
        event = {"event": "agent_execution", "thread_id": f"dashboard-test-{int(time.time())}",
                 "status": "SETTLED", "severity": "CRITICAL", "anomaly_type": "THERMAL_EXCURSION",
                 "node_code": "CN-TUN-FRIDGE-01", "governorate": "Tunis", "approved_units": 500,
                 "max_quota": 8000, "tx_hash": None}
        try:
            r = requests.post(url, json=event, timeout=5)
            (st.success if r.ok else st.error)(f"n8n a répondu HTTP {r.status_code}")
        except Exception as exc:  # noqa: BLE001
            st.error(f"n8n injoignable : {type(exc).__name__}. Le workflow est-il importé et activé ?")


# ---------------------------------------------------------------------------------------------- main
def main():
    st.title("PharmaSovereign-TN : tableau de bord")
    st.caption("Chaîne du froid, anti-fuite des médicaments subventionnés, agent LangGraph et preuve on-chain.")
    if not sidebar_login():
        st.info("Connectez-vous dans la barre latérale (comptes de démonstration créés par `seed_track2`).")
        return
    tab1, tab2, tab3, tab4 = st.tabs(["Carte", "Télémétrie et flux", "Agent", "Blockchain et ZK"])
    with tab1:
        screen_map()
    with tab2:
        screen_telemetry()
    with tab3:
        screen_agent()
    with tab4:
        screen_chain()


main()
