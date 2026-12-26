import re
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

TZ = "Europe/Zurich"
FORMAT_DATE = "%d.%m.%Y %H:%M"
PROFILS = ["Uniforme", "Journée plus chargée", "Soirée plus chargée", "Hiver", "Été"]
# (coefficient 8h-18h, coefficient 18h-22h, coefficient du reste)
COEFS = {"Uniforme": (1, 1, 1), "Journée plus chargée": (1.8, .9, .5),
         "Soirée plus chargée": (.7, 1.8, .6), "Hiver": (1.2, 1.6, .8), "Été": (1.6, 1.0, .4)}
MOTIF_DATE = re.compile(
    r"^\s*(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./]\d{1,2}[./]\d{4})(?:[ T\t;]+(\d{1,2}:\d{2}(?::\d{2})?))?")


# ---------------------------------------------------------------- Lecture des données
def nombre(valeur):
    """Accepte 1'234,5 / 1 234,5 / 1.234,5 / 1234.5 / 12 kWh. Lève ValueError sinon."""
    if isinstance(valeur, (int, float)) and not pd.isna(valeur):
        return float(valeur)
    texte = re.sub(r"(?i)kvarh|kwh|['’\s]", "", str(valeur))
    if "," in texte and "." in texte:
        millier = "." if texte.rfind(",") > texte.rfind(".") else ","
        texte = texte.replace(millier, "")
    texte = texte.replace(",", ".")
    if not re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", texte):
        raise ValueError(f"nombre illisible : {valeur!r}")
    return float(texte)


def lire_date(jour, heure):
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            d = datetime.strptime(jour, fmt)
            break
        except ValueError:
            pass
    else:
        raise ValueError(f"date illisible : {jour}")
    if heure:
        h = datetime.strptime(heure[:5] if heure[1] != ":" else heure[:4], "%H:%M")
        d = d.replace(hour=h.hour, minute=h.minute)
    return d


def localiser(naive, ete=None, deja_vues=None):
    """Ajoute le fuseau suisse. En octobre, 02:xx existe deux fois : d'abord été, puis hiver."""
    if ete is None:
        ete = not (deja_vues is not None and naive in deja_vues)
    if deja_vues is not None:
        deja_vues.add(naive)
    try:
        return pd.Timestamp(naive).tz_localize(TZ, ambiguous=ete, nonexistent="raise")
    except Exception:
        raise ValueError(f"heure inexistante (passage à l'heure d'été) : {naive:{FORMAT_DATE}}")


def analyser_texte(texte, ti=1.0):
    """Retourne (tableau avec Horodatage, Date, C1..Cn ; liste des lignes rejetées)."""
    lignes, rejets, vues, largeur = [], [], set(), None
    for no, ligne in enumerate(texte.splitlines(), 1):
        if not ligne.strip():
            continue
        ete = True if re.search(r"\((DST|CEST)\)", ligne) else False if "(CET)" in ligne else None
        propre = re.sub(r"\((DST|CEST|CET)\)", " ", ligne).strip()
        try:
            m = MOTIF_DATE.match(propre)
            if not m:
                raise ValueError("pas de date en début de ligne (en-tête ?)")
            reste = re.sub(r"(?i)\b(kwh|kvarh)\b", "", propre[m.end():]).strip(" \t;")
            # Avec tabulations ou ";", les espaces sont des séparateurs de milliers
            separateur = r"\s*[\t;]\s*" if re.search(r"[\t;]", reste) else r"\s+"
            valeurs = [nombre(v) * ti for v in re.split(separateur, reste) if v.strip()]
            if not valeurs:
                raise ValueError("aucune valeur")
            if largeur and len(valeurs) != largeur:
                raise ValueError(f"{len(valeurs)} valeur(s) au lieu de {largeur}")
            horodatage = localiser(lire_date(m[1], m[2]), ete, vues)
            largeur = len(valeurs)
            date_txt = f"{horodatage:{FORMAT_DATE}}" if m[2] else f"{horodatage:%d.%m.%Y}"
            lignes.append([horodatage, date_txt] + valeurs)
        except ValueError as e:
            rejets.append(f"Ligne {no} : {e} → {ligne.strip()[:60]}")
    colonnes = ["Horodatage", "Date"] + [f"C{i}" for i in range(1, (largeur or 0) + 1)]
    return pd.DataFrame(lignes, columns=colonnes), rejets


