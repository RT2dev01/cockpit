import streamlit as st
import pandas as pd
from io import BytesIO
from datetime import datetime, timedelta
import plotly.express as px

st.set_page_config(page_title="Data Manager", layout="wide", page_icon="⚡")

if "page" not in st.session_state:
    st.session_state.page = "Accueil"
if "historique" not in st.session_state:
    st.session_state.historique = []
if "compteur" not in st.session_state:
    st.session_state.compteur = 0

def sauvegarder_historique(nom, df):
    st.session_state.historique.insert(0, {
        "nom": nom,
        "date": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "df": df.copy()
    })
    st.session_state.historique = st.session_state.historique[:10]

if st.session_state.page == "Accueil":
    st.title("⚡ Data Manager")
    st.caption("Choisis une section")

    st.metric("Traitements effectués", st.session_state.compteur)

    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.image(r"C:\Users\Romain Trolliet\Desktop\dev\images\indextrad.jpg", use_container_width=True)
        if st.button("Indextrad", use_container_width=True):
            st.session_state.page = "Indextrad"
            st.rerun()
    with col2:
        st.image(r"C:\Users\Romain Trolliet\Desktop\dev\images\datatranslate.jpg", use_container_width=True)
        if st.button("DataTranslate", use_container_width=True):
            st.session_state.page = "DataTranslate"
            st.rerun()
    with col3:
        st.image(r"C:\Users\Romain Trolliet\Desktop\dev\images\historique.jpg", use_container_width=True)
        if st.button("Historique", use_container_width=True):
            st.session_state.page = "Historique"
            st.rerun()
    with col4:
        st.image(r"C:\Users\Romain Trolliet\Desktop\dev\images\analyseur.jpg", use_container_width=True)
        if st.button("Analyseur", use_container_width=True):
            st.session_state.page = "Analyseur"
            st.rerun()

