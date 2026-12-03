import base64
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime

import pandas as pd
import plotly.express as px
import streamlit as st
from google import genai
from google.genai import types
from google.genai.errors import APIError
from streamlit_calendar import calendar

# --- CONFIGURAZIONE PAGINA ---
st.set_page_config(
    page_title="Tactical AI Coach",
    page_icon="⚽",
    layout="wide",
    initial_sidebar_state="expanded",
)

CONFIG_FILE = "config.json"


# --- FUNZIONI DI GESTIONE DATI LOCALI & GITHUB ---
def load_data():
    if not os.path.exists(CONFIG_FILE):
        st.error("File config.json non trovato! Crealo nella stessa cartella di app.py.")
        st.stop()
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_data(data):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def sync_json_to_github(data, token, repo, file_path="config.json", branch="main"):
    """Carica e aggiorna config.json sul repository GitHub tramite REST API."""
    api_url = f"https://api.github.com/repos/{repo}/contents/{file_path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Tactical-AI-Coach",
    }

    # 1. Recupera lo SHA attuale del file (se esiste)
    sha = None
    get_req = urllib.request.Request(f"{api_url}?ref={branch}", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(get_req, timeout=15) as resp:
            existing = json.loads(resp.read().decode("utf-8"))
            sha = existing.get("sha")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise RuntimeError(f"Errore lettura GitHub ({e.code}): {e.read().decode('utf-8', errors='ignore')}")

    # 2. Prepara il payload JSON in base64
    json_str = json.dumps(data, indent=2, ensure_ascii=False)
    content_b64 = base64.b64encode(json_str.encode("utf-8")).decode("utf-8")

    payload = {
        "message": f"Aggiornamento {file_path} da Tactical AI Coach ({datetime.now().strftime('%Y-%m-%d %H:%M')})",
        "content": content_b64,
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha

    put_req = urllib.request.Request(
        api_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json"},
        method="PUT",
    )
    try:
        with urllib.request.urlopen(put_req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Errore salvataggio GitHub ({e.code}): {e.read().decode('utf-8', errors='ignore')}")


data = load_data()


# --- STILE CSS DINAMICO (NEON BLUE GLOW) ---
def apply_custom_css(theme):
    bg = theme["bg_color"]
    box_bg = theme["box_bg"]
    border = theme["border_color"]
    glow_px = theme["glow_intensity"]
    glow_op = theme["glow_opacity"]

    hex_c = border.lstrip("#")
    rgb = tuple(int(hex_c[i : i + 2], 16) for i in (0, 2, 4))
    rgba_glow = f"rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, {glow_op})"

    css = f"""
    <style>
        .stApp {{
            background-color: {bg};
            color: #e0f2fe;
        }}
        section[data-testid="stSidebar"] {{
            background-color: {box_bg};
            border-right: 1px solid {border};
        }}

        .neon-box {{
            background-color: {box_bg};
            border: 1.5px solid {border};
            border-radius: 12px;
            padding: 20px;
            margin-bottom: 20px;
            box-shadow: 0 0 {glow_px}px {rgba_glow}, inset 0 0 {int(glow_px / 2)}px rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, 0.1);
            transition: all 0.3s ease;
        }}
        .neon-box:hover {{
            box-shadow: 0 0 {glow_px + 8}px {rgba_glow}, inset 0 0 {int(glow_px / 1.5)}px rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, 0.2);
        }}

        h1, h2, h3 {{
            color: #ffffff !important;
            text-shadow: 0 0 10px {rgba_glow};
        }}

        .stButton > button, .stDownloadButton > button {{
            background-color: transparent;
            color: {border};
            border: 1.5px solid {border};
            border-radius: 8px;
            box-shadow: 0 0 8px {rgba_glow};
            font-weight: 600;
            transition: 0.2s;
        }}
        .stButton > button:hover, .stDownloadButton > button:hover {{
            background-color: {border};
            color: #000000;
            box-shadow: 0 0 18px {rgba_glow};
        }}

        .time-badge {{
            background-color: rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, 0.15);
            border: 1px solid {border};
            color: {border};
            padding: 3px 10px;
            border-radius: 20px;
            font-size: 0.85em;
            font-weight: bold;
            float: right;
        }}
    </style>
    """
    st.markdown(css, unsafe_allow_html=True)


apply_custom_css(data["theme"])


# --- FUNZIONE GENERAZIONE AI ---
def generate_training_session(api_key, session_type, objective, total_duration, include_match, weights):
    client = genai.Client(api_key=api_key)

    active_weights = weights.copy()
    if not include_match:
        active_weights.pop("Partitella Finale", None)

    total_w = sum(active_weights.values())
    if total_w <= 0:
        active_weights = {
            "Riscaldamento & Stretching": 20,
            "Atletica, Forza & Coordinazione": 40,
            "Esercizi Analitici (Non Competitivi)": 40,
        }
        total_w = sum(active_weights.values())

    minutes_breakdown = {
        k: round((v / total_w) * total_duration) for k, v in active_weights.items()
    }

    prompt = f"""
    Sei un preparatore atletico e allenatore di calcio professionista UEFA A.
    Crea una seduta di allenamento dettagliata e pronta per il campo.

    PARAMETRI SEDUTA:
    - Tipologia seduta: {session_type}
    - Obiettivo principale: {objective}
    - Durata totale: {total_duration} minuti
    - Partitella finale inclusa: {"SÌ" if include_match else "NO"}

    RIPARTIZIONE TEMPISTICHE OBBLIGATORIA (rispetta esattamente questi minuti):
    {json.dumps(minutes_breakdown, indent=2, ensure_ascii=False)}

    STRUTTURA RICHIESTA:
    Ogni seduta deve includere:
    1. Riscaldamento & Stretching (mobilità articolare, attivazione e stretching dinamico/statico).
    2. Atletica, Forza & Coordinazione (lavoro fisico mirato al calcio: cambi di direzione, forza funzionale, frequenze).
    3. Esercizi Analitici (Non Competitivi): esercitazioni tecniche/tattiche a secco o senza opposizione attiva per apprendere il gesto/principio dell'obiettivo.
    4. Esercizi Situazionali (Competitivi): esercitazioni con opposizione, punteggio, sfide 1v1, 2v2 o possessi a tema legati all'obiettivo.
    {"5. Partitella Finale: partita a tema con regole specifiche per rinforzare l'obiettivo del giorno." if include_match else ""}

    Per ogni esercizio specifica: Nome esercizio, Minuti, Spazi/Materiale, Descrizione chiara dello svolgimento e Varianti/Focus del mister.
    """

    response_schema = {
        "type": "OBJECT",
        "properties": {
            "titolo_seduta": {"type": "STRING"},
            "focus_generale": {"type": "STRING"},
            "blocchi": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "fase": {"type": "STRING"},
                        "nome_esercizio": {"type": "STRING"},
                        "durata_minuti": {"type": "INTEGER"},
                        "tipologia": {
                            "type": "STRING",
                            "description": "Atletico/Stretching, Non Competitivo, Competitivo, o Partitella",
                        },
                        "spazi_materiale": {"type": "STRING"},
                        "descrizione": {"type": "STRING"},
                        "coaching_points": {"type": "STRING"},
                    },
                    "required": [
                        "fase",
                        "nome_esercizio",
                        "durata_minuti",
                        "tipologia",
                        "spazi_materiale",
                        "descrizione",
                        "coaching_points",
                    ],
                },
            },
        },
        "required": ["titolo_seduta", "focus_generale", "blocchi"],
    }

    models_to_try = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite"]
    last_error = None

    for model_name in models_to_try:
        for attempt in range(3):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=response_schema,
                        temperature=0.7,
                    ),
                )
                return json.loads(response.text)
            except APIError as e:
                last_error = e
                if e.code == 503 and attempt < 2:
                    time.sleep(2**attempt)
                    continue
                break

    raise last_error


