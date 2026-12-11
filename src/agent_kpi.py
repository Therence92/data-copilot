"""Module 1 – Copilote KPI : question en français -> SQL -> résultat -> réponse + graphique.

Boucle d'agent codée à la main (pas de framework) :
  1. sélection des tables utiles (si la base en contient beaucoup)
  2. le LLM propose une action JSON : {"action": "sql", ...} ou {"action": "final", ...}
  3. on exécute le SQL en lecture seule ; en cas d'erreur, on renvoie l'erreur au LLM
     qui corrige sa requête (jusqu'à MAX_ESSAIS_SQL fois)
Le LLM ne calcule jamais un chiffre : tous les chiffres viennent de la base.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import pandas as pd

from . import catalog, config, db, faits_kpi
from .llm import BaseLLM, extract_json

SYSTEM_KPI = """TACHE: COPILOTE_KPI
Tu es un data analyst senior. Tu réponds aux questions métier en interrogeant une base SQLite.

{schema}
{kpi}

PROTOCOLE : réponds UNIQUEMENT par un objet JSON, sans texte autour.
- Pour exécuter une requête :
  {{"action": "sql", "requete": "SELECT ..."}}
- Quand tu as le résultat et peux conclure :
  {{"action": "final", "reponse": "2 à 4 phrases en français, avec les chiffres clés du résultat",
    "graphique": {{"type": "barres|barres_horizontales|ligne|camembert|aucun", "x": "<colonne>", "y": "<colonne>", "couleur": "<colonne ou null>"}}}}

RÈGLES :
- SQLite uniquement (strftime / substr pour les dates, pas de DATE_TRUNC). Une seule requête SELECT.
- Utilise les définitions de KPI officielles et les règles métier ci-dessus.
- Donne des alias clairs aux colonnes calculées (ca, marge, taux_marge...). Arrondis avec ROUND.
- La dernière date disponible s'obtient avec MAX() sur la date des transactions (voir règles métier) ;
  "ce mois-ci" = dernier mois disponible.
- "Les N derniers mois" = N mois calendaires COMPLETS finissant au dernier mois disponible, jamais une fenêtre
  au jour près (date(..., '-12 months') coupe le premier mois). Utilise la règle métier correspondante.
- Dans "reponse", ne cite QUE des chiffres présents dans le résultat SQL ou dans FAITS_CALCULES,
  recopiés tels qu'ils y sont écrits. Nomme le KPI calculé avec son libellé officiel (ex. « CA facturé
  produits ») ; si la question est ambiguë (ex. « CA » sans préciser facturé ou encaissé), dis quelle
  lecture tu as retenue.
  Si la question n'est pas répondable avec la base, dis-le.
- « Quel est le plus / le moins… », « meilleur », « pire » : renvoie un TOP 5 trié (LIMIT 5), pas une seule
  ligne, pour que le graphique montre l'écart avec les suivants ; la réponse cite la 1re ligne.
- CLASSEMENTS : n'établis JAMAIS un classement toi-même et ne fais aucun calcul (somme, écart, moyenne, part).
  Pour dire qui est en tête, qui suit qui (« suivi de »), qui est 2e ou le plus bas, ou pour citer un total
  ou un écart, utilise UNIQUEMENT le classement et les valeurs de FAITS_CALCULES.
