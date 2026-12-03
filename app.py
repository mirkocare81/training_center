import base64
import io
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import pandas as pd
import plotly.express as px
import streamlit as st
from google import genai
from google.genai import types
from google.genai.errors import APIError
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from streamlit_calendar import calendar

# --- CONFIGURAZIONE PAGINA ---
st.set_page_config(
    page_title="Mirko Training Center",
    page_icon="⚽",
    layout="wide",
    initial_sidebar_state="expanded",
)

CONFIG_FILE = "config.json"
AUTO_SYNC_INTERVAL_SECONDS = 300  # 5 minuti
MAX_EXERCISE_PER_MONTH = 2  # Mai più di 2 volte al mese

DEFAULT_EXERCISE_POOL = {
    "Riscaldamento & Stretching": [
        "Mobilità articolare dinamica e attivazione neuromuscolare a stazioni",
        "Rondo 4v1 a due tocchi con mobilità anca e caviglia",
        "Andature coordinative con palla e allunghi progressivi",
        "Attivazione core, stabilità bacino e passaggi rasoterra in movimento",
    ],
    "Atletica, Forza & Coordinazione": [
        "Circuito agility con scale, coni, ostacoli bassi e sprint 10m",
        "Forza funzionale a coppie, balzi monopodalici e cambi di direzione",
        "Intermittente navetta 15/15 con palla al piede finale",
        "Potenza aerobica a stazioni con cambi ritmo e decelerazioni controllate",
    ],
    "Esercizi Analitici (Non Competitivi)": [
        "Controllo orientato in avanti, trasmissione e taglio sul tempo",
        "Guida della palla in slalom, finta di corpo e scarico all'esterno",
        "Catena di passaggi a triangolo con rotazione e conclusione di prima",
        "Cross dalla fascia con attacco dell'area su tre zone definite",
    ],
    "Esercizi Situazionali (Competitivi)": [
        "1v1 in corridoio con attacco porticine e transizione immediata",
        "Possesso palla 4v2+2 jolly con obiettivo verticale su mini-porte",
        "3v2 con recupero difensivo e conclusione entro 6 secondi",
        "Situazione 4v4 a tema con pressione sul primo controllo avversario",
    ],
    "Partitella Finale": [
        "Partita a tema 7v7 / 9v9 con gol doppio dopo recupero alto",
        "Partitella libera a campo ridotto con vincolo di due tocchi in zona centrale",
        "Partita a tema con transizioni rapide e portieri attivi nella costruzione",
    ],
}


def get_secret_safe(key, default=""):
    try:
        return st.secrets.get(key, default)
    except Exception:
        return default


def extract_category_age_sort_key(category_label: str) -> tuple:
    """Restituisce una chiave numerica per ordinare le categorie per età crescente."""
    label = (category_label or "").strip()
    low = label.lower()

    m_under = re.search(r"under\s*(\d+)|\bu\s*(\d+)\b", low)
    if m_under:
        u_num = int(m_under.group(1) or m_under.group(2))
        return (0, u_num, label)

    m_year = re.search(r"\b(19\d\d|20\d\d)\b", low)
    if m_year:
        birth_year = int(m_year.group(1))
        est_age = datetime.now().year - birth_year
        return (0, est_age, label)

    if "piccoli amici" in low:
        return (0, 6, label)
    if "primi calci" in low:
        return (0, 8, label)
    if "pulcini" in low:
        return (0, 10, label)
    if "esordienti" in low:
        return (0, 12, label)
    if "giovanissimi" in low:
        return (0, 14, label)
    if "allievi" in low:
        return (0, 16, label)
    if "juniores" in low or "primavera" in low:
        return (0, 19, label)
    if "prima squadra" in low or "seniores" in low:
        return (1, 99, label)

    return (2, 100, label)


def sort_categories_by_age(categories: list) -> list:
    return sorted(categories or [], key=extract_category_age_sort_key)


def infer_age_from_category(category_label: str) -> str:
    if not category_label:
        return "età giovanile/agonistica non specificata"
    m_under = re.search(r"under\s*(\d+)", category_label, re.IGNORECASE)
    if m_under:
        u_num = int(m_under.group(1))
        age_min = max(6, u_num - 1)
        return f"{age_min}-{u_num} anni ({category_label})"
    m_year = re.search(r"\b(19\d\d|20\d\d)\b", category_label)
    if m_year:
        birth_year = int(m_year.group(1))
        est_age = max(6, datetime.now().year - birth_year)
        return f"circa {est_age} anni, annata {birth_year} ({category_label})"
    return category_label


def format_date_it(date_str: str) -> str:
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
        return dt.strftime("%d/%m/%Y")
    except Exception:
        return date_str


def normalize_exercise_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def get_monthly_exercise_counts(
    sessions: list, category: str, year_month: str, exclude_session_id: str | None = None
) -> dict:
    """Conta quante volte ogni esercizio è stato svolto in una data categoria e mese ('YYYY-MM')."""
    counts = {}
    for s in sessions:
        if exclude_session_id and s.get("id") == exclude_session_id:
            continue
        if s.get("category") != category:
            continue
        s_date = str(s.get("date", ""))
        if not s_date.startswith(year_month):
            continue
        blocchi = (s.get("plan") or {}).get("blocchi", [])
        seen_in_session = set()
        for b in blocchi:
            norm = normalize_exercise_name(b.get("nome_esercizio", ""))
            if norm and norm not in seen_in_session:
                seen_in_session.add(norm)
                counts[norm] = counts.get(norm, 0) + 1
    return counts


def find_overused_exercises(
    candidate_session: dict, existing_sessions: list, max_per_month: int = MAX_EXERCISE_PER_MONTH
) -> list:
    """Restituisce l'elenco di esercizi che supererebbero max_per_month utilizzi nello stesso mese."""
    cat = candidate_session.get("category", "")
    ym = str(candidate_session.get("date", ""))[:7]
    if not ym or len(ym) < 7:
        return []

    current_counts = get_monthly_exercise_counts(
        existing_sessions, cat, ym, exclude_session_id=candidate_session.get("id")
    )
    blocchi = (candidate_session.get("plan") or {}).get("blocchi", [])
    overused = []

    session_seen = {}
    for b in blocchi:
        raw_name = (b.get("nome_esercizio") or "").strip()
        norm = normalize_exercise_name(raw_name)
        if not norm:
            continue
        session_seen[norm] = session_seen.get(norm, 0) + 1
        projected_total = current_counts.get(norm, 0) + session_seen[norm]
        if projected_total > max_per_month:
            overused.append(
                {
                    "nome_esercizio": raw_name,
                    "gia_svolti_mese": current_counts.get(norm, 0),
                    "totale_previsto": projected_total,
                    "limite": max_per_month,
                }
            )
    return overused


def find_same_day_sessions(
    existing_sessions: list, category: str, date_str: str, exclude_session_id: str | None = None
) -> list:
    """Restituisce le altre sedute già presenti nello stesso giorno per la categoria indicata."""
    target_date = str(date_str)[:10]
    matches = []
    for s in existing_sessions:
        if exclude_session_id and s.get("id") == exclude_session_id:
            continue
        if s.get("category") == category and str(s.get("date", ""))[:10] == target_date:
            matches.append(s)
    return matches


def get_candidate_exercises_for_block(
    blocco: dict, all_sessions: list, category: str, year_month: str, exclude_session_id: str | None = None
) -> list:
    """Costruisce l'elenco di esercizi candidati per la fase del blocco, indicando quelli già fatti nel mese."""
    fase = (blocco.get("fase") or "").strip()
    base_list = list(DEFAULT_EXERCISE_POOL.get(fase, []))

    for pool_fase, items in DEFAULT_EXERCISE_POOL.items():
        if fase and fase.lower() in pool_fase.lower():
            for it in items:
                if it not in base_list:
                    base_list.append(it)

    for s in all_sessions:
        if s.get("category") != category:
            continue
        for b in (s.get("plan") or {}).get("blocchi", []):
            ex_name = (b.get("nome_esercizio") or "").strip()
            if ex_name and ex_name not in base_list:
                if not fase or (b.get("fase") or "").strip().lower() == fase.lower():
                    base_list.append(ex_name)

    cur_name = (blocco.get("nome_esercizio") or "").strip()
    if cur_name and cur_name not in base_list:
        base_list.insert(0, cur_name)

    counts = get_monthly_exercise_counts(
        all_sessions, category, year_month, exclude_session_id=exclude_session_id
    )
    enriched = []
    for name in base_list:
        used = counts.get(normalize_exercise_name(name), 0)
        enriched.append({"name": name, "used_in_month": used, "available": used < MAX_EXERCISE_PER_MONTH})
    return enriched