# --- LETTURA SECRETS OPZIONALI ---
def get_secret_safe(key, default=""):
    try:
        return st.secrets.get(key, default)
    except Exception:
        return default


default_api_key = get_secret_safe("GEMINI_API_KEY", "")
default_gh_token = get_secret_safe("GITHUB_TOKEN", "")
default_gh_repo = get_secret_safe("GITHUB_REPO", "mirkocare81/training_center")
default_gh_branch = get_secret_safe("GITHUB_BRANCH", "main")


# --- SIDEBAR NAVIGAZIONE, API KEY & GESTIONE JSON ---
with st.sidebar:
    st.markdown("## ⚽ TACTICAL AI")
    st.caption("Match & Training Planner")

    page = st.radio(
        "Navigazione",
        [
            "⚡ Generatore Seduta",
            "📅 Calendario Allenamenti",
            "📊 Riepilogo Obiettivi",
            "⚙️ Pannello Admin",
        ],
    )

    st.divider()
    api_key = st.text_input(
        "🔑 Gemini API Key",
        value=default_api_key,
        type="password",
        help="Inserisci la tua API Key di Google AI Studio oppure configurala in st.secrets['GEMINI_API_KEY']",
    )
    if not api_key:
        st.info("Inserisci la Gemini API Key per generare le sedute con l'IA.")

    st.divider()
    st.markdown("### 💾 Database & JSON")

    # Pulsante principale per aggiornare/salvare il file config.json
    if st.button("🔄 Aggiorna config.json", use_container_width=True, help="Salva lo stato attuale su config.json e sincronizza su GitHub se configurato"):
        save_data(data)
        if default_gh_token and default_gh_repo:
            try:
                sync_json_to_github(data, default_gh_token, default_gh_repo, CONFIG_FILE, default_gh_branch)
                st.success("✅ config.json aggiornato in locale e su GitHub!")
            except Exception as e:
                st.warning(f"Salvato in locale, ma errore GitHub: {e}")
        else:
            st.success("✅ config.json locale aggiornato!")
        st.rerun()

    # Download di backup del JSON aggiornato
    st.download_button(
        label="📥 Scarica backup .json",
        data=json.dumps(data, indent=2, ensure_ascii=False),
        file_name=f"config_backup_{datetime.now().strftime('%Y%m%d_%H%M')}.json",
        mime="application/json",
        use_container_width=True,
    )

    # Opzioni avanzate: ripristino da file .json o credenziali GitHub manuali
    with st.expander("☁️ Ripristina / Sync GitHub"):
        uploaded_json = st.file_uploader("Carica file .json", type=["json"], label_visibility="collapsed")
        if uploaded_json is not None:
            if st.button("📤 Sovrascrivi da file caricato", use_container_width=True):
                try:
                    new_data = json.load(uploaded_json)
                    if "theme" in new_data and "session_weights" in new_data and "sessions" in new_data:
                        save_data(new_data)
                        st.success("✅ Database ripristinato!")
                        st.rerun()
                    else:
                        st.error("Il file JSON non ha la struttura valida di config.json.")
                except Exception as e:
                    st.error(f"Errore lettura JSON: {e}")

        gh_repo_input = st.text_input("Repo GitHub (user/repo)", value=default_gh_repo)
        gh_token_input = st.text_input("GitHub Token", value=default_gh_token, type="password")
        gh_branch_input = st.text_input("Branch", value=default_gh_branch)

        if st.button("☁️ Forza Push su GitHub", use_container_width=True):
            if not gh_token_input or not gh_repo_input:
                st.error("Inserisci Repo e GitHub Token (oppure salvali nei Secrets di Streamlit).")
            else:
                try:
                    save_data(data)
                    sync_json_to_github(data, gh_token_input, gh_repo_input, CONFIG_FILE, gh_branch_input)
                    st.success("✅ config.json pushato su GitHub!")
                except Exception as e:
                    st.error(f"Errore GitHub: {e}")


