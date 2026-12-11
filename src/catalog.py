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
        if v.get("definition") and (any(re.search(rf"\b{re.escape(r)}\b", sql, re.I) for r in reperes)
                                    or (v.get("motif") and re.search(v["motif"], sql, re.I))):
            if v["definition"] not in out:
                out.append(v["definition"])
    # Date de référence : quand la requête découpe ou filtre par une date, on dit laquelle.
    for col, message in (load().get("dates_reference") or {}).items():
        if re.search(_motif_datation(col.split(".")[-1]), sql, re.I):
            message = " ".join(message.split())
            if message not in out:
                out.append(message)
    return out


def _motif_datation(col: str) -> str:
    """La colonne sert à dater : découpage en année / mois (substr, strftime) ou filtre sur une période.

    Un simple calcul de durée (julianday(livraison) - julianday(achat)) ne compte pas."""
    c = rf"(?:\w+\.)?{re.escape(col)}"
    return (rf"substr\(\s*{c}\s*,\s*1\s*,\s*[47]\s*\)"                       # année ou mois
            rf"|strftime\(\s*'[^']*'\s*,\s*{c}\b"
            rf"|{c}\s*(?:,\s*1\s*,\s*\d+\s*\))?\s*(?:like|between|>=|<=|>|<|=)\s*'\d{{4}}")  # filtre de période


def controles_requete(sql: str, question: str = "") -> list[str]:
    """Pièges connus de la base repérés dans une requête (`controles_requete` du dictionnaire).

    Deux formes : `motif` (expression régulière sur le SQL, éventuellement limitée aux questions qui
    contiennent `si_question`) ou `tables_ensemble` (tables agrégées dans le même SELECT : double comptage)."""
    out = []
    for c in load().get("controles_requete") or []:
        if c.get("si_question") and not re.search(c["si_question"], question or "", re.I):
            continue
        touche = False
        if c.get("motif"):
            touche = bool(re.search(c["motif"], sql or "", re.I))
        if c.get("tables_ensemble"):
            touche = touche or any(_agrege_ensemble(bloc, c["tables_ensemble"]) for bloc in blocs_select(sql or ""))
        if touche:
            out.append(" ".join(c["message"].split()))
    return out


def blocs_select(sql: str) -> list[str]:
    """Découpe une requête en blocs SELECT : chaque sous-requête entre parenthèses devient un bloc à part
    (remplacée par « (sousreq) » dans le bloc parent)."""
    blocs, pile, texte = [], [[]], sql
    for ch in texte:
        if ch == "(":
            pile.append([])
        elif ch == ")" and len(pile) > 1:
            interieur = "".join(pile.pop())
            if re.search(r"\bselect\b", interieur, re.I):
                blocs.append(interieur)
                pile[-1].append("(sousreq)")
            else:
                pile[-1].append("(" + interieur + ")")
        else:
            pile[-1].append(ch)
    blocs.append("".join(pile[0]))
    return blocs


def _agrege_ensemble(bloc: str, noms: list[str]) -> bool:
    """Vrai si toutes les tables `noms` sont jointes dans ce bloc ET qu'il agrège (SUM, AVG, COUNT)."""
    tables_du_bloc = {m.lower() for m in re.findall(r"\b(?:from|join)\s+(\w+)", bloc, re.I)}
    return all(n.lower() in tables_du_bloc for n in noms) and bool(re.search(r"\b(?:sum|avg|count)\s*\(", bloc, re.I))


def periodes_incompletes(question: str, sql: str, resultat=None) -> list[str]:
    """Avertissements `annees_incompletes` du dictionnaire : une année partielle est comparée telle quelle.

    Déclenché si l'année apparaît dans la question, dans le SQL ou dans une colonne « année » du résultat,
    sauf si le résultat est une série mensuelle (chaque mois se lit seul) ou si la requête borne
    elle-même la période à l'intérieur de l'année (ex. '2018-06-30'). Si la requête compare les mêmes
    mois de chaque année (filtre sur le mois), on affiche `perimetre_egal` : quels mois sont comparés."""
    annees = load().get("annees_incompletes") or {}
    if not annees or not sql:
        return []
    valeurs_resultat: set[str] = set()
    if resultat is not None and not resultat.empty:
        for col in resultat.columns:
            v = resultat[col].dropna().astype(str)
            if len(v) and v.str.fullmatch(r"\d{4}-\d{2}").all():
                return []                                     # série mensuelle : rien de trompeur
            if len(v) and v.str.fullmatch(r"\d{4}(\.0)?").all():
                valeurs_resultat |= {x[:4] for x in v}
    out = []
    for annee, message in annees.items():
        annee = str(annee)
        cite = annee in (question or "") or annee in sql or annee in valeurs_resultat
        if not cite:
            continue
        if re.search(r"substr\([^)]*,\s*6\s*,\s*2\s*\)|strftime\(\s*'%m'", sql, re.I):
            # comparaison à périmètre égal (mêmes mois chaque année) : on dit quels mois, car un
            # « CA 2017 » limité à janvier-août n'est pas le CA de l'année 2017
            if isinstance(message, dict) and message.get("perimetre_egal"):
                out.append(" ".join(message["perimetre_egal"].split()))
            continue
        if re.search(rf"'{annee}-(0[2-9]|1[01])", sql):                       # période bornée, ex. '2018-06-30'
            continue
        texte = message.get("message") if isinstance(message, dict) else message
        out.append(" ".join(texte.split()))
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
