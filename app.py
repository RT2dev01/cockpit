from mimetypes import inited

import streamlit as st
import pandas as pd
from io import BytesIO, StringIO
from datetime import datetime, timedelta
import sqlite3

st.set_page_config(page_title="Data Manager", layout="wide", page_icon="⚡")
st.title("⚡ Data Manager")
st.caption("Outil pour traiter index et courbes de charge")

if "historique" not in st.session_state:
    st.session_state.historique = []

def sauvegarder_historique(nom, df):
    st.session_state.historique.insert(0, {
        "nom": nom,
        "date": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "df": df
    })
    st.session_state.historique = st.session_state.historique[:10]


tab1, tab2, tab3, tab4 = st.tabs(["Indextrad", "DataTranslate", "Historique", "Analyseur"])

# ==================== INDEXTRAD ====================
with tab1:
    st.header("Indextrad")
    df_t = pd.DataFrame({"Date": ["01.09.2026"], "Index HP": [0.0], "Index HC": [0.0]})
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df_t.to_excel(w, index=False)
    st.download_button("Télécharger template Index", buf.getvalue(), "template_index.xlsx")

    mode = st.radio("Mode", ["Fichier", "Saisie manuelle"], horizontal=True)
    if mode == "Fichier":
        f = st.file_uploader("Fichier", type=["csv", "xlsx"])
        if f and st.button("Calculer"):
            try:
                df = pd.read_excel(f) if str(f.name).endswith("xlsx") else pd.read_csv(f)
                hp = float(df.iloc[-1]["Index HP"]) - float(df.iloc[0]["Index HP"])
                hc = float(df.iloc[-1]["Index HC"]) - float(df.iloc[0]["Index HC"])
                st.success(f"HP : {hp:.2f} | HC : {hc:.2f}")
                st.dataframe(df.head())
            except Exception as e:
                st.error("Vérifie les colonnes Index HP et Index HC")
    else:
        c1, c2 = st.columns(2)
        with c1:
            hpd = st.number_input("HP début", 0.0)
            hcd = st.number_input("HC début", 0.0)
        with c2:
            hpf = st.number_input("HP fin", 0.0)
            hcf = st.number_input("HC fin", 0.0)
        if st.button("Calculer"):
            st.success(f"HP : {hpf - hpd:.2f} | HC : {hcf - hcd:.2f}")

# ==================== DATATRANSLATE ====================
with tab2:
    st.header("DataTranslate")
    action = st.radio("Action", ["Nettoyer", "Générer 15 min", "Index journaliers"], horizontal=True)
    st.divider()

    if action == "Nettoyer":
        ti = st.number_input("Coefficient TI", value=1.0, step=0.1, key="ti_clean")
        data = st.text_area("Colle tes données", height=180, key="data_clean")
        if st.button("Traiter", type="primary") and data.strip():
            rows = []
            for line in data.strip().splitlines():
                parts = [p for p in line.replace("\t", " ").split() if p]
                if len(parts) >= 2:
                    date = parts[0]
                    vals = []
                    for v in parts[1:]:
                        c = v.replace("kWh", "").replace("kvarh", "").replace(",", ".").strip()
                        try:
                            vals.append(round(float(c) * ti, 3))
                        except:
                            vals.append(v)
                    rows.append([date] + vals)
            if rows:
                df = pd.DataFrame(rows)
                st.dataframe(df)
                sauvegarder_historique("Nettoyage", df)
                st.success(f"{len(rows)} lignes traitées")

    elif action == "Générer 15 min":
        d1 = st.date_input("Début")
        d2 = st.date_input("Fin")
        if st.button("Générer", type="primary"):
            rng = pd.date_range(d1, d2 + pd.Timedelta(days=1), freq="15min")[:-1]
            df = pd.DataFrame({"Date": rng.strftime("%d.%m.%Y %H:%M")})
            st.dataframe(df)
            st.text_area("Copier", df.to_csv(index=False, sep="\t", header=False), height=150)
            sauvegarder_historique("Génération 15 min", df)
            st.success(f"{len(df)} quarts d'heure générés")

        elif action == "Index journaliers":
            ti = st.number_input("Coefficient TI", value=1.0, step=0.1, key="ti_index")
            mode = st.radio("Mode", ["Consommation totale", "Lissage 15 min"], horizontal=True)
            data = st.text_area("Colle les index", height=180, key="data_index")

        if st.button("Traiter", type="primary") and data.strip():
            rows = []
            for line in data.strip().splitlines():
                cleaned = line.replace("\t", " ").replace("(DST)", "").replace("(CET)", "")
                parts = [p.strip() for p in cleaned.split() if p.strip()]
                if len(parts) < 2:
                    continue
                # Date (on prend le premier élément)
                d = parts[0]
                nums = []
                for v in parts[1:]:
                    c = (v.replace("kWh", "")
                          .replace("kvarh", "")
                          .replace(",", ".")
                          .strip())
                    try:
                        nums.append(float(c) * ti)
                    except:
                        pass
                if nums:
                    rows.append([d] + nums)

            if len(rows) >= 2:
                df = pd.DataFrame(rows)
                df.columns = ["Date"] + [f"C{i}" for i in range(1, df.shape[1])]

                if mode == "Consommation totale":
                    msg = ""
                    for col in df.columns[1:]:
                        if pd.api.types.is_numeric_dtype(df[col]):
                            conso = df[col].iloc[-1] - df[col].iloc[0]
                            msg += f"{col} : {conso:.2f}\n"
                    st.success(msg)
                    st.dataframe(df)
                    sauvegarder_historique("Consommation totale", df)

                else:  # Lissage 15 min
                    res = []
                    for i in range(len(df) - 1):
                        try:
                            # Essaie plusieurs formats de date
                            date_str = str(df.iloc[i, 0])
                            for fmt in ("%d.%m.%Y", "%d.%m.%Y %H:%M", "%Y-%m-%d"):
                                try:
                                    start = datetime.strptime(date_str[:10], fmt)
                                    break
                                except:
                                    continue
                            else:
                                continue

                            for col in df.columns[1:]:
                                if pd.api.types.is_numeric_dtype(df[col]):
                                    conso_jour = df[col].iloc[i + 1] - df[col].iloc[i]
                                    pas = conso_jour / 96.0
                                    for q in range(96):
                                        moment = start + timedelta(minutes=15 * q)
                                        res.append([
                                            moment.strftime("%d.%m.%Y %H:%M"),
                                            col,
                                            round(pas, 4)
                                        ])
                        except:
                            continue

                    if res:
                        dfr = pd.DataFrame(res, columns=["Date", "Colonne", "Valeur_15min"])
                        st.dataframe(dfr)
                        st.text_area("Copier", dfr.to_csv(index=False, sep="\t"), height=150)
                        sauvegarder_historique("Lissage 15 min", dfr)
                        st.success(f"{len(dfr)} points générés")
                    else:
                        st.warning("Impossible de générer la courbe. Vérifie le format des dates.")
            else:
                st.warning("Pas assez de lignes valides")

with tab4:
    st.header("Analyseur")
    st.write("Section en cours de développement")