# ==========================================
# PAGINA 1: GENERATORE SEDUTA
# ==========================================
if page == "⚡ Generatore Seduta":
    st.title("⚡ Generatore Seduta AI")

    with st.container():
        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        col1, col2, col3 = st.columns(3)

        with col1:
            session_date = st.date_input("📅 Data Allenamento", datetime.today())
            session_type = st.selectbox("🎯 Tipo di Seduta", ["Tecnica", "Tattica", "Atletica"])

        with col2:
            available_objs = data["objectives"].get(session_type, [])
            selected_obj = st.selectbox("📌 Obiettivo Principale", available_objs + ["+ Nuovo obiettivo..."])
            if selected_obj == "+ Nuovo obiettivo...":
                custom_obj = st.text_input("Scrivi il nuovo obiettivo:")
                final_obj = custom_obj.strip() if custom_obj and custom_obj.strip() else "Obiettivo Generico"
            else:
                final_obj = selected_obj

        with col3:
            duration = st.number_input(
                "⏱️ Durata Totale (minuti)",
                min_value=45,
                max_value=150,
                value=data["default_duration_minutes"],
                step=5,
            )
            include_match = st.checkbox("🥅 Includi Partitella Finale", value=True)

        generate_btn = st.button("🚀 GENERA SEDUTA CON IA", use_container_width=True)
        st.markdown("</div>", unsafe_allow_html=True)

    if generate_btn:
        if not api_key:
            st.error("⚠️ Inserisci la tua Gemini API Key nella barra laterale prima di generare!")
        else:
            if selected_obj == "+ Nuovo obiettivo..." and final_obj not in data["objectives"].get(session_type, []):
                data["objectives"].setdefault(session_type, []).append(final_obj)
                save_data(data)

            with st.spinner("L'IA sta strutturando esercizi, carichi e tempistiche..."):
                try:
                    generated_plan = generate_training_session(
                        api_key,
                        session_type,
                        final_obj,
                        duration,
                        include_match,
                        data["session_weights"],
                    )
                    st.session_state["current_plan"] = {
                        "date": session_date.strftime("%Y-%m-%d"),
                        "type": session_type,
                        "objective": final_obj,
                        "duration": duration,
                        "include_match": include_match,
                        "plan": generated_plan,
                    }
                except Exception as e:
                    st.error(f"Errore durante la generazione AI: {e}")

    if "current_plan" in st.session_state:
        cp = st.session_state["current_plan"]
        plan = cp["plan"]

        st.markdown(
            f"""
        <div class="neon-box">
            <h2>📋 {plan['titolo_seduta']}</h2>
            <p><strong>Data:</strong> {cp['date']} | <strong>Tipo:</strong> {cp['type']} | <strong>Obiettivo:</strong> {cp['objective']} | <strong>Durata:</strong> {cp['duration']} min</p>
            <p><em>{plan['focus_generale']}</em></p>
        </div>
        """,
            unsafe_allow_html=True,
        )

        for blocco in plan["blocchi"]:
            st.markdown(
                f"""
            <div class="neon-box">
                <span class="time-badge">⏱️ {blocco['durata_minuti']} min | {blocco['tipologia']}</span>
                <h3>{blocco['fase']}: {blocco['nome_esercizio']}</h3>
                <p><strong>📍 Spazi & Materiale:</strong> {blocco['spazi_materiale']}</p>
                <p>{blocco['descrizione']}</p>
                <p style="color: #38bdf8;"><strong>💡 Coaching Points:</strong> {blocco['coaching_points']}</p>
            </div>
            """,
                unsafe_allow_html=True,
            )

        if st.button("💾 SALVA SEDUTA NEL CALENDARIO", use_container_width=True):
            cp_to_save = cp.copy()
            cp_to_save["id"] = f"{cp['date']}_{len(data['sessions']) + 1}_{int(time.time())}"
            data["sessions"].append(cp_to_save)
            save_data(data)
            st.success("✅ Seduta salvata nel calendario! Usa il pulsante nella barra laterale per scaricare o sincronizzare il .json.")


