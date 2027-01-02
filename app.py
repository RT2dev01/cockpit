import re
import unicodedata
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


# ---------------------------------------------------------------- Fluides et unités
# unité : (facteur vers l'unité de base, est-ce une puissance ou un débit ?)
ENERGIE = {"kWh": (1, False), "MWh": (1000, False), "Wh": (.001, False),
           "kW": (1, True), "MW": (1000, True), "W": (.001, True)}
VOLUME = {"m³": (1, False), "L": (.001, False), "m³/h": (1, True), "L/h": (.001, True), "L/min": (.06, True)}
CHALEUR = {**ENERGIE, "GJ": (1000 / 3.6, False)}
# conversion : unité de base qu'on peut transformer en kWh avec un coefficient
FLUIDES = {
    "Électricité": {"icone": ":material/bolt:", "base": "kWh", "unites": ENERGIE, "teinte": "courbe"},
    "Gaz": {"icone": ":material/local_fire_department:", "base": "m³", "teinte": "hp", "conversion": True,
            "unites": {"m³": (1, False), "m³/h": (1, True), **ENERGIE}},
    "Eau": {"icone": ":material/water_drop:", "base": "m³", "unites": VOLUME, "teinte": "hc"},
    "Chaleur": {"icone": ":material/thermostat:", "base": "kWh", "unites": CHALEUR, "teinte": "hp"},
    "Froid": {"icone": ":material/ac_unit:", "base": "kWh", "unites": CHALEUR, "teinte": "hc"},
    "Mazout": {"icone": ":material/oil_barrel:", "base": "L", "teinte": "hp", "conversion": True,
               "unites": {"L": (1, False), "m³": (1000, False), "L/h": (1, True)}},
    "Air comprimé": {"icone": ":material/air:", "base": "Nm³", "teinte": "courbe",
                     "unites": {"Nm³": (1, False), "Nm³/h": (1, True)}},
    "Autre": {"icone": ":material/category:", "base": "unité", "teinte": "courbe",
              "unites": {"unité": (1, False), "unité/h": (1, True)}},
}


def debit_de(q):
    """Unité de puissance ou de débit qui correspond à une quantité : kWh -> kW, m³ -> m³/h."""
    return "kW" if q == "kWh" else f"{q}/h"


def unite_de_base(fluide, unite):
    """Gaz saisi en kWh : on reste en kWh. Sinon, l'unité de base du fluide."""
    return "kWh" if unite in CHALEUR else FLUIDES[fluide]["base"]


def motif_unite(unite):
    """Unité tolérée à côté d'un nombre. Une autre unité que celle choisie est refusée, pas ignorée."""
    motif = re.escape(unite).replace("m³", "m[³3]")
    return rf"(?<![A-Za-z])(?:{motif}{'|kvarh' if unite == 'kWh' else ''})(?![\w/])"


def decimales(x):
    """Assez de chiffres pour les petits débits d'eau, sans surcharger les grands nombres."""
    x = abs(x)
    return 1 if x >= 100 or x == 0 else 2 if x >= 1 else 3


# ---------------------------------------------------------------- Lecture des données
def nombre(valeur, unite="kWh"):
    """Accepte 1'234,5 / 1 234,5 / 1.234,5 / 1234.5 / 12 kWh (si unite = kWh). Lève ValueError sinon."""
    if isinstance(valeur, (int, float)) and not pd.isna(valeur):
        return float(valeur)
    texte = re.sub(r"['’\s]", "", re.sub(motif_unite(unite), "", str(valeur), flags=re.I))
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


def analyser_texte(texte, ti=1.0, unite="kWh"):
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
            reste = re.sub(motif_unite(unite), "", propre[m.end():], flags=re.I).strip(" \t;")
            # Avec tabulations ou ";", les espaces sont des séparateurs de milliers
            separateur = r"\s*[\t;]\s*" if re.search(r"[\t;]", reste) else r"\s+"
            valeurs = [nombre(v, unite) * ti for v in re.split(separateur, reste) if v.strip()]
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


def consommation_totale(df, unite="kWh"):
    lignes, alertes = [], []
    for col in [c for c in df.columns if c not in ("Horodatage", "Date")]:
        total, notes = consommation_index(df[col].tolist(), df["Date"].tolist(), col)
        lignes.append([col, df[col].iloc[0], df[col].iloc[-1], round(total, 6), unite])
        alertes += notes
    return pd.DataFrame(lignes, columns=["Colonne", "Début", "Fin", "Consommation", "Unité"]), alertes


def lire_fichier(f):
    if f.name.lower().endswith(".xlsx"):
        df = pd.read_excel(f)
    else:
        df = pd.read_csv(f, sep=None, engine="python", encoding="utf-8-sig", dtype=str)
    df.columns = [str(c).strip() for c in df.columns]
    return df


def calculer_indextrad(df, ti, colonnes=("Index HP", "Index HC"), unite="kWh"):
    """Retourne ({colonne: (premier index, dernier index, consommation)}, alertes)."""
    df = df.copy()
    if colonnes == ("Index",) and "Index" not in df.columns:
        # Un seul index : on accepte un autre nom s'il n'y a pas d'ambiguïté
        autres = [c for c in df.columns if "date" not in c.lower()]
        proches = [c for c in autres if "index" in c.lower()] or autres
        if len(proches) == 1:
            df = df.rename(columns={proches[0]: "Index"})
    manquantes = [c for c in colonnes if c not in df.columns]
    if manquantes:
        raise ValueError(f"Colonne(s) absente(s) : {', '.join(manquantes)}. Trouvées : {', '.join(df.columns)}")
    df = df.dropna(subset=list(colonnes), how="all").copy()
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
    for col in colonnes:
        valeurs = []
        for no, v in zip(df.index, df[col]):
            try:
                valeurs.append(nombre(v, unite))
            except ValueError:
                raise ValueError(f"{col}, ligne {no + 2} : valeur illisible ({v!r})")
        total, notes = consommation_index(valeurs, [f"ligne {no + 2}" for no in df.index], col)
        resultat[col] = (valeurs[0] * ti, valeurs[-1] * ti, total * ti)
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


