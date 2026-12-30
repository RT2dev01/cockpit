import re
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

TZ = "Europe/Zurich"
FORMAT_DATE = "%d.%m.%Y %H:%M"
PROFILS = ["Uniforme", "Journée plus chargée", "Soirée plus chargée", "Hiver", "Été"]
# (coefficient 8h-18h, coefficient 18h-22h, coefficient du reste)
COEFS = {"Uniforme": (1, 1, 1), "Journée plus chargée": (1.8, .9, .5),
         "Soirée plus chargée": (.7, 1.8, .6), "Hiver": (1.2, 1.6, .8), "Été": (1.6, 1.0, .4)}
MOTIF_DATE = re.compile(
    r"^\s*(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./]\d{1,2}[./]\d{4})(?:[ T\t;]+(\d{1,2}:\d{2}(?::\d{2})?))?")

FORMATS_COURBE = ("%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M")
FUSEAUX_FIXES = {"Heure d'hiver toute l'année (UTC+1)": "Etc/GMT-1", "UTC": "UTC"}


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
    if heure and re.fullmatch(r"24:00(:00)?", heure):
        d += timedelta(days=1)  # 24:00 = 00:00 le lendemain
    elif heure:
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


def consommation_index(valeurs, reperes, nom):
    """
    Consommation d'une suite d'index (triée par date), même si le compteur a été remplacé.
    Un relevé isolé, trop bas ou trop haut par rapport à ses voisins, est ignoré (faute de frappe).
    Sinon une baisse = nouveau compteur : on additionne avant et après, l'intervalle de la baisse compte 0.
    """
    points, alertes = list(zip(valeurs, reperes)), []
    i = 1
    while i < len(points):
        if points[i][0] < points[i - 1][0]:
            if i + 1 < len(points) and points[i + 1][0] >= points[i - 1][0]:
                faux = i
            elif i >= 2 and points[i][0] >= points[i - 2][0]:
                faux = i - 1
            else:
                faux = None
            if faux is not None:
                v, repere = points.pop(faux)
                alertes.append(f"{nom} : relevé {v:.12g} ({repere}) incohérent avec ses voisins, ignoré. À vérifier.")
                i = max(1, faux)
                continue
            alertes.append(f"{nom} : l'index passe de {points[i - 1][0]:.12g} à {points[i][0]:.12g} ({points[i][1]}), traité "
                           "comme un changement de compteur. La consommation entre ces deux relevés est inconnue "
                           "et compte pour 0.")
        i += 1
    total = sum(max(b[0] - a[0], 0) for a, b in zip(points, points[1:]))
    return total, alertes


def consommation_totale(df):
    lignes, alertes = [], []
    for col in [c for c in df.columns if c not in ("Horodatage", "Date")]:
        total, notes = consommation_index(df[col].tolist(), df["Date"].tolist(), col)
        lignes.append([col, df[col].iloc[0], df[col].iloc[-1], round(total, 3)])
        alertes += notes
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
        total, notes = consommation_index(valeurs, [f"ligne {no + 2}" for no in df.index], col)
        resultat[col[-2:]] = total * ti
        alertes += notes
    return resultat, alertes


def vers_excel(df):
    tampon = BytesIO()
    df.to_excel(tampon, index=False)
    return tampon.getvalue()


# ---------------------------------------------------------------- Analyseur : calculs
def dates_texte(textes):
    """Lit des dates texte. Rapide si le format est constant, tolérant sinon. 24:00 = 00:00 le lendemain."""
    minuit = textes.str.contains(r"\b24:00", regex=True)
    if minuit.any():
        textes = textes.str.replace(r"\b24:00", "00:00", regex=True)
    dates = None
    for fmt in FORMATS_COURBE:
        essai = pd.to_datetime(textes, format=fmt, errors="coerce")
        if essai.notna().mean() > .5:
            dates = essai
            break
    if dates is None:
        dates = pd.Series(pd.NaT, index=textes.index, dtype="datetime64[ns]")
    reste = dates.isna()
    if reste.any():
        iso = textes[reste].str.match(r"\d{4}-").all()
        dates = dates.astype("datetime64[ns]")
        dates[reste] = pd.to_datetime(textes[reste], dayfirst=not iso, format="mixed", errors="coerce")
    return dates + pd.to_timedelta(minuit.astype(int), unit="D")


