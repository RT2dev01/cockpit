import streamlit as st
import pandas as pd
from io import BytesIO, StringIO
from datetime import datetime

st.set_page_config(page_title="Data Manager", layout="wide")
st.title("Gestion de données")

tab1, tab2, tab3, tab4 = st.tabs(["Indextrad", "DataTranslate", "Analyseur", "Autres"])

# ==================== INDEXTRAD ====================
with tab1:
    st.header("Indextrad")
    mode = st.radio("Mode", ["Fichier", "Saisie manuelle"], horizontal=True)
    unite = st.selectbox("Unité", ["kWh", "MWh"])
    sens = st.selectbox("Sens", ["Soutirage", "Refoulement"])

    if mode == "Fichier":
        fichier = st.file_uploader("Fichier", type=["csv", "xlsx"])
        if fichier:
            try:
                df = pd.read_excel(fichier) if fichier.name.endswith("xlsx") else pd.read_csv(fichier)
                st.dataframe(df.head())
                conso_hp = float(df.iloc[-1]["Index HP"]) - float(df.iloc[0]["Index HP"])
                conso_hc = float(df.iloc[-1]["Index HC"]) - float(df.iloc[0]["Index HC"])
                st.success(f"HP : {conso_hp:.2f} {unite} | HC : {conso_hc:.2f} {unite} ({sens})")
            except Exception as e:
                st.error("Vérifie les colonnes Index HP et Index HC")
                st.write(str(e))
    else:
        c1, c2 = st.columns(2)
        with c1:
            hp_d = st.number_input("HP début", min_value=0.0)
            hc_d = st.number_input("HC début", min_value=0.0)
        with c2:
            hp_f = st.number_input("HP fin", min_value=0.0)
            hc_f = st.number_input("HC fin", min_value=0.0)
        if st.button("Calculer la consommation"):
            st.success(f"HP : {hp_f - hp_d:.2f} {unite} | HC : {hc_f - hc_d:.2f} {unite}")