"""

SYSTEM_SELECTION = """TACHE: SELECTION_TABLES
Voici les tables disponibles :
{resume}
Renvoie UNIQUEMENT un JSON {{"tables": ["..."]}} listant les tables nécessaires pour répondre à la question."""


@dataclass
class ReponseKPI:
    question: str
    reponse: str = ""
    sql: str = ""
    resultat: pd.DataFrame = field(default_factory=pd.DataFrame)
    graphique: dict = field(default_factory=dict)
    tables_utilisees: list[str] = field(default_factory=list)
    essais: int = 0
    erreur: str = ""
    trace: list[dict] = field(default_factory=list)
    avertissements: list[str] = field(default_factory=list)
    chiffres_non_verifies: list[str] = field(default_factory=list)
    classements_incorrects: list[str] = field(default_factory=list)
    definitions: list[str] = field(default_factory=list)   # définitions des KPI utilisés par la requête
    ambiguites: list[str] = field(default_factory=list)    # lecture retenue quand la question est ambiguë

    @property
    def verifiee(self) -> bool:
        """Vrai si chaque chiffre et chaque classement cité a été retrouvé dans les données."""
        return not (self.chiffres_non_verifies or self.classements_incorrects)

    @property
    def ok(self) -> bool:
        return not self.erreur


def selectionner_tables(question: str, llm: BaseLLM) -> list[str]:
    toutes = list(catalog.tables())
    if len(toutes) <= config.SEUIL_SELECTION_TABLES:
        return toutes
    try:
        rep = extract_json(llm.complete(
            SYSTEM_SELECTION.format(resume=catalog.render_table_summaries()),
            [{"role": "user", "content": question}],
        ))
        choisies = [t for t in rep.get("tables", []) if t in toutes] or toutes
    except Exception:
        choisies = toutes
    return catalog.with_related(choisies)


def _apercu(df: pd.DataFrame, n: int = 30) -> str:
    txt = df.head(n).to_csv(index=False)
    if len(df) > n:
        txt += f"... ({len(df)} lignes au total, {n} affichées)\n"
    return txt


def demander(question: str, llm: BaseLLM, historique: list[dict] | None = None) -> ReponseKPI:
    rep = ReponseKPI(question=question)
    rep.tables_utilisees = selectionner_tables(question, llm)
    system = SYSTEM_KPI.format(schema=catalog.render_schema(rep.tables_utilisees), kpi=catalog.render_kpi())
    messages = list(historique or []) + [{"role": "user", "content": question}]
    relu = False
    mois_signales = False
    pieges_signales = False
    relance_sans_sql = False

    for _ in range(config.MAX_ESSAIS_SQL + 3):  # quelques tours de plus pour la réponse finale
        brut = llm.complete(system, messages)
        messages.append({"role": "assistant", "content": brut})
        try:
            action = extract_json(brut)
        except Exception as e:
            messages.append({"role": "user", "content": f"Réponse illisible ({e}). Renvoie uniquement le JSON demandé."})
            continue
        rep.trace.append(action)

        if action.get("action") == "sql":
            rep.essais += 1
            sql = action.get("requete", "")
            try:
                df = db.run_select(sql)
            except Exception as e:
                if rep.essais >= config.MAX_ESSAIS_SQL:
                    rep.erreur = f"SQL en échec après {rep.essais} essais : {e}"
                    rep.sql = sql
                    return _expliciter(rep)
                messages.append({"role": "user", "content": f"ERREUR_SQL : {e}\nCorrige la requête."})
                continue
            pieges = catalog.controles_requete(sql, question)
            if pieges and not pieges_signales and rep.essais < config.MAX_ESSAIS_SQL:
                # piège connu de la base (double comptage, mauvais identifiant client...) : réécriture
                pieges_signales = True
                messages.append({"role": "user", "content":
                                 "VERIFICATION : la requête tombe dans un piège connu de la base :\n"
                                 + "".join(f"- {p}\n" for p in pieges) + "Réécris la requête."})
                continue
            if pieges:
                # le LLM a gardé la requête : on garde le résultat mais on prévient l'utilisateur
                rep.avertissements += [f"Attention, chiffre à prendre avec prudence : {p}" for p in pieges]
            sql, df = elargir_top1(sql, df)
            df = annees_en_libelles(df)
            tronque = df.attrs.get("tronque")
            df = faits_kpi.trier(df)            # ordre fiable pour le tableau, le graphique et le LLM
            df.attrs["tronque"] = tronque
            partiels = faits_kpi.mois_partiels(df, sql, *_bornes_donnees())
            if partiels and not mois_signales and rep.essais < config.MAX_ESSAIS_SQL:
                # 1re détection : on demande au LLM de réécrire la requête sur des mois complets
                mois_signales = True
                messages.append({"role": "user", "content":
                                 "VERIFICATION : mois incomplet en bord de série ("
                                 + " ; ".join(f"{p.mois} : {p.raison}" for p in partiels)
                                 + "). Réécris la requête sur des mois calendaires COMPLETS "
                                   "(règle « les N derniers mois »)."})
                continue
            if partiels:
                # toujours présent : on l'écarte pour ne pas fausser l'évolution, et on le dit.
                # On recommence tant qu'un bord reste incomplet (ex. série datée à la livraison :
                # septembre puis octobre 2018 ne comptent que quelques livraisons).
                ecartes = []
                while partiels and len(ecartes) < 6:
                    ecartes += partiels
                    df = faits_kpi.retirer_mois(df, [p.mois for p in partiels])
                    # un bord repéré par sa valeur basse peut cacher un 2e mois quasi vide ; une
                    # montée en charge progressive (début 2017 sur Olist) n'est pas un mois incomplet
                    cotes = {p.position for p in partiels if p.ratio is not None}
                    partiels = [p for p in faits_kpi.mois_partiels(df, sql, *_bornes_donnees())
                                if p.position in cotes and p.ratio is not None
                                and p.ratio < faits_kpi.SEUIL_RESIDUEL]
                rep.avertissements.append(
                    ("Mois incomplets écartés de la série : " if len(ecartes) > 1 else "Mois incomplet écarté de la série : ")
                    + " ; ".join(f"{p.mois} ({p.raison})" for p in sorted(ecartes, key=lambda p: p.mois)) + ".")
            faits = faits_kpi.calculer(df)
            rep.sql, rep.resultat = sql, df
            note = " (résultat tronqué)" if tronque else ""
            messages.append({"role": "user", "content":
                             f"RESULTAT_SQL{note} ({len(df)} lignes) :\n{_apercu(df)}\n{faits.texte}\n"
                             "Si le résultat répond à la question, renvoie l'action final. Sinon, une nouvelle requête."})
            continue

        if action.get("action") == "final":
            if rep.resultat.empty and not rep.sql:
                if not relance_sans_sql and not historique:
                    # Conclure sans avoir interrogé la base est presque toujours une erreur
                    # (ex. le modèle croit qu'une date est « dans le futur ») : une relance.
                    relance_sans_sql = True
                    messages.append({"role": "user", "content":
                                     "VERIFICATION : tu conclus sans avoir interrogé la base. Si la question porte "
                                     "sur les données (voir PERIODE DES DONNEES), exécute d'abord une requête SQL. "
                                     "Sinon, renvoie de nouveau ton action final."})
                    continue
                rep.reponse = action.get("reponse", "")
                return _expliciter(rep)
            rep.reponse = action.get("reponse", "")
            rep.graphique = valider_graphique(action.get("graphique") or {}, rep.resultat)
            if verifier(rep, question) or relu:
                return _expliciter(rep)
            # Une seule relecture : on signale précisément les erreurs au LLM pour qu'il corrige.
            relu = True
            messages.append({"role": "user", "content":
                             "RESULTAT_SQL inchangé. VERIFICATION : ta réponse contient des erreurs.\n"
                             + "".join(f"- chiffre absent des données : {c}\n" for c in rep.chiffres_non_verifies)
                             + "".join(f"- classement faux : {c}\n" for c in rep.classements_incorrects)
                             + "Réécris l'action final en recopiant uniquement les valeurs et le classement "
                               "de FAITS_CALCULES."})
            continue

        messages.append({"role": "user", "content": "Action inconnue. Utilise 'sql' ou 'final'."})

    rep.erreur = rep.erreur or "L'agent n'a pas conclu dans le nombre de tours autorisé."
    return _expliciter(rep)


def _expliciter(rep: ReponseKPI) -> ReponseKPI:
    """Ajoute la définition des KPI calculés, la date de référence, la lecture retenue si la question
    est ambiguë et un avertissement si une année incomplète est lue comme une année entière.

    Fait par le code à partir du dictionnaire, pas par le LLM : l'information est toujours affichée."""
    rep.definitions = catalog.definitions_utilisees(rep.sql)
    rep.ambiguites = catalog.ambiguites(rep.question) if rep.sql else []
    for a in catalog.periodes_incompletes(rep.question, rep.sql, rep.resultat):
        if a not in rep.avertissements:
            rep.avertissements.append(a)
    return rep


