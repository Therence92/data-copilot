"""Dictionnaire de données : chargement, rendu pour le LLM, sélection des tables."""
from __future__ import annotations

import re
from functools import lru_cache

import yaml

from . import config, db


def load() -> dict:
    """Dictionnaire de la source active (voir config.activer_source)."""
    return _load(str(config.dictionnaire_path()))


@lru_cache
def _load(chemin: str) -> dict:
    with open(chemin, encoding="utf-8") as f:
        return yaml.safe_load(f)


def tables() -> dict:
    return load()["tables"]


def table_faits() -> str:
    """Table des transactions (sert à repérer les fiches de référentiel jamais utilisées)."""
    return load().get("table_faits", "ventes")


def date_transactions() -> str:
    """Colonne de date des transactions, au format table.colonne."""
    return load().get("date_transactions", "ventes.date_vente")


def devise() -> str:
    return (load().get("source") or {}).get("devise", "€")


def foreign_keys() -> list[tuple[str, str, str, str]]:
    """[(table, colonne, table_cible, colonne_cible), ...]"""
    out = []
    for t, spec in tables().items():
        for col, cible in (spec.get("cles_etrangeres") or {}).items():
            tt, tc = cible.split(".")
            out.append((t, col, tt, tc))
    return out


def with_related(selected: list[str]) -> list[str]:
    """Ajoute les tables reliées par clé étrangère pour que les jointures restent possibles."""
    sel = set(selected)
    for t, _, tt, _ in foreign_keys():
        if t in sel:
            sel.add(tt)
    return [t for t in tables() if t in sel]


def exemples_valeurs(table: str, col: str, n: int = 5) -> list:
    try:
        df = db.run_select(f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL LIMIT {n}", n)
        return df.iloc[:, 0].tolist()
    except Exception:
        return []


def render_schema(selected: list[str] | None = None, with_examples: bool = True) -> str:
    lines = []
    for t, spec in tables().items():
        if selected and t not in selected:
            continue
        lines.append(f"TABLE {t} -- {spec.get('description', '')}")
        for col, c in spec["colonnes"].items():
            ex = ""
            if with_examples and c.get("type") == "texte" and not col.endswith("_id"):
                vals = c.get("valeurs") or exemples_valeurs(t, col)
                if vals:
                    ex = f" ex: {', '.join(map(str, vals[:5]))}"
            lines.append(f"  - {col} ({c.get('type')}) : {c.get('description', '')}{ex}")
        for col, cible in (spec.get("cles_etrangeres") or {}).items():
            lines.append(f"  JOINTURE {t}.{col} = {cible}")
        for j in spec.get("jointures_conseillees") or []:
            lines.append(f"  JOINTURE CONSEILLEE {j}")
        lines.append("")
    return "\n".join(lines)


def render_kpi() -> str:
    d = load()
    lines = ["KPI OFFICIELS (utiliser exactement ces définitions) :"]
    for k, v in d.get("kpi", {}).items():
        lines.append(f"  - {k} ({v['libelle']}) = {v['sql']}")
    lines.append("REGLES METIER :")
    lines += [f"  - {r}" for r in d.get("regles_metier", [])]
    periode = periode_donnees()
    if periode:
        lines.append(f"PERIODE DES DONNEES : du {periode[0]} au {periode[1]}. Toute question sur cette période "
                     "a une réponse dans la base : interroge-la, même si la date te paraît future.")
    exemples = d.get("exemples_sql") or []
    if exemples:
        lines.append("EXEMPLES DE REQUETES CORRECTES (gabarits à adapter, pas des réponses toutes faites) :")
        for ex in exemples:
            lines.append(f"  Q : {ex['question']}")
            lines.append(f"  SQL : {' '.join(ex['sql'].split())}")
    return "\n".join(lines)


def definitions_utilisees(sql: str) -> list[str]:
    """Définitions des KPI qu'une requête utilise, repérés par les colonnes `reperes` du dictionnaire.

    Affichées sous la réponse : on sait toujours quel « CA » (ou autre KPI) a été calculé."""
    if not sql:
        return []
    out = []
    for v in (load().get("kpi") or {}).values():
        reperes = v.get("reperes") or []
        if v.get("definition") and any(re.search(rf"\b{re.escape(r)}\b", sql, re.I) for r in reperes):
            if v["definition"] not in out:
                out.append(v["definition"])
    return out


def ambiguites(question: str) -> list[str]:
    """Messages des ambiguïtés déclarées dans le dictionnaire (`ambiguites`) que la question déclenche."""
    out = []
    for a in load().get("ambiguites") or []:
        if re.search(a["mots"], question, re.I) and not (a.get("sauf") and re.search(a["sauf"], question, re.I)):
            out.append(" ".join(a["message"].split()))
    return out


def periode_donnees() -> tuple[str, str] | None:
    """Première et dernière date des données, via la requête `periode_sql` du dictionnaire."""
    sql = load().get("periode_sql")
    if not sql:
        return None
    return _periode(str(config.db_path()), sql)


@lru_cache
def _periode(base: str, sql: str) -> tuple[str, str] | None:
    try:
        ligne = db.run_select(sql, 1).iloc[0]
        return str(ligne.iloc[0])[:10], str(ligne.iloc[1])[:10]
    except Exception:  # base absente ou requête invalide : on n'affiche pas la période
        return None


def render_table_summaries() -> str:
    return "\n".join(f"- {t} : {s.get('description', '')}" for t, s in tables().items())
