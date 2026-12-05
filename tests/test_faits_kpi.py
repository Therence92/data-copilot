"""Copilote KPI : faits calculés en Python et contrôle des chiffres et des classements cités."""
import json

import pandas as pd
import pytest

from src import agent_kpi, faits_kpi
from src.llm import BaseLLM, get_llm

# Cas réel observé en production : CA et taux de marge par région en 2026 (ordre alphabétique renvoyé par SQL).
DF = pd.DataFrame({
    "region": ["Nord-Est", "Ouest", "Sud-Est", "Sud-Ouest", "Île-de-France"],
    "ca": [1826250.47, 3190708.79, 1857482.54, 3079571.79, 2999439.47],
    "taux_marge": [0.4262, 0.4862, 0.4132, 0.4025, 0.4180],
})
QUESTION = "Quel est le CA et le taux de marge par région en 2026 ?"
REPONSE_FAUSSE = (
    "En 2026, le chiffre d'affaires (CA) le plus élevé est enregistré dans la région Ouest avec 3 190 708,79 €, "
    "suivi de l'Île-de-France (2 999 439,47 €). Le taux de marge le plus performant se situe également en Ouest "
    "avec 48,62 %, tandis que la région Sud-Ouest affiche le taux de marge le plus bas à 40,25 %. Globalement, "
    "chaque région a généré entre 1,83 M€ et 3,19 M€ de CA avec des marges brutes comprises entre 40,25 % et 48,62 %."
)
REPONSE_JUSTE = REPONSE_FAUSSE.replace("suivi de l'Île-de-France (2 999 439,47 €)", "suivi du Sud-Ouest (3 079 571,79 €)")


def faits():
    return faits_kpi.calculer(faits_kpi.trier(DF))


# --- tri et faits calculés --------------------------------------------------------
def test_tri_par_mesure_principale():
    df = faits_kpi.trier(DF)
    assert df.region.tolist() == ["Ouest", "Sud-Ouest", "Île-de-France", "Sud-Est", "Nord-Est"]


def test_tri_chronologique_pour_une_serie_temporelle():
    df = pd.DataFrame({"mois": ["2026-03", "2026-01", "2026-02"], "ca": [3.0, 1.0, 2.0]})
    assert faits_kpi.trier(df).mois.tolist() == ["2026-01", "2026-02", "2026-03"]


def test_faits_contiennent_classement_total_ecarts():
    f = faits()
    assert f.mesure == "ca" and f.dimension == "region"
    assert "2. Sud-Ouest : 3 079 571,79" in f.texte
    assert "total : 12 953 453,06" in f.texte
    assert "plus bas : Sud-Ouest (40,25 %)" in f.texte          # min du taux, calculé en Python
    assert f.rangs["ca"]["ile-de-france"] == 3 and f.rangs["taux_marge"]["sud-ouest"] == 5


# --- chiffres -------------------------------------------------------------------------
def test_chiffres_formats_francais_acceptes():
    f = faits()
    assert faits_kpi.chiffres_non_verifies(REPONSE_JUSTE, f, QUESTION) == []
    # total et part du total : calculés en Python, donc citables
    assert faits_kpi.chiffres_non_verifies("CA total de 12 953 453,06 €, dont 24,63 % pour l'Ouest.", f) == []


@pytest.mark.parametrize("texte, suspect", [
    ("L'Ouest réalise 3 200 000,00 €.", "3 200 000,00"),
    ("Taux de marge de 51,20 % en Ouest.", "51,20 %"),
    ("Le CA atteint 4,10 M€.", "4,10 M€"),
])
def test_chiffre_invente_signale(texte, suspect):
    assert faits_kpi.chiffres_non_verifies(texte, faits()) == [suspect]


def test_identifiants_annees_et_question_ignores():
    f = faits_kpi.calculer(pd.DataFrame({"client": ["Société Calypso SARL (C0132)"], "ca": [170347.01]}))
    texte = "Top 10 en 2025 : Société Calypso SARL (C0132) avec 170 347,01 €."
    assert faits_kpi.chiffres_non_verifies(texte, f, "Top 10 des clients en 2025") == []