# ==================== DATATRANSLATE ====================
with tab2:
    st.header("DataTranslate")
    action = st.radio(
        "Action",
        ["Nettoyer / transformer", "Générer quarts d'heure vides", "Traiter des index journaliers"],
        horizontal=True
    )

    # ==================== NETTOYER / TRANSFORMER ====================
    if action == "Nettoyer / transformer":
        col1, col2 = st.columns(2)
        with col1:
            conversion = st.selectbox("Conversion", ["Aucune", "kWh → kW", "kW → kWh"])
            ti = st.number_input("Coefficient TI", min_value=0.0, value=1.0, step=0.1)
        with col2:
            donnees = st.text_area("Colle tes données ici", height=300)

        if st.button("Traiter", type="primary"):
            if donnees.strip():
                lignes_propres = []
                for ligne in donnees.strip().split("\n"):
                    parties = [p.strip() for p in ligne.split("\t") if p.strip()]
                    if not parties:
                        continue
                    date_brute = parties[0]
                    try:
                        dt = datetime.fromisoformat(date_brute.replace("Z", "+00:00"))
                        date_propre = dt.strftime("%d.%m.%Y %H:%M")
                    except:
                        date_propre = date_brute
                    valeurs = []
                    for val in parties[1:]:
                        v_clean = (val.replace("\u00a0", "").replace(" ", "")
                                      .replace("kWh", "").replace("kW", "")
                                      .replace(",", ".").strip())
                        try:
                            v_num = float(v_clean)
                            if conversion == "kWh → kW":
                                v_num *= 4
                            elif conversion == "kW → kWh":
                                v_num /= 4
                            v_num *= ti
                            valeurs.append(round(v_num, 3))
                        except:
                            valeurs.append(v_clean)
                    lignes_propres.append([date_propre] + valeurs)
                if lignes_propres:
                    st.session_state["resultat"] = pd.DataFrame(lignes_propres)
                    st.success(f"{len(lignes_propres)} lignes traitées")

        if "resultat" in st.session_state:
            st.dataframe(st.session_state["resultat"])
            st.text_area("À copier", st.session_state["resultat"].to_csv(index=False, sep="\t", header=False), height=200)

    # ==================== GÉNÉRER QUARTS D'HEURE ====================
    elif action == "Générer quarts d'heure vides":
        d1 = st.date_input("Date début")
        d2 = st.date_input("Date fin")
        if st.button("Générer les 15 min"):
            dates = pd.date_range(start=d1, end=d2 + pd.Timedelta(days=1), freq="15min")[:-1]
            df_gen = pd.DataFrame({"Date": dates.strftime("%d.%m.%Y %H:%M")})
            st.dataframe(df_gen)
            st.text_area("À copier", df_gen.to_csv(index=False, sep="\t", header=False), height=200)

    # ==================== TRAITER INDEX JOURNALIERS ====================
    elif action == "Traiter des index journaliers":
        mode_index = st.radio("Traitement", ["Calculer la consommation totale", "Lisser en courbe 15 min"], horizontal=True)
        ti = st.number_input("Coefficient TI", min_value=0.0, value=1.0, step=0.1, key="ti_idx")
        donnees = st.text_area("Colle les index ici", height=250)

        if st.button("Traiter les index", type="primary"):
            if not donnees.strip():
                st.warning("Colle des données")
            else:
                lignes = []
                for ligne in donnees.strip().split("\n"):
                    parties = [p.strip() for p in ligne.split("\t") if p.strip()]
                    if len(parties) < 2:
                        continue
                    date_brute = parties[0]
                    try:
                        dt = datetime.fromisoformat(date_brute.replace("Z", "+00:00"))
                        date_p = dt.strftime("%d.%m.%Y")
                    except:
                        date_p = date_brute[:10]
                    vals = []
                    for v in parties[1:]:
                        vc = v.replace("\u00a0", "").replace(" ", "").replace("kWh", "").replace(",", ".").strip()
                        try:
                            vals.append(float(vc) * ti)
                        except:
                            vals.append(None)
                    lignes.append([date_p] + vals)

                if len(lignes) < 2:
                    st.warning("Minimum 2 lignes requises")
                else:
                    df = pd.DataFrame(lignes)
                    df.columns = ["Date"] + [f"Col{i}" for i in range(1, df.shape[1])]

                    if mode_index == "Calculer la consommation totale":
                        msg = ""
                        for col in df.columns[1:]:
                            if pd.api.types.is_numeric_dtype(df[col]):
                                conso = df[col].iloc[-1] - df[col].iloc[0]
                                msg += f"{col} : {conso:.3f} kWh\n"
                        st.success(msg)
                        st.dataframe(df)
                    else:
                        result = []
                        for i in range(len(df) - 1):
                            try:
                                d_start = datetime.strptime(df.iloc[i]["Date"], "%d.%m.%Y")
                            except:
                                continue
                            for col in df.columns[1:]:
                                if pd.api.types.is_numeric_dtype(df[col]):
                                    conso_jour = df[col].iloc[i+1] - df[col].iloc[i]
                                    pas = conso_jour / 96
                                    for q in range(96):
                                        moment = d_start + timedelta(minutes=15*q)
                                        result.append([moment.strftime("%d.%m.%Y %H:%M"), col, round(pas, 4)])
                        if result:
                            df_15 = pd.DataFrame(result, columns=["Date", "Colonne", "Valeur_15min"])
                            st.session_state["courbe"] = df_15
                            st.success(f"{len(df_15)} points générés")

        if "courbe" in st.session_state and mode_index == "Lisser en courbe 15 min":
            st.dataframe(st.session_state["courbe"])
            st.text_area("À copier", st.session_state["courbe"].to_csv(index=False, sep="\t"), height=250)


with tab3:
    st.header("Analyseur")
    st.write("À venir")

with tab4:
    st.header("Autres")
    st.write("À venir")