# ==========================================
# PAGINA 2: CALENDARIO ALLENAMENTI
# ==========================================
elif page == "📅 Calendario Allenamenti":
    st.title("📅 Calendario Programmazione")

    events = []
    color_map = {"Tecnica": "#00d4ff", "Tattica": "#3b82f6", "Atletica": "#0ea5e9"}

    for s in data["sessions"]:
        events.append(
            {
                "id": s["id"],
                "title": f"[{s['type'][:3].upper()}] {s['objective']}",
                "start": s["date"],
                "end": s["date"],
                "backgroundColor": color_map.get(s["type"], "#00d4ff"),
                "borderColor": "#ffffff",
                "textColor": "#000000",
            }
        )

    calendar_options = {
        "editable": False,
        "selectable": True,
        "headerToolbar": {
            "left": "today prev,next",
            "center": "title",
            "right": "dayGridMonth,listWeek",
        },
        "initialView": "dayGridMonth",
    }

    col_cal, col_det = st.columns([1.3, 1])

    with col_cal:
        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        cal_state = calendar(events=events, options=calendar_options, key="training_calendar")
        st.markdown("</div>", unsafe_allow_html=True)

    with col_det:
        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        st.subheader("🔍 Dettaglio Giorno")

        selected_date = None
        if cal_state.get("dateClick"):
            selected_date = cal_state["dateClick"]["date"][:10]
        elif cal_state.get("eventClick"):
            selected_date = cal_state["eventClick"]["event"]["start"][:10]

        if selected_date:
            st.markdown(f"**Data selezionata:** `{selected_date}`")
            day_sessions = [s for s in data["sessions"] if s["date"] == selected_date]

            if not day_sessions:
                st.info("Nessuna seduta programmata per questa data.")
            else:
                for ds in day_sessions:
                    with st.expander(
                        f"⚽ {ds['type']} - {ds['objective']} ({ds['duration']} min)", expanded=True
                    ):
                        st.write(f"**Titolo:** {ds['plan']['titolo_seduta']}")
                        for b in ds["plan"]["blocchi"]:
                            st.markdown(
                                f"- **{b['fase']} ({b['durata_minuti']}'):** {b['nome_esercizio']} *({b['tipologia']})*"
                            )
                            st.caption(b["descrizione"])
                        if st.button("🗑️ Elimina seduta", key=f"del_{ds['id']}"):
                            data["sessions"] = [x for x in data["sessions"] if x["id"] != ds["id"]]
                            save_data(data)
                            st.rerun()
        else:
            st.info("👈 Clicca su un giorno o su un evento nel calendario per visualizzare la scheda di allenamento.")
        st.markdown("</div>", unsafe_allow_html=True)


