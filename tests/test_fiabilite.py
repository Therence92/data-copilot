"""Fiabilité du Copilote KPI : exemples few-shot, période des données, relances et banc de test."""
import json

import pandas as pd
import pytest
import yaml

from benchmark.run_benchmark import HERE as DOSSIER_BENCHMARK, est_erreur_api, tableau_markdown
from src import agent_kpi, catalog, config, db
from src.llm import BaseLLM, extract_json


def _normaliser(q: str) -> str:
    return "".join(ch for ch in q.lower() if ch.isalnum())


@pytest.mark.parametrize("source", ["dictionnaire", "olist"])
def test_exemples_sql_valides_et_distincts_du_benchmark(source):
    config.activer_source(source)
    try:
        exemples = catalog.load().get("exemples_sql") or []
        assert len(exemples) >= 3
        questions_bench = {_normaliser(q["question"])
                           for q in yaml.safe_load(open(DOSSIER_BENCHMARK / "questions.yaml", encoding="utf-8"))}
        for ex in exemples:
            assert _normaliser(ex["question"]) not in questions_bench  # pas de triche
            assert not db.run_select(ex["sql"]).empty                  # chaque exemple s'exécute
    finally:
        config.activer_source(config.SOURCE_DEFAUT)


def test_prompt_contient_periode_et_exemples():
    texte = catalog.render_kpi()
    assert "PERIODE DES DONNEES : du 2024-01-01 au 2026-09-30" in texte
    assert "EXEMPLES DE REQUETES CORRECTES" in texte
    assert "Top 3 des produits Premium" in texte


class LLMScripte(BaseLLM):
    """Rejoue une liste de réponses et garde les messages reçus."""
    def __init__(self, reponses):
        super().__init__(model="script")
        self.reponses, self.recus = list(reponses), []

    def _complete(self, system, messages):
        self.recus.append(messages[-1]["content"])
        return json.dumps(self.reponses.pop(0))


def test_final_sans_sql_relance_une_fois():
    llm = LLMScripte([
        {"action": "final", "reponse": "Pas de données pour septembre 2026."},
        {"action": "sql", "requete": "SELECT ROUND(SUM(ca), 2) AS ca FROM ventes "
                                     "WHERE quantite > 0 AND date_vente LIKE '2026-09%'"},
        {"action": "final", "reponse": "Voici le CA de septembre 2026.", "graphique": {"type": "aucun"}},
    ])
    r = agent_kpi.demander("Quel est le CA de septembre 2026 ?", llm)
    assert "sans avoir interrogé la base" in llm.recus[1]
    assert r.essais == 1 and not r.resultat.empty and not r.erreur


def test_final_sans_sql_accepte_a_la_deuxieme_fois():
    llm = LLMScripte([{"action": "final", "reponse": "Bonjour !"}] * 2)
    r = agent_kpi.demander("Bonjour", llm)
    assert r.reponse == "Bonjour !" and r.essais == 0


def test_extract_json_ignore_le_raisonnement():
    assert extract_json('<think>je pense {pas du json}</think>{"action": "sql"}') == {"action": "sql"}


def test_erreurs_api_reconnues():
    assert est_erreur_api(Exception("Error code: 429 - Rate limit reached for model"))
    assert est_erreur_api(Exception("Error code: 401 - Invalid API Key"))
    assert not est_erreur_api(ValueError("JSON incomplet dans la réponse du modèle"))


def test_tableau_markdown():
    synthese = pd.DataFrame(
        [{"fournisseur": "groq", "modele": "openai/gpt-oss-120b", "nb_questions": 20, "nb_correct": 19,
          "taux_correct": 0.95, "erreurs_api": 0, "essais_sql_moyens": 1.05, "secondes_moyennes": 6.2}]
    ).set_index(["fournisseur", "modele"])
    assert "| groq | `openai/gpt-oss-120b` | 19/20 (95%) | 1.05 | 6.2 | 0 |" in tableau_markdown(synthese)