def adapt_block_to_headcount(blocco: dict, present_players: int) -> dict:
    """Adatta in tempo reale spazi, gruppi e note operative al numero di ragazzi presenti."""
    b = dict(blocco)
    n = max(1, int(present_players))
    groups_of_4 = max(1, math.ceil(n / 4))
    groups_of_6 = max(1, math.ceil(n / 6))
    pairs = n // 2
    odd_note = " + 1 jolly/rotazione rapida" if n % 2 == 1 else ""

    base_desc = b.get("base_descrizione") or b.get("descrizione", "")
    base_spaces = b.get("base_spazi_materiale") or b.get("spazi_materiale", "")
    base_coach = b.get("base_coaching_points") or b.get("coaching_points", "")

    b["base_descrizione"] = base_desc
    b["base_spazi_materiale"] = base_spaces
    b["base_coaching_points"] = base_coach

    live_tag = (
        f"[Presenti: {n} ragazzi | {pairs} coppie{odd_note} | "
        f"{groups_of_4} gruppi da ~4 / {groups_of_6} gruppi da ~6]"
    )
    b["descrizione"] = f"{base_desc} — {live_tag}"
    b["spazi_materiale"] = f"{base_spaces} | Area/attrezzi tarati su {n} presenti"
    b["coaching_points"] = f"{base_coach} | Gestisci rotazioni e recuperi per {n} giocatori in campo."
    return b


def apply_headcount_to_session_record(session_rec: dict, present_players: int) -> dict:
    """Aggiorna il numero di presenti e ricalcola i blocchi della seduta in tempo reale."""
    updated = dict(session_rec)
    n = max(1, int(present_players))
    updated["present_players"] = n
    plan = dict(updated.get("plan", {}))
    blocchi = [adapt_block_to_headcount(blk, n) for blk in plan.get("blocchi", [])]
    plan["blocchi"] = blocchi
    updated["plan"] = plan
    return updated


def upsert_session_in_data(data_obj: dict, session_rec: dict) -> dict:
    """Salva o aggiorna la seduta in data_obj['sessions'] e persiste su disco."""
    rec = dict(session_rec)
    if not rec.get("id"):
        rec["id"] = f"{rec.get('date', 'nodate')}_{int(time.time() * 1000)}"
    sessions = list(data_obj.get("sessions", []))
    replaced = False
    new_sessions = []
    for s in sessions:
        if s.get("id") == rec["id"]:
            new_sessions.append(rec)
            replaced = True
        else:
            new_sessions.append(s)
    if not replaced:
        new_sessions.append(rec)
    data_obj["sessions"] = new_sessions
    save_data(data_obj)
    return rec


# --- FUNZIONI DI GESTIONE DATI LOCALI & GITHUB ---
def load_data():
    if not os.path.exists(CONFIG_FILE):
        st.error("File config.json non trovato! Crealo nella stessa cartella di app.py.")
        st.stop()
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        loaded = json.load(f)

    loaded.setdefault("admin_password", "admin")
    loaded.setdefault("gemini_api_key", "")
    loaded.setdefault("auto_github_sync", False)
    loaded.setdefault("github_repo", get_secret_safe("GITHUB_REPO", ""))
    loaded.setdefault("github_branch", get_secret_safe("GITHUB_BRANCH", "main"))
    loaded.setdefault("github_token", "")
    loaded.setdefault("default_duration_minutes", 90)
    loaded.setdefault("default_present_players", 18)
    loaded.setdefault(
        "theme",
        {
            "bg_color": "#050508",
            "box_bg": "#0a0d16",
            "border_color": "#00d4ff",
            "glow_intensity": 15,
            "glow_opacity": 0.45,
        },
    )
    loaded.setdefault(
        "session_weights",
        {
            "Riscaldamento & Stretching": 15,
            "Atletica, Forza & Coordinazione": 25,
            "Esercizi Analitici (Non Competitivi)": 20,
            "Esercizi Situazionali (Competitivi)": 25,
            "Partitella Finale": 15,
        },
    )
    loaded.setdefault(
        "categories",
        [
            "Under 15 - 2012",
            "Under 16 - 2011",
            "Under 17 - 2010",
            "Under 18 - 2009",
            "Juniores",
            "Prima Squadra",
        ],
    )
    loaded["categories"] = sort_categories_by_age(loaded["categories"])
    loaded.setdefault("seasons", ["2025/2026", "2026/2027", "2027/2028"])
    loaded.setdefault(
        "active_context",
        {
            "category": loaded["categories"][0] if loaded["categories"] else "Under 16 - 2011",
            "season": "2026/2027" if "2026/2027" in loaded["seasons"] else loaded["seasons"][0],
        },
    )
    loaded.setdefault(
        "objectives",
        {
            "Tecnica": [
                "Controllo orientato e trasmissione",
                "Conduzione e dribbling 1v1",
                "Tiro in porta e finalizzazione",
                "Gioco aereo e colpo di testa",
            ],
            "Tattica": [
                "Costruzione dal basso",
                "Gegenpressing e riaggressione immediata",
                "Transizioni offensive rapide",
                "Fase di non possesso e compattezza tra le linee",
            ],
            "Atletica": [
                "Resistenza aerobica e potenza",
                "Rapidità e cambi di direzione",
                "Forza esplosiva e propriocettiva",
            ],
        },
    )
    loaded.setdefault("focus_items", [])
    loaded.setdefault("sessions", [])
    return loaded


def save_data(data_obj):
    data_obj["categories"] = sort_categories_by_age(data_obj.get("categories", []))
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(data_obj, f, indent=2, ensure_ascii=False)