# ==========================================
# PAGINA 3: RIEPILOGO OBIETTIVI
# ==========================================
elif page == "📊 Riepilogo Obiettivi":
    st.title("📊 Analisi & Frequenza Obiettivi")

    if not data["sessions"]:
        st.info("Nessuna seduta salvata finora. Genera e salva il tuo primo allenamento!")
    else:
        df = pd.DataFrame(data["sessions"])

        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown(
                f'<div class="neon-box"><h3>Sedute Totali</h3><h1>{len(df)}</h1></div>',
                unsafe_allow_html=True,
            )
        with c2:
            tot_min = df["duration"].sum()
            st.markdown(
                f'<div class="neon-box"><h3>Minuti Totali</h3><h1>{tot_min} min</h1></div>',
                unsafe_allow_html=True,
            )
        with c3:
            top_obj = df["objective"].mode()[0]
            st.markdown(
                f'<div class="neon-box"><h3>Obiettivo più allenato</h3><h4>{top_obj}</h4></div>',
                unsafe_allow_html=True,
            )

        summary_df = (
            df.groupby(["type", "objective"])
            .agg(
                Volte_Svolto=("id", "count"),
                Minuti_Totali=("duration", "sum"),
                Ultima_Data=("date", "max"),
            )
            .reset_index()
            .sort_values(by="Volte_Svolto", ascending=False)
        )

        col_tab, col_chart = st.columns([1, 1])

        with col_tab:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("📋 Registro Obiettivi Svolti")
            st.dataframe(summary_df, use_container_width=True, hide_index=True)
            st.markdown("</div>", unsafe_allow_html=True)

        with col_chart:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("📈 Distribuzione Lavoro")
            fig = px.bar(
                summary_df,
                x="Volte_Svolto",
                y="objective",
                color="type",
                orientation="h",
                color_discrete_map={
                    "Tecnica": "#00d4ff",
                    "Tattica": "#2563eb",
                    "Atletica": "#38bdf8",
                },
            )
            fig.update_layout(
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                font=dict(color="#e0f2fe"),
                yaxis_title="",
                xaxis_title="Numero di sedute",
            )
            st.plotly_chart(fig, use_container_width=True)
            st.markdown("</div>", unsafe_allow_html=True)