# ---------------------------------------------------------------- Calculs
def quarts_d_heure(d1, d2):
    debut = pd.Timestamp(d1).tz_localize(TZ)
    fin = pd.Timestamp(d2 + timedelta(days=1)).tz_localize(TZ)
    return pd.date_range(debut, fin, freq="15min", inclusive="left")


def tableau_temps(index):
    return pd.DataFrame({"Date": index.strftime(FORMAT_DATE), "Fuseau": index.strftime("%Z")})


def preparer_index(df):
    """Trie par date et refuse les doublons."""
    df = df.sort_values("Horodatage").reset_index(drop=True)
    doublons = df.loc[df["Horodatage"].duplicated(), "Date"].tolist()
    if doublons:
        raise ValueError(f"Dates en double : {', '.join(doublons[:5])}")
    return df


def lisser(df, profil):
    """Répartit chaque différence d'index sur les quarts d'heure réels entre deux relevés."""
    jour, soir, nuit = COEFS[profil]
    resultats, alertes = [], []
    colonnes = [c for c in df.columns if c not in ("Horodatage", "Date")]
    for i in range(len(df) - 1):
        t0, t1 = df["Horodatage"].iloc[i], df["Horodatage"].iloc[i + 1]
        if t0.minute % 15 or t1.minute % 15:
            alertes.append(f"{df['Date'].iloc[i]} : l'heure doit tomber sur un quart d'heure, intervalle ignoré")
            continue
        moments = pd.date_range(t0, t1, freq="15min", inclusive="left")
        poids = [jour if 8 <= m.hour < 18 else soir if 18 <= m.hour < 22 else nuit for m in moments]
        if t1 - t0 > timedelta(hours=25):
            alertes.append(f"Trou entre {df['Date'].iloc[i]} et {df['Date'].iloc[i + 1]} : "
                           "consommation répartie sur toute la période")
        for col in colonnes:
            ecart = df[col].iloc[i + 1] - df[col].iloc[i]
            if ecart < 0:
                alertes.append(f"{col} : index en baisse après {df['Date'].iloc[i]}, intervalle ignoré")
                continue
            total = sum(poids)
            resultats += [[f"{m:{FORMAT_DATE}}", f"{m:%Z}", col, round(ecart * p / total, 6)]
                          for m, p in zip(moments, poids)]
    return pd.DataFrame(resultats, columns=["Date", "Fuseau", "Colonne", "Valeur_15min"]), alertes


def consommation_totale(df):
    lignes, alertes = [], []
    for col in [c for c in df.columns if c not in ("Horodatage", "Date")]:
        lignes.append([col, df[col].iloc[0], df[col].iloc[-1], round(df[col].iloc[-1] - df[col].iloc[0], 3)])
        if (df[col].diff() < 0).any():
            alertes.append(f"{col} : un index diminue (changement de compteur ou erreur de saisie ?)")
    return pd.DataFrame(lignes, columns=["Colonne", "Début", "Fin", "Consommation"]), alertes


def lire_fichier(f):
    if f.name.lower().endswith(".xlsx"):
        df = pd.read_excel(f)
    else:
        df = pd.read_csv(f, sep=None, engine="python", encoding="utf-8-sig", dtype=str)
    df.columns = [str(c).strip() for c in df.columns]
    return df


def calculer_indextrad(df, ti):
    manquantes = [c for c in ("Index HP", "Index HC") if c not in df.columns]
    if manquantes:
        raise ValueError(f"Colonne(s) absente(s) : {', '.join(manquantes)}. Trouvées : {', '.join(df.columns)}")
    df = df.dropna(subset=["Index HP", "Index HC"], how="all").copy()
    if len(df) < 2:
        raise ValueError("Il faut au moins deux relevés.")
    alertes = []
    col_date = next((c for c in df.columns if "date" in c.lower()), None)
    if col_date:
        iso = df[col_date].astype(str).str.match(r"\d{4}-").all()
        dates = pd.to_datetime(df[col_date], dayfirst=not iso, format="mixed", errors="coerce")
        if dates.notna().all():
            df = df.iloc[dates.argsort(kind="stable")]
        else:
            alertes.append("Dates illisibles : l'ordre du fichier a été conservé.")
    else:
        alertes.append("Pas de colonne Date : l'ordre du fichier a été conservé.")
    resultat = {}
    for col in ("Index HP", "Index HC"):
        valeurs = []
        for no, v in zip(df.index, df[col]):
            try:
                valeurs.append(nombre(v))
            except ValueError:
                raise ValueError(f"{col}, ligne {no + 2} : valeur illisible ({v!r})")
        resultat[col[-2:]] = (valeurs[-1] - valeurs[0]) * ti
        if pd.Series(valeurs).diff().lt(0).any():
            alertes.append(f"{col} : un index diminue, vérifie les relevés.")
    return resultat, alertes


