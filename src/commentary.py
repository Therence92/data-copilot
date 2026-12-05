"""Module 3 – Commentaire CODIR.

Python calcule TOUS les chiffres (réalisé, M-1, N-1, objectif, contributeurs).
Le LLM ne fait que rédiger à partir de ces "faits", puis un contrôle automatique
vérifie qu'il n'a pas inventé de chiffre.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache

import pandas as pd

from . import catalog, config, db
from .llm import BaseLLM

MOIS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
           "août", "septembre", "octobre", "novembre", "décembre"]

# Requêtes par défaut (base fictive). Une autre source les décrit dans le bloc `codir:` de son
# dictionnaire YAML : `sql_base` doit renvoyer les colonnes mois (AAAA-MM), region, categorie, ca
# et, si la source en a, marge. `sql_objectifs` (mois, region, objectif_ca) est facultatif.
SQL_BASE = """
SELECT substr(v.date_vente, 1, 7) AS mois, c.region, p.categorie,
       SUM(v.ca) AS ca, SUM(v.ca - v.cout) AS marge, COUNT(*) AS nb_lignes
FROM ventes v
JOIN clients c ON c.client_id = v.client_id
JOIN produits p ON p.produit_id = v.produit_id
WHERE v.quantite > 0
GROUP BY 1, 2, 3
"""
SQL_OBJECTIFS = "SELECT mois, region, objectif_ca FROM objectifs"


def parametres() -> dict:
    """Paramètres CODIR de la source active (bloc `codir:` du dictionnaire)."""
    p = catalog.load().get("codir") or {}
    return {
        "sql_base": p.get("sql_base", SQL_BASE),
        "sql_objectifs": p.get("sql_objectifs", SQL_OBJECTIFS if "codir" not in catalog.load() else None),
        "libelle_region": p.get("libelle_region", "Région"),
        "libelle_categorie": p.get("libelle_categorie", "Catégorie"),
        "mois_min": p.get("mois_min"),
        "mois_max": p.get("mois_max"),
    }


SYSTEM = """TACHE: COMMENTAIRE
Tu rédiges le commentaire mensuel de performance commerciale pour un comité de direction.
Contraintes :
- 4 à 6 puces, 150 mots maximum au total, en français, ton factuel et direct.
- 1re puce : le message principal (CA, évolution, atteinte de l'objectif).
- Ensuite : ce qui tire la performance, ce qui la freine (régions, catégories), la marge.
- Dernière puce : un point d'attention ou une action recommandée.
- Utilise UNIQUEMENT les chiffres des FAITS, recopiés tels quels (déjà formatés). N'en calcule aucun autre.
- "axes" donne le libellé métier des colonnes region et categorie, et la devise. Une valeur "n.d."
  (non disponible, ex. marge ou objectif absents de la source) ne doit pas être commentée.
"""


def fmt_euro(x: float, devise: str | None = None) -> str:
    """Montant abrégé dans la devise de la source (€ par défaut, R$ pour Olist...)."""
    if x is None or pd.isna(x):
        return "n.d."
    d = devise or catalog.devise()
    if d == "€":
        unites = ("M€", "k€", "€")
    else:
        unites = (f"M {d}", f"k {d}", d)
    if abs(x) >= 1_000_000:
        return f"{x / 1_000_000:.2f} {unites[0]}".replace(".", ",")
    if abs(x) >= 1_000:
        return f"{x / 1_000:.0f} {unites[1]}"
    return f"{x:.0f} {unites[2]}"


def fmt_pct(x: float | None, signe: bool = True) -> str:
    if x is None or pd.isna(x):
        return "n.d."
    s = f"{x * 100:+.1f} %" if signe else f"{x * 100:.1f} %"
    return s.replace(".", ",")


def fmt_pts(x: float | None) -> str:
    if x is None or pd.isna(x):
        return "n.d."
    return f"{x * 100:+.1f} pt".replace(".", ",")


def mois_precedent(m: str, n: int = 1) -> str:
    p = pd.Period(m, "M") - n
    return str(p)


def libelle_mois(m: str) -> str:
    y, mo = m.split("-")
    return f"{MOIS_FR[int(mo) - 1].capitalize()} {y}"


@dataclass
class Commentaire:
    mois: str
    faits: dict
    tableau_regions: pd.DataFrame
    tableau_categories: pd.DataFrame
    texte: str = ""
    chiffres_non_verifies: list[str] = field(default_factory=list)


def _base() -> pd.DataFrame:
    chemin = config.db_path()
    mtime = chemin.stat().st_mtime if chemin.exists() else 0
    return _base_cache(str(chemin), mtime, parametres()["sql_base"]).copy()


@lru_cache(maxsize=8)
def _base_cache(chemin: str, mtime: float, sql: str) -> pd.DataFrame:
    base = db.run_select(sql, 1_000_000)
    if "marge" not in base:          # source sans coût de revient : marge non disponible
        base["marge"] = float("nan")
    return base


def mois_disponibles() -> list[str]:
    p = parametres()
    mois = sorted(_base().mois.dropna().unique(), reverse=True)
    return [m for m in mois if (not p["mois_min"] or m >= p["mois_min"]) and (not p["mois_max"] or m <= p["mois_max"])]


def a_marge() -> bool:
    return bool(_base().marge.notna().any())


def a_objectifs() -> bool:
    return bool(parametres()["sql_objectifs"])


def calculer_faits(mois: str) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    p = parametres()
    base = _base()
    obj = db.run_select(p["sql_objectifs"], 100000) if p["sql_objectifs"] \
        else pd.DataFrame(columns=["mois", "region", "objectif_ca"])
    m1, n1 = mois_precedent(mois, 1), mois_precedent(mois, 12)

    def agg(dim: str) -> pd.DataFrame:
        t = base.groupby(["mois", dim], as_index=False)[["ca", "marge"]].sum(min_count=1)
        cur = t[t.mois == mois].set_index(dim)
        out = pd.DataFrame({
            "ca": cur.ca,
            "ca_m1": t[t.mois == m1].set_index(dim).ca,
            "ca_n1": t[t.mois == n1].set_index(dim).ca,
            "marge": cur.marge,
        })
        out[["ca", "ca_m1", "ca_n1"]] = out[["ca", "ca_m1", "ca_n1"]].fillna(0)
        out["var_m1"] = out.ca / out.ca_m1.replace(0, pd.NA) - 1
        out["var_n1"] = out.ca / out.ca_n1.replace(0, pd.NA) - 1
        out["taux_marge"] = out.marge / out.ca.replace(0, pd.NA)
        out["contribution_n1"] = out.ca - out.ca_n1
        return out

    reg = agg("region")
    o = obj[obj.mois == mois].set_index("region").objectif_ca
    reg["objectif"] = o.astype(float)
    reg["atteinte"] = reg.ca / reg.objectif
    cat = agg("categorie")

    tot = lambda m: base[base.mois == m][["ca", "marge"]].sum(min_count=1).fillna({"ca": 0})  # noqa: E731
    g, gm1, gn1 = tot(mois), tot(m1), tot(n1)
    objectif_total = float(o.sum()) if len(o) else None
    taux = g.marge / g.ca if g.ca and pd.notna(g.marge) else None
    taux_n1 = gn1.marge / gn1.ca if gn1.ca and pd.notna(gn1.marge) else None

    def lignes(df, cle, max_lignes=12):
        df = df.sort_values("contribution_n1", ascending=False)
        if len(df) > max_lignes:   # beaucoup de modalités : on garde les plus forts et les plus faibles contributeurs
            df = pd.concat([df.head(max_lignes // 2), df.tail(max_lignes // 2)])
        return [{
            cle: idx, "ca_fmt": fmt_euro(r.ca), "var_n1_fmt": fmt_pct(r.var_n1), "var_m1_fmt": fmt_pct(r.var_m1),
            "contribution_n1_fmt": fmt_euro(r.contribution_n1), "taux_marge_fmt": fmt_pct(r.taux_marge, False),
            **({"atteinte_fmt": fmt_pct(r.atteinte, False)} if "atteinte" in df else {}),
        } for idx, r in df.iterrows()]

    faits = {
        "periode": {"mois": mois, "libelle": libelle_mois(mois)},
        "axes": {"region": p["libelle_region"], "categorie": p["libelle_categorie"],
                 "devise": catalog.devise()},
        "global": {
            "ca_fmt": fmt_euro(g.ca), "var_m1_fmt": fmt_pct(g.ca / gm1.ca - 1 if gm1.ca else None),
            "var_n1_fmt": fmt_pct(g.ca / gn1.ca - 1 if gn1.ca else None),
            "objectif_fmt": fmt_euro(objectif_total) if objectif_total else "n.d.",
            "atteinte_objectif_fmt": fmt_pct(g.ca / objectif_total, False) if objectif_total else "n.d.",
            "marge_fmt": fmt_euro(g.marge), "taux_marge_fmt": fmt_pct(taux, False),
            "evol_taux_marge_n1_fmt": fmt_pts(taux - taux_n1 if taux is not None and taux_n1 is not None else None),
        },
        "regions_par_contribution_n1": lignes(reg, "region"),
        "categories_par_contribution_n1": lignes(cat, "categorie"),
    }
    return faits, reg.reset_index(names="region"), cat.reset_index(names="categorie")


def _nombres(txt: str) -> list[str]:
    return re.findall(r"[+-]?\d+(?:[.,]\d+)?", txt)


def verifier_chiffres(texte: str, faits: dict) -> list[str]:
    """Garde-fou anti-hallucination : chaque nombre du texte doit exister dans les faits."""
    autorises = set(_nombres(json.dumps(faits, ensure_ascii=False)))
    autorises |= {a.lstrip("+-") for a in autorises}
    suspects = []
    for n in _nombres(texte):
        brut = n.lstrip("+-")
        if brut in autorises or n in autorises:
            continue
        if re.fullmatch(r"(19|20)\d\d", brut) or brut in {str(i) for i in range(1, 13)}:
            continue  # années et numéros de mois/puces
        suspects.append(n)
    return suspects


def generer(mois: str, llm: BaseLLM) -> Commentaire:
    faits, reg, cat = calculer_faits(mois)
    texte = llm.complete(SYSTEM, [{"role": "user", "content": "FAITS: " + json.dumps(faits, ensure_ascii=False, indent=1)}])
    return Commentaire(mois, faits, reg, cat, texte.strip(), verifier_chiffres(texte, faits))
