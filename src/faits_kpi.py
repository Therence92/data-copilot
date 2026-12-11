"""Faits calculés et contrôle des réponses du Copilote KPI.

Le LLM ne doit jamais calculer ni classer lui-même. Ce module :
  1. trie le résultat SQL par la mesure principale (ou chronologiquement pour une série temporelle) ;
  2. calcule en Python les rangs, écarts, parts, total, moyenne, minimum et maximum de chaque mesure,
     et les met en forme pour que le LLM n'ait plus qu'à les recopier ;
  3. vérifie la réponse rédigée : chaque chiffre cité doit exister dans le résultat ou dans ces faits,
     et chaque classement cité (« en tête », « suivi de », « 2e », « le plus bas »…) doit être exact.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

import pandas as pd

# Colonnes préférées comme mesure principale, dans cet ordre (préfixes de nom de colonne).
PRIORITE_MESURES = ("ca", "chiffre", "montant", "total", "marge", "objectif", "nb", "nombre", "quantite", "panier")
MOTS_TAUX = ("taux", "part", "pct", "pourcent", "ratio", "atteinte", "evol", "variation", "remise")
MAX_LIGNES_CLASSEMENT = 30


# ----------------------------------------------------------------------------- mise en forme
def _nb(x: float, dec: int) -> str:
    return f"{x:,.{dec}f}".replace(",", " ").replace(".", ",")


def est_taux(col: str, serie: pd.Series) -> bool:
    nom = _sans_accents(col)
    return any(m in nom for m in MOTS_TAUX) and serie.dropna().abs().le(5).all()


def formater(x: float, taux: bool) -> str:
    if x is None or pd.isna(x):
        return "n.d."
    x = round(float(x), 6 if taux else 2)
    if taux:
        return _nb(100 * x, 2) + " %"
    return _nb(x, 0 if float(x).is_integer() else 2)


# ----------------------------------------------------------------------------- structure du résultat
def _sans_accents(txt: str) -> str:
    txt = unicodedata.normalize("NFKD", str(txt).lower())
    return "".join(c for c in txt if not unicodedata.combining(c))


def colonnes_numeriques(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])]


def dimension(df: pd.DataFrame) -> str | None:
    """Première colonne de libellés (non numérique)."""
    num = colonnes_numeriques(df)
    return next((c for c in df.columns if c not in num), None)


def est_temporelle(df: pd.DataFrame, dim: str | None) -> bool:
    if dim is None:
        return False
    vals = df[dim].astype(str)
    return bool(vals.str.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?|T[1-4]|\d{4}-?T[1-4]|S[12]").all()) \
        or any(m in _sans_accents(dim) for m in ("mois", "annee", "date", "trimestre", "semaine", "periode"))


def mesure_principale(df: pd.DataFrame, preferee: str | None = None) -> str | None:
    num = colonnes_numeriques(df)
    if preferee in num:
        return preferee
    hors_taux = [c for c in num if not est_taux(c, df[c])]
    for p in PRIORITE_MESURES:
        for c in hors_taux:
            if _sans_accents(c).startswith(p):
                return c
    return (hors_taux or num or [None])[0]


def trier(df: pd.DataFrame, mesure: str | None = None) -> pd.DataFrame:
    """Résultat trié : chronologique pour une série temporelle, sinon par mesure principale décroissante."""
    if df.empty or len(df) < 2:
        return df
    dim = dimension(df)
    if est_temporelle(df, dim):
        return df.sort_values(dim, kind="stable").reset_index(drop=True)
    m = mesure_principale(df, mesure)
    if m is None:
        return df
    return df.sort_values(m, ascending=False, kind="stable", na_position="last").reset_index(drop=True)


# ----------------------------------------------------------------------------- faits
@dataclass
class Faits:
    dimension: str | None
    mesure: str | None
    temporel: bool
    texte: str                                    # bloc donné au LLM
    valeurs: set[float] = field(default_factory=set)   # tous les nombres autorisés (bruts)
    rangs: dict[str, dict[str, int]] = field(default_factory=dict)  # mesure -> libellé normalisé -> rang (1 = plus haut)
    libelles: dict[str, str] = field(default_factory=dict)          # libellé normalisé -> libellé d'origine


def calculer(df: pd.DataFrame, mesure: str | None = None) -> Faits:
    """Rangs, écarts, parts, total, moyenne, min et max calculés en Python."""
    dim = dimension(df)
    num = colonnes_numeriques(df)
    m = mesure_principale(df, mesure)
    temporel = est_temporelle(df, dim)
    f = Faits(dim, m, temporel, "")
    for c in num:
        f.valeurs |= {float(v) for v in df[c].dropna()}
    if df.empty or not num:
        f.texte = "Aucune valeur numérique à analyser."
        return f

    lignes = [f"FAITS_CALCULES (calculés en Python, à recopier tels quels ; {len(df)} lignes)"]
    if dim is None or len(df) == 1:
        for c in num:
            lignes.append(f"- {c} = {formater(df[c].iloc[0], est_taux(c, df[c]))}")
        f.texte = "\n".join(lignes)
        return f

    labels = df[dim].astype(str)
    f.libelles = {_sans_accents(l): l for l in labels}
    for c in num:
        s = df[c]
        taux = est_taux(c, s)
        valide = s.dropna()
        if valide.empty:
            continue
        rang = s.rank(ascending=False, method="min")
        f.rangs[c] = {_sans_accents(l): int(r) for l, r in zip(labels, rang) if pd.notna(r)}
        i_max, i_min = valide.idxmax(), valide.idxmin()
        bloc = [f"\nMesure « {c} »" + (" (taux)" if taux else "") + (" – MESURE PRINCIPALE" if c == m else "")]
        bloc.append(f"- plus haut : {labels[i_max]} ({formater(s[i_max], taux)}) ; "
                    f"plus bas : {labels[i_min]} ({formater(s[i_min], taux)})")
        f.valeurs |= {float(valide.mean())}
        if not taux:
            total = float(valide.sum())
            f.valeurs |= {total, float(s[i_max] - s[i_min])}
            bloc.append(f"- total : {formater(total, False)} ; moyenne : {formater(valide.mean(), False)}")
        else:
            bloc.append(f"- moyenne simple des lignes : {formater(valide.mean(), True)}")
        if temporel:
            premier, dernier = s.iloc[0], s.iloc[-1]
            bloc.append(f"- première période {labels.iloc[0]} : {formater(premier, taux)} ; "
                        f"dernière période {labels.iloc[-1]} : {formater(dernier, taux)}")
            if not taux and premier:
                evo = dernier / premier - 1
                f.valeurs |= {evo, float(dernier - premier)}
                bloc.append(f"- évolution première → dernière période : {formater(evo, True)} "
                            f"({formater(dernier - premier, False)})")
        if c == m or len(num) <= 3:
            ordre = s.sort_values(ascending=False, kind="stable", na_position="last")
            total = float(valide.sum()) if not taux else None
            bloc.append("- classement décroissant (rang. libellé : valeur"
                        + (" ; part du total ; écart avec le suivant)" if not taux else " ; écart avec le suivant)"))
            idx = list(ordre.index)
            for k, i in enumerate(idx[:MAX_LIGNES_CLASSEMENT]):
                v = s[i]
                morceaux = [formater(v, taux)]
                if total:
                    part = v / total
                    f.valeurs.add(float(part))
                    morceaux.append(f"{formater(part, True)} du total")
                if k + 1 < len(idx) and pd.notna(v) and pd.notna(s[idx[k + 1]]):
                    ecart = round(float(v - s[idx[k + 1]]), 6 if taux else 2)
                    f.valeurs.add(float(ecart))
                    morceaux.append(f"écart {formater(ecart, taux).replace(' %', ' pt')}")
                bloc.append(f"  {int(rang[i])}. {labels[i]} : " + " ; ".join(morceaux))
            if len(idx) > MAX_LIGNES_CLASSEMENT:
                bloc.append(f"  … {len(idx) - MAX_LIGNES_CLASSEMENT} lignes suivantes non listées")
        lignes += bloc
    f.texte = "\n".join(lignes)
    return f


# ----------------------------------------------------------------------------- vérification des chiffres
# Nombre « à la française » : 3 190 708,79 · 3190708.79 · 48,62 · 3,19 M€ · 120 k€
NOMBRE = re.compile(
    r"(?<![\w.,])([+\-−]?\d{1,3}(?:[   ]\d{3})+(?:,\d+)?|[+\-−]?\d+(?:[.,]\d+)?)"
    r"(\s*(?:M€|Md€|k€|K€|millions?|milliards?|M\b|k\b))?(\s*%| ?pts?\b| ?points?\b)?",
    re.IGNORECASE,
)
ECHELLES = {"k": 1e3, "m": 1e6, "million": 1e6, "millions": 1e6, "md": 1e9, "milliard": 1e9, "milliards": 1e9}


@dataclass
class NombreCite:
    brut: str
    valeur: float
    decimales: int
    echelle: float
    pourcent: bool


def nombres_cites(texte: str) -> list[NombreCite]:
    out = []
    for m in NOMBRE.finditer(texte):
        nombre, unite, pct = m.group(1), (m.group(2) or "").strip(), (m.group(3) or "").strip()
        propre = re.sub(r"[   ]", "", nombre).replace("−", "-").replace(",", ".")
        try:
            v = abs(float(propre))
        except ValueError:
            continue
        dec = len(propre.split(".")[1]) if "." in propre else 0
        cle = _sans_accents(unite).replace("€", "").strip()
        echelle = ECHELLES.get(cle, 1.0)
        out.append(NombreCite(m.group(0).strip(), v, dec, echelle, bool(pct)))
    return out


def _ignorable(n: NombreCite, texte_question: str) -> bool:
    v = n.valeur
    if n.echelle == 1 and not n.pourcent and v.is_integer():
        if 1900 <= v <= 2100 or v <= 12:  # années, mois, petits dénombrements (« les 3 premiers »)
            return True
        if str(int(v)) in texte_question:  # repris de la question (« top 10 »)
            return True
    return False


def _correspond(n: NombreCite, a: float) -> bool:
    a = abs(a)
    candidats = [a / n.echelle]
    if n.pourcent:
        candidats = [a * 100, a]  # ratio 0,4862 cité « 48,62 % », ou colonne déjà en %
    for c in candidats:
        if abs(round(c, n.decimales) - n.valeur) < 10 ** -(n.decimales + 2):
            return True
        # tolérance d'arrondi « à la louche » (ex. 3,2 M€ pour 3 190 708) : écart < une demi-unité du dernier chiffre
        if abs(c - n.valeur) <= 0.5 * 10 ** -n.decimales + 1e-9:
            return True
    return False


def chiffres_non_verifies(texte: str, faits: Faits, question: str = "") -> list[str]:
    suspects = []
    for n in nombres_cites(texte):
        if _ignorable(n, question):
            continue
        if not any(_correspond(n, a) for a in faits.valeurs):
            suspects.append(n.brut)
    return list(dict.fromkeys(suspects))


# ----------------------------------------------------------------------------- vérification des classements
_RANGS = {
    1: r"premi[eè]re?|1(?:er|re|ère)",
    2: r"deuxi[eè]me|seconde?|2(?:e|ème|nd|nde)",
    3: r"troisi[eè]me|3(?:e|ème)",
    4: r"quatri[eè]me|4(?:e|ème)",
    5: r"cinqui[eè]me|5(?:e|ème)",
}
# Un ordinal ne compte que s'il désigne une place (« 2e place », « arrive deuxième », « se classe 3e »),
# pour ne pas confondre avec « premier semestre » ou « deuxième trimestre ».
ORDINAUX = {r: rf"(?:{m})\s+(?:place|position|rang)|(?:arrive(?:nt)?|se classe(?:nt)?|figure(?:nt)?|termine(?:nt)?|est|sont)"
               rf"\s+(?:en\s+|à la\s+|au\s+)?(?:{m})(?![\w-])"
            for r, m in _RANGS.items()}
ORDINAUX[1] += r"|en t[eê]te|leader|num[ée]ro un|n°\s?1"
SUPERLATIF_HAUT = r"(?:le|la|les) plus (?:[ée]lev[ée]e?s?|important[e]?s?|fort[e]?s?|grand[e]?s?|haut[e]?s?)|meilleure?s?|maximum|record"
SUPERLATIF_BAS = r"(?:le|la|les) plus (?:bas(?:se)?s?|faibles?|petit[e]?s?)|minimum|lanterne rouge|derni[eè]re (?:place|position)"
SUITE = r"suivie?s? (?:de|du|des|par)|puis|devant|talonn[ée]e?s? par"


def _rang(r: int) -> str:
    return "1er" if r == 1 else f"{r}e"


def _mesure_de_la_phrase(phrase: str, faits: Faits, defaut: str | None = None) -> str | None:
    """Mesure dont la phrase parle (« taux de marge » → taux_marge), sinon `defaut` ou la mesure principale."""
    p = _sans_accents(phrase)
    meilleure, score = defaut or faits.mesure, 0
    for c in faits.rangs:
        mots = [w for w in re.split(r"[_\s]+", _sans_accents(c)) if w]
        alias = {"ca": "chiffre d'affaires", "nb": "nombre", "qte": "quantite"}
        trouves = sum(1 for w in mots if re.search(rf"\b{re.escape(w)}\b", p)
                      or (w in alias and alias[w] in p))
        if trouves == len(mots) and len(mots) > score:
            meilleure, score = c, len(mots)
    return meilleure


def _positions_libelles(phrase: str, faits: Faits) -> list[tuple[int, str]]:
    p = _sans_accents(phrase)
    trouves = []
    for norm in sorted(faits.libelles, key=len, reverse=True):
        for m in re.finditer(rf"(?<![\w-]){re.escape(norm)}(?![\w-])", p):
            if not any(s <= m.start() < e for s, e, _ in trouves):
                trouves.append((m.start(), m.end(), norm))
    return sorted((s, n) for s, _, n in trouves)


def classements_incorrects(texte: str, faits: Faits) -> list[str]:
    """Contrôle les affirmations de classement sur les libellés du résultat."""
    if not faits.rangs or not faits.libelles or faits.temporel:
        return []
    erreurs = []
    for phrase in re.split(r"(?<=[.!?;])\s+|\n+", texte):
        positions = _positions_libelles(phrase, faits)
        if not positions:
            continue
        mesure = _mesure_de_la_phrase(phrase, faits)
        rangs = faits.rangs.get(mesure, {})
        n = len(rangs)
        p = _sans_accents(phrase)
        nom = lambda norm: faits.libelles.get(norm, norm)  # noqa: E731

        # « X … suivi de Y », « X puis Y », « X devant Y »
        for m in re.finditer(SUITE, p):
            avant = [l for pos, l in positions if pos < m.start()]
            apres = [l for pos, l in positions if pos >= m.end()]
            if not avant or not apres:
                continue
            x, y = avant[-1], apres[0]
            if x not in rangs or y not in rangs:
                continue
            strict = not m.group(0).startswith("devant")
            ok = rangs[y] == rangs[x] + 1 if strict else rangs[x] < rangs[y]
            if not ok:
                erreurs.append(f"« {nom(x)} … {m.group(0)} {nom(y)} » : {nom(x)} est {_rang(rangs[x])} et {nom(y)} "
                               f"est {_rang(rangs[y])} sur « {mesure} »")

        # ordinaux et superlatifs : rattachés au libellé le plus proche dans la même proposition
        propositions = re.split(r",|\btandis que\b|\balors que\b|\bmais\b|\bet\b(?= l[ae]s? | l')", p)
        decalage = 0
        for prop in propositions:
            libs = [l for pos, l in positions if decalage <= pos < decalage + len(prop)]
            decalage += len(prop) + 1
            mes_prop = _mesure_de_la_phrase(prop, faits, defaut=mesure)
            rangs = faits.rangs.get(mes_prop, {})
            n = len(rangs)
            if len(libs) != 1 or libs[0] not in rangs:
                continue
            lib = libs[0]
            for rang_attendu, motif in ORDINAUX.items():
                if re.search(rf"(?<!\w)(?:{motif})(?!\w)", prop) and rangs[lib] != rang_attendu \
                        and not re.search(SUITE, prop):
                    erreurs.append(f"{nom(lib)} présenté comme {_rang(rang_attendu)} alors qu'il est {_rang(rangs[lib])} "
                                   f"sur « {mes_prop} »")
            if re.search(SUPERLATIF_HAUT, prop) and rangs[lib] != 1:
                erreurs.append(f"{nom(lib)} présenté comme le plus haut alors qu'il est {_rang(rangs[lib])} "
                               f"sur « {mes_prop} »")
            if re.search(SUPERLATIF_BAS, prop) and rangs[lib] != max(rangs.values()):
                erreurs.append(f"{nom(lib)} présenté comme le plus bas alors qu'il est {_rang(rangs[lib])} sur {n} "
                               f"sur « {mes_prop} »")
    return list(dict.fromkeys(erreurs))


# ----------------------------------------------------------------------------- mois partiels en bord de série
MOIS = re.compile(r"^\d{4}-\d{2}$")
FENETRE_AU_JOUR = re.compile(r"'\s*[-+]\s*\d+\s+(?:days?|months?|years?)\s*'", re.IGNORECASE)
SEUIL_PARTIEL = 0.5      # bord < 50 % de la médiane des autres mois : quasi certainement partiel
SEUIL_FENETRE = 0.85
SEUIL_RESIDUEL = 0.1     # après un 1er mois écarté sur ce bord : on n'écarte le suivant que s'il est quasi vide     # avec une fenêtre au jour près dans le SQL, on est plus strict


@dataclass
class MoisPartiel:
    mois: str
    position: str        # "premier" ou "dernier"
    raison: str
    ratio: float | None = None   # valeur du mois / médiane des autres (si c'est ce signal qui l'a repéré)


def mois_partiels(df: pd.DataFrame, sql: str = "", premiere_date: str | None = None,
                  derniere_date: str | None = None) -> list[MoisPartiel]:
    """Mois incomplets en début ou en fin d'une série mensuelle.

    Trois signaux : les données s'arrêtent en cours de mois ; le SQL filtre au jour près
    (ex. date(MAX(date_vente), '-12 months')) ; la valeur du mois en bord est anormalement basse.
    """
    dim = dimension(df)
    if dim is None or len(df) < 3 or not df[dim].astype(str).str.fullmatch(MOIS.pattern).all():
        return []
    # mesures additives seulement (un taux n'est pas faussé par un mois incomplet)
    mesures = [c for c in colonnes_numeriques(df) if not est_taux(c, df[c])]
    if not mesures:
        return []
    m = mesure_principale(df) if mesure_principale(df) in mesures else mesures[0]
    serie = df.sort_values(dim).reset_index(drop=True)
    mois = serie[dim].astype(str)
    filtre_au_jour = bool(FENETRE_AU_JOUR.search(sql or "")) and "start of month" not in (sql or "").lower()
    out = []
    for pos, i, voisins in (("premier", 0, serie[m].iloc[1:]), ("dernier", len(serie) - 1, serie[m].iloc[:-1])):
        v, med = serie[m].iloc[i], voisins.median()
        raison, r = None, None
        if pos == "dernier" and derniere_date and mois.iloc[i] == derniere_date[:7] \
                and pd.Timestamp(derniere_date) != pd.Timestamp(derniere_date) + pd.offsets.MonthEnd(0):
            raison = f"les données s'arrêtent le {derniere_date}, en cours de mois"
        elif pos == "premier" and premiere_date and mois.iloc[i] == premiere_date[:7] \
                and pd.Timestamp(premiere_date).day != 1:
            raison = f"les données commencent le {premiere_date}, en cours de mois"
        elif med and pd.notna(v) and med > 0:
            ratio = v / med
            if ratio < SEUIL_PARTIEL or (filtre_au_jour and ratio < SEUIL_FENETRE):
                r = float(ratio)
                raison = (f"{m} = {formater(v, False)}, soit {formater(ratio, True)} de la médiane des autres mois"
                          + (" ; la requête filtre au jour près" if filtre_au_jour else ""))
        if raison:
            out.append(MoisPartiel(mois.iloc[i], pos, raison, r))
    return out


def retirer_mois(df: pd.DataFrame, mois: list[str]) -> pd.DataFrame:
    dim = dimension(df)
    out = df[~df[dim].astype(str).isin(mois)].reset_index(drop=True)
    out.attrs.update(df.attrs)
    return out