def vers_excel(df):
    tampon = BytesIO()
    df.to_excel(tampon, index=False)
    return tampon.getvalue()


def courbe_de_charge(df, heure_debut_hp, heure_fin_hp, weekend_en_hc):
    """df : colonnes Date et Valeur (kWh par quart d'heure)."""
    dates = pd.to_datetime(df["Date"], format=FORMAT_DATE)
    hp = (dates.dt.hour >= heure_debut_hp) & (dates.dt.hour < heure_fin_hp)
    if weekend_en_hc:
        hp &= dates.dt.dayofweek < 5
    i = df["Valeur"].idxmax()
    return {"total": df["Valeur"].sum(), "pointe_kw": df["Valeur"].max() * 4, "date_pointe": df["Date"][i],
            "hp": df.loc[hp, "Valeur"].sum(), "hc": df.loc[~hp, "Valeur"].sum()}


# ---------------------------------------------------------------- Interface
def initialiser():
    st.session_state.setdefault("page", "Accueil")
    st.session_state.setdefault("historique", [])
    st.session_state.setdefault("compteur", 0)
    st.session_state.setdefault("resultats", {})


def enregistrer(cle, nom, df, message, alertes=(), copie=False):
    """Garde le résultat à l'écran (même après un téléchargement) et l'ajoute à l'historique."""
    st.session_state.resultats[cle] = {"df": df, "message": message, "alertes": list(alertes),
                                       "copie": copie}
    st.session_state.historique.insert(0, {"nom": nom, "df": df.copy(),
                                           "date": f"{pd.Timestamp.now(tz=TZ):{FORMAT_DATE}}"})
    del st.session_state.historique[10:]
    st.session_state.compteur += 1


def montrer_alertes(alertes, titre="Points à vérifier"):
    if alertes:
        with st.expander(f"⚠️ {titre} ({len(alertes)})", expanded=True):
            st.text("\n".join(alertes[:100]))


def boutons_telechargement(df, cle):
    c1, c2 = st.columns(2)
    c1.download_button("⬇️ CSV", df.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       f"{cle}.csv", "text/csv", key=f"csv_{cle}")
    c2.download_button("⬇️ Excel", vers_excel(df), f"{cle}.xlsx", key=f"xlsx_{cle}")


def afficher_resultat(cle):
    r = st.session_state.resultats.get(cle)
    if not r:
        return
    st.success(r["message"])
    montrer_alertes(r["alertes"])
    st.dataframe(r["df"])
    if r["copie"]:
        st.text_area("Copier", r["df"].to_csv(index=False, sep="\t", decimal=","), height=150)
    boutons_telechargement(r["df"], cle)


def vider(cle_texte, cle_resultat):
    st.session_state[cle_texte] = ""
    st.session_state.resultats.pop(cle_resultat, None)


def aller(page):
    st.session_state.page = page


def page_accueil():
    st.title("⚡ Data Manager")
    st.caption("Choisis une section")
    st.metric("Traitements effectués", st.session_state.compteur)
    pages = ["Indextrad", "DataTranslate", "Historique", "Analyseur"]
    for colonne, page in zip(st.columns(4), pages):
        with colonne:
            image = Path(__file__).parent / "images" / f"{page.lower()}.jpg"
            if image.exists():
                st.image(str(image), width="stretch")
            st.button(page, width="stretch", on_click=aller, args=(page,))