# ==========================================
# PAGINA 4: PANNELLO AMMINISTRATORE
# ==========================================
elif page == "⚙️ Pannello Admin":
    st.title("⚙️ Pannello Amministratore")

    if "admin_auth" not in st.session_state:
        st.session_state["admin_auth"] = False

    if not st.session_state["admin_auth"]:
        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        pwd = st.text_input("Inserisci Password Amministratore (default: admin)", type="password")
        if st.button("Accedi"):
            if pwd == data["admin_password"]:
                st.session_state["admin_auth"] = True
                st.rerun()
            else:
                st.error("Password errata.")
        st.markdown("</div>", unsafe_allow_html=True)
    else:
        col_w, col_g = st.columns(2)

        with col_w:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("⚖️ Peso Percentuale Attività per Seduta")
            st.caption("Regola la ripartizione del tempo totale tra le varie fasi:")

            new_weights = {}
            for k, v in data["session_weights"].items():
                new_weights[k] = st.slider(f"{k} (%)", 0, 60, int(v), step=5)

            tot_pct = sum(new_weights.values())
            if tot_pct != 100:
                st.warning(
                    f"⚠️ La somma attuale è **{tot_pct}%** (consigliato: 100%). L'app riproporzionerà comunque i minuti in automatico."
                )
            else:
                st.success("✅ Somma perfetta: 100%")

            new_def_dur = st.number_input(
                "Durata predefinita seduta (min)",
                45,
                180,
                data["default_duration_minutes"],
                step=5,
            )
            st.markdown("</div>", unsafe_allow_html=True)

        with col_g:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("🎨 Effetti Grafici & Neon Glow")

            new_border = st.color_picker("Colore Bordo e Glow", data["theme"]["border_color"])
            new_bg = st.color_picker("Colore Sfondo Principale", data["theme"]["bg_color"])
            new_box_bg = st.color_picker("Colore Sfondo Box", data["theme"]["box_bg"])
            new_glow_int = st.slider("Raggio Glow (px)", 0, 40, int(data["theme"]["glow_intensity"]))
            new_glow_op = st.slider(
                "Intensità Luminosa Glow",
                0.0,
                1.0,
                float(data["theme"]["glow_opacity"]),
                step=0.05,
            )

            new_pwd = st.text_input("Cambia Password Admin", value=data["admin_password"], type="password")
            st.markdown("</div>", unsafe_allow_html=True)

        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        st.subheader("📚 Gestione Libreria Obiettivi")
        obj_cat = st.selectbox("Categoria da modificare", ["Tecnica", "Tattica", "Atletica"])
        objs_text = st.text_area(
            "Un obiettivo per riga:",
            value="\n".join(data["objectives"].get(obj_cat, [])),
            height=130,
        )
        st.markdown("</div>", unsafe_allow_html=True)

        if st.button("💾 SALVA TUTTE LE IMPOSTAZIONI", use_container_width=True):
            data["session_weights"] = new_weights
            data["default_duration_minutes"] = new_def_dur
            data["theme"]["border_color"] = new_border
            data["theme"]["bg_color"] = new_bg
            data["theme"]["box_bg"] = new_box_bg
            data["theme"]["glow_intensity"] = new_glow_int
            data["theme"]["glow_opacity"] = new_glow_op
            data["admin_password"] = new_pwd
            data["objectives"][obj_cat] = [line.strip() for line in objs_text.split("\n") if line.strip()]

            save_data(data)
            st.success("✅ Impostazioni salvate! Ricaricamento tema in corso...")
            st.rerun()
