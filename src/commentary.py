"""Module 3 – Commentaire CODIR.

Python calcule TOUS les chiffres (réalisé, M-1, N-1, objectif, contributeurs).
Le LLM ne fait que rédiger à partir de ces "faits", puis un contrôle automatique
vérifie qu'il n'a pas inventé de chiffre.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import pandas as pd

from . import db
from .llm import BaseLLM

MOIS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
           "août", "septembre", "octobre", "novembre", "décembre"]

SQL_BASE = """
SELECT substr(v.date_vente, 1, 7) AS mois, c.region, p.categorie,
       SUM(v.ca) AS ca, SUM(v.ca - v.cout) AS marge, COUNT(*) AS nb_lignes
FROM ventes v
JOIN clients c ON c.client_id = v.client_id
JOIN produits p ON p.produit_id = v.produit_id
WHERE v.quantite > 0
GROUP BY 1, 2, 3
"""

SYSTEM = """TACHE: COMMENTAIRE
Tu rédiges le commentaire mensuel de performance commerciale pour un comité de direction.
Contraintes :
- 4 à 6 puces, 150 mots maximum au total, en français, ton factuel et direct.
- 1re puce : le message principal (CA, évolution, atteinte de l'objectif).
- Ensuite : ce qui tire la performance, ce qui la freine (régions, catégories), la marge.
- Dernière puce : un point d'attention ou une action recommandée.
- Utilise UNIQUEMENT les chiffres des FAITS, recopiés tels quels (déjà formatés). N'en calcule aucun autre.
"""


def fmt_euro(x: float) -> str:
    if abs(x) >= 1_000_000:
        return f"{x / 1_000_000:.2f} M€".replace(".", ",")
    if abs(x) >= 1_000:
        return f"{x / 1_000:.0f} k€"
    return f"{x:.0f} €"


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


def mois_disponibles() -> list[str]:
    df = db.run_select("SELECT DISTINCT substr(date_vente, 1, 7) AS mois FROM ventes ORDER BY mois DESC", 1000)
    return df.mois.tolist()


def calculer_faits(mois: str) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    base = db.run_select(SQL_BASE, 100000)
    obj = db.run_select("SELECT mois, region, objectif_ca FROM objectifs", 100000)
    m1, n1 = mois_precedent(mois, 1), mois_precedent(mois, 12)

    def agg(dim: str) -> pd.DataFrame:
        t = base.groupby(["mois", dim], as_index=False)[["ca", "marge"]].sum()
        cur = t[t.mois == mois].set_index(dim)
        out = pd.DataFrame({
            "ca": cur.ca,
            "ca_m1": t[t.mois == m1].set_index(dim).ca,
            "ca_n1": t[t.mois == n1].set_index(dim).ca,
            "marge": cur.marge,
        }).fillna(0)
        out["var_m1"] = out.ca / out.ca_m1.replace(0, pd.NA) - 1
        out["var_n1"] = out.ca / out.ca_n1.replace(0, pd.NA) - 1
        out["taux_marge"] = out.marge / out.ca.replace(0, pd.NA)
        out["contribution_n1"] = out.ca - out.ca_n1
        return out

    reg = agg("region")
    o = obj[obj.mois == mois].set_index("region").objectif_ca
    reg["objectif"] = o
    reg["atteinte"] = reg.ca / reg.objectif
    cat = agg("categorie")

    tot = lambda m: base[base.mois == m][["ca", "marge"]].sum()  # noqa: E731
    g, gm1, gn1 = tot(mois), tot(m1), tot(n1)
    objectif_total = float(o.sum()) if len(o) else None
    taux = g.marge / g.ca if g.ca else None
    taux_n1 = gn1.marge / gn1.ca if gn1.ca else None

    def lignes(df, cle):
        return [{
            cle: idx, "ca_fmt": fmt_euro(r.ca), "var_n1_fmt": fmt_pct(r.var_n1), "var_m1_fmt": fmt_pct(r.var_m1),
            "contribution_n1_fmt": fmt_euro(r.contribution_n1), "taux_marge_fmt": fmt_pct(r.taux_marge, False),
            **({"atteinte_fmt": fmt_pct(r.atteinte, False)} if "atteinte" in df else {}),
        } for idx, r in df.sort_values("contribution_n1", ascending=False).iterrows()]

    faits = {
        "periode": {"mois": mois, "libelle": libelle_mois(mois)},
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
