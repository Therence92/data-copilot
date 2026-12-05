"""Tests sans clé API (fournisseur mock). Lancer : pytest -q"""
import io

import pandas as pd
import pytest
from openpyxl import load_workbook
from pptx import Presentation

from benchmark.run_benchmark import meme_resultat
from src import agent_kpi, commentary, db, export, quality
from src.llm import extract_json, get_llm


@pytest.fixture(scope="module")
def llm():
    return get_llm("mock")


# --- garde-fous SQL ---------------------------------------------------------
@pytest.mark.parametrize("sql", [
    "DELETE FROM ventes",
    "DROP TABLE clients",
    "SELECT 1; DROP TABLE clients",
    "UPDATE ventes SET ca = 0",
    "PRAGMA table_info(ventes)",
    "ATTACH DATABASE 'x.db' AS x",
])
def test_sql_dangereux_refuse(sql):
    with pytest.raises(db.SQLRefuse):
        db.run_select(sql)


def test_sql_lecture_ok():
    df = db.run_select("WITH t AS (SELECT region FROM clients) SELECT COUNT(*) AS n FROM t WHERE region = 'Ouest'")
    assert df.n.iloc[0] > 0


def test_point_virgule_dans_une_chaine_autorise():
    assert db.run_select("SELECT 'a;b' AS x").x.iloc[0] == "a;b"


# --- LLM ----------------------------------------------------------------------
def test_extract_json_tolerant():
    assert extract_json('Voici :\n```json\n{"action": "sql", "requete": "SELECT \'}\'"}\n```') == \
        {"action": "sql", "requete": "SELECT '}'"}


# --- module qualité -------------------------------------------------------------
def test_qualite_detecte_les_erreurs_injectees():
    r = quality.analyser()
    par_nom = {c.controle: c.anomalies for c in r.controles}
    assert par_nom["ventes.client_id existe dans clients"] == 25
    assert par_nom["quantite dans [0 ; +∞]"] == 9
    assert par_nom["siret valide (14 chiffres + clé de Luhn)"] >= 15
    assert par_nom["Quasi-doublons (raison_sociale + ville)"] >= 10
    assert 0 < r.score < 100


def test_luhn():
    assert quality.luhn_ok("73282932000074")      # SIRET valide connu
    assert not quality.luhn_ok("73282932000075")
    assert not quality.luhn_ok("123")


# --- module copilote -----------------------------------------------------------
def test_agent_boucle_complete(llm):
    r = agent_kpi.demander("CA par région", llm)
    assert r.ok and not r.resultat.empty
    assert r.graphique["type"] == "barres" and r.graphique["x"] == "region"


def test_graphique_corrige_si_colonnes_inventees():
    df = pd.DataFrame({"mois": ["2026-01", "2026-02"], "ca": [1.0, 2.0]})
    g = agent_kpi.valider_graphique({"type": "ligne", "x": "inexistante", "y": "autre"}, df)
    assert g == {"type": "ligne", "x": "mois", "y": "ca", "couleur": None}


# --- module commentaire --------------------------------------------------------
def test_garde_fou_chiffres():
    faits = {"global": {"ca_fmt": "1,41 M€", "var_m1_fmt": "-8,9 %"}}
    assert commentary.verifier_chiffres("CA de 1,41 M€ (-8,9 %) en 2026", faits) == []
    assert commentary.verifier_chiffres("CA de 1,52 M€", faits) == ["1,52"]


def test_commentaire(llm):
    c = commentary.generer(commentary.mois_disponibles()[0], llm)
    assert c.texte and not c.chiffres_non_verifies
    assert set(c.tableau_regions.region) == {"Île-de-France", "Ouest", "Sud-Est", "Sud-Ouest", "Nord-Est"}


# --- exports ------------------------------------------------------------------
def test_exports_ouvrables(llm):
    r = agent_kpi.demander("CA par région", llm)
    wb = load_workbook(io.BytesIO(export.excel_reponse(r.question, r.resultat, r.graphique, r.sql, 95.0)))
    assert wb.sheetnames == ["Données", "Graphique", "Méthode"]
    assert len(wb["Graphique"]._charts) == 1  # graphique natif présent
    prs = Presentation(io.BytesIO(export.pptx_reponse(r.question, r.reponse, r.resultat, r.graphique)))
    assert any(sh.has_chart for sh in prs.slides[0].shapes)
    assert export.png(r.resultat, r.graphique)[:4] == b"\x89PNG"
    assert export.csv(r.resultat).startswith(b"\xef\xbb\xbf")

    c = commentary.generer(commentary.mois_disponibles()[0], llm)
    wb = load_workbook(io.BytesIO(export.excel_commentaire(c)))
    assert wb["Régions"]["F4"].value.startswith("=IFERROR")   # formule, pas valeur figée
    assert len(Presentation(io.BytesIO(export.pptx_commentaire(c))).slides) == 2


# --- banc de test ---------------------------------------------------------------
def test_comparaison_resultats():
    ref = pd.DataFrame({"region": ["A", "B"], "ca": [100.0, 200.0]})
    assert meme_resultat(ref, pd.DataFrame({"r": ["B", "A"], "chiffre": [200.004, 100.0]}))
    assert not meme_resultat(ref, pd.DataFrame({"r": ["A"], "chiffre": [100.0]}))