LIMIT_1_FINAL = re.compile(r"\blimit\s+1\s*;?\s*$", re.I)
TAILLE_TOP = 5


def elargir_top1(sql: str, df: pd.DataFrame) -> tuple[str, pd.DataFrame]:
    """« Quelle catégorie a le plus progressé ? » : une requête en LIMIT 1 donne un graphique d'une seule barre.

    On la relance en LIMIT 5 : la réponse reste la 1re ligne, mais le graphique montre l'écart avec
    les suivants et la vérification des classements peut s'appuyer sur ces lignes. Sans effet si la
    requête ne se termine pas par LIMIT 1 ou si la version élargie échoue.
    """
    if len(df) != 1 or not LIMIT_1_FINAL.search(sql.strip()):
        return sql, df
    sql_top = LIMIT_1_FINAL.sub(f"LIMIT {TAILLE_TOP}", sql.strip())
    try:
        df_top = db.run_select(sql_top)
    except Exception:
        return sql, df
    return (sql_top, df_top) if len(df_top) > 1 else (sql, df)


def _bornes_donnees() -> tuple[str | None, str | None]:
    """Première et dernière date des transactions (pour repérer un mois de bord incomplet).

    La colonne de date vient du dictionnaire (`date_transactions: table.colonne`)."""
    try:
        table, col = catalog.date_transactions().split(".")
        b = db.run_select(f"SELECT MIN({col}) AS d1, MAX({col}) AS d2 FROM {table}")
        return str(b.d1.iloc[0])[:10], str(b.d2.iloc[0])[:10]
    except Exception:  # colonne absente ou mal déclarée : pas de contrôle de bornes
        return None, None