def lire_moments(serie, fuseau, base):
    """Dates du fichier -> instants en heure suisse. Retourne (moments, alertes)."""
    if isinstance(serie.dtype, pd.DatetimeTZDtype):
        return serie.dt.tz_convert(TZ), []
    if pd.api.types.is_datetime64_any_dtype(serie):
        naives = serie
    else:
        textes = serie.astype(str).str.strip()
        if textes.str.contains(r"\d:\d{2}.*(?:Z|[+-]\d{2}:?\d{2})$", regex=True).mean() > .5:
            return pd.to_datetime(textes, utc=True, format="mixed", errors="coerce").dt.tz_convert(TZ), []
        naives = dates_texte(textes)
    if base in FUSEAUX_FIXES:
        return naives.dt.tz_localize(FUSEAUX_FIXES[base]).dt.tz_convert(TZ), []
    if fuseau is not None:
        ete = fuseau.astype(str).str.strip().isin(["CEST", "DST"]).to_numpy()
    else:
        # Octobre : 02:xx existe deux fois, d'abord en heure d'été, puis en heure d'hiver
        connues = naives.dropna()
        decroissant = len(connues) > 1 and connues.iloc[0] > connues.iloc[-1]
        ete = (naives.groupby(naives, dropna=False).cumcount(ascending=not decroissant) == 0).to_numpy()
    moments = naives.dt.tz_localize(TZ, ambiguous=ete, nonexistent="NaT")
    if base == "Automatique" and (moments.isna() & naives.notna()).any():
        # 02:xx le jour du passage à l'heure d'été n'existe pas en Suisse : fichier en heure d'hiver fixe
        return (naives.dt.tz_localize("Etc/GMT-1").dt.tz_convert(TZ),
                ["Le fichier semble être en heure d'hiver toute l'année (UTC+1) : converti en heure suisse."])
    return moments, []


def lire_nombres(serie):
    """Version rapide de nombre() pour une colonne. Vide ou illisible -> NaN."""
    if pd.api.types.is_numeric_dtype(serie):
        return serie.astype(float)
    textes = serie.astype("object").where(serie.notna(), "").astype(str)
    textes = textes.str.replace(r"(?i)k?varh|k?wh?\b|['’\s]", "", regex=True)
    mixtes = textes.str.contains(",", regex=False) & textes.str.contains(".", regex=False)
    valeurs = pd.to_numeric(textes.str.replace(",", ".", regex=False), errors="coerce").astype(float)
    for i in textes.index[mixtes]:
        try:
            valeurs[i] = nombre(textes[i])
        except ValueError:
            pass
    return valeurs


@st.cache_data(show_spinner="Lecture du fichier…", max_entries=10)
def lire_fichier_cache(nom, contenu):
    f = BytesIO(contenu)
    f.name = nom
    return lire_fichier(f)


@st.cache_data(show_spinner="Préparation de la courbe…", max_entries=20)
def preparer_courbe(dates, valeurs, fuseau, unite, fin_intervalle, base):
    """Retourne (courbe triée : Moment, kWh, kW ; pas en minutes ; alertes)."""
    dates, valeurs = dates.reset_index(drop=True), valeurs.reset_index(drop=True)
    moments, alertes = lire_moments(dates, None if fuseau is None else fuseau.reset_index(drop=True), base)
    v = lire_nombres(valeurs)
    vides = valeurs.isna() | valeurs.astype(str).str.strip().eq("")
    for nb, texte in ((int((moments.isna()).sum()), "date(s) illisible(s) ou inexistante(s), ligne(s) ignorée(s)"),
                      (int((vides & moments.notna()).sum()), "valeur(s) vide(s), ignorée(s) et non comptée(s) comme 0"),
                      (int((v.isna() & ~vides).sum()), "valeur(s) illisible(s), ignorée(s)")):
        if nb:
            alertes.append(f"{nb} {texte}")
    df = pd.DataFrame({"Moment": moments, "v": v}).dropna().sort_values("Moment", kind="stable")
    doublons = int(df["Moment"].duplicated().sum())
    if doublons:
        alertes.append(f"{doublons} date(s) en double : seule la première valeur est gardée")
        df = df.drop_duplicates("Moment")
    df = df.reset_index(drop=True)
    if len(df) < 2:
        raise ValueError("il faut au moins deux points lisibles. Vérifie les colonnes choisies dans Réglages.")

    ecarts = df["Moment"].diff().dt.total_seconds().div(60).iloc[1:]
    pas = float(ecarts.mode().iloc[0])
    manquants = int((ecarts[ecarts > pas] / pas - 1).round().sum())
    if manquants:
        alertes.append(f"{manquants} point(s) manquant(s) : l'énergie totale est sous-estimée d'autant")
    if (ecarts < pas).any():
        alertes.append(f"Pas de temps irrégulier : {pas:g} min retenu pour convertir en kW")
    if pas > 60:
        alertes.append("Pas de temps supérieur à 1 h : pointe et heures pleines/creuses ne sont pas fiables")
    if (df["v"] < 0).any():
        alertes.append(f"{int((df['v'] < 0).sum())} valeur(s) négative(s) : injection ou erreur ?")

    if fin_intervalle:
        df["Moment"] -= pd.Timedelta(minutes=pas)
    v = df.pop("v") / (1000 if unite in ("Wh", "W") else 1)
    puissance = unite in ("kW", "W")
    df["kWh"] = v * pas / 60 if puissance else v
    df["kW"] = v if puissance else v * 60 / pas
    return df, pas, alertes