# --- classements ----------------------------------------------------------------------
def test_erreur_de_classement_observee_detectee():
    erreurs = faits_kpi.classements_incorrects(REPONSE_FAUSSE, faits())
    assert len(erreurs) == 1 and "Île-de-France est 3e" in erreurs[0]


def test_classement_juste_accepte():
    assert faits_kpi.classements_incorrects(REPONSE_JUSTE, faits()) == []


@pytest.mark.parametrize("texte", [
    "Le Sud-Ouest est en tête avec 3 079 571,79 €.",
    "L'Île-de-France arrive deuxième.",
    "Le Nord-Est affiche le CA le plus élevé.",
    "L'Ouest a le taux de marge le plus bas.",
    "Le Sud-Est devant le Sud-Ouest.",
])
def test_affirmations_fausses_signalees(texte):
    assert faits_kpi.classements_incorrects(texte, faits())


@pytest.mark.parametrize("texte", [
    "L'Ouest est en tête, puis le Sud-Ouest.",
    "Le Nord-Est a le CA le plus bas mais le 2e taux de marge... ",
    "Le Sud-Ouest arrive deuxième.",
    "L'Île-de-France devant le Nord-Est.",
    "Au premier semestre, l'Île-de-France progresse.",          # « premier semestre » n'est pas un rang
])
def test_affirmations_justes_acceptees(texte):
    assert faits_kpi.classements_incorrects(texte, faits()) == []


# --- boucle d'agent : relecture automatique -----------------------------------------
class LLMScripte(BaseLLM):
    """Renvoie les réponses prévues dans l'ordre et garde les messages reçus."""
    name = "scripte"

    def __init__(self, reponses):
        super().__init__(model="scripte")
        self.reponses, self.recus = list(reponses), []

    def _complete(self, system, messages):
        self.recus.append(messages[-1]["content"])
        return self.reponses.pop(0)


SQL = ("SELECT c.region, ROUND(SUM(v.ca), 2) AS ca, ROUND(SUM(v.ca - v.cout) * 1.0 / SUM(v.ca), 4) AS taux_marge "
       "FROM ventes v JOIN clients c ON c.client_id = v.client_id "
       "WHERE v.quantite > 0 AND v.date_vente LIKE '2026%' GROUP BY c.region")
GRAPH = {"type": "barres", "x": "region", "y": "ca"}


def _final(texte):
    return json.dumps({"action": "final", "reponse": texte, "graphique": GRAPH}, ensure_ascii=False)


def test_agent_donne_les_faits_et_trie_le_resultat():
    llm = LLMScripte([json.dumps({"action": "sql", "requete": SQL}), _final(REPONSE_JUSTE)])
    r = agent_kpi.demander(QUESTION, llm)
    assert r.resultat.region.tolist()[:3] == ["Ouest", "Sud-Ouest", "Île-de-France"]
    assert "FAITS_CALCULES" in llm.recus[1] and "2. Sud-Ouest" in llm.recus[1]
    assert r.verifiee and r.reponse == REPONSE_JUSTE


def test_agent_fait_corriger_une_erreur_de_classement():
    llm = LLMScripte([json.dumps({"action": "sql", "requete": SQL}), _final(REPONSE_FAUSSE), _final(REPONSE_JUSTE)])
    r = agent_kpi.demander(QUESTION, llm)
    assert "classement faux" in llm.recus[2]
    assert r.verifiee and r.reponse == REPONSE_JUSTE


def test_agent_signale_si_l_erreur_persiste():
    llm = LLMScripte([json.dumps({"action": "sql", "requete": SQL}), _final(REPONSE_FAUSSE), _final(REPONSE_FAUSSE)])
    r = agent_kpi.demander(QUESTION, llm)
    assert r.ok and not r.verifiee and r.classements_incorrects


def test_mode_mock_toujours_verifie():
    r = agent_kpi.demander("CA par région", get_llm("mock"))
    assert r.ok and r.verifiee