def lire_nombres(serie, unite="kWh"):
    """Version rapide de nombre() pour une colonne. Vide ou illisible -> NaN."""
    if pd.api.types.is_numeric_dtype(serie):
        return serie.astype(float)
    textes = serie.astype("object").where(serie.notna(), "").astype(str)
    textes = textes.str.replace(motif_unite(unite), "", regex=True, flags=re.I).str.replace(r"['’\s]", "", regex=True)
    mixtes = textes.str.contains(",", regex=False) & textes.str.contains(".", regex=False)
    valeurs = pd.to_numeric(textes.str.replace(",", ".", regex=False), errors="coerce").astype(float)
    for i in textes.index[mixtes]:
        try:
            valeurs[i] = nombre(textes[i], unite)
        except ValueError:
            pass
    return valeurs


@st.cache_data(show_spinner="Lecture du fichier…", max_entries=10)
def lire_fichier_cache(nom, contenu):
    f = BytesIO(contenu)
    f.name = nom
    return lire_fichier(f)


@st.cache_data(show_spinner="Préparation de la courbe…", max_entries=20)
def preparer_courbe(dates, valeurs, fuseau, unite, facteur, est_debit, fin_intervalle, base):
    """Retourne (courbe triée : Moment, q = quantité, p = puissance ou débit horaire ; pas en minutes ; alertes)."""
    dates, valeurs = dates.reset_index(drop=True), valeurs.reset_index(drop=True)
    moments, alertes = lire_moments(dates, None if fuseau is None else fuseau.reset_index(drop=True), base)
    v = lire_nombres(valeurs, unite)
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
        alertes.append(f"{manquants} point(s) manquant(s) : la consommation totale est sous-estimée d'autant")
    if (ecarts < pas).any():
        alertes.append(f"Pas de temps irrégulier : {pas:g} min retenu pour calculer la puissance ou le débit")
    if pas > 60:
        alertes.append("Pas de temps supérieur à 1 h : la pointe et le profil horaire ne sont pas fiables")
    if (df["v"] < 0).any():
        alertes.append(f"{int((df['v'] < 0).sum())} valeur(s) négative(s) : injection, retour ou erreur ?")

    if fin_intervalle:
        df["Moment"] -= pd.Timedelta(minutes=pas)
    v = df.pop("v") * facteur
    df["q"] = v * pas / 60 if est_debit else v
    df["p"] = v if est_debit else v * 60 / pas
    return df, pas, alertes


def masque_hp(moments, heure_debut, heure_fin, jours_hc):
    return (moments.dt.hour >= heure_debut) & (moments.dt.hour < heure_fin) & ~moments.dt.dayofweek.isin(jours_hc)


def indicateurs(df, pas):
    """df : Moment, q (quantité), p (puissance ou débit), HP (booléen)."""
    total, pointe, moyenne = df["q"].sum(), df["p"].max(), df["p"].mean()
    hp, duree_h = df.loc[df["HP"], "q"].sum(), len(df) * pas / 60
    return {"total": total, "pointe": pointe, "date_pointe": df.loc[df["p"].idxmax(), "Moment"],
            "moyenne": moyenne, "talon": df["p"].quantile(.05), "hp": hp, "hc": total - hp,
            "facteur": moyenne / pointe if pointe > 0 else 0, "heures": total / pointe if pointe > 0 else 0,
            "duree_h": duree_h, "par_jour": total / duree_h * 24}


def bilan(df, periode, q, tarifs, prix=(0, 0, 0)):
    """Totaux par jour ("D") ou par mois ("M"). prix en CHF : par unité HP, par unité HC, par kW de pointe mensuelle.
    Sans double tarif, tout est compté au premier prix."""
    cle = df["Moment"].dt.tz_localize(None).dt.to_period(periode)
    d = df.assign(hp=df["q"].where(df["HP"], 0), hc=df["q"].where(~df["HP"], 0))
    res = d.groupby(cle).agg(HP=("hp", "sum"), HC=("hc", "sum"), Total=("q", "sum"), Pointe=("p", "max"))
    res.columns = [f"HP ({q})", f"HC ({q})", f"Total ({q})", f"Pointe ({debit_de(q)})"]
    if periode == "M" and any(prix):
        res["Coût (CHF)"] = res.iloc[:, 0] * prix[0] + res.iloc[:, 1] * prix[1] + res.iloc[:, 3] * prix[2]
    if not tarifs:
        res = res.iloc[:, 2:]
    res.index = res.index.strftime("%d.%m.%Y" if periode == "D" else "%m.%Y")
    return res.rename_axis("Jour" if periode == "D" else "Mois").reset_index()


def plus_fortes_pointes(df, p):
    """Une pointe par jour, pour ne pas lister dix quarts d'heure voisins."""
    top = df.loc[df.groupby(df["Moment"].dt.date)["p"].idxmax()].nlargest(10, "p")
    jours = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
    return pd.DataFrame({"Date": top["Moment"].dt.strftime(FORMAT_DATE),
                         "Jour": [jours[j] for j in top["Moment"].dt.dayofweek], f"Pointe ({p})": top["p"]})