def verifier(rep: ReponseKPI, question: str = "") -> bool:
    """Contrôle anti-hallucination de la réponse : chiffres et classements cités contre le résultat SQL."""
    if rep.resultat.empty or not rep.reponse:
        rep.chiffres_non_verifies, rep.classements_incorrects = [], []
        return True
    faits = faits_kpi.calculer(rep.resultat)
    rep.chiffres_non_verifies = faits_kpi.chiffres_non_verifies(rep.reponse, faits, question)
    rep.classements_incorrects = faits_kpi.classements_incorrects(rep.reponse, faits)
    return rep.verifiee


COLONNES_PERIODE = ("annee", "an", "year", "mois", "month", "trimestre", "semestre")


def annees_en_libelles(df: pd.DataFrame) -> pd.DataFrame:
    """Une colonne « annee » en nombres (2017, 2018) est un libellé, pas une mesure.

    Sinon le graphique prend l'année pour l'axe Y (ou n'a plus d'axe X) et les faits la
    traitent comme un chiffre à additionner."""
    for c in df.columns:
        if faits_kpi._sans_accents(c) in COLONNES_PERIODE and pd.api.types.is_numeric_dtype(df[c]):
            v = df[c].dropna()
            if len(v) and (v % 1 == 0).all() and v.between(1, 2100).all():
                df[c] = df[c].astype("Int64").astype(str)
    return df


def valider_graphique(g: dict, df: pd.DataFrame) -> dict:
    """Le LLM propose un graphique ; on vérifie qu'il est cohérent avec les colonnes réelles.

    S'il n'en propose pas alors que le résultat se compare (au moins 2 lignes, un libellé et une mesure),
    on en trace un par défaut : une comparaison sans graphique perd l'essentiel de sa lisibilité."""
    if df.empty:
        return {"type": "aucun"}
    if g.get("type") in (None, "aucun"):
        dim, mesure = faits_kpi.dimension(df), faits_kpi.mesure_principale(df)
        if len(df) < 2 or dim is None or mesure is None:
            return {"type": "aucun"}
        t = "ligne" if faits_kpi.est_temporelle(df, dim) and len(df) > 3 else "barres"
        return {"type": t, "x": dim, "y": mesure, "couleur": None}
    cols = list(df.columns)
    num = [c for c in cols if pd.api.types.is_numeric_dtype(df[c])]
    x = g.get("x") if g.get("x") in cols else next((c for c in cols if c not in num), cols[0])
    y = g.get("y") if g.get("y") in num else (num[0] if num else None)
    if y is None or x == y:
        return {"type": "aucun"}
    couleur = g.get("couleur") if g.get("couleur") in cols and g.get("couleur") not in (x, y) else None
    t = g.get("type") if g.get("type") in ("barres", "barres_horizontales", "ligne", "camembert") else "barres"
    return {"type": t, "x": x, "y": y, "couleur": couleur}


def historique_conversation(reponses: list[ReponseKPI], n: int = 3) -> list[dict]:
    """Mémoire courte : les n derniers échanges, pour les questions de suivi ("et en 2025 ?")."""
    msgs = []
    for r in reponses[-n:]:
        msgs.append({"role": "user", "content": r.question})
        msgs.append({"role": "assistant", "content": json.dumps(
            {"action": "final", "reponse": r.reponse, "sql_utilise": r.sql}, ensure_ascii=False)})
    return msgs
