"""« Les N derniers mois » : mois calendaires complets, et garde-fou sur les mois partiels en bord de série."""
import json

import pandas as pd

from src import agent_kpi, catalog, db, faits_kpi
from src.llm import BaseLLM

# Fenêtre glissante au jour près (erreur observée en production) : le premier mois ne compte qu'un jour.
SQL_AU_JOUR = ("SELECT substr(date_vente, 1, 7) AS mois, ROUND(SUM(ca), 2) AS ca FROM ventes "
               "WHERE quantite > 0 AND date_vente >= date((SELECT MAX(date_vente) FROM ventes), '-12 months') "
               "GROUP BY mois ORDER BY mois")
SQL_COMPLET = ("SELECT substr(date_vente, 1, 7) AS mois, ROUND(SUM(ca), 2) AS ca FROM ventes "
               "WHERE quantite > 0 AND substr(date_vente, 1, 7) >= "
               "strftime('%Y-%m', (SELECT MAX(date_vente) FROM ventes), 'start of month', '-11 months') "
               "GROUP BY mois ORDER BY mois")
QUESTION = "Évolution mensuelle du CA sur les 12 derniers mois"


def test_requete_de_reference_donne_12_mois_complets():
    df = db.run_select(SQL_COMPLET)
    assert df.mois.tolist()[0] == "2025-10" and df.mois.tolist()[-1] == "2026-09" and len(df) == 12
    assert faits_kpi.mois_partiels(df, SQL_COMPLET, "2024-01-01", "2026-09-30") == []


def test_regle_metier_dans_le_prompt():
    assert "mois calendaires COMPLETS" in catalog.render_kpi() + agent_kpi.SYSTEM_KPI


def test_mois_partiel_detecte_sur_le_cas_reel():
    df = db.run_select(SQL_AU_JOUR)
    p = faits_kpi.mois_partiels(df, SQL_AU_JOUR, "2024-01-01", "2026-09-30")
    assert [(x.mois, x.position) for x in p] == [("2025-09", "premier")]


def test_donnees_arretees_en_cours_de_mois():
    df = pd.DataFrame({"mois": ["2026-07", "2026-08", "2026-09"], "ca": [100.0, 110.0, 95.0]})
    p = faits_kpi.mois_partiels(df, "", "2024-01-01", "2026-09-17")
    assert [(x.mois, x.position) for x in p] == [("2026-09", "dernier")]


def test_series_normales_non_signalees():
    df = pd.DataFrame({"mois": ["2026-01", "2026-02", "2026-03", "2026-04"], "ca": [90.0, 100.0, 120.0, 70.0]})
    assert faits_kpi.mois_partiels(df, "", "2024-01-01", "2026-09-30") == []
    taux = pd.DataFrame({"mois": ["2026-01", "2026-02", "2026-03"], "taux_marge": [0.1, 0.4, 0.4]})
    assert faits_kpi.mois_partiels(taux) == []                     # un taux n'est pas faussé par un mois partiel
    regions = pd.DataFrame({"region": ["A", "B", "C"], "ca": [1.0, 100.0, 100.0]})
    assert faits_kpi.mois_partiels(regions) == []                  # pas une série mensuelle


class LLMScripte(BaseLLM):
    name = "scripte"

    def __init__(self, reponses):
        super().__init__(model="scripte")
        self.reponses, self.recus = list(reponses), []

    def _complete(self, system, messages):
        self.recus.append(messages[-1]["content"])
        return self.reponses.pop(0)


def _sql(q):
    return json.dumps({"action": "sql", "requete": q})


def _final(t):
    return json.dumps({"action": "final", "reponse": t, "graphique": {"type": "ligne", "x": "mois", "y": "ca"}},
                      ensure_ascii=False)


def test_agent_fait_reecrire_la_requete_sur_mois_complets():
    llm = LLMScripte([_sql(SQL_AU_JOUR), _sql(SQL_COMPLET), _final("Le CA mensuel est stable.")])
    r = agent_kpi.demander(QUESTION, llm)
    assert "mois incomplet" in llm.recus[1] and "2025-09" in llm.recus[1]
    assert r.sql == SQL_COMPLET and r.resultat.mois.iloc[0] == "2025-10" and r.resultat.ca.iloc[0] > 1_000_000
    assert r.avertissements == []
    assert "première période 2025-10" in llm.recus[2]                 # faits calculés sur la bonne série


def test_agent_ecarte_le_mois_partiel_si_le_llm_insiste():
    llm = LLMScripte([_sql(SQL_AU_JOUR), _sql(SQL_AU_JOUR), _final("Le CA mensuel est stable.")])
    r = agent_kpi.demander(QUESTION, llm)
    assert r.resultat.mois.tolist()[0] == "2025-10" and len(r.resultat) == 12
    assert r.avertissements and "2025-09" in r.avertissements[0]


def test_variation_trompeuse_signalee():
    """Une évolution calculée depuis le mois partiel n'est plus vérifiable une fois le mois écarté."""
    df = db.run_select(SQL_AU_JOUR)
    fausse = df.ca.iloc[-1] / df.ca.iloc[0] - 1
    texte = f"Hausse de {fausse * 100:,.2f} % entre le premier et le dernier mois.".replace(",", " ").replace(".", ",")
    llm = LLMScripte([_sql(SQL_AU_JOUR), _sql(SQL_AU_JOUR), _final(texte), _final(texte)])
    r = agent_kpi.demander(QUESTION, llm)
    assert r.chiffres_non_verifies and not r.verifiee
