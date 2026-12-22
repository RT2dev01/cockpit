import streamlit as st
import pandas as pd
from io import BytesIO, StringIO
from datetime import datetime, timedelta
import sqlite3

st.set_page_config(page_title="Data Manager", layout="wide")
st.title("Gestion de données")

st.markdown("""
<style>
    .stTabs [data-baseweb="tab-list"] { gap: 4px; }
    .stTabs [data-baseweb="tab"] {
        height: 50px; background-color: #1e293b; border-radius: 10px 10px 0 0;
        padding: 0 24px; color: #94a3b8; font-weight: 500;
    }
    .stTabs [aria-selected="true"] { background-color: #0ea5e9; color: white; }
    .stButton > button {
        border-radius: 12px; background: linear-gradient(90deg, #0ea5e9, #38bdf8);
        color: white; border: none; font-weight: 600;
    }
    .stButton > button:hover { transform: translateY(-2px); }
</style>
""", unsafe_allow_html=True)

def init_db():
    conn = sqlite3.connect("historique.db")
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS historique (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nom TEXT, date TEXT, donnees TEXT)""")
    conn.commit()
    conn.close()

def sauvegarder_historique(nom, df):
    conn = sqlite3.connect("historique.db")
    c = conn.cursor()
    c.execute("INSERT INTO historique (nom, date, donnees) VALUES (?, ?, ?)",
              (nom, datetime.now().strftime("%d.%m.%Y %H:%M"), df.to_csv(index=False)))
    c.execute("""DELETE FROM historique WHERE id NOT IN (
        SELECT id FROM historique ORDER BY id DESC LIMIT 10)""")
    conn.commit()
    conn.close()

def charger_historique():
    conn = sqlite3.connect("historique.db")
    df = pd.read_sql_query("SELECT id, nom, date FROM historique ORDER BY id DESC", conn)
    conn.close()
    return df

init_db()

tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs(
    ["Indextrad", "DataTranslate", "Analyseur", "Templates", "Historique", "Autres"])

with tab1:
    st.header("Indextrad")
    mode = st.radio("Mode", ["Fichier", "Saisie manuelle"], horizontal=True)
    unite = st.selectbox("Unité", ["kWh", "MWh"])
    sens = st.selectbox("Sens", ["Soutirage", "Refoulement", "Injection", "Production"])
    if mode == "Fichier":
        fichier = st.file_uploader("Fichier", type=["csv", "xlsx"])
        if fichier:
            try:
                df = pd.read_excel(fichier) if str(fichier.name).endswith("xlsx") else pd.read_csv(fichier)
                st.dataframe(df.head())
                conso_hp = float(df.iloc[-1]["Index HP"]) - float(df.iloc[0]["Index HP"])
                conso_hc = float(df.iloc[-1]["Index HC"]) - float(df.iloc[0]["Index HC"])
                st.success(f"HP : {conso_hp:.2f} {unite} | HC : {conso_hc:.2f} {unite} ({sens})")
            except:
                st.warning("Colonnes attendues : Index HP et Index HC")
    else:
        c1, c2 = st.columns(2)
        with c1:
            hp_d = st.number_input("HP début", min_value=0.0)
            hc_d = st.number_input("HC début", min_value=0.0)
        with c2:
            hp_f = st.number_input("HP fin", min_value=0.0)
            hc_f = st.number_input("HC fin", min_value=0.0)
        if st.button("Calculer"):
            st.success(f"HP : {hp_f-hp_d:.2f} | HC : {hc_f-hc_d:.2f} {unite}")

with tab2:
    st.header("DataTranslate")
    action = st.radio("Action", ["Nettoyer / transformer", "Générer quarts d'heure vides", "Traiter des index journaliers"], horizontal=True)
    st.divider()

    if action == "Nettoyer / transformer":
        c1, c2 = st.columns(2)
        with c1:
            conversion = st.selectbox("Conversion", ["Aucune", "kWh → kW", "kW → kWh"])
            ti = st.number_input("TI", value=1.0, step=0.1)
        with c2:
            data = st.text_area("Colle tes données", height=220)
        if st.button("Traiter", type="primary", use_container_width=True) and data.strip():
            rows = []
            for line in data.strip().split("\n"):
                parts = [p.strip() for p in line.split("\t") if p.strip()]
                if not parts: continue
                date = parts[0]
                try:
                    date = datetime.fromisoformat(date.replace("Z","+00:00")).strftime("%d.%m.%Y %H:%M")
                except: pass
                vals = []
                for v in parts[1:]:
                    clean = v.replace("\u00a0","").replace(" ","").replace("kWh","").replace("kW","").replace(",",".").strip()
                    try:
                        num = float(clean)
                        if conversion == "kWh → kW": num *= 4
                        elif conversion == "kW → kWh": num /= 4
                        num *= ti
                        vals.append(round(num, 3))
                    except:
                        vals.append(clean)
                rows.append([date] + vals)
            if rows:
                df_res = pd.DataFrame(rows)
                st.session_state.res = df_res
                sauvegarder_historique("Nettoyage / transformation", df_res)
                st.success(f"{len(rows)} lignes traitées et sauvegardées")
        if "res" in st.session_state:
            st.dataframe(st.session_state.res, use_container_width=True)
            st.text_area("Copier", st.session_state.res.to_csv(index=False, sep="\t", header=False), height=180)

    elif action == "Générer quarts d'heure vides":
        c1, c2 = st.columns(2)
        with c1:
            d1 = st.date_input("Début")
        with c2:
            d2 = st.date_input("Fin")
        if st.button("Générer", type="primary", use_container_width=True):
            rng = pd.date_range(d1, d2 + pd.Timedelta(days=1), freq="15min")[:-1]
            df = pd.DataFrame({"Date": rng.strftime("%d.%m.%Y %H:%M")})
            st.dataframe(df, use_container_width=True)
            st.text_area("Copier", df.to_csv(index=False, sep="\t", header=False), height=180)
            sauvegarder_historique("Génération quarts d'heure", df)
            st.success("Généré et sauvegardé")

    elif action == "Traiter des index journaliers":
        mode = st.radio("Mode", ["Consommation totale", "Lissage 15 min"], horizontal=True)
        ti = st.number_input("TI", value=1.0, step=0.1, key="ti_index")
        profil = "Uniforme"
        if mode == "Lissage 15 min":
            with st.expander("Paramètres avancés de lissage"):
                profil = st.selectbox("Profil", ["Uniforme", "Journée plus chargée", "Soirée plus chargée"])
        if "zone_index" not in st.session_state:
            st.session_state.zone_index = ""
        data = st.text_area("Colle les index", value=st.session_state.zone_index, height=220, key="zone_index")
        col1, col2 = st.columns([4, 1])
        with col1:
            traiter = st.button("Traiter les index", type="primary", use_container_width=True)
        with col2:
            if st.button("Reset", use_container_width=True):
                st.session_state.zone_index = ""
                st.rerun()
        if traiter and data.strip():
            rows = []
            for line in data.strip().split("\n"):
                parts = [p.strip() for p in line.replace("\t", " ").split() if p.strip()]
                if len(parts) < 2: continue
                d = parts[0][:10]
                nums = []
                for v in parts[1:]:
                    c = v.replace("\u00a0", "").replace("kWh", "").replace(",", ".").strip()
                    try: nums.append(float(c) * ti)
                    except: pass
                if nums: rows.append([d] + nums)
            if len(rows) >= 2:
                df = pd.DataFrame(rows)
                df.columns = ["Date"] + [f"C{i}" for i in range(1, df.shape[1])]
                if mode == "Consommation totale":
                    msg = ""
                    for col in df.columns[1:]:
                        if pd.api.types.is_numeric_dtype(df[col]):
                            msg += f"{col} : {df[col].iloc[-1] - df[col].iloc[0]:.3f} kWh\n"
                    st.success(msg)
                    st.dataframe(df, use_container_width=True)
                    sauvegarder_historique("Consommation totale index", df)
                else:
                    res = []
                    for i in range(len(df)-1):
                        try: start = datetime.strptime(df.iloc[i, 0], "%d.%m.%Y")
                        except: continue
                        for col in df.columns[1:]:
                            if pd.api.types.is_numeric_dtype(df[col]):
                                conso_jour = df[col].iloc[i+1] - df[col].iloc[i]
                                poids = [1.0]*96
                                if profil == "Journée plus chargée":
                                    poids = [1.8 if 8 <= (q*15)//60 < 18 else 0.6 for q in range(96)]
                                elif profil == "Soirée plus chargée":
                                    poids = [1.8 if 17 <= (q*15)//60 < 22 else 0.7 for q in range(96)]
                                total = sum(poids)
                                for q in range(96):
                                    moment = start + timedelta(minutes=15*q)
                                    val = conso_jour * poids[q] / total
                                    res.append([moment.strftime("%d.%m.%Y %H:%M"), col, round(val, 4)])
                    if res:
                        dfr = pd.DataFrame(res, columns=["Date", "Col", "Valeur"])
                        st.dataframe(dfr, use_container_width=True)
                        st.text_area("Copier", dfr.to_csv(index=False, sep="\t"), height=200)
                        sauvegarder_historique(f"Lissage index ({profil})", dfr)
                        st.success(f"{len(dfr)} points générés et sauvegardés")

with tab5:
    st.header("Historique")
    st.caption("10 derniers traitements")
    hist = charger_historique()
    if hist.empty:
        st.info("Aucun historique.")
    else:
        for _, row in hist.iterrows():
            with st.expander(f"{row['date']} — {row['nom']}"):
                conn = sqlite3.connect("historique.db")
                data = pd.read_sql_query("SELECT donnees FROM historique WHERE id = ?", conn, params=(int(row["id"]),))
                conn.close()
                if not data.empty:
                    df_h = pd.read_csv(StringIO(data.iloc[0]["donnees"]))
                    st.dataframe(df_h, use_container_width=True)
                    if "Date" in df_h.columns and len(df_h.columns) > 1:
                        import plotly.express as px
                        fig = px.line(df_h, x="Date", y=df_h.columns[1], title="Évolution")
                        st.plotly_chart(fig, use_container_width=True)
                    st.text_area("Copier", df_h.to_csv(index=False, sep="\t"), height=140, key=f"h{row['id']}")

with tab3:
    with tab3:
        st.header("Analyseur")
        st.caption("Importe et analyse tes données")

    source = st.radio("Source des données", ["Coller des données", "Fichier Excel/CSV"], horizontal=True)

    df_analyse = None

    if source == "Coller des données":
        data = st.text_area("Colle tes données ici", height=200)
        if st.button("Analyser les données collées") and data.strip():
            try:
                df_analyse = pd.read_csv(StringIO(data), sep="\t")
            except:
                df_analyse = pd.read_csv(StringIO(data))
    else:
        fichier = st.file_uploader("Choisis un fichier", type=["csv", "xlsx"])
        if fichier:
            df_analyse = pd.read_excel(fichier) if fichier.name.endswith("xlsx") else pd.read_csv(fichier)

    if df_analyse is not None and not df_analyse.empty:
        st.subheader("Aperçu des données")
        st.dataframe(df_analyse.head(10), use_container_width=True)

        st.subheader("Statistiques rapides")
        col1, col2, col3 = st.columns(3)
        with col1:
            st.metric("Nombre de lignes", len(df_analyse))
        with col2:
            st.metric("Nombre de colonnes", len(df_analyse.columns))
        with col3:
            numeric_cols = df_analyse.select_dtypes(include="number").columns
            st.metric("Colonnes numériques", len(numeric_cols))

        if len(numeric_cols) > 0:
            st.subheader("Sommes et moyennes")
            stats = df_analyse[numeric_cols].agg(["sum", "mean"]).round(2)
            st.dataframe(stats, use_container_width=True)

            # Graphique simple
            if "Date" in df_analyse.columns:
                import plotly.express as px
                fig = px.line(df_analyse, x="Date", y=numeric_cols[0], title="Évolution")
                st.plotly_chart(fig, use_container_width=True)

        sauvegarder_historique("Analyse de données", df_analyse)
        st.success("Analyse terminée et sauvegardée dans l’historique")

with tab4:
    st.header("Templates")
    df1 = pd.DataFrame({"Date index": ["01.09.2026 00:00"], "Index HP": [0.0], "Index HC": [0.0]})
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df1.to_excel(w, index=False)
    st.download_button("Template Index", buf.getvalue(), "template_index.xlsx")

with tab6:
    st.header("Autres")
    st.write("À venir")