def ecoulement_continu(df, pas):
    """Plus longue suite de jours complets où l'eau ne s'arrête jamais : (nombre de jours, premier jour)."""
    jours = df.groupby(df["Moment"].dt.date)["p"].agg(["min", "size"])
    complet = (jours["min"] > 0) & (jours["size"] >= 23 * 60 / pas)
    meilleur, suite, avant = (0, None), 0, None
    for jour, ok in complet.items():
        suite = (suite + 1 if avant and jour - avant == timedelta(days=1) else 1) if ok else 0
        if suite > meilleur[0]:
            meilleur = (suite, jour - timedelta(days=suite - 1))
        avant = jour
    return meilleur


def alleger(df, pas, maximum=4000):
    """Réduit le nombre de points tracés en gardant le min et le max de chaque tranche, et coupe la ligne aux trous."""
    trous = df.loc[df["Moment"].diff() > pd.Timedelta(minutes=pas * 1.5), "Moment"] if pas else []
    if len(df) > maximum:
        tranche = df.groupby(df.index // -(-len(df) // (maximum // 2)))["p"]
        df = df.loc[sorted(set(tranche.idxmin()) | set(tranche.idxmax()))]
    if len(trous):
        vides = pd.DataFrame({"Moment": trous - pd.Timedelta(minutes=pas / 2), "p": float("nan")})
        df = pd.concat([df[["Moment", "p"]], vides]).sort_values("Moment")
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
    st.session_state.setdefault("fluide", "Électricité")
    st.session_state.setdefault("unite_autre", "unité")


def enregistrer(cle, nom, df, message, alertes=(), copie=False, fluide=None, unite=None):
    """Garde le résultat à l'écran (même après un téléchargement) et l'ajoute à l'historique."""
    st.session_state.resultats[cle] = {"df": df, "message": message, "alertes": list(alertes),
                                       "copie": copie, "unite": unite}
    st.session_state.historique.insert(0, {"nom": nom, "df": df.copy(), "fluide": fluide, "unite": unite,
                                           "date": f"{pd.Timestamp.now(tz=TZ):{FORMAT_DATE}}"})
    del st.session_state.historique[10:]
    st.session_state.compteur += 1


def nom_traitement(i, h):
    return f"{h['date']} - {h['nom']}{' - ' + h['fluide'] if h['fluide'] else ''} (#{i + 1})"


def nom_fichier(*morceaux):
    """nettoyage, Électricité -> nettoyage_electricite"""
    texte = unicodedata.normalize("NFKD", "_".join(m for m in morceaux if m)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", texte.lower()).strip("_")


def garder_fluide():
    if st.session_state._fluide:  # re-cliquer sur le fluide actif le désélectionne : on l'ignore
        st.session_state.fluide = st.session_state._fluide


def garder_unite():
    st.session_state.unite_autre = st.session_state._unite_autre.strip() or "unité"


def choisir_fluide():
    """Le choix suit d'une page à l'autre."""
    st.session_state._fluide = st.session_state.fluide
    st.pills("Fluide", list(FLUIDES), key="_fluide", on_change=garder_fluide,
             format_func=lambda f: f"{FLUIDES[f]['icone']} {f}")
    return st.session_state.fluide


def choisir_unite(fluide, cle, debits=False, imposee=None, nom_colonne="", avertir=None):
    """Unité des données + conversion éventuelle. Retourne (unité lue, facteur, est un débit, unité du résultat)."""
    infos = FLUIDES[fluide]
    if fluide == "Autre" and not imposee:
        st.session_state._unite_autre = st.session_state.unite_autre
        st.text_input("Nom de l'unité", key="_unite_autre", on_change=garder_unite, placeholder="kg, pièces, bouteilles…")
        u = st.session_state.unite_autre
        infos = {"unites": {u: (1, False), f"{u}/h": (1, True)}}
    unites = [u for u, (_, debit) in infos["unites"].items() if debits or not debit]
    if imposee:
        unite, facteur, debit, resultat = imposee, 1, False, imposee
    else:
        texte = re.sub(r"m3", "m³", nom_colonne, flags=re.I).replace("_", " ")

        def presentes(liste):
            return [u for u in liste if re.search(rf"(?<![A-Za-z³]){re.escape(u)}(?![\w³/])", texte, re.I)]

        trouvees = presentes(unites)
        depart = max(trouvees, key=len) if trouvees else unites[0]
        ailleurs = presentes({u for infos_f in FLUIDES.values() for u in infos_f["unites"]})
        if ailleurs and not trouvees and fluide != "Autre":
            avertir.warning(f"La colonne « {nom_colonne} » semble être en {max(ailleurs, key=len)}, une unité que "
                            f"« {fluide} » n'utilise pas. Vérifie le fluide.")
        unite = st.selectbox("Unité des données", unites, index=unites.index(depart),
                             key=f"unite_{cle}_{fluide}_{nom_colonne}") if len(unites) > 1 else unites[0]
        facteur, debit = infos["unites"][unite]
        resultat = unite_de_base(fluide, unite) if fluide != "Autre" else unites[0]
    if infos.get("conversion") and resultat != "kWh":
        coef = st.number_input(f"Conversion en kWh (kWh par {resultat})", min_value=0.0, step=.1, format="%.3f",
                               key=f"conversion_{cle}_{fluide}",
                               help=f"Coefficient indiqué sur ta facture. 0 = rester en {resultat}.")
        if coef:
            facteur, resultat = facteur * coef, "kWh"
    return unite, facteur, debit, resultat


def choisir_coefficient(fluide, cle):
    if fluide == "Électricité":
        return st.number_input("Coefficient TI", min_value=0.0001, value=1.0, step=0.1, key=f"ti_{cle}")
    return st.number_input("Coefficient du compteur", min_value=0.0001, value=1.0, step=0.1, format="%.4f",
                           key=f"coef_{cle}", help="1 si l'index se lit directement. Sinon, valeur d'une unité "
                                                   "de l'index, par exemple 10 ou 0.01.")


def entete(titre, description):
    st.title(titre, anchor=False)
    st.markdown(f":gray[{description}]")


def quantite(x, q, reference=None):
    """12'345 kWh -> 12.35 MWh, 3.2 m³ -> 3.20 m³ (reference : même échelle pour plusieurs chiffres liés)."""
    ref = abs(x if reference is None else reference)
    if q == "kWh" and ref >= 10000:
        return f"{fmt(x / 1000, 2)} MWh"
    return f"{fmt(x, decimales(ref))} {q}"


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


def tableau(df):
    """Petit tableau avec séparateur de milliers suisse."""
    formats = {n: (lambda v, d=decimales(df[n].abs().max()): fmt(v, d)) for n in df.select_dtypes("number").columns}
    st.dataframe(df.style.format(formats), hide_index=True, height=35 * (min(len(df), 24) + 1) + 3)


def montrer_alertes(alertes, titre="Points à vérifier"):
    if alertes:
        with st.expander(f"{titre} ({len(alertes)})", expanded=True, icon=":material/warning:"):
            st.text("\n".join(alertes[:100]))


def boutons_telechargement(df, cle, fichier):
    """Les fichiers sont créés au clic (fonctions), pas à chaque affichage de la page.
    on_click="ignore" est nécessaire : recharger la page au clic supprimerait le fichier avant son envoi."""
    c1, c2 = st.columns(2)
    c1.download_button("Télécharger en CSV", lambda: df.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       f"{fichier}.csv", "text/csv", key=f"csv_{cle}", on_click="ignore",
                       icon=":material/download:", width="stretch")
    c2.download_button("Télécharger en Excel", lambda: vers_excel(df), f"{fichier}.xlsx", key=f"xlsx_{cle}",
                       on_click="ignore", icon=":material/download:", width="stretch")


def afficher_resultat(cle):
    r = st.session_state.resultats.get(cle)
    if not r:
        return
    df, q = r["df"], r["unite"]
    st.subheader("Résultat", anchor=False)
    if list(df.columns) == ["HP", "HC"]:
        hp, hc = df.iloc[0]
        c1, c2, c3 = st.columns(3)
        c1.metric("Heures pleines", f"{fmt(hp, 2)} {q}")
        c2.metric("Heures creuses", f"{fmt(hc, 2)} {q}")
        c3.metric("Total", f"{fmt(hp + hc, 2)} {q}")
        barre_hp_hc(hp, hc)
    else:
        if "Consommation" in df.columns and len(df) == 1:
            x = df["Consommation"].iloc[0]
            st.metric("Consommation", f"{fmt(x, max(2, decimales(x)))} {q}")
        st.success(r["message"], icon=":material/check:")
    montrer_alertes(r["alertes"])
    if "Consommation" in df.columns:
        tableau(df)
    elif list(df.columns) != ["HP", "HC"]:
        st.dataframe(df, hide_index=True)
    if r["copie"]:
        st.text_area("Copier", df.to_csv(index=False, sep="\t", decimal=","), height=150)
    boutons_telechargement(df, cle, nom_fichier(cle, q))


def vider(cle_texte, cle_resultat):
    st.session_state[cle_texte] = ""
    st.session_state.resultats.pop(cle_resultat, None)


SECTIONS = {  # titre : (icône, description)
    "Indextrad": (":material/speed:", "Consommation entre des relevés de compteur."),
    "DataTranslate": (":material/transform:", "Nettoyer des données et lisser des index en 15 min."),
    "Analyseur": (":material/monitoring:", "Pointe, talon, profil et coût d'une courbe de charge."),
    "Historique": (":material/history:", "Retrouver et télécharger les derniers traitements."),
}


def page_legale():
    entete("Cadre légal", "Éditeur, protection des données, conditions d'utilisation et repères.")
    st.html(Path(__file__).parent / "cadre_legal.html")


def creer_pages():
    fonctions = {"Indextrad": page_indextrad, "DataTranslate": page_datatranslate,
                 "Analyseur": page_analyseur, "Historique": page_historique}
    return {"Accueil": st.Page(page_accueil, title="Accueil", icon=":material/home:", default=True),
            **{nom: st.Page(f, title=nom, icon=SECTIONS[nom][0], url_path=nom.lower())
               for nom, f in fonctions.items()},
            "Cadre légal": st.Page(page_legale, title="Cadre légal", url_path="cadre-legal", visibility="hidden")}


def page_accueil():
    entete("Conso", "Traite tes relevés et analyse tes consommations, quel que soit le fluide.")
    choisir_fluide()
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
        st.dataframe(pd.DataFrame([{"Date": h["date"], "Traitement": h["nom"], "Fluide": h["fluide"] or "-",
                                    "Lignes": len(h["df"])}
                                   for h in st.session_state.historique[:5]]), hide_index=True)
        n = st.session_state.compteur
        st.caption(f"{n} traitement{'s' if n > 1 else ''} depuis l'ouverture de la page.")
    else:
        st.caption("Rien pour l'instant. Commence par Indextrad ou DataTranslate.")


def page_indextrad():
    entete("Indextrad", SECTIONS["Indextrad"][1])
    fluide = choisir_fluide()
    double = False
    if fluide == "Électricité":
        double = st.radio("Compteur", ["Heures pleines / heures creuses", "Index unique"],
                          horizontal=True).startswith("Heures")
    mode = st.radio("Mode", ["Fichier", "Saisie manuelle"], horizontal=True)
    c1, c2 = st.columns(2)
    with c1:
        ti = choisir_coefficient(fluide, "indextrad")
    with c2:
        unite, facteur, _, q = choisir_unite(fluide, "indextrad")
    cle, k = f"indextrad_{fluide}", ti * facteur
    colonnes = ("Index HP", "Index HC") if double else ("Index",)
    valeurs, alertes, nom = None, [], "Indextrad"
    if mode == "Fichier":
        f = st.file_uploader("Fichier (colonnes Index HP et Index HC)" if double else
                             "Fichier (une colonne date et une colonne Index)", type=["csv", "xlsx"])
        if f and st.button("Calculer", type="primary"):
            st.session_state.resultats.pop(cle, None)
            try:
                valeurs, alertes = calculer_indextrad(lire_fichier(f), k, colonnes, unite)
            except Exception as e:
                st.error(f"Fichier non traité : {e}")
    else:
        nom = "Indextrad (saisie)"
        c1, c2 = st.columns(2)
        saisies = {}
        for col in colonnes:
            court = col.removeprefix("Index ")
            saisies[col] = (c1.number_input(f"{court} début", min_value=0.0, format="%.3f"),
                            c2.number_input(f"{court} fin", min_value=0.0, format="%.3f"))
        if st.button("Calculer", type="primary"):
            valeurs = {col: (a * k, b * k, (b - a) * k) for col, (a, b) in saisies.items()}
            if any(v[2] < 0 for v in valeurs.values()):
                alertes = ["Un index de fin est inférieur à celui de début."]
    if valeurs:
        if double:
            df = pd.DataFrame([{col[-2:]: v[2] for col, v in valeurs.items()}])
        else:
            df = pd.DataFrame([["Index", *valeurs["Index"], q]],
                              columns=["Colonne", "Début", "Fin", "Consommation", "Unité"])
        enregistrer(cle, nom, df, "Calcul terminé", alertes, fluide=fluide, unite=q)
    afficher_resultat(cle)


def page_datatranslate():
    entete("DataTranslate", SECTIONS["DataTranslate"][1])
    action = st.radio("Action", ["Nettoyer", "Générer 15 min", "Index journaliers"], horizontal=True)
    if action != "Générer 15 min":
        fluide = choisir_fluide()
        c1, c2 = st.columns(2)
        with c1:
            ti = choisir_coefficient(fluide, "data")
        with c2:
            unite, facteur, _, q = choisir_unite(fluide, "data")
        infos = {"fluide": fluide, "unite": q}
    if action == "Nettoyer":
        cle = f"nettoyage_{fluide}"
        st.button("Vider la zone", on_click=vider, args=("data_clean", cle))
        data = st.text_area("Colle tes données", height=160, key="data_clean")
        if st.button("Traiter", type="primary") and data.strip():
            st.session_state.resultats.pop(cle, None)
            df, rejets = analyser_texte(data, ti * facteur, unite)
            if df.empty:
                st.error("Aucune ligne exploitable.")
                montrer_alertes(rejets, "Lignes rejetées")
            else:
                df = df.drop(columns="Horodatage").round(6)
                enregistrer(cle, "Nettoyage", df, f"{len(df)} lignes traitées, valeurs en {q}", rejets, copie=True,
                            **infos)
        afficher_resultat(cle)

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
        mode = st.radio("Mode", ["Consommation totale", "Lissage 15 min"], horizontal=True)
        profil = "Uniforme"
        if mode == "Lissage 15 min":
            with st.expander("Paramètres avancés de lissage"):
                profil = st.selectbox("Profil", PROFILS)
        cle = f"{'conso' if mode == 'Consommation totale' else 'lissage'}_{fluide}"
        st.button("Vider la zone", on_click=vider, args=("data_index", cle))
        data = st.text_area("Colle les index (date puis valeurs)", height=160, key="data_index")
        if st.button("Traiter", type="primary") and data.strip():
            st.session_state.resultats.pop(cle, None)
            df, rejets = analyser_texte(data, ti * facteur, unite)
            try:
                if len(df) < 2:
                    raise ValueError("Pas assez de lignes exploitables (minimum 2).")
                df = preparer_index(df)
                if mode == "Consommation totale":
                    res, alertes = consommation_totale(df, q)
                    enregistrer(cle, "Consommation totale", res,
                                f"Du {df['Date'].iloc[0]} au {df['Date'].iloc[-1]}", rejets + alertes, **infos)
                else:
                    res, alertes = lisser(df, profil)
                    if res.empty:
                        raise ValueError("Aucune courbe générée. " + " ; ".join(alertes[:3]))
                    enregistrer(cle, "Lissage 15 min", res, f"{len(res)} points générés, en {q} par 15 min",
                                rejets + alertes, copie=True, **infos)
            except ValueError as e:
                st.error(str(e))
                montrer_alertes(rejets, "Lignes rejetées")
        afficher_resultat(cle)


def graphe_historique(df, cle, fluide, unite):
    c = couleurs(fluide)
    if "Consommation" in df.columns:
        fig = go.Figure(go.Bar(x=df["Colonne"], y=df["Consommation"], marker_color=c["courbe"], width=.4,
                               hovertemplate="%{x} : %{y:,.1f}<extra></extra>"))
        return afficher_figure(fig, c, unite, cle)
    if "Valeur_15min" in df.columns:
        series = [(nom, d["Date"], d["Valeur_15min"]) for nom, d in df.groupby("Colonne")]
    else:
        series = [(nom, df["Date"], df[nom]) for nom in df.columns if re.fullmatch(r"C\d+", nom)]
    if not series:
        return None
    teintes = list(dict.fromkeys([c["courbe"], c["autre"], c["hp"], c["hc"], c["vert"], c["violet"]]))[:4]
    fig = go.Figure()
    for (nom, dates, valeurs), teinte in zip(series, teintes):
        d = pd.DataFrame({"Moment": dates_texte(dates.astype(str)), "p": valeurs}).reset_index(drop=True)
        d = alleger(d, 15 if "Valeur_15min" in df.columns else None)
        fig.add_scatter(x=d["Moment"], y=d["p"], mode="lines", name=nom, line=dict(color=teinte, width=1.5),
                        hovertemplate="%{x|%d.%m.%Y %H:%M}<br>%{y:,.3f}")
    axe_dates(fig)
    fig.update_layout(showlegend=len(series) > 1)
    afficher_figure(fig, c, f"{unite} par 15 min" if "Valeur_15min" in df.columns else unite, cle)
    if len(series) > len(teintes):
        st.caption(f"Graphique limité aux {len(teintes)} premières colonnes sur {len(series)}.")


def page_historique():
    entete("Historique", "Les 10 derniers traitements. Tout s'efface si tu fermes ou recharges la page : "
                         "télécharge ce que tu veux garder.")
    if not st.session_state.historique:
        st.info("Aucun traitement pour l'instant. Commence par Indextrad ou DataTranslate.", icon=":material/history:")
        return
    noms = [nom_traitement(i, h) for i, h in enumerate(st.session_state.historique)]
    i = noms.index(st.selectbox("Traitement", noms))
    h = st.session_state.historique[i]
    df = h["df"]
    graphe_historique(df, f"graphe_{i}", h["fluide"], h["unite"])
    if "Consommation" in df.columns or list(df.columns) == ["HP", "HC"]:
        tableau(df)
    else:
        st.dataframe(df, hide_index=True)
    boutons_telechargement(df, f"historique_{i}", nom_fichier(h["nom"], h["fluide"], h["unite"]))


def fmt(valeur, decimales=0):
    """12345.6 -> 12'346"""
    return f"{valeur:,.{decimales}f}".replace(",", "'")


def couleurs(fluide=None):
    """Orange = heures pleines, bleu = heures creuses. La courbe prend la teinte du fluide (eau bleue, gaz orange)."""
    if st.context.theme.type == "light":
        c = {"hp": "#f47230", "hc": "#257de0", "vert": "#00b894", "violet": "#6a4ce2", "texte": "#14222e",
             "fond": "#ffffff", "grille": "#e1e8ed",
             "echelle": ["#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"]}
    else:
        c = {"hp": "#e76624", "hc": "#338ced", "vert": "#00a888", "violet": "#9887ef", "texte": "#e8eef3",
             "fond": "#0f1a24", "grille": "#253442",
             "echelle": ["#0e3d7e", "#1b64be", "#338ced", "#84b9f3", "#cce3fd"]}
    teinte = FLUIDES[fluide]["teinte"] if fluide else "courbe"
    return {**c, "courbe": c["vert"] if teinte == "courbe" else c[teinte],
            "autre": c["hp"] if teinte == "hc" else c["violet"]}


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


def graphe_courbe(df, pas, r, c, p):
    trace = alleger(df, pas)
    fig = go.Figure(go.Scattergl(x=trace["Moment"].dt.tz_localize(None), y=trace["p"], mode="lines",
                                 line=dict(color=c["courbe"], width=1.5), name="Courbe",
                                 hovertemplate=f"%{{x|%d.%m.%Y %H:%M}}<br>%{{y:,.3f}} {p}<extra></extra>"))
    fig.add_scatter(x=[r["date_pointe"].tz_localize(None)], y=[r["pointe"]], mode="markers+text",
                    marker=dict(size=11, color=c["texte"], line=dict(color=c["fond"], width=2)),
                    text=[quantite(r["pointe"], p)],
                    textposition="top center", hoverinfo="skip")
    fig.update_layout(showlegend=False)
    fig.update_yaxes(range=[min(0, df["p"].min() * 1.1), r["pointe"] * 1.15])
    axe_dates(fig)
    afficher_figure(fig, c, p)
    if len(trace) < len(df):
        st.caption(f"{fmt(len(df))} points résumés par leurs minimums et maximums : aucune pointe n'est perdue. "
                   "Réduis la période pour voir chaque point.")


def graphe_carte(df, c, p):
    local = df["Moment"].dt
    carte = df.pivot_table(index=local.hour, columns=local.date, values="p", aggfunc="mean")
    fig = go.Figure(go.Heatmap(x=carte.columns, y=carte.index, z=carte.values, colorscale=c["echelle"],
                               colorbar=dict(title=p, thickness=12),
                               hovertemplate=f"%{{x|%d.%m.%Y}}, %{{y}} h<br>%{{z:,.3f}} {p}<extra></extra>"))
    axe_dates(fig)
    fig.update_yaxes(autorange="reversed", dtick=3, ticksuffix=" h", showgrid=False)
    afficher_figure(fig, c, None)
    st.caption("Moyenne par heure. Une consommation marquée la nuit ou le week-end mérite une vérification.")


def graphe_profil(df, c, p):
    local = df["Moment"].dt
    heure = local.strftime("%H:%M")
    fig = go.Figure()
    for nom, masque, couleur in (("Lundi à vendredi", local.dayofweek < 5, c["courbe"]),
                                 ("Samedi et dimanche", local.dayofweek >= 5, c["autre"])):
        if masque.any():
            profil = df[masque].groupby(heure[masque])["p"].mean()
            fig.add_scatter(x=profil.index, y=profil, mode="lines", name=nom, line=dict(color=couleur, width=2),
                            hovertemplate=f"%{{y:,.3f}} {p}")
    fig.update_layout(hovermode="x unified")
    fig.update_xaxes(categoryorder="category ascending", nticks=13)
    fig.update_yaxes(rangemode="tozero")
    afficher_figure(fig, c, p)


def graphe_bilan(df, mensuel, c, q, tarifs):
    table = mensuel if len(mensuel) > 2 else bilan(df, "D", q, tarifs)
    x = table.columns[0]
    series = (("HP", "Heures pleines", c["hp"]), ("HC", "Heures creuses", c["hc"])) if tarifs else \
        (("Total", "Consommation", c["courbe"]),)
    fig = go.Figure([go.Bar(x=table[x], y=table[f"{k} ({q})"], name=nom, marker_color=couleur,
                            hovertemplate=f"%{{y:,.2f}} {q}") for k, nom, couleur in series])
    fig.update_layout(barmode="stack", hovermode="x unified", showlegend=tarifs)
    fig.update_xaxes(type="category")
    afficher_figure(fig, c, q)


def graphe_monotone(df, c, p):
    q = pd.Series([i / 500 for i in range(501)])
    fig = go.Figure(go.Scatter(x=q * 100, y=df["p"].quantile(1 - q), mode="lines",
                               line=dict(color=c["courbe"], width=2),
                               hovertemplate=f"%{{x:.1f}} % du temps au-dessus de %{{y:,.3f}} {p}<extra></extra>"))
    fig.update_xaxes(ticksuffix=" %")
    fig.update_yaxes(rangemode="tozero")
    afficher_figure(fig, c, p)
    st.caption("Valeurs classées de la plus haute à la plus basse. Une chute raide à gauche = pointes rares, "
               "donc plus faciles à écrêter.")


def deviner(colonnes, motif, defaut=0):
    return next((i for i, col in enumerate(colonnes) if re.search(motif, str(col), re.I)), defaut)


def page_analyseur():
    entete("Analyseur de courbe de charge", SECTIONS["Analyseur"][1])
    sources = {nom_traitement(i, h): h
               for i, h in enumerate(st.session_state.historique) if "Valeur_15min" in h["df"].columns}
    imposee = None
    choix = st.radio("Source", ["Historique (lissage)", "Fichier"], horizontal=True, index=0 if sources else 1)
    if choix == "Fichier":
        fluide = choisir_fluide()
        f = st.file_uploader("CSV ou Excel : une colonne date et une colonne de consommation, puissance ou débit",
                             type=["csv", "xlsx"])
        if not f:
            return
        try:
            df = lire_fichier_cache(f.name, f.getvalue())
        except Exception as e:
            st.error(f"Fichier illisible : {e}")
            return
    elif sources:
        h = sources[st.selectbox("Traitement", list(sources))]
        df, fluide, imposee = h["df"], h["fluide"], h["unite"]
        st.caption(":material/info: Courbe estimée par lissage : pointe, talon et profil viennent du profil choisi, "
                   "pas d'une mesure.")
    else:
        st.info("Fais d'abord un lissage 15 min, ou importe un fichier.")
        return

    if "Colonne" in df.columns:
        noms = sorted(df["Colonne"].unique())
        col = st.selectbox("Colonne", noms) if len(noms) > 1 else noms[0]
        df = df[df["Colonne"] == col]

    tarifs = fluide == "Électricité"

    # ---- Réglages : devinés, modifiables
    colonnes = list(df.columns)
    avertissement = st.container()
    with st.expander("Réglages", icon=":material/tune:"):
        g1, g2, g3 = st.columns(3)
        col_date = g1.selectbox("Colonne date", colonnes, index=deviner(colonnes, "date|horodat|time|temps"))
        candidates = [x for x in colonnes if x not in (col_date, "Fuseau", "Colonne")]
        if not candidates:
            st.error("Aucune colonne de valeurs.")
            return
        col_val = g1.selectbox("Colonne valeurs", candidates,
                                index=deviner(candidates, r"kwh|kw|valeur|conso|m3|m³|volume|d[ée]bit|litre"))
        with g2:
            unite, facteur, est_debit, q = choisir_unite(fluide, "analyse", True, imposee, str(col_val),
                                                          avertissement)
        p = debit_de(q)
        repere = g2.selectbox("L'heure indique", ["Le début de l'intervalle", "La fin de l'intervalle"])
        base = g2.selectbox("Heure du fichier", ["Automatique", "Heure suisse", *FUSEAUX_FIXES])
        semaine = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"]
        hd, hf, jours_hc = 0, 24, []
        if tarifs:
            hd, hf = g3.slider("Heures pleines", 0, 24, (6, 22))
            jours_hc = g3.multiselect("Jours entiers en heures creuses", semaine, ["Sam", "Dim"])
        st.caption("Prix (facultatif, pour estimer le coût par mois)")
        p1, p2, p3 = st.columns(3)
        centimes = q == "kWh"  # l'énergie se paie en ct/kWh, les volumes en CHF/m³ ou CHF/L
        monnaie, diviseur = ("ct", 100) if centimes else ("CHF", 1)
        prix_hp = p1.number_input(f"{'HP' if tarifs else 'Prix'} ({monnaie}/{q})", min_value=0.0, step=.5,
                                  help="Eau potable + eaux usées." if fluide == "Eau" else None)
        prix_hc = p2.number_input(f"HC ({monnaie}/{q})", min_value=0.0, step=.5) if tarifs else 0
        prix_pointe = p3.number_input("Pointe mensuelle (CHF/kW)", min_value=0.0, step=.5) if p == "kW" else 0
        prix = (prix_hp / diviseur, prix_hc / diviseur, prix_pointe)

    try:
        courbe, pas, alertes = preparer_courbe(df[col_date], df[col_val],
                                               df["Fuseau"] if "Fuseau" in df.columns else None,
                                               unite, facteur, est_debit, repere.startswith("La fin"), base)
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
    mensuel, pointes = bilan(data, "M", q, tarifs, prix), plus_fortes_pointes(data, p)
    if not imposee and not est_debit and len(courbe) > 96 and courbe["q"].is_monotonic_increasing \
            and courbe["q"].iloc[0] < courbe["q"].iloc[-1]:
        alertes = alertes + ["Les valeurs ne font que monter : ce sont sans doute des index de compteur, pas des "
                             "consommations. Passe d'abord par DataTranslate > Index journaliers."]
    if fluide == "Eau" and not imposee and pas <= 60:
        jours, depuis = ecoulement_continu(data, pas)
        if jours >= 3:
            alertes = alertes + [f"L'eau n'a jamais cessé de couler pendant {jours} jours de suite, dès le "
                                 f"{depuis:%d.%m.%Y} : fuite possible, sauf usage permanent connu."]

    # ---- Chiffres clés
    utilisation = ("Durée d'utilisation", f"{fmt(r['heures'])} h", "Consommation ÷ pointe, sur la période affichée.")
    ligne1 = st.columns(4)
    ligne1[0].metric("Consommation", quantite(r["total"], q))
    if tarifs:
        ligne1[1].metric("Heures pleines", quantite(r["hp"], q, r["total"]))
        ligne1[2].metric("Heures creuses", quantite(r["hc"], q, r["total"]))
    else:
        ligne1[1].metric("Moyenne par jour", quantite(r["par_jour"], q))
        ligne1[2].metric(utilisation[0], utilisation[1], help=utilisation[2])
    if any(prix):
        ligne1[3].metric("Coût estimé", f"{fmt(mensuel['Coût (CHF)'].sum())} CHF",
                         help="Consommation et, si son prix est rempli, pointe de chaque mois. "
                              "Un mois entamé compte une pointe entière. Sans abonnement ni taxes.")
    elif tarifs:
        ligne1[3].metric(utilisation[0], utilisation[1], help=utilisation[2])
    if tarifs:
        barre_hp_hc(r["hp"], r["hc"])
    ligne2 = st.columns(4)
    ligne2[0].metric("Pointe", quantite(r["pointe"], p), help=f"Atteinte le {r['date_pointe']:{FORMAT_DATE}}")
    ligne2[1].metric("Puissance moyenne" if p == "kW" else "Débit moyen", quantite(r["moyenne"], p))
    ligne2[2].metric("Talon", quantite(r["talon"], p),
                     help="Dépassé 95 % du temps : ce qui tourne ou coule en permanence.")
    ligne2[3].metric("Facteur de charge", f"{r['facteur'] * 100:.0f} %",
                     help="Moyenne ÷ pointe. Bas = pointes marquées.")
    st.caption(f"{fmt(len(data))} points de {pas:g} min, soit {fmt(r['duree_h'] / 24, 1)} jours de données. "
               f"Pointe atteinte le {r['date_pointe']:{FORMAT_DATE}}.")
    montrer_alertes(alertes)

    # ---- Un seul graphique calculé à la fois
    c = couleurs(fluide)
    parts = "Répartition HP/HC" if tarifs else "Consommation par période"
    vues = ["Courbe", "Carte jour × heure", "Journée type", parts, "Monotone"]
    vue = st.segmented_control("Graphique", vues, default="Courbe") or "Courbe"
    if vue == "Courbe":
        graphe_courbe(data, pas, r, c, p)
    elif vue == "Journée type":
        graphe_profil(data, c, p)
    elif vue == parts:
        graphe_bilan(data, mensuel, c, q, tarifs)
    elif vue == "Monotone":
        graphe_monotone(data, c, p)
    else:
        graphe_carte(data, c, p)

    t1, t2 = st.columns([3, 2])
    with t1:
        st.subheader("Par mois", anchor=False)
        tableau(mensuel)
    with t2:
        st.subheader("10 plus fortes pointes", anchor=False)
        tableau(pointes)

    if st.button("Préparer l'export Excel"):
        lignes = [("Fluide", fluide), ("Période", f"{periode[0]:%d.%m.%Y} - {periode[1]:%d.%m.%Y}"),
                  (f"Consommation ({q})", r["total"]), (f"Moyenne par jour ({q})", r["par_jour"])]
        if tarifs:
            lignes += [(f"Heures pleines ({q})", r["hp"]), (f"Heures creuses ({q})", r["hc"])]
        lignes += [(f"Pointe ({p})", r["pointe"]), ("Date de la pointe", f"{r['date_pointe']:{FORMAT_DATE}}"),
                   (f"Moyenne ({p})", r["moyenne"]), (f"Talon ({p})", r["talon"]),
                   ("Facteur de charge", r["facteur"]), ("Durée d'utilisation (h)", r["heures"]),
                   *[("À vérifier", a) for a in alertes]]
        export = pd.DataFrame({"Date": data["Moment"].dt.strftime(FORMAT_DATE),
                               "Fuseau": data["Moment"].dt.strftime("%Z"), q: data["q"], p: data["p"]})
        if tarifs:
            export["Tarif"] = data["HP"].map({True: "HP", False: "HC"})
        st.download_button("Télécharger l'analyse", icon=":material/download:", on_click="ignore",
                           file_name=f"{nom_fichier('analyse', fluide)}.xlsx",
                           data=export_analyse(pd.DataFrame(lignes, columns=["Indicateur", "Valeur"]),
                                               mensuel, pointes, export))


def main():
    st.set_page_config(page_title="Conso", layout="wide", page_icon="⚡")
    initialiser()
    st.html(STYLE)
    pages = creer_pages()
    page = st.navigation(list(pages.values()), position="top")
    page.run()
    if page.title != "Cadre légal":
        st.divider()
        st.page_link(pages["Cadre légal"], label="Cadre légal")


if __name__ == "__main__":
    main()