def page_indextrad():
    st.header("Indextrad")
    mode = st.radio("Mode", ["Fichier", "Saisie manuelle"], horizontal=True)
    ti = st.number_input("Coefficient TI", min_value=0.0001, value=1.0, step=0.1, key="ti_indextrad")
    if mode == "Fichier":
        f = st.file_uploader("Fichier (colonnes Index HP et Index HC)", type=["csv", "xlsx"])
        if f and st.button("Calculer", type="primary"):
            st.session_state.resultats.pop("indextrad", None)
            try:
                res, alertes = calculer_indextrad(lire_fichier(f), ti)
                df = pd.DataFrame([res])
                enregistrer("indextrad", "Indextrad", df,
                            f"HP : {res['HP']:.2f} | HC : {res['HC']:.2f}", alertes)
            except Exception as e:
                st.error(f"Fichier non traité : {e}")
    else:
        c1, c2 = st.columns(2)
        hpd = c1.number_input("HP début", min_value=0.0, format="%.3f")
        hcd = c1.number_input("HC début", min_value=0.0, format="%.3f")
        hpf = c2.number_input("HP fin", min_value=0.0, format="%.3f")
        hcf = c2.number_input("HC fin", min_value=0.0, format="%.3f")
        if st.button("Calculer", type="primary"):
            hp, hc = (hpf - hpd) * ti, (hcf - hcd) * ti
            alertes = ["Un index de fin est inférieur à celui de début."] if min(hp, hc) < 0 else []
            enregistrer("indextrad", "Indextrad (saisie)", pd.DataFrame([{"HP": hp, "HC": hc}]),
                        f"HP : {hp:.2f} | HC : {hc:.2f}", alertes)
    afficher_resultat("indextrad")


def page_datatranslate():
    st.header("DataTranslate")
    action = st.radio("Action", ["Nettoyer", "Générer 15 min", "Index journaliers"], horizontal=True)
    st.divider()

    if action == "Nettoyer":
        ti = st.number_input("Coefficient TI", value=1.0, step=0.1, key="ti_clean")
        st.button("Reset zone", on_click=vider, args=("data_clean", "nettoyage"))
        data = st.text_area("Colle tes données", height=160, key="data_clean")
        if st.button("Traiter", type="primary") and data.strip():
            st.session_state.resultats.pop("nettoyage", None)
            df, rejets = analyser_texte(data, ti)
            if df.empty:
                st.error("Aucune ligne exploitable.")
                montrer_alertes(rejets, "Lignes rejetées")
            else:
                df = df.drop(columns="Horodatage").round(3)
                enregistrer("nettoyage", "Nettoyage", df, f"{len(df)} lignes traitées", rejets, copie=True)
        afficher_resultat("nettoyage")

    elif action == "Générer 15 min":
        aujourd_hui = pd.Timestamp.now(tz=TZ).date()
        d1 = st.date_input("Début", aujourd_hui)
        d2 = st.date_input("Fin", aujourd_hui)
        if st.button("Générer", type="primary"):
            st.session_state.resultats.pop("quarts", None)
            if d2 < d1:
                st.error("La date de fin est avant la date de début.")
            elif (d2 - d1).days > 1100:
                st.error("Période limitée à 3 ans.")
            else:
                df = tableau_temps(quarts_d_heure(d1, d2))
                enregistrer("quarts", "Génération 15 min", df,
                            f"{len(df)} quarts d'heure générés (00:00 à 23:45)", copie=True)
        afficher_resultat("quarts")

    else:
        ti = st.number_input("Coefficient TI", value=1.0, step=0.1, key="ti_index")
        mode = st.radio("Mode", ["Consommation totale", "Lissage 15 min"], horizontal=True)
        profil = "Uniforme"
        if mode == "Lissage 15 min":
            with st.expander("Paramètres avancés de lissage"):
                profil = st.selectbox("Profil", PROFILS)
        cle = "conso" if mode == "Consommation totale" else "lissage"
        st.button("Reset zone", on_click=vider, args=("data_index", cle))
        data = st.text_area("Colle les index (date puis valeurs)", height=160, key="data_index")
        if st.button("Traiter", type="primary") and data.strip():
            st.session_state.resultats.pop(cle, None)
            df, rejets = analyser_texte(data, ti)
            try:
                if len(df) < 2:
                    raise ValueError("Pas assez de lignes exploitables (minimum 2).")
                df = preparer_index(df)
                if mode == "Consommation totale":
                    res, alertes = consommation_totale(df)
                    enregistrer(cle, "Consommation totale", res,
                                f"Du {df['Date'].iloc[0]} au {df['Date'].iloc[-1]}", rejets + alertes)
                else:
                    res, alertes = lisser(df, profil)
                    if res.empty:
                        raise ValueError("Aucune courbe générée. " + " ; ".join(alertes[:3]))
                    enregistrer(cle, "Lissage 15 min", res, f"{len(res)} points générés",
                                rejets + alertes, copie=True)
            except ValueError as e:
                st.error(str(e))
                montrer_alertes(rejets, "Lignes rejetées")
        afficher_resultat(cle)