else:
    if st.button("← Retour à l'accueil"):
        st.session_state.page = "Accueil"
        st.rerun()
    st.sidebar.metric("Traitements effectués", st.session_state.compteur)

    if st.session_state.page == "Indextrad":
        st.header("Indextrad")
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
                    st.session_state.compteur += 1
                except:
                    st.warning("Vérifie les colonnes Index HP et Index HC")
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
                st.session_state.compteur += 1

    elif st.session_state.page == "DataTranslate":
        st.header("DataTranslate")
        action = st.radio("Action", ["Nettoyer", "Générer 15 min", "Index journaliers"], horizontal=True)
        st.divider()

        if action == "Nettoyer":
            ti = st.number_input("Coefficient TI", value=1.0, step=0.1, key="ti_clean")
            if st.button("Reset zone", key="reset_clean"):
                st.session_state.data_clean = ""
                st.rerun()
            data = st.text_area("Colle tes données", height=160, key="data_clean")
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
                    st.session_state.compteur += 1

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
                st.session_state.compteur += 1

        elif action == "Index journaliers":
            ti = st.number_input("Coefficient TI", value=1.0, step=0.1, key="ti_index")
            mode = st.radio("Mode", ["Consommation totale", "Lissage 15 min"], horizontal=True)
            profil = "Uniforme"
            if mode == "Lissage 15 min":
                with st.expander("Paramètres avancés de lissage"):
                    profil = st.selectbox("Profil", ["Uniforme", "Journée plus chargée", "Soirée plus chargée", "Hiver", "Été"])
            if st.button("Reset zone", key="reset_index"):
                st.session_state.data_index = ""
                st.rerun()
            data = st.text_area("Colle les index", height=160, key="data_index")

            if st.button("Traiter", type="primary") and data.strip():
                rows = []
                for line in data.strip().splitlines():
                    cleaned = line.replace("\t", " ").replace("(DST)", "").replace("(CET)", "")
                    parts = [p.strip() for p in cleaned.split() if p.strip()]
                    if len(parts) < 2:
                        continue
                    if len(parts) >= 3 and ":" in parts[1]:
                        date_str = parts[0] + " " + parts[1]
                        value_parts = parts[2:]
                    else:
                        date_str = parts[0]
                        value_parts = parts[1:]
                    nums = []
                    for v in value_parts:
                        c = v.replace("kWh", "").replace("kvarh", "").replace(",", ".").strip()
                        try:
                            nums.append(float(c) * ti)
                        except:
                            pass
                    if nums:
                        rows.append([date_str] + nums)

                if len(rows) >= 2:
                    df = pd.DataFrame(rows)
                    df.columns = ["Date"] + [f"C{i}" for i in range(1, df.shape[1])]

                    if mode == "Consommation totale":
                        msg = ""
                        for col in df.columns[1:]:
                            if pd.api.types.is_numeric_dtype(df[col]):
                                conso = df[col].iloc[-1] - df[col].iloc[0]
                                msg += f"{col} : {conso:.3f}\n"
                        st.success(msg or "Aucune donnée numérique")
                        st.dataframe(df)
                        sauvegarder_historique("Consommation totale", df)
                        st.session_state.compteur += 1
                    else:
                        res = []
                        for i in range(len(df) - 1):
                            date_str = str(df.iloc[i, 0])
                            start = None
                            for fmt in ("%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
                                try:
                                    start = datetime.strptime(date_str, fmt)
                                    break
                                except:
                                    try:
                                        start = datetime.strptime(date_str[:10], fmt)
                                        break
                                    except:
                                        continue
                            if not start:
                                continue
                            for col in df.columns[1:]:
                                if pd.api.types.is_numeric_dtype(df[col]):
                                    conso_jour = df[col].iloc[i + 1] - df[col].iloc[i]
                                    if profil == "Journée plus chargée":
                                        coef = [1.8 if 8 <= (q*15)//60 < 18 else 0.9 if 18 <= (q*15)//60 < 22 else 0.5 for q in range(96)]
                                    elif profil == "Soirée plus chargée":
                                        coef = [0.7 if 8 <= (q*15)//60 < 18 else 1.8 if 18 <= (q*15)//60 < 22 else 0.6 for q in range(96)]
                                    elif profil == "Hiver":
                                        coef = [1.2 if 8 <= (q*15)//60 < 18 else 1.6 if 18 <= (q*15)//60 < 22 else 0.8 for q in range(96)]
                                    elif profil == "Été":
                                        coef = [1.6 if 8 <= (q*15)//60 < 18 else 1.0 if 18 <= (q*15)//60 < 22 else 0.4 for q in range(96)]
                                    else:
                                        coef = [1.0] * 96
                                    total_coef = sum(coef)
                                    for q in range(96):
                                        moment = start + timedelta(minutes=15 * q)
                                        val = conso_jour * coef[q] / total_coef
                                        res.append([moment.strftime("%d.%m.%Y %H:%M"), col, round(val, 6)])
                        if res:
                            dfr = pd.DataFrame(res, columns=["Date", "Colonne", "Valeur_15min"])
                            st.dataframe(dfr)
                            st.text_area("Copier", dfr.to_csv(index=False, sep="\t"), height=150)
                            sauvegarder_historique("Lissage 15 min", dfr)
                            st.success(f"{len(dfr)} points générés")
                            st.session_state.compteur += 1
                        else:
                            st.warning("Aucune courbe générée")
                else:
                    st.warning("Pas assez de lignes")

    elif st.session_state.page == "Historique":
        st.header("Historique")
        if not st.session_state.historique:
            st.info("Aucun historique")
        else:
            for i, item in enumerate(st.session_state.historique):
                with st.expander(f"{item['date']} - {item['nom']}"):
                    dfh = item["df"]
                    st.dataframe(dfh)
                    numeric = dfh.select_dtypes(include="number").columns
                    if len(numeric) > 0:
                        fig = px.line(dfh, y=numeric[0], title="Évolution", markers=True)
                        st.plotly_chart(fig, use_container_width=True, key=f"chart_{i}")

    elif st.session_state.page == "Analyseur":
        st.header("Analyseur")
        st.write("Section en cours de développement")