def masque_hp(moments, heure_debut, heure_fin, jours_hc):
    return (moments.dt.hour >= heure_debut) & (moments.dt.hour < heure_fin) & ~moments.dt.dayofweek.isin(jours_hc)


def indicateurs(df, pas):
    """df : Moment, kWh, kW, HP (booléen)."""
    total, pointe, moyenne = df["kWh"].sum(), df["kW"].max(), df["kW"].mean()
    hp = df.loc[df["HP"], "kWh"].sum()
    return {"total": total, "pointe": pointe, "date_pointe": df.loc[df["kW"].idxmax(), "Moment"],
            "moyenne": moyenne, "talon": df["kW"].quantile(.05), "hp": hp, "hc": total - hp,
            "facteur": moyenne / pointe if pointe > 0 else 0, "heures": total / pointe if pointe > 0 else 0,
            "duree_h": len(df) * pas / 60}


def bilan(df, periode, prix=(0, 0, 0)):
    """Totaux par jour ("D") ou par mois ("M"). prix : ct/kWh HP, ct/kWh HC, CHF/kW de pointe mensuelle."""
    cle = df["Moment"].dt.tz_localize(None).dt.to_period(periode)
    d = df.assign(hp=df["kWh"].where(df["HP"], 0), hc=df["kWh"].where(~df["HP"], 0))
    res = d.groupby(cle).agg(HP=("hp", "sum"), HC=("hc", "sum"), Total=("kWh", "sum"), Pointe=("kW", "max"))
    res.columns = ["HP (kWh)", "HC (kWh)", "Total (kWh)", "Pointe (kW)"]
    if periode == "M" and any(prix):
        res["Coût (CHF)"] = ((res["HP (kWh)"] * prix[0] + res["HC (kWh)"] * prix[1]) / 100
                             + res["Pointe (kW)"] * prix[2])
    res.index = res.index.strftime("%d.%m.%Y" if periode == "D" else "%m.%Y")
    return res.rename_axis("Jour" if periode == "D" else "Mois").reset_index()


def plus_fortes_pointes(df, n=10):
    """Une pointe par jour, pour ne pas lister dix quarts d'heure voisins."""
    top = df.loc[df.groupby(df["Moment"].dt.date)["kW"].idxmax()].nlargest(n, "kW")
    jours = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
    return pd.DataFrame({"Date": top["Moment"].dt.strftime(FORMAT_DATE),
                         "Jour": [jours[j] for j in top["Moment"].dt.dayofweek], "Puissance (kW)": top["kW"]})