def page_historique():
    st.header("Historique")
    st.caption("10 derniers traitements. Effacé si tu fermes ou recharges la page : télécharge ce que tu gardes.")
    if not st.session_state.historique:
        st.info("Aucun historique")
    for i, item in enumerate(st.session_state.historique):
        with st.expander(f"{item['date']} - {item['nom']}"):
            df = item["df"]
            st.dataframe(df)
            y = next((c for c in ("Valeur_15min", "Consommation", "C1") if c in df.columns), None)
            if y:
                x = "Date" if "Date" in df.columns else "Colonne"
                trace = px.bar if y == "Consommation" else px.line
                fig = trace(df, x=x, y=y, color="Colonne" if "Valeur_15min" in df.columns else None)
                st.plotly_chart(fig, key=f"graphe_{i}")
            boutons_telechargement(df, f"historique_{i}")


def page_analyseur():
    st.header("Analyseur de courbe de charge")
    sources = {f"{h['date']} - {h['nom']} (#{i + 1})": h["df"]
               for i, h in enumerate(st.session_state.historique) if "Valeur_15min" in h["df"].columns}
    choix = st.radio("Source", ["Historique (lissage)", "Fichier"], horizontal=True)
    if choix == "Fichier":
        f = st.file_uploader("CSV ou Excel : une date et des kWh par quart d'heure", type=["csv", "xlsx"])
        if not f:
            return
        try:
            df = lire_fichier(f)
        except Exception as e:
            st.error(f"Fichier illisible : {e}")
            return
    elif sources:
        df = sources[st.selectbox("Traitement", list(sources))]
    else:
        st.info("Fais d'abord un lissage 15 min, ou importe un fichier.")
        return

    if "Colonne" in df.columns:
        col = st.selectbox("Colonne", sorted(df["Colonne"].unique()))
        df = df[df["Colonne"] == col]
    col_date = st.selectbox("Colonne date", list(df.columns),
                            index=list(df.columns).index("Date") if "Date" in df.columns else 0)
    candidates = [c for c in df.columns if c not in (col_date, "Fuseau", "Colonne")]
    if not candidates:
        st.error("Aucune colonne de valeurs.")
        return
    col_val = st.selectbox("Colonne kWh", candidates)
    hd, hf = st.slider("Heures pleines", 0, 24, (6, 22))
    weekend = st.checkbox("Week-end en heures creuses", value=True)
    try:
        textes = df[col_date].astype(str)
        iso = textes.str.match(r"\d{4}-").all()
        dates = pd.to_datetime(textes, dayfirst=not iso, format="mixed")
        data = pd.DataFrame({"Date": dates.dt.strftime(FORMAT_DATE).values,
                             "Valeur": [nombre(v) for v in df[col_val]]})
        r = courbe_de_charge(data, hd, hf, weekend)
    except Exception as e:
        st.error(f"Analyse impossible : {e}")
        return
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total", f"{r['total']:.1f} kWh")
    c2.metric("Pointe", f"{r['pointe_kw']:.1f} kW")
    c3.metric("Heures pleines", f"{r['hp']:.1f} kWh")
    c4.metric("Heures creuses", f"{r['hc']:.1f} kWh")
    st.caption(f"Pointe le {r['date_pointe']}. Valeurs attendues : un point par quart d'heure.")
    data["Puissance kW"] = data["Valeur"] * 4
    data["Moment"] = dates.values
    st.plotly_chart(px.line(data, x="Moment", y="Puissance kW", title="Courbe de charge"))


def main():
    st.set_page_config(page_title="Data Manager", layout="wide", page_icon="⚡")
    initialiser()
    page = st.session_state.page
    if page == "Accueil":
        page_accueil()
        return
    st.button("← Retour à l'accueil", on_click=aller, args=("Accueil",))
    compteur = st.sidebar.empty()
    {"Indextrad": page_indextrad, "DataTranslate": page_datatranslate,
     "Historique": page_historique, "Analyseur": page_analyseur}[page]()
    compteur.metric("Traitements effectués", st.session_state.compteur)  # après les calculs


if __name__ == "__main__":
    main()