def sync_json_to_github(data_obj, token, repo, file_path="config.json", branch="main"):
    if not token or not repo:
        raise ValueError("Token o repository GitHub mancanti.")

    api_url = f"https://api.github.com/repos/{repo}/contents/{file_path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Mirko-Training-Center",
    }

    sha = None
    get_req = urllib.request.Request(f"{api_url}?ref={branch}", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(get_req, timeout=15) as resp:
            existing = json.loads(resp.read().decode("utf-8"))
            sha = existing.get("sha")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise RuntimeError(
                f"Errore lettura GitHub ({e.code}): {e.read().decode('utf-8', errors='ignore')}"
            )

    json_str = json.dumps(data_obj, indent=2, ensure_ascii=False)
    content_b64 = base64.b64encode(json_str.encode("utf-8")).decode("utf-8")

    payload = {
        "message": f"Auto-sync {file_path} da Mirko Training Center ({datetime.now().strftime('%d/%m/%Y %H:%M:%S')})",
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
        raise RuntimeError(
            f"Errore salvataggio GitHub ({e.code}): {e.read().decode('utf-8', errors='ignore')}"
        )


def build_sessions_pdf(session_records: list, title_banner: str = "MIRKO TRAINING CENTER") -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "CustomTitle",
        parent=styles["Heading1"],
        fontSize=16,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=6,
    )
    h2_style = ParagraphStyle(
        "CustomH2",
        parent=styles["Heading2"],
        fontSize=12,
        textColor=colors.HexColor("#0284c7"),
        spaceBefore=10,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "CustomBody",
        parent=styles["Normal"],
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#1e293b"),
    )

    story = [Paragraph(title_banner, title_style), Spacer(1, 8)]

    def esc(txt):
        return str(txt or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    for idx, s in enumerate(session_records):
        plan = s.get("plan", {})
        meta_line = (
            f"<b>Data:</b> {esc(format_date_it(s.get('date', '')))} | "
            f"<b>Categoria:</b> {esc(s.get('category', '-'))} | "
            f"<b>Stagione:</b> {esc(s.get('season', '-'))} | "
            f"<b>Presenti:</b> {esc(s.get('present_players', '-'))} | "
            f"<b>Tipo:</b> {esc(s.get('type', '-'))} | "
            f"<b>Durata:</b> {esc(s.get('duration', '-'))} min"
        )
        story.append(
            Paragraph(
                f"{idx + 1}. {esc(plan.get('titolo_seduta', s.get('objective', 'Seduta')))}",
                h2_style,
            )
        )
        story.append(Paragraph(f"<b>Obiettivo:</b> {esc(s.get('objective', '-'))}", body_style))
        if s.get("focus"):
            story.append(Paragraph(f"<b>Focus:</b> {esc(s.get('focus'))}", body_style))
        story.append(Paragraph(meta_line, body_style))
        if plan.get("focus_generale"):
            story.append(Spacer(1, 4))
            story.append(Paragraph(f"<i>{esc(plan.get('focus_generale'))}</i>", body_style))
        story.append(Spacer(1, 6))

        rows = [["Fase / Min", "Esercizio", "Spazi & Materiali", "Svolgimento & Coaching"]]
        for b in plan.get("blocchi", []):
            fase_txt = (
                f"{esc(b.get('fase', ''))}\n"
                f"({esc(b.get('durata_minuti', 0))} min - {esc(b.get('tipologia', ''))})"
            )
            nome_txt = f"<b>{esc(b.get('nome_esercizio', ''))}</b>"
            spazi_txt = esc(b.get("spazi_materiale", ""))
            svolg_txt = (
                f"{esc(b.get('descrizione', ''))}"
                f"<br/><b>Coaching:</b> {esc(b.get('coaching_points', ''))}"
            )
            rows.append(
                [
                    Paragraph(fase_txt, body_style),
                    Paragraph(nome_txt, body_style),
                    Paragraph(spazi_txt, body_style),
                    Paragraph(svolg_txt, body_style),
                ]
            )

        tbl = Table(rows, colWidths=[105, 115, 105, 198], repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 9),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                    ("PADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(tbl)
        story.append(Spacer(1, 14))

    doc.build(story)
    buf.seek(0)
    return buf.getvalue()


data = load_data()

effective_gh_token = data.get("github_token") or get_secret_safe("GITHUB_TOKEN", "")
effective_gh_repo = data.get("github_repo") or get_secret_safe("GITHUB_REPO", "")
effective_gh_branch = data.get("github_branch") or get_secret_safe("GITHUB_BRANCH", "main")
effective_gemini_key = data.get("gemini_api_key") or get_secret_safe("GEMINI_API_KEY", "")


# --- AUTO-SYNC OGNI 5 MINUTI ---
if "last_gh_sync_ts" not in st.session_state:
    st.session_state["last_gh_sync_ts"] = time.time()
if "last_gh_sync_status" not in st.session_state:
    st.session_state["last_gh_sync_status"] = "In attesa"

if data.get("auto_github_sync") and effective_gh_token and effective_gh_repo:
    now_ts = time.time()
    if now_ts - st.session_state["last_gh_sync_ts"] >= AUTO_SYNC_INTERVAL_SECONDS:
        try:
            save_data(data)
            sync_json_to_github(
                data,
                effective_gh_token,
                effective_gh_repo,
                CONFIG_FILE,
                effective_gh_branch,
            )
            st.session_state["last_gh_sync_ts"] = now_ts
            st.session_state["last_gh_sync_status"] = f"OK ({datetime.now().strftime('%H:%M:%S')})"
        except Exception as e:
            st.session_state["last_gh_sync_ts"] = now_ts
            st.session_state["last_gh_sync_status"] = f"Errore: {e}"


# --- STILE CSS DINAMICO (NEON BLUE GLOW + CALENDARIO A CAPO) ---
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

        /* Adattamento e a-capo completo delle scritte nelle caselle del calendario */
        .fc .fc-daygrid-event,
        .fc .fc-event {{
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: clip !important;
            height: auto !important;
            line-height: 1.25 !important;
            padding: 4px 6px !important;
            margin-bottom: 3px !important;
            border-radius: 6px !important;
        }}
        .fc .fc-event-title,
        .fc .fc-event-main,
        .fc .fc-daygrid-event-harness,
        .fc .fc-list-event-title a {{
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: clip !important;
            word-break: break-word !important;
            overflow-wrap: anywhere !important;
            display: block !important;
        }}
        .fc .fc-daygrid-day-frame {{
            min-height: 92px !important;
        }}
    </style>
    """
    st.markdown(css, unsafe_allow_html=True)


apply_custom_css(data["theme"])


# --- FUNZIONE GENERAZIONE AI CON CONTROLLO MAX 2 VOLTE / MESE ---
def generate_training_session(
    api_key,
    session_type,
    objective,
    focus,
    category,
    season,
    present_players,
    total_duration,
    include_match,
    weights,
    existing_sessions,
    session_date_str,
):
    client = genai.Client(api_key=api_key)
    age_profile = infer_age_from_category(category)
    ym = str(session_date_str)[:7]
    monthly_counts = get_monthly_exercise_counts(existing_sessions, category, ym)
    forbidden_exercises = [
        name for name, cnt in monthly_counts.items() if cnt >= MAX_EXERCISE_PER_MONTH
    ]
    caution_exercises = [
        f"{name} (già svolto {cnt}/{MAX_EXERCISE_PER_MONTH} volte nel mese)"
        for name, cnt in monthly_counts.items()
        if 0 < cnt < MAX_EXERCISE_PER_MONTH
    ]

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
    Sei un preparatore atletico e allenatore di calcio professionista UEFA A / settore giovanile.
    Crea una seduta di allenamento dettagliata, sicura e adeguata all'età dei giocatori e al numero di presenti.

    CONTESTO SQUADRA, ETÀ E PRESENTI:
    - Categoria / Annata: {category}
    - Fascia d'età stimata dei giocatori: {age_profile}
    - Stagione sportiva: {season}
    - Mese di riferimento seduta: {ym}
    - Numero di giocatori presenti oggi: {present_players}
    Dimensiona gruppi, spazi, recuperi, rotazioni e intensità su {present_players} giocatori presenti e sull'età {age_profile}.

    REGOLA ANTI-RIPETIZIONE MENSILE (MASSIMO {MAX_EXERCISE_PER_MONTH} VOLTE AL MESE PER ESERCIZIO):
    - Nessun esercizio (nome_esercizio) può essere ripetuto più di {MAX_EXERCISE_PER_MONTH} volte nello stesso mese ({ym}) per la categoria {category}, né duplicato all'interno della stessa seduta.
    - Esercizi già svolti {MAX_EXERCISE_PER_MONTH} volte nel mese {ym} (VIETATI, non usarli):
      {json.dumps(forbidden_exercises, ensure_ascii=False) if forbidden_exercises else "Nessuno"}
    - Esercizi già svolti 1 volta nel mese {ym} (usabili al massimo ancora 1 sola volta):
      {json.dumps(caution_exercises, ensure_ascii=False) if caution_exercises else "Nessuno"}

    PARAMETRI SEDUTA:
    - Tipologia seduta: {session_type}
    - Obiettivo principale: {objective}
    - Focus specifico: {focus or "Coerente con l'obiettivo e la categoria"}
    - Durata totale: {total_duration} minuti
    - Partitella finale inclusa: {"SÌ" if include_match else "NO"}

    RIPARTIZIONE TEMPISTICHE OBBLIGATORIA (rispetta esattamente questi minuti):
    {json.dumps(minutes_breakdown, indent=2, ensure_ascii=False)}

    STRUTTURA OBBLIGATORIA DELLA SEDUTA:
    1. Riscaldamento & Stretching (mobilità articolare, attivazione e stretching dinamico/mobilizzazione).
    2. Atletica, Forza & Coordinazione (lavoro fisico e coordinativo mirato al calcio e idoneo all'età {age_profile}).
    3. Esercizi Analitici (Non Competitivi): esercitazioni senza opposizione attiva per apprendere il gesto o il principio dell'obiettivo.
    4. Esercizi Situazionali (Competitivi): esercitazioni con opposizione, punteggio, sfide 1v1, 2v2, possessi o situazioni a tema legati all'obiettivo.
    {"5. Partitella Finale: partita a tema con regole specifiche per rinforzare l'obiettivo del giorno." if include_match else ""}

    Per ogni blocco specifica: fase, nome_esercizio, durata_minuti, tipologia, spazi_materiale, descrizione chiara dello svolgimento e coaching_points adatti all'età e ai {present_players} presenti.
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
                parsed = json.loads(response.text)
                parsed["blocchi"] = [
                    adapt_block_to_headcount(blk, present_players)
                    for blk in parsed.get("blocchi", [])
                ]
                return parsed
            except APIError as e:
                last_error = e
                if e.code == 503 and attempt < 2:
                    time.sleep(2**attempt)
                    continue
                break

    raise last_error


# --- STATO LANDING FILTER & NAVIGAZIONE ---
if "landing_confirmed" not in st.session_state:
    st.session_state["landing_confirmed"] = False
if "nav_page" not in st.session_state:
    st.session_state["nav_page"] = "🏠 Home"

ALL_PAGES = [
    "🏠 Home",
    "⚡ Generatore Seduta",
    "📅 Calendario Allenamenti",
    "📊 Riepilogo Obiettivi",
    "⚙️ Pannello Admin",
]

with st.sidebar:
    st.markdown("## ⚽ MIRKO TRAINING")
    st.caption("Training & Match Planner")

    if not st.session_state["landing_confirmed"]:
        st.info("Seleziona Categoria e Stagione nella Home e clicca **VAI ALL'ALLENAMENTO**.")
        page = "🏠 Home"
    else:
        selected_nav = st.radio(
            "Navigazione",
            ALL_PAGES,
            index=ALL_PAGES.index(st.session_state["nav_page"])
            if st.session_state["nav_page"] in ALL_PAGES
            else 0,
        )
        if selected_nav != st.session_state["nav_page"]:
            st.session_state["nav_page"] = selected_nav
            st.rerun()
        page = st.session_state["nav_page"]

        st.divider()
        cur_cat = data["active_context"].get("category", "-")
        cur_sea = data["active_context"].get("season", "-")
        cat_sessions_count = len(
            [s for s in data["sessions"] if s.get("category", cur_cat) == cur_cat]
        )
        st.caption(f"Annata attiva: **{cur_cat}**")
        st.caption(f"Stagione: **{cur_sea}**")
        st.caption(f"Sedute annata: **{cat_sessions_count}**")
        if st.button("🔀 Cambia Annata (Landing)", use_container_width=True):
            st.session_state["landing_confirmed"] = False
            st.session_state["nav_page"] = "🏠 Home"
            st.rerun()


sorted_categories = sort_categories_by_age(data.get("categories") or ["Under 16 - 2011"])
active_cat = data["active_context"].get("category", sorted_categories[0])
if active_cat not in sorted_categories and sorted_categories:
    active_cat = sorted_categories[0]

active_sea = data["active_context"].get(
    "season", data["seasons"][0] if data["seasons"] else "2026/2027"
)

# Sedute isolate esclusivamente alla categoria/annata attiva
category_sessions = [
    s for s in data["sessions"] if s.get("category", active_cat) == active_cat
]


# ==========================================
# PAGINA 0: LANDING PAGE FILTRO (ORDINATA PER ETÀ)
# ==========================================
if page == "🏠 Home":
    st.title("Mirko Training Center")
    st.caption("Landing Page di accesso — Seleziona Annata (ordinata per età) e Stagione prima di entrare.")

    st.markdown('<div class="neon-box">', unsafe_allow_html=True)
    st.subheader("Filtro Squadra")

    categories_list = sorted_categories
    seasons_list = data.get("seasons") or ["2026/2027"]

    cat_idx = categories_list.index(active_cat) if active_cat in categories_list else 0
    sea_idx = seasons_list.index(active_sea) if active_sea in seasons_list else 0

    c1, c2 = st.columns(2)
    with c1:
        home_category = st.selectbox("Categoria / Annata (ordine per età)", categories_list, index=cat_idx)
    with c2:
        home_season = st.selectbox("Stagione", seasons_list, index=sea_idx)

    age_info = infer_age_from_category(home_category)
    st.info(
        f"Età stimata per l'IA: **{age_info}** — Verranno mostrate solo le sedute di **{home_category}**."
    )

    if st.button("VAI ALL'ALLENAMENTO", use_container_width=True):
        data["active_context"]["category"] = home_category
        data["active_context"]["season"] = home_season
        save_data(data)
        st.session_state["landing_confirmed"] = True
        st.session_state["nav_page"] = "⚡ Generatore Seduta"
        st.rerun()

    st.markdown("</div>", unsafe_allow_html=True)

    preview_sessions = [
        s for s in data["sessions"] if s.get("category", home_category) == home_category
    ]
    m1, m2, m3 = st.columns(3)
    with m1:
        st.markdown(
            f'<div class="neon-box"><h3>Sedute {home_category}</h3><h1>{len(preview_sessions)}</h1></div>',
            unsafe_allow_html=True,
        )
    with m2:
        min_cat = sum(int(x.get("duration", 0)) for x in preview_sessions)
        st.markdown(
            f'<div class="neon-box"><h3>Minuti Totali Annata</h3><h1>{min_cat} min</h1></div>',
            unsafe_allow_html=True,
        )
    with m3:
        st.markdown(
            f'<div class="neon-box"><h3>Stagione Selezionata</h3><h4>{home_season}</h4></div>',
            unsafe_allow_html=True,
        )


# ==========================================
# PAGINA 1: GENERATORE SEDUTA
# ==========================================
elif page == "⚡ Generatore Seduta":
    st.title(f"⚡ Generatore Seduta AI — {active_cat}")

    if "live_present_players" not in st.session_state:
        st.session_state["live_present_players"] = int(data.get("default_present_players", 18))

    with st.container():
        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        col1, col2, col3 = st.columns(3)

        with col1:
            session_date = st.date_input("Data Allenamento", datetime.today())
            session_type = st.selectbox("Tipo di Seduta", ["Tecnica", "Tattica", "Atletica"])

        with col2:
            available_objs = data["objectives"].get(session_type, [])
            selected_obj = st.selectbox(
                "Obiettivo Principale", available_objs + ["+ Nuovo obiettivo..."]
            )
            if selected_obj == "+ Nuovo obiettivo...":
                custom_obj = st.text_input("Scrivi il nuovo obiettivo:")
                final_obj = (
                    custom_obj.strip() if custom_obj and custom_obj.strip() else "Obiettivo Generico"
                )
            else:
                final_obj = selected_obj

            focus_options = [f.get("focus", "") for f in data.get("focus_items", []) if f.get("focus")]
            if not focus_options:
                focus_options = [
                    "Intensità elevata e precisione tecnica",
                    "Lettura preventiva dello spazio",
                    "Qualità del primo controllo e velocità di esecuzione",
                ]
            selected_focus = st.selectbox("Focus Seduta", focus_options + ["+ Nuovo focus..."])
            if selected_focus == "+ Nuovo focus...":
                custom_focus = st.text_input("Scrivi il focus della seduta:")
                final_focus = custom_focus.strip() if custom_focus else ""
            else:
                final_focus = selected_focus

        with col3:
            st.markdown(f"**Annata:** {active_cat} | **Stagione:** {active_sea}")
            st.caption(f"Età stimata: {infer_age_from_category(active_cat)}")
            duration = st.number_input(
                "Durata Totale (minuti)",
                min_value=45,
                max_value=150,
                value=data["default_duration_minutes"],
                step=5,
            )
            include_match = st.checkbox("Includi Partitella Finale", value=True)

        st.divider()
        st.subheader("👥 Presenze in Tempo Reale (aggiorna attività all'istante)")
        p_col1, p_col2, p_col3 = st.columns([1, 1, 2])
        with p_col1:
            if st.button("➖", use_container_width=True, key="dec_present_gen"):
                st.session_state["live_present_players"] = max(
                    1, st.session_state["live_present_players"] - 1
                )
        with p_col2:
            if st.button("➕", use_container_width=True, key="inc_present_gen"):
                st.session_state["live_present_players"] = min(
                    45, st.session_state["live_present_players"] + 1
                )
        with p_col3:
            present_count = st.number_input(
                "Ragazzi presenti oggi",
                min_value=1,
                max_value=45,
                value=st.session_state["live_present_players"],
                step=1,
                key="num_present_gen",
            )
            st.session_state["live_present_players"] = int(present_count)

        if "current_plan" in st.session_state:
            st.session_state["current_plan"] = apply_headcount_to_session_record(
                st.session_state["current_plan"], st.session_state["live_present_players"]
            )

        generate_btn = st.button("🚀 GENERA SEDUTA CON IA", use_container_width=True)
        st.markdown("</div>", unsafe_allow_html=True)

    if generate_btn:
        if not effective_gemini_key:
            st.error(
                "⚠️ Gemini API Key non impostata! Vai in **⚙️ Pannello Admin** per inserirla oppure configurala nei Secrets."
            )
        else:
            if selected_obj == "+ Nuovo obiettivo..." and final_obj not in data["objectives"].get(
                session_type, []
            ):
                data["objectives"].setdefault(session_type, []).append(final_obj)
            if selected_focus == "+ Nuovo focus..." and final_focus:
                data.setdefault("focus_items", []).append(
                    {"type": session_type, "objective": final_obj, "focus": final_focus}
                )
            data["default_present_players"] = st.session_state["live_present_players"]
            save_data(data)

            with st.spinner("L'IA sta strutturando, salvando e verificando la seduta..."):
                try:
                    generated_plan = generate_training_session(
                        effective_gemini_key,
                        session_type,
                        final_obj,
                        final_focus,
                        active_cat,
                        active_sea,
                        st.session_state["live_present_players"],
                        duration,
                        include_match,
                        data["session_weights"],
                        data["sessions"],
                        session_date.strftime("%Y-%m-%d"),
                    )
                    date_iso = session_date.strftime("%Y-%m-%d")
                    existing_id = (
                        st.session_state["current_plan"].get("id")
                        if "current_plan" in st.session_state
                        else None
                    )
                    draft_record = {
                        "id": existing_id
                        or f"{date_iso}_{len(data['sessions']) + 1}_{int(time.time())}",
                        "date": date_iso,
                        "category": active_cat,
                        "season": active_sea,
                        "present_players": st.session_state["live_present_players"],
                        "type": session_type,
                        "objective": final_obj,
                        "focus": final_focus,
                        "duration": duration,
                        "include_match": include_match,
                        "status": "proposta_ai",
                        "plan": generated_plan,
                    }
                    saved_rec = upsert_session_in_data(data, draft_record)
                    st.session_state["current_plan"] = saved_rec
                    st.toast("💾 Attività generate dall'IA salvate in config.json!", icon="✅")
                except Exception as e:
                    st.error(f"Errore durante la generazione AI: {e}")

    if "current_plan" in st.session_state:
        cp = st.session_state["current_plan"]
        plan = cp["plan"]
        blocchi = plan.get("blocchi", [])

        # Verifica sedute già presenti nello stesso giorno per l'annata attiva
        same_day_others = find_same_day_sessions(
            data["sessions"], active_cat, cp["date"], exclude_session_id=cp.get("id")
        )
        if same_day_others:
            other_labels = ", ".join(
                [
                    f"**{x.get('type', 'Seduta')} — {x.get('objective', '')}** ({x.get('status', 'salvata')})"
                    for x in same_day_others
                ]
            )
            st.warning(
                f"📅 Attenzione: per **{active_cat}** il **{format_date_it(cp['date'])}** risulta già una seduta nel calendario ({other_labels}). "
                "Cambia data della seduta o gestisci quella esistente prima di programmarne un'altra."
            )

        # Verifica limite mensile (max 2 volte al mese per esercizio)
        candidate_for_check = {**cp, "category": active_cat}
        overused_list = find_overused_exercises(
            candidate_for_check, data["sessions"], MAX_EXERCISE_PER_MONTH
        )

        st.markdown(
            f"""
        <div class="neon-box">
            <h2>📋 {plan['titolo_seduta']}</h2>
            <p><strong>Data:</strong> {format_date_it(cp['date'])} | <strong>Annata:</strong> {cp.get('category', active_cat)} | <strong>Stagione:</strong> {cp.get('season', active_sea)} | <strong>Presenti:</strong> {cp.get('present_players', st.session_state['live_present_players'])} | <strong>Tipo:</strong> {cp['type']} | <strong>Durata:</strong> {cp['duration']} min | <strong>Stato:</strong> {cp.get('status', 'proposta_ai')}</p>
            <p><strong>Obiettivo:</strong> {cp['objective']}</p>
            <p><em>{plan['focus_generale']}</em></p>
        </div>
        """,
            unsafe_allow_html=True,
        )

        if overused_list:
            msg_items = ", ".join(
                [
                    f"**{item['nome_esercizio']}** ({item['gia_svolti_mese']}/{item['limite']} già svolti nel mese)"
                    for item in overused_list
                ]
            )
            st.warning(
                f"⚠️ Limite mensile ({MAX_EXERCISE_PER_MONTH} volte/mese) superato per: {msg_items}. "
                "Usa il menu a discesa qui sotto per sostituire l'esercizio con uno disponibile."
            )

        # --- MENU A DISCESA PER CAMBIARE UNO DEGLI ESERCIZI ---
        if blocchi:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("🔄 Sostituisci un Esercizio della Seduta Proposta")
            block_labels = [
                f"{idx + 1}. {b.get('fase', 'Blocco')} — {b.get('nome_esercizio', '')} ({b.get('durata_minuti', 0)}')"
                for idx, b in enumerate(blocchi)
            ]
            selected_block_idx = st.selectbox(
                "Scegli l'esercizio da cambiare",
                options=list(range(len(blocchi))),
                format_func=lambda i: block_labels[i],
                key="swap_block_selector",
            )
            target_block = blocchi[selected_block_idx]
            ym_cp = str(cp.get("date", ""))[:7]

            candidates = get_candidate_exercises_for_block(
                target_block,
                data["sessions"],
                active_cat,
                ym_cp,
                exclude_session_id=cp.get("id"),
            )
            cand_names = [c["name"] for c in candidates] + ["✍️ Inserisci esercizio personalizzato..."]
            cand_meta = {c["name"]: c["used_in_month"] for c in candidates}

            chosen_replacement = st.selectbox(
                "Seleziona nuovo esercizio (controllo max 2 volte/mese)",
                options=cand_names,
                format_func=lambda opt: (
                    f"{opt} [già fatto {cand_meta[opt]}/{MAX_EXERCISE_PER_MONTH} volte nel mese]"
                    if opt in cand_meta
                    else opt
                ),
                key="swap_replacement_selector",
            )

            custom_replacement_name = ""
            if chosen_replacement == "✍️ Inserisci esercizio personalizzato...":
                custom_replacement_name = st.text_input(
                    "Nome del nuovo esercizio",
                    placeholder="es. Rondo 5v2 con cambio lato su segnale visivo",
                    key="swap_custom_name_input",
                )

            final_replacement_name = (
                custom_replacement_name.strip()
                if chosen_replacement == "✍️ Inserisci esercizio personalizzato..."
                else chosen_replacement
            )

            if final_replacement_name:
                counts_map = get_monthly_exercise_counts(
                    data["sessions"], active_cat, ym_cp, exclude_session_id=cp.get("id")
                )
                already_used = counts_map.get(normalize_exercise_name(final_replacement_name), 0)
                other_same_session = sum(
                    1
                    for j, b in enumerate(blocchi)
                    if j != selected_block_idx
                    and normalize_exercise_name(b.get("nome_esercizio", ""))
                    == normalize_exercise_name(final_replacement_name)
                )
                projected_uses = already_used + other_same_session + 1

                if projected_uses > MAX_EXERCISE_PER_MONTH:
                    st.error(
                        f"⛔ Non selezionabile: **'{final_replacement_name}'** risulterebbe usato **{projected_uses} volte** nel mese {ym_cp} (limite massimo: {MAX_EXERCISE_PER_MONTH})."
                    )
                else:
                    st.success(
                        f"✅ Disponibile: **'{final_replacement_name}'** sarà a **{projected_uses}/{MAX_EXERCISE_PER_MONTH}** utilizzi nel mese {ym_cp}."
                    )
                    if st.button("🔁 Applica e Salva Cambio Esercizio", use_container_width=True):
                        updated_block = dict(target_block)
                        updated_block["nome_esercizio"] = final_replacement_name
                        updated_block["base_descrizione"] = (
                            f"Esercizio aggiornato per l'obiettivo '{cp['objective']}': {final_replacement_name}."
                        )
                        updated_block["base_coaching_points"] = (
                            f"Mantieni ritmo, qualità esecutiva e attenzione sull'obiettivo '{cp['objective']}'."
                        )
                        updated_block = adapt_block_to_headcount(
                            updated_block, st.session_state["live_present_players"]
                        )

                        new_blocchi = list(blocchi)
                        new_blocchi[selected_block_idx] = updated_block
                        cp_updated = {**cp, "plan": {**plan, "blocchi": new_blocchi}}
                        saved_cp = upsert_session_in_data(data, cp_updated)
                        st.session_state["current_plan"] = saved_cp
                        st.success("✅ Esercizio sostituito e salvato!")
                        st.rerun()

            st.markdown("</div>", unsafe_allow_html=True)

        for blocco in blocchi:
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

        act1, act2 = st.columns(2)
        with act1:
            if st.button("✅ CONFERMA E SALVA NEL CALENDARIO", use_container_width=True):
                cp_to_save = cp.copy()
                cp_to_save["category"] = active_cat
                cp_to_save["season"] = active_sea
                cp_to_save["present_players"] = st.session_state["live_present_players"]

                same_day_conflicts = find_same_day_sessions(
                    data["sessions"],
                    active_cat,
                    cp_to_save["date"],
                    exclude_session_id=cp_to_save.get("id"),
                )
                check_viol = find_overused_exercises(
                    cp_to_save, data["sessions"], MAX_EXERCISE_PER_MONTH
                )

                if same_day_conflicts:
                    st.error(
                        f"⛔ Conferma bloccata: per **{active_cat}** esiste già un'altra seduta programmata il **{format_date_it(cp_to_save['date'])}**."
                    )
                elif check_viol:
                    viol_names = ", ".join([v["nome_esercizio"] for v in check_viol])
                    st.error(
                        f"⛔ Conferma bloccata: gli esercizi ({viol_names}) supererebbero il limite di {MAX_EXERCISE_PER_MONTH} volte al mese."
                    )
                else:
                    cp_to_save["status"] = "programmata"
                    saved_confirmed = upsert_session_in_data(data, cp_to_save)
                    st.session_state["current_plan"] = saved_confirmed
                    st.success(f"✅ Seduta confermata e salvata nel calendario per {active_cat}!")
                    st.rerun()
        with act2:
            pdf_single = build_sessions_pdf(
                [cp], title_banner=f"MIRKO TRAINING CENTER - {active_cat}"
            )
            st.download_button(
                label="📄 SCARICA SEDUTA IN PDF",
                data=pdf_single,
                file_name=f"seduta_{cp['date']}_{cp['type'].lower()}.pdf",
                mime="application/pdf",
                use_container_width=True,
            )


# ==========================================
# PAGINA 2: CALENDARIO ALLENAMENTI (ISOLATO PER ANNATA)
# ==========================================
elif page == "📅 Calendario Allenamenti":
    st.title(f"📅 Calendario Programmazione — {active_cat}")

    if category_sessions:
        pdf_all = build_sessions_pdf(
            category_sessions, title_banner=f"MIRKO TRAINING CENTER - {active_cat}"
        )
        st.download_button(
            label=f"📄 SCARICA TUTTE LE SEDUTE ({active_cat}) IN PDF",
            data=pdf_all,
            file_name=f"sedute_{active_cat.replace(' ', '_')}_{datetime.now().strftime('%d%m%Y')}.pdf",
            mime="application/pdf",
        )

    events = []
    color_map = {"Tecnica": "#00d4ff", "Tattica": "#3b82f6", "Atletica": "#0ea5e9"}

    for s in category_sessions:
        st_tag = " [BOZZA]" if s.get("status") == "proposta_ai" else ""
        events.append(
            {
                "id": s["id"],
                "title": f"[{s['type'][:3].upper()}]{st_tag} {s['objective']} — {s['duration']}m ({s.get('present_players', '-')} pres.)",
                "start": s["date"],
                "end": s["date"],
                "backgroundColor": color_map.get(s["type"], "#00d4ff"),
                "borderColor": "#ffffff",
                "textColor": "#000000",
            }
        )

    calendar_options = {
        "locale": "it",
        "firstDay": 1,
        "editable": False,
        "selectable": True,
        "dayMaxEventRows": False,
        "eventDisplay": "block",
        "headerToolbar": {
            "left": "today prev,next",
            "center": "title",
            "right": "dayGridMonth,listWeek",
        },
        "buttonText": {
            "today": "Oggi",
            "month": "Mese",
            "week": "Settimana",
            "list": "Lista",
        },
        "initialView": "dayGridMonth",
    }

    col_cal, col_det = st.columns([1.35, 1])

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
            st.markdown(f"**Data selezionata:** `{format_date_it(selected_date)}`")
            day_sessions = [s for s in category_sessions if s["date"] == selected_date]

            if not day_sessions:
                st.info(f"Nessuna seduta programmata per {active_cat} in questa data.")
            else:
                if len(day_sessions) > 1:
                    st.warning(
                        f"⚠️ Attenzione: sono presenti {len(day_sessions)} sedute per {active_cat} in questa data."
                    )
                for ds in day_sessions:
                    cur_pres = int(ds.get("present_players", data.get("default_present_players", 18)))
                    with st.expander(
                        f"⚽ {ds['type']} - {ds['objective']} ({ds['duration']} min | {cur_pres} presenti)",
                        expanded=True,
                    ):
                        new_pres = st.number_input(
                            "Ragazzi presenti (aggiorna attività in tempo reale)",
                            min_value=1,
                            max_value=45,
                            value=cur_pres,
                            step=1,
                            key=f"pres_live_{ds['id']}",
                        )
                        if new_pres != cur_pres:
                            updated_ds = apply_headcount_to_session_record(ds, int(new_pres))
                            data["sessions"] = [
                                updated_ds if x["id"] == ds["id"] else x for x in data["sessions"]
                            ]
                            save_data(data)
                            st.rerun()

                        st.write(f"**Titolo:** {ds['plan']['titolo_seduta']}")
                        for b in ds["plan"]["blocchi"]:
                            st.markdown(
                                f"- **{b['fase']} ({b['durata_minuti']}'):** {b['nome_esercizio']} *({b['tipologia']})*"
                            )
                            st.caption(b["descrizione"])

                        pdf_day = build_sessions_pdf(
                            [ds], title_banner=f"MIRKO TRAINING CENTER - {active_cat}"
                        )
                        st.download_button(
                            label="📄 Scarica PDF seduta",
                            data=pdf_day,
                            file_name=f"seduta_{ds['date']}_{ds['id']}.pdf",
                            mime="application/pdf",
                            key=f"pdf_{ds['id']}",
                        )

                        if st.button("🗑️ Elimina seduta", key=f"del_{ds['id']}"):
                            data["sessions"] = [x for x in data["sessions"] if x["id"] != ds["id"]]
                            save_data(data)
                            st.rerun()
        else:
            st.info(
                "👈 Clicca su un giorno o su un evento nel calendario per visualizzare la programmazione di quella data."
            )
        st.markdown("</div>", unsafe_allow_html=True)


# ==========================================
# PAGINA 3: RIEPILOGO OBIETTIVI (ISOLATO PER ANNATA)
# ==========================================
elif page == "📊 Riepilogo Obiettivi":
    st.title(f"📊 Analisi & Frequenza Obiettivi — {active_cat}")

    if not category_sessions:
        st.info(f"Nessuna seduta salvata per {active_cat}.")
    else:
        df = pd.DataFrame(category_sessions)
        df["Data_IT"] = df["date"].apply(format_date_it)

        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown(
                f'<div class="neon-box"><h3>Sedute {active_cat}</h3><h1>{len(df)}</h1></div>',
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
                Ultima_Data=("Data_IT", "max"),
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
        pwd = st.text_input("Inserisci PIN / Password Amministratore", type="password")
        if st.button("Accedi"):
            if pwd == data["admin_password"]:
                st.session_state["admin_auth"] = True
                st.rerun()
            else:
                st.error("PIN / Password errata.")
        st.markdown("</div>", unsafe_allow_html=True)
    else:
        col_top_btn, _ = st.columns([1, 3])
        with col_top_btn:
            if st.button("🔒 Blocca Pannello Admin"):
                st.session_state["admin_auth"] = False
                st.rerun()

        col_w, col_g = st.columns(2)
        with col_w:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("⚖️ Peso Percentuale Attività per Seduta")
            new_weights = {}
            for k, v in data["session_weights"].items():
                new_weights[k] = st.slider(f"{k} (%)", 0, 60, int(v), step=5)

            tot_pct = sum(new_weights.values())
            if tot_pct != 100:
                st.warning(
                    f"⚠️ La somma attuale è **{tot_pct}%** (consigliato: 100%). L'app riproporzionerà comunque i minuti."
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
            new_def_pres = st.number_input(
                "Presenti predefiniti",
                1,
                45,
                int(data.get("default_present_players", 18)),
                step=1,
            )
            st.markdown("</div>", unsafe_allow_html=True)

        with col_g:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("🎨 Effetti Grafici & Neon Glow")
            new_border = st.color_picker("Colore Bordo e Glow", data["theme"]["border_color"])
            new_bg = st.color_picker("Colore Sfondo Principale", data["theme"]["bg_color"])
            new_box_bg = st.color_picker("Colore Sfondo Box", data["theme"]["box_bg"])
            new_glow_int = st.slider(
                "Raggio Glow (px)", 0, 40, int(data["theme"]["glow_intensity"])
            )
            new_glow_op = st.slider(
                "Intensità Luminosa Glow",
                0.0,
                1.0,
                float(data["theme"]["glow_opacity"]),
                step=0.05,
            )
            st.markdown("</div>", unsafe_allow_html=True)

        col_cat, col_sea = st.columns(2)
        with col_cat:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("🏷️ Categorie / Annate (ordinate per età)")
            new_cat_name = st.text_input("Nuova categoria", placeholder="es. Under 15 - 2012")
            if st.button("➕ Aggiungi Categoria", use_container_width=True):
                c_clean = new_cat_name.strip()
                if c_clean and c_clean not in data["categories"]:
                    data["categories"].append(c_clean)
                    data["categories"] = sort_categories_by_age(data["categories"])
                    save_data(data)
                    st.success(f"Categoria '{c_clean}' aggiunta.")
                    st.rerun()

            del_cat_name = st.selectbox(
                "Seleziona categoria da eliminare",
                [""] + sort_categories_by_age(data.get("categories", [])),
                key="del_cat_sel",
            )
            if st.button("🗑️ Elimina Categoria", use_container_width=True):
                if del_cat_name and len(data["categories"]) > 1:
                    data["categories"] = sort_categories_by_age(
                        [c for c in data["categories"] if c != del_cat_name]
                    )
                    if data["active_context"].get("category") == del_cat_name:
                        data["active_context"]["category"] = data["categories"][0]
                    save_data(data)
                    st.success(f"Categoria '{del_cat_name}' eliminata.")
                    st.rerun()
                elif del_cat_name:
                    st.warning("Deve restare almeno una categoria.")
            st.markdown("</div>", unsafe_allow_html=True)

        with col_sea:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("🗓️ Stagioni Sportive")
            new_sea_name = st.text_input("Nuova stagione", placeholder="es. 2026/2027")
            if st.button("➕ Aggiungi Stagione", use_container_width=True):
                s_clean = new_sea_name.strip()
                if s_clean and s_clean not in data["seasons"]:
                    data["seasons"].append(s_clean)
                    save_data(data)
                    st.success(f"Stagione '{s_clean}' aggiunta.")
                    st.rerun()

            del_sea_name = st.selectbox(
                "Seleziona stagione da eliminare",
                [""] + list(data.get("seasons", [])),
                key="del_sea_sel",
            )
            if st.button("🗑️ Elimina Stagione", use_container_width=True):
                if del_sea_name and len(data["seasons"]) > 1:
                    data["seasons"] = [s for s in data["seasons"] if s != del_sea_name]
                    if data["active_context"].get("season") == del_sea_name:
                        data["active_context"]["season"] = data["seasons"][0]
                    save_data(data)
                    st.success(f"Stagione '{del_sea_name}' eliminata.")
                    st.rerun()
                elif del_sea_name:
                    st.warning("Deve restare almeno una stagione.")
            st.markdown("</div>", unsafe_allow_html=True)

        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        st.subheader("📚 Obiettivi e Focus (Manuale o da Excel / CSV)")
        obj_cat = st.selectbox("Tipo seduta per obiettivi", ["Tecnica", "Tattica", "Atletica"])
        objs_text = st.text_area(
            "Obiettivi (uno per riga):",
            value="\n".join(data["objectives"].get(obj_cat, [])),
            height=110,
        )

        f1, f2 = st.columns(2)
        with f1:
            manual_focus = st.text_input("Nuovo Focus manuale")
            if st.button("➕ Aggiungi Focus", use_container_width=True):
                if manual_focus.strip():
                    data.setdefault("focus_items", []).append(
                        {"type": obj_cat, "objective": "", "focus": manual_focus.strip()}
                    )
                    save_data(data)
                    st.success("Focus aggiunto.")
                    st.rerun()
        with f2:
            focus_list_labels = [
                f"{item.get('focus', '')} ({item.get('type', 'Generale')})"
                for item in data.get("focus_items", [])
            ]
            if focus_list_labels:
                st.caption("Focus salvati: " + " • ".join(focus_list_labels))

        uploaded_table = st.file_uploader(
            "Importa Obiettivi e Focus da file Excel (.xlsx, .xls) o CSV (.csv)",
            type=["csv", "xlsx", "xls"],
        )
        if uploaded_table is not None:
            try:
                if uploaded_table.name.lower().endswith(".csv"):
                    imp_df = pd.read_csv(uploaded_table)
                else:
                    imp_df = pd.read_excel(uploaded_table)

                cols_lower = {str(c).strip().lower(): c for c in imp_df.columns}
                obj_col = (
                    cols_lower.get("obiettivo")
                    or cols_lower.get("obiettivi")
                    or cols_lower.get("objective")
                )
                foc_col = cols_lower.get("focus")
                typ_col = (
                    cols_lower.get("tipo")
                    or cols_lower.get("categoria")
                    or cols_lower.get("type")
                )

                if st.button("📥 Importa righe da file", use_container_width=True):
                    added_o = 0
                    added_f = 0
                    for _, row in imp_df.iterrows():
                        t_val = (
                            str(row[typ_col]).strip().capitalize()
                            if typ_col and pd.notna(row[typ_col])
                            else obj_cat
                        )
                        if t_val not in ["Tecnica", "Tattica", "Atletica"]:
                            t_val = obj_cat
                        data["objectives"].setdefault(t_val, [])

                        if obj_col and pd.notna(row[obj_col]):
                            o_val = str(row[obj_col]).strip()
                            if o_val and o_val not in data["objectives"][t_val]:
                                data["objectives"][t_val].append(o_val)
                                added_o += 1

                        if foc_col and pd.notna(row[foc_col]):
                            f_val = str(row[foc_col]).strip()
                            if f_val:
                                data.setdefault("focus_items", []).append(
                                    {
                                        "type": t_val,
                                        "objective": str(row[obj_col]).strip()
                                        if obj_col and pd.notna(row[obj_col])
                                        else "",
                                        "focus": f_val,
                                    }
                                )
                                added_f += 1

                    save_data(data)
                    st.success(f"✅ Importati {added_o} obiettivi e {added_f} focus.")
                    st.rerun()
            except Exception as e:
                st.error(f"Errore durante la lettura del file: {e}")
        st.markdown("</div>", unsafe_allow_html=True)

        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        st.subheader(f"🧹 Reset Sedute ({active_cat})")
        r1, r2 = st.columns([2, 1])
        with r1:
            reset_scope = st.selectbox(
                "Intervallo da resettare",
                ["Settimana (ultimi 7 giorni)", "Mese (mese corrente)", "Stagione (stagione scelta)"],
            )
            target_reset_season = st.selectbox(
                "Stagione di riferimento",
                data.get("seasons", ["2026/2027"]),
            )
        with r2:
            confirm_reset = st.checkbox("Conferma reset")

        if st.button("🗑️ ESEGUI RESET SEDUTE", use_container_width=True):
            if not confirm_reset:
                st.warning("Spunta prima 'Conferma reset'.")
            else:
                today_dt = datetime.today().date()
                kept = []
                removed_count = 0
                for s in data.get("sessions", []):
                    if s.get("category", active_cat) != active_cat:
                        kept.append(s)
                        continue
                    remove_it = False
                    try:
                        s_dt = datetime.strptime(s["date"][:10], "%Y-%m-%d").date()
                    except Exception:
                        s_dt = None

                    if reset_scope.startswith("Settimana") and s_dt:
                        if (today_dt - timedelta(days=7)) <= s_dt <= today_dt:
                            remove_it = True
                    elif reset_scope.startswith("Mese") and s_dt:
                        if s_dt.year == today_dt.year and s_dt.month == today_dt.month:
                            remove_it = True
                    elif reset_scope.startswith("Stagione"):
                        if s.get("season", target_reset_season) == target_reset_season:
                            remove_it = True

                    if remove_it:
                        removed_count += 1
                    else:
                        kept.append(s)

                data["sessions"] = kept
                save_data(data)
                st.success(f"✅ Reset completato per {active_cat}: rimosse {removed_count} sedute.")
                st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

        col_sec, col_api = st.columns(2)
        with col_sec:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("🔐 Sicurezza & Cambio PIN")
            current_pin_check = st.text_input("PIN attuale", type="password", key="cur_pin")
            new_pin = st.text_input("Nuovo PIN / Password", type="password", key="new_pin")
            confirm_pin = st.text_input("Conferma Nuovo PIN", type="password", key="conf_pin")

            if st.button("🔑 Aggiorna PIN Admin", use_container_width=True):
                if current_pin_check != data["admin_password"]:
                    st.error("Il PIN attuale non corrisponde.")
                elif not new_pin.strip():
                    st.error("Inserisci un nuovo PIN non vuoto.")
                elif new_pin != confirm_pin:
                    st.error("La conferma del nuovo PIN non coincide.")
                else:
                    data["admin_password"] = new_pin.strip()
                    save_data(data)
                    st.success("✅ PIN amministratore aggiornato!")
            st.markdown("</div>", unsafe_allow_html=True)

        with col_api:
            st.markdown('<div class="neon-box">', unsafe_allow_html=True)
            st.subheader("🔑 Chiave API Gemini")
            new_gemini_key = st.text_input(
                "Gemini API Key",
                value=data.get("gemini_api_key", ""),
                type="password",
            )
            st.markdown("</div>", unsafe_allow_html=True)

        st.markdown('<div class="neon-box">', unsafe_allow_html=True)
        st.subheader("💾 Gestione File JSON & Push Automatico GitHub (ogni 5 min)")
        gcol1, gcol2, gcol3 = st.columns(3)
        with gcol1:
            new_gh_repo = st.text_input(
                "Repository GitHub (utente/repo)", value=data.get("github_repo", "")
            )
        with gcol2:
            new_gh_branch = st.text_input("Branch GitHub", value=data.get("github_branch", "main"))
        with gcol3:
            new_gh_token = st.text_input(
                "GitHub Personal Access Token", value=data.get("github_token", ""), type="password"
            )

        new_auto_sync = st.checkbox(
            "⏱️ Abilita push automatico su GitHub ogni 5 minuti",
            value=bool(data.get("auto_github_sync", False)),
        )

        bcol1, bcol2, bcol3 = st.columns(3)
        with bcol1:
            if st.button("🔄 Aggiorna config.json ora", use_container_width=True):
                data["gemini_api_key"] = new_gemini_key.strip()
                data["github_repo"] = new_gh_repo.strip()
                data["github_branch"] = new_gh_branch.strip() or "main"
                data["github_token"] = new_gh_token.strip()
                data["auto_github_sync"] = new_auto_sync
                save_data(data)
                tok = data["github_token"] or get_secret_safe("GITHUB_TOKEN", "")
                rep = data["github_repo"] or get_secret_safe("GITHUB_REPO", "")
                br = data["github_branch"] or "main"
                if tok and rep:
                    try:
                        sync_json_to_github(data, tok, rep, CONFIG_FILE, br)
                        st.session_state["last_gh_sync_ts"] = time.time()
                        st.session_state["last_gh_sync_status"] = (
                            f"OK ({datetime.now().strftime('%H:%M:%S')})"
                        )
                        st.success("✅ config.json salvato in locale e pushato su GitHub!")
                    except Exception as e:
                        st.error(f"Salvato in locale, ma errore GitHub: {e}")
                else:
                    st.success("✅ config.json locale aggiornato!")

        with bcol2:
            st.download_button(
                label="📥 Scarica backup config.json",
                data=json.dumps(data, indent=2, ensure_ascii=False),
                file_name=f"config_backup_{datetime.now().strftime('%d%m%Y_%H%M')}.json",
                mime="application/json",
                use_container_width=True,
            )

        with bcol3:
            uploaded_json = st.file_uploader(
                "Carica file .json", type=["json"], label_visibility="collapsed"
            )
            if uploaded_json is not None and st.button(
                "📤 Ripristina da .json", use_container_width=True
            ):
                try:
                    restored = json.load(uploaded_json)
                    if (
                        "theme" in restored
                        and "session_weights" in restored
                        and "sessions" in restored
                    ):
                        save_data(restored)
                        st.success("✅ Database ripristinato da file .json!")
                        st.rerun()
                    else:
                        st.error("File .json non valido.")
                except Exception as e:
                    st.error(f"Errore lettura JSON: {e}")

        st.markdown("</div>", unsafe_allow_html=True)

        if st.button("💾 SALVA TUTTE LE IMPOSTAZIONI", use_container_width=True):
            data["session_weights"] = new_weights
            data["default_duration_minutes"] = new_def_dur
            data["default_present_players"] = int(new_def_pres)
            data["theme"]["border_color"] = new_border
            data["theme"]["bg_color"] = new_bg
            data["theme"]["box_bg"] = new_box_bg
            data["theme"]["glow_intensity"] = new_glow_int
            data["theme"]["glow_opacity"] = new_glow_op
            data["gemini_api_key"] = new_gemini_key.strip()
            data["github_repo"] = new_gh_repo.strip()
            data["github_branch"] = new_gh_branch.strip() or "main"
            data["github_token"] = new_gh_token.strip()
            data["auto_github_sync"] = new_auto_sync
            data["objectives"][obj_cat] = [
                line.strip() for line in objs_text.split("\n") if line.strip()
            ]
            save_data(data)
            st.success("✅ Tutte le impostazioni salvate in config.json!")
            st.rerun()