def alleger(df, pas, maximum=4000):
    """Réduit le nombre de points tracés en gardant le min et le max de chaque tranche, et coupe la ligne aux trous."""
    trous = df.loc[df["Moment"].diff() > pd.Timedelta(minutes=pas * 1.5), "Moment"] if pas else []
    if len(df) > maximum:
        tranche = df.groupby(df.index // -(-len(df) // (maximum // 2)))["kW"]
        df = df.loc[sorted(set(tranche.idxmin()) | set(tranche.idxmax()))]
    if len(trous):
        vides = pd.DataFrame({"Moment": trous - pd.Timedelta(minutes=pas / 2), "kW": float("nan")})
        df = pd.concat([df[["Moment", "kW"]], vides]).sort_values("Moment")
    return df


@st.cache_data(show_spinner="Création du fichier Excel…", max_entries=5)
def export_analyse(resume, mensuel, pointes, courbe):
    tampon = BytesIO()
    with pd.ExcelWriter(tampon, engine="openpyxl") as x:
        for nom, table in (("Résumé", resume), ("Par mois", mensuel), ("Pointes", pointes), ("Courbe", courbe)):
            table.to_excel(x, sheet_name=nom, index=False)
            for cellules in x.sheets[nom].iter_cols(max_row=1):
                x.sheets[nom].column_dimensions[cellules[0].column_letter].width = 22
    return tampon.getvalue()


# ---------------------------------------------------------------- Interface
STYLE = """<style>
.block-container {max-width: 1240px; padding-top: 4.5rem; padding-bottom: 4rem}
/* Chiffres clés : étroits, alignés, jamais coupés */
[data-testid="stMetricValue"], [data-testid="stMetricValue"] * {
    font-family: "Barlow Semi Condensed", sans-serif; font-weight: 600; font-variant-numeric: tabular-nums;
    white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: anywhere}
[data-testid="stMetricValue"] {font-size: 1.9rem; line-height: 1.2}
/* Vignettes de l'accueil : bandeau large au lieu d'un grand carré */
.st-key-accueil [data-testid="stImage"] img {height: 150px; object-fit: cover; border-radius: 4px}
@media (max-width: 640px) {.st-key-accueil [data-testid="stImage"] img {height: 220px}}
.st-key-accueil h3 {padding-bottom: 0}
/* Boutons "Ouvrir" toujours en bas des cartes, donc alignés */
.st-key-accueil [class*="st-key-ouvrir_"] {margin-top: auto}
.part {display: flex; gap: 2px; height: 14px; margin-bottom: .5rem}
.part div:first-child {border-radius: 4px 0 0 4px}
.part div:last-child {border-radius: 0 4px 4px 0}
.legende {display: flex; flex-wrap: wrap; justify-content: space-between; gap: .25rem 1.5rem; font-size: .95rem}
.legende i {display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: .45rem}
</style>"""


def initialiser():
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


def entete(titre, description):
    st.title(titre, anchor=False)
    st.markdown(f":gray[{description}]")


def energie(x, reference=None):
    """kWh, ou MWh à partir de 10'000 kWh (reference : même unité pour plusieurs chiffres liés)."""
    return f"{fmt(x / 1000, 2)} MWh" if abs(x if reference is None else reference) >= 10000 else f"{fmt(x, 1)} kWh"


def barre_hp_hc(hp, hc):
    """Répartition jour / nuit : orange = heures pleines, bleu = heures creuses, partout dans l'app."""
    total = hp + hc
    if hp < 0 or hc < 0 or total <= 0:
        return
    c, p = couleurs(), hp / total * 100
    st.html(f'''<div class="part"><div style="width:{p:.2f}%;background:{c["hp"]}"></div>
        <div style="width:{100 - p:.2f}%;background:{c["hc"]}"></div></div>
        <div class="legende"><span><i style="background:{c["hp"]}"></i>Heures pleines {p:.0f} %</span>
        <span><i style="background:{c["hc"]}"></i>Heures creuses {100 - p:.0f} %</span></div>''')


def tableau(df, decimales=1):
    """Petit tableau avec séparateur de milliers suisse."""
    nombres = list(df.select_dtypes("number").columns)
    st.dataframe(df.style.format({n: lambda v: fmt(v, decimales) for n in nombres}), hide_index=True,
                 height=35 * (min(len(df), 24) + 1) + 3)


def montrer_alertes(alertes, titre="Points à vérifier"):
    if alertes:
        with st.expander(f"{titre} ({len(alertes)})", expanded=True, icon=":material/warning:"):
            st.text("\n".join(alertes[:100]))


def boutons_telechargement(df, cle):
    """Les fichiers sont créés au clic (fonctions), pas à chaque affichage de la page.
    on_click="ignore" est nécessaire : recharger la page au clic supprimerait le fichier avant son envoi."""
    c1, c2 = st.columns(2)
    c1.download_button("Télécharger en CSV", lambda: df.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       f"{cle}.csv", "text/csv", key=f"csv_{cle}", on_click="ignore",
                       icon=":material/download:", width="stretch")
    c2.download_button("Télécharger en Excel", lambda: vers_excel(df), f"{cle}.xlsx", key=f"xlsx_{cle}",
                       on_click="ignore", icon=":material/download:", width="stretch")


def afficher_resultat(cle):
    r = st.session_state.resultats.get(cle)
    if not r:
        return
    df = r["df"]
    st.subheader("Résultat", anchor=False)
    if list(df.columns) == ["HP", "HC"]:
        hp, hc = df.iloc[0]
        c1, c2, c3 = st.columns(3)
        c1.metric("Heures pleines", f"{fmt(hp, 2)} kWh")
        c2.metric("Heures creuses", f"{fmt(hc, 2)} kWh")
        c3.metric("Total", f"{fmt(hp + hc, 2)} kWh")
        barre_hp_hc(hp, hc)
    else:
        st.success(r["message"], icon=":material/check:")
    montrer_alertes(r["alertes"])
    if "Consommation" in df.columns:
        tableau(df, 3)
    elif list(df.columns) != ["HP", "HC"]:
        st.dataframe(df, hide_index=True)
    if r["copie"]:
        st.text_area("Copier", r["df"].to_csv(index=False, sep="\t", decimal=","), height=150)
    boutons_telechargement(r["df"], cle)


def vider(cle_texte, cle_resultat):
    st.session_state[cle_texte] = ""
    st.session_state.resultats.pop(cle_resultat, None)


SECTIONS = {  # titre : (icône, description)
    "Indextrad": (":material/speed:", "Consommation HP et HC à partir des relevés d'index."),
    "DataTranslate": (":material/transform:", "Nettoyer des données et lisser des index en 15 min."),
    "Analyseur": (":material/monitoring:", "Pointe, talon, répartition et profil d'une courbe de charge."),
    "Historique": (":material/history:", "Retrouver et télécharger les derniers traitements."),
}


def creer_pages():
    fonctions = {"Indextrad": page_indextrad, "DataTranslate": page_datatranslate,
                 "Analyseur": page_analyseur, "Historique": page_historique}
    return {"Accueil": st.Page(page_accueil, title="Accueil", icon=":material/home:", default=True),
            **{nom: st.Page(f, title=nom, icon=SECTIONS[nom][0], url_path=nom.lower())
               for nom, f in fonctions.items()}}


def page_accueil():
    entete("Data Manager", "Traite tes index énergétiques et analyse tes courbes de charge.")
    with st.container(key="accueil"):
        for colonne, (nom, (_, description)) in zip(st.columns(4), SECTIONS.items()):
            with colonne.container(border=True, height="stretch"):
                image = Path(__file__).parent / "images" / f"{nom.lower()}.jpg"
                if image.exists():
                    st.image(str(image), width="stretch")
                st.subheader(nom, anchor=False)
                st.markdown(f":gray[{description}]")
                if st.button("Ouvrir", key=f"ouvrir_{nom}", width="stretch"):
                    st.switch_page(creer_pages()[nom])
    st.subheader("Derniers traitements", anchor=False)
    if st.session_state.historique:
        st.dataframe(pd.DataFrame([{"Date": h["date"], "Traitement": h["nom"], "Lignes": len(h["df"])}
                                   for h in st.session_state.historique[:5]]), hide_index=True)
        n = st.session_state.compteur
        st.caption(f"{n} traitement{'s' if n > 1 else ''} depuis l'ouverture de la page.")
    else:
        st.caption("Rien pour l'instant. Commence par Indextrad ou DataTranslate.")


def page_indextrad():
    entete("Indextrad", SECTIONS["Indextrad"][1])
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
    entete("DataTranslate", SECTIONS["DataTranslate"][1])
    action = st.radio("Action", ["Nettoyer", "Générer 15 min", "Index journaliers"], horizontal=True)
    if action == "Nettoyer":
        ti = st.number_input("Coefficient TI", value=1.0, step=0.1, key="ti_clean")
        st.button("Vider la zone", on_click=vider, args=("data_clean", "nettoyage"))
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
        st.button("Vider la zone", on_click=vider, args=("data_index", cle))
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


def graphe_historique(df, cle):
    c = couleurs()
    if "Consommation" in df.columns:
        fig = go.Figure(go.Bar(x=df["Colonne"], y=df["Consommation"], marker_color=c["courbe"], width=.4,
                               hovertemplate="%{x} : %{y:,.1f}<extra></extra>"))
        return afficher_figure(fig, c, None, cle)
    if "Valeur_15min" in df.columns:
        series = [(nom, d["Date"], d["Valeur_15min"]) for nom, d in df.groupby("Colonne")]
    else:
        series = [(nom, df["Date"], df[nom]) for nom in df.columns if re.fullmatch(r"C\d+", nom)]
    if not series:
        return None
    teintes = [c["courbe"], c["autre"], c["hp"], c["hc"]]
    fig = go.Figure()
    for (nom, dates, valeurs), teinte in zip(series, teintes):
        d = pd.DataFrame({"Moment": dates_texte(dates.astype(str)), "kW": valeurs}).reset_index(drop=True)
        d = alleger(d, 15 if "Valeur_15min" in df.columns else None)
        fig.add_scatter(x=d["Moment"], y=d["kW"], mode="lines", name=nom, line=dict(color=teinte, width=1.5),
                        hovertemplate="%{x|%d.%m.%Y %H:%M}<br>%{y:,.3f}")
    axe_dates(fig)
    fig.update_layout(showlegend=len(series) > 1)
    afficher_figure(fig, c, None, cle)
    if len(series) > len(teintes):
        st.caption(f"Graphique limité aux {len(teintes)} premières colonnes sur {len(series)}.")


def page_historique():
    entete("Historique", "Les 10 derniers traitements. Tout s'efface si tu fermes ou recharges la page : "
                         "télécharge ce que tu veux garder.")
    if not st.session_state.historique:
        st.info("Aucun traitement pour l'instant. Commence par Indextrad ou DataTranslate.", icon=":material/history:")
        return
    noms = [f"{h['date']} - {h['nom']} (#{i + 1})" for i, h in enumerate(st.session_state.historique)]
    i = noms.index(st.selectbox("Traitement", noms))
    df = st.session_state.historique[i]["df"]
    graphe_historique(df, f"graphe_{i}")
    if "Consommation" in df.columns or list(df.columns) == ["HP", "HC"]:
        tableau(df, 3)
    else:
        st.dataframe(df, hide_index=True)
    boutons_telechargement(df, f"historique_{i}")


def fmt(valeur, decimales=0):
    """12345.6 -> 12'346"""
    return f"{valeur:,.{decimales}f}".replace(",", "'")


def couleurs():
    """Orange = heures pleines, bleu = heures creuses, vert = puissance."""
    if st.context.theme.type == "light":
        return {"hp": "#f47230", "hc": "#257de0", "courbe": "#00b894", "autre": "#6a4ce2", "texte": "#14222e",
                "fond": "#ffffff", "grille": "#e1e8ed",
                "echelle": ["#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"]}
    return {"hp": "#e76624", "hc": "#338ced", "courbe": "#00a888", "autre": "#9887ef", "texte": "#e8eef3",
            "fond": "#0f1a24", "grille": "#253442",
            "echelle": ["#0e3d7e", "#1b64be", "#338ced", "#84b9f3", "#cce3fd"]}


def afficher_figure(fig, c, unite_y, cle=None):
    fig.update_layout(height=420, margin=dict(l=10, r=10, t=30, b=10), separators=".'", bargap=.35, barcornerradius=3,
                      font=dict(family="Barlow, sans-serif", size=14),
                      legend=dict(orientation="h", y=1.1, x=0, title=None, traceorder="normal"),
                      hoverlabel=dict(namelength=-1))
    fig.update_xaxes(title=None, showgrid=False)
    fig.update_yaxes(title=unite_y, gridcolor=c["grille"], zeroline=False)
    st.plotly_chart(fig, width="stretch", config={"displaylogo": False, "displayModeBar": False}, key=cle)


def axe_dates(fig):
    """Dates en chiffres : Plotly écrirait les mois en anglais."""
    fig.update_xaxes(tickformatstops=[dict(dtickrange=[None, 86399999], value="%H:%M\n%d.%m.%Y"),
                                      dict(dtickrange=[86400000, "M1"], value="%d.%m.%Y"),
                                      dict(dtickrange=["M1", None], value="%m.%Y")])


def graphe_courbe(df, pas, r, c):
    trace = alleger(df, pas)
    fig = go.Figure(go.Scattergl(x=trace["Moment"].dt.tz_localize(None), y=trace["kW"], mode="lines",
                                 line=dict(color=c["courbe"], width=1.5), name="Puissance",
                                 hovertemplate="%{x|%d.%m.%Y %H:%M}<br>%{y:,.2f} kW<extra></extra>"))
    fig.add_scatter(x=[r["date_pointe"].tz_localize(None)], y=[r["pointe"]], mode="markers+text",
                    marker=dict(size=11, color=c["texte"], line=dict(color=c["fond"], width=2)),
                    text=[f"{fmt(r['pointe'], 1)} kW"],
                    textposition="top center", hoverinfo="skip")
    fig.update_layout(showlegend=False)
    fig.update_yaxes(range=[min(0, df["kW"].min() * 1.1), r["pointe"] * 1.15])
    axe_dates(fig)
    afficher_figure(fig, c, "kW")
    if len(trace) < len(df):
        st.caption(f"{fmt(len(df))} points résumés par leurs minimums et maximums : aucune pointe n'est perdue. "
                   "Réduis la période pour voir chaque point.")


def graphe_carte(df, c):
    local = df["Moment"].dt
    carte = df.pivot_table(index=local.hour, columns=local.date, values="kW", aggfunc="mean")
    fig = go.Figure(go.Heatmap(x=carte.columns, y=carte.index, z=carte.values, colorscale=c["echelle"],
                               colorbar=dict(title="kW", thickness=12),
                               hovertemplate="%{x|%d.%m.%Y}, %{y} h<br>%{z:,.2f} kW<extra></extra>"))
    axe_dates(fig)
    fig.update_yaxes(autorange="reversed", dtick=3, ticksuffix=" h", showgrid=False)
    afficher_figure(fig, c, None)
    st.caption("Puissance moyenne par heure. Une bande claire la nuit ou le week-end = consommation à questionner.")


def graphe_profil(df, c):
    local = df["Moment"].dt
    heure = local.strftime("%H:%M")
    fig = go.Figure()
    for nom, masque, couleur in (("Lundi à vendredi", local.dayofweek < 5, c["courbe"]),
                                 ("Samedi et dimanche", local.dayofweek >= 5, c["autre"])):
        if masque.any():
            profil = df[masque].groupby(heure[masque])["kW"].mean()
            fig.add_scatter(x=profil.index, y=profil, mode="lines", name=nom, line=dict(color=couleur, width=2),
                            hovertemplate="%{y:,.2f} kW")
    fig.update_layout(hovermode="x unified")
    fig.update_xaxes(categoryorder="category ascending", nticks=13)
    fig.update_yaxes(rangemode="tozero")
    afficher_figure(fig, c, "kW")


def graphe_bilan(df, mensuel, c):
    if len(mensuel) > 2:
        table = mensuel
    else:
        table = bilan(df, "D")
    x = table.columns[0]
    fig = go.Figure([go.Bar(x=table[x], y=table[f"{k} (kWh)"], name=nom, marker_color=c[k.lower()],
                            hovertemplate="%{y:,.1f} kWh")
                     for k, nom in (("HP", "Heures pleines"), ("HC", "Heures creuses"))])
    fig.update_layout(barmode="stack", hovermode="x unified")
    fig.update_xaxes(type="category")
    afficher_figure(fig, c, "kWh")


def graphe_monotone(df, c):
    q = pd.Series([i / 500 for i in range(501)])
    fig = go.Figure(go.Scatter(x=q * 100, y=df["kW"].quantile(1 - q), mode="lines",
                               line=dict(color=c["courbe"], width=2),
                               hovertemplate="%{x:.1f} % du temps au-dessus de %{y:,.2f} kW<extra></extra>"))
    fig.update_xaxes(ticksuffix=" %")
    fig.update_yaxes(rangemode="tozero")
    afficher_figure(fig, c, "kW")
    st.caption("Puissances classées de la plus haute à la plus basse. Une chute raide à gauche = pointes rares, "
               "donc plus faciles à écrêter.")


def deviner(colonnes, motif, defaut=0):
    return next((i for i, col in enumerate(colonnes) if re.search(motif, str(col), re.I)), defaut)


def page_analyseur():
    entete("Analyseur de courbe de charge", SECTIONS["Analyseur"][1])
    sources = {f"{h['date']} - {h['nom']} (#{i + 1})": h["df"]
               for i, h in enumerate(st.session_state.historique) if "Valeur_15min" in h["df"].columns}
    choix = st.radio("Source", ["Historique (lissage)", "Fichier"], horizontal=True, index=0 if sources else 1)
    if choix == "Fichier":
        f = st.file_uploader("CSV ou Excel : une colonne date et une colonne de kWh ou de kW", type=["csv", "xlsx"])
        if not f:
            return
        try:
            df = lire_fichier_cache(f.name, f.getvalue())
        except Exception as e:
            st.error(f"Fichier illisible : {e}")
            return
    elif sources:
        df = sources[st.selectbox("Traitement", list(sources))]
        st.caption(":material/info: Courbe estimée par lissage : pointe, talon et profil viennent du profil choisi, "
                   "pas d'une mesure.")
    else:
        st.info("Fais d'abord un lissage 15 min, ou importe un fichier.")
        return

    if "Colonne" in df.columns:
        noms = sorted(df["Colonne"].unique())
        col = st.selectbox("Colonne", noms) if len(noms) > 1 else noms[0]
        df = df[df["Colonne"] == col]

    # ---- Réglages : devinés, modifiables
    colonnes = list(df.columns)
    with st.expander("Réglages", icon=":material/tune:"):
        g1, g2, g3 = st.columns(3)
        col_date = g1.selectbox("Colonne date", colonnes, index=deviner(colonnes, "date|horodat|time|temps"))
        candidates = [x for x in colonnes if x not in (col_date, "Fuseau", "Colonne")]
        if not candidates:
            st.error("Aucune colonne de valeurs.")
            return
        col_val = g1.selectbox("Colonne valeurs", candidates, index=deviner(candidates, r"kwh|kw|valeur|conso"))
        unites = ["kWh", "kW", "Wh", "W"]
        nom = str(col_val).lower()
        devinee = next((u for u in unites if re.search(rf"\b{u.lower()}\b", nom.replace("_", " "))), "kWh")
        unite = g2.selectbox("Unité", unites, index=unites.index(devinee), key=f"unite_{col_val}")
        repere = g2.selectbox("L'heure indique", ["Le début de l'intervalle", "La fin de l'intervalle"])
        base = g2.selectbox("Heure du fichier", ["Automatique", "Heure suisse", *FUSEAUX_FIXES])
        hd, hf = g3.slider("Heures pleines", 0, 24, (6, 22))
        semaine = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"]
        jours_hc = g3.multiselect("Jours entiers en heures creuses", semaine, ["Sam", "Dim"])
        st.caption("Prix (facultatif, pour estimer le coût par mois)")
        p1, p2, p3 = st.columns(3)
        prix = (p1.number_input("HP (ct/kWh)", min_value=0.0, step=.5),
                p2.number_input("HC (ct/kWh)", min_value=0.0, step=.5),
                p3.number_input("Pointe mensuelle (CHF/kW)", min_value=0.0, step=.5))

    try:
        courbe, pas, alertes = preparer_courbe(df[col_date], df[col_val],
                                               df["Fuseau"] if "Fuseau" in df.columns else None,
                                               unite, repere.startswith("La fin"), base)
    except Exception as e:
        st.error(f"Analyse impossible : {e}")
        return

    premier, dernier = courbe["Moment"].iloc[0].date(), courbe["Moment"].iloc[-1].date()
    periode = st.date_input("Période", (premier, dernier), min_value=premier, max_value=dernier, format="DD.MM.YYYY")
    if len(periode) < 2:
        st.info("Choisis aussi la date de fin.")
        return
    debut, fin = pd.Timestamp(periode[0], tz=TZ), pd.Timestamp(periode[1] + timedelta(days=1), tz=TZ)
    data = courbe[(courbe["Moment"] >= debut) & (courbe["Moment"] < fin)].reset_index(drop=True)
    if data.empty:
        st.warning("Aucune donnée sur cette période.")
        return
    data["HP"] = masque_hp(data["Moment"], hd, hf, [semaine.index(j) for j in jours_hc])
    r = indicateurs(data, pas)
    mensuel, pointes = bilan(data, "M", prix), plus_fortes_pointes(data)

    # ---- Chiffres clés
    ligne1 = st.columns(4)
    ligne1[0].metric("Consommation", energie(r["total"]))
    ligne1[1].metric("Heures pleines", energie(r["hp"], r["total"]))
    ligne1[2].metric("Heures creuses", energie(r["hc"], r["total"]))
    if any(prix):
        ligne1[3].metric("Coût estimé", f"{fmt(mensuel['Coût (CHF)'].sum())} CHF",
                         help="Énergie HP et HC + pointe de chaque mois. Un mois entamé compte une pointe entière.")
    else:
        ligne1[3].metric("Durée d'utilisation", f"{fmt(r['heures'])} h",
                         help="Consommation ÷ pointe, sur la période affichée.")
    barre_hp_hc(r["hp"], r["hc"])
    ligne2 = st.columns(4)
    ligne2[0].metric("Pointe", f"{fmt(r['pointe'], 1)} kW", help=f"Atteinte le {r['date_pointe']:{FORMAT_DATE}}")
    ligne2[1].metric("Puissance moyenne", f"{fmt(r['moyenne'], 1)} kW")
    ligne2[2].metric("Talon", f"{fmt(r['talon'], 1)} kW",
                     help="Puissance dépassée 95 % du temps : ce qui tourne en permanence.")
    ligne2[3].metric("Facteur de charge", f"{r['facteur'] * 100:.0f} %",
                     help="Puissance moyenne ÷ pointe. Bas = pointes marquées.")
    st.caption(f"{fmt(len(data))} points de {pas:g} min, soit {fmt(r['duree_h'] / 24, 1)} jours de données. "
               f"Pointe atteinte le {r['date_pointe']:{FORMAT_DATE}}.")
    montrer_alertes(alertes)

    # ---- Un seul graphique calculé à la fois
    c = couleurs()
    vues = ["Courbe", "Carte jour × heure", "Journée type", "Répartition HP/HC", "Monotone"]
    vue = st.segmented_control("Graphique", vues, default="Courbe") or "Courbe"
    if vue == "Courbe":
        graphe_courbe(data, pas, r, c)
    elif vue == "Journée type":
        graphe_profil(data, c)
    elif vue == "Répartition HP/HC":
        graphe_bilan(data, mensuel, c)
    elif vue == "Monotone":
        graphe_monotone(data, c)
    else:
        graphe_carte(data, c)

    t1, t2 = st.columns([3, 2])
    with t1:
        st.subheader("Par mois", anchor=False)
        tableau(mensuel)
    with t2:
        st.subheader("10 plus fortes pointes", anchor=False)
        tableau(pointes)

    if st.button("Préparer l'export Excel"):
        resume = pd.DataFrame([
            ("Période", f"{periode[0]:%d.%m.%Y} - {periode[1]:%d.%m.%Y}"), ("Consommation (kWh)", r["total"]),
            ("Heures pleines (kWh)", r["hp"]), ("Heures creuses (kWh)", r["hc"]), ("Pointe (kW)", r["pointe"]),
            ("Date de la pointe", f"{r['date_pointe']:{FORMAT_DATE}}"), ("Puissance moyenne (kW)", r["moyenne"]),
            ("Talon (kW)", r["talon"]), ("Facteur de charge", r["facteur"]), ("Durée d'utilisation (h)", r["heures"]),
            *[("À vérifier", a) for a in alertes]], columns=["Indicateur", "Valeur"])
        export = data.assign(Date=data["Moment"].dt.strftime(FORMAT_DATE), Fuseau=data["Moment"].dt.strftime("%Z"),
                             Tarif=data["HP"].map({True: "HP", False: "HC"}))
        st.download_button("Télécharger l'analyse", icon=":material/download:", on_click="ignore",
                           file_name="analyse_courbe.xlsx", data=export_analyse(resume, mensuel, pointes, export[["Date", "Fuseau", "kWh", "kW", "Tarif"]]))


def main():
    st.set_page_config(page_title="Data Manager", layout="wide", page_icon="⚡")
    initialiser()
    st.html(STYLE)
    st.navigation(list(creer_pages().values()), position="top").run()


if __name__ == "__main__":
    main()
