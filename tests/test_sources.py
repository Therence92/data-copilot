"""Sources de données multiples : base fictive (par défaut) et données réelles Olist. Lancer : pytest -q"""
import io
import json
import lzma
import sqlite3

import pandas as pd
import pytest
from openpyxl import load_workbook
from pptx import Presentation

from data import build_olist
from src import agent_kpi, catalog, commentary, config, db, export, quality
from src.llm import get_llm


@pytest.fixture
def olist():
    config.activer_source("olist")
    db.preparer_base()          # décompresse data/olist.db.xz si besoin
    yield
    config.activer_source(config.SOURCE_DEFAUT)


@pytest.fixture(scope="module")
def llm():
    return get_llm("mock")


# --- sélection de la source ------------------------------------------------------
def test_sources_declarees_par_les_yaml():
    s = config.sources()
    assert list(s)[:2] == ["dictionnaire", "olist"]          # base fictive en premier
    assert config.source_active() == "dictionnaire"
    assert s["olist"]["licence"] == "CC BY-NC-SA 4.0"


def test_changer_de_source_change_base_et_dictionnaire(olist):
    assert config.db_path().name == "olist.db"
    assert "order_items" in catalog.tables() and "ventes" not in catalog.tables()
    assert catalog.devise() == "R$"
    config.activer_source("dictionnaire")
    assert "ventes" in catalog.tables() and catalog.devise() == "€"


def test_source_inconnue_refusee():
    with pytest.raises(ValueError):
        config.activer_source("inexistante")


def test_toutes_les_tables_du_dictionnaire_existent(olist):
    assert set(catalog.tables()) <= set(db.list_tables())
    for t, spec in catalog.tables().items():
        colonnes = set(db.run_select(f"SELECT * FROM {t} LIMIT 1").columns)
        assert set(spec["colonnes"]) <= colonnes, t


# --- construction reproductible de la base Olist ------------------------------------
def _mini_csv(dossier):
    ecrire = lambda nom, df: df.to_csv(dossier / build_olist.FICHIERS[nom], index=False)  # noqa: E731
    ecrire("customers", pd.DataFrame({"customer_id": ["c" * 32, "d" * 32], "customer_unique_id": ["u" * 32, "u" * 32],
                                      "customer_zip_code_prefix": ["01001", "20000"], "customer_city": ["sp", "rio"],
                                      "customer_state": ["SP", "RJ"]}))
    ecrire("orders", pd.DataFrame({
        "order_id": ["b" * 32, "a" * 32, "e" * 32], "customer_id": ["c" * 32, "d" * 32, "d" * 32],
        "order_status": ["delivered", "canceled", "delivered"],
        "order_purchase_timestamp": ["2017-03-01 10:00:00", "2018-08-31 23:00:00", "2016-10-05 08:00:00"],
        "order_approved_at": ["2017-03-01 11:00:00", None, None],
        "order_delivered_carrier_date": ["2017-03-02 09:00:00", None, None],
        "order_delivered_customer_date": ["2017-03-09 15:00:00", None, None],
        "order_estimated_delivery_date": ["2017-03-15 00:00:00", "2018-09-20 00:00:00", "2016-11-01 00:00:00"]}))
    ecrire("order_items", pd.DataFrame({"order_id": ["b" * 32, "a" * 32, "e" * 32], "order_item_id": [1, 1, 1],
                                        "product_id": ["p" * 32] * 3, "seller_id": ["s" * 32] * 3,
                                        "shipping_limit_date": ["2017-03-03 00:00:00"] * 3,
                                        "price": [100.0, 50.0, 10.0], "freight_value": [10.0, 5.0, 1.0]}))
    ecrire("order_payments", pd.DataFrame({"order_id": ["b" * 32], "payment_sequential": [1],
                                           "payment_type": ["boleto"], "payment_installments": [1],
                                           "payment_value": [110.0]}))
    ecrire("order_reviews", pd.DataFrame({"review_id": ["r" * 32], "order_id": ["b" * 32], "review_score": [5],
                                          "review_comment_title": ["ok"], "review_comment_message": ["texte libre"],
                                          "review_creation_date": ["2017-03-10 00:00:00"],
                                          "review_answer_timestamp": ["2017-03-11 12:00:00"]}))
    ecrire("products", pd.DataFrame({"product_id": ["p" * 32], "product_category_name": ["perfumaria"],
                                     "product_name_lenght": [40], "product_description_lenght": [300],
                                     "product_photos_qty": [1], "product_weight_g": [200], "product_length_cm": [10],
                                     "product_height_cm": [10], "product_width_cm": [10]}))
    ecrire("sellers", pd.DataFrame({"seller_id": ["s" * 32], "seller_zip_code_prefix": ["13023"],
                                    "seller_city": ["campinas"], "seller_state": ["SP"]}))
    (dossier / build_olist.FICHIERS["traduction"]).write_text(
        "﻿product_category_name,product_category_name_english\nperfumaria,perfumery\n", encoding="utf-8")


def test_script_de_construction(tmp_path):
    _mini_csv(tmp_path)
    sortie, archive = tmp_path / "olist.db", tmp_path / "olist.db.xz"
    build_olist.main([str(tmp_path), "--sortie", str(sortie), "--archive", str(archive)])
    with sqlite3.connect(sortie) as con:
        orders = pd.read_sql("SELECT * FROM orders ORDER BY order_id", con)
        items = pd.read_sql("SELECT * FROM order_items", con)
        products = pd.read_sql("SELECT * FROM products", con)
        customers = pd.read_sql("SELECT * FROM customers ORDER BY customer_id", con)
        reviews = pd.read_sql("SELECT * FROM order_reviews", con)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "geolocation" not in tables
    assert len(orders) == 2                                   # commande de 2016 hors période
    assert orders.order_id.tolist() == [1, 2]                 # numéros attribués dans l'ordre des identifiants
    assert orders.set_index("order_id").order_status[1] == "canceled"   # 'aaa…' < 'bbb…'
    assert set(items.order_id) == {1, 2}                      # jointures conservées
    assert orders.order_delivered_customer_date.dropna().tolist() == ["2017-03-09"]
    assert products.product_category_name_english.tolist() == ["perfumery"]
    assert customers.customer_region.tolist() == ["Sudeste", "Sudeste"]
    assert "review_comment_message" not in reviews.columns
    with lzma.open(archive) as f:                            # l'archive contient bien la même base
        assert f.read() == sortie.read_bytes()


# --- les trois modules fonctionnent sur Olist ----------------------------------------
def test_qualite_olist_detecte_les_anomalies_reelles(olist):
    rq = quality.analyser()
    par_nom = {(c.table, c.controle): c.anomalies for c in rq.controles}
    assert par_nom[("products", "product_category_name renseigné")] == 610
    assert par_nom[("orders", "Commande livrée sans date de livraison")] == 8
    assert par_nom[("order_items", "order_items.order_id existe dans orders")] == 0
    assert 0 < rq.score < 100


def test_copilote_kpi_olist(olist, llm):
    r = agent_kpi.demander("CA par macro-région", llm)
    assert r.ok and r.verifiee
    assert set(r.resultat.region) == {"Sudeste", "Sul", "Nordeste", "Centro-Oeste", "Norte"}
    assert r.resultat.region.iloc[0] == "Sudeste"


def test_regles_metier_olist(olist):
    """Les définitions du dictionnaire donnent des chiffres cohérents avec le dataset."""
    k = catalog.load()["kpi"]
    df = db.run_select(f"SELECT {k['nb_commandes']['sql']} AS n, {k['nb_clients']['sql']} AS clients "
                       "FROM orders JOIN customers ON customers.customer_id = orders.customer_id")
    assert df.n.iloc[0] > 95_000 and df.clients.iloc[0] < df.n.iloc[0]   # des clients commandent plusieurs fois


def test_commentaire_codir_olist(olist, llm):
    mois = commentary.mois_disponibles()
    assert mois[0] == "2018-08" and mois[-1] == "2017-01"
    c = commentary.generer(mois[0], llm)
    assert c.texte and not c.chiffres_non_verifies
    assert "R$" in c.faits["global"]["ca_fmt"]
    assert c.faits["global"]["taux_marge_fmt"] == "n.d."      # pas de coût de revient dans Olist
    assert c.faits["global"]["atteinte_objectif_fmt"] == "n.d."
    assert set(c.tableau_regions.region) == {"Sudeste", "Sul", "Nordeste", "Centro-Oeste", "Norte"}
    assert len(c.faits["categories_par_contribution_n1"]) <= 12   # 70+ catégories résumées pour le LLM


def test_exports_olist(olist, llm):
    c = commentary.generer(commentary.mois_disponibles()[0], llm)
    wb = load_workbook(io.BytesIO(export.excel_commentaire(c)))
    assert wb["Régions"]["A3"].value == "Macro-région du client"
    assert "R$" in wb["Régions"]["B4"].number_format
    prs = Presentation(io.BytesIO(export.pptx_commentaire(c)))
    assert len(prs.slides) == 2
    r = agent_kpi.demander("CA par macro-région", llm)
    assert load_workbook(io.BytesIO(export.excel_reponse(r.question, r.resultat, r.graphique, r.sql, 99.0)))


def test_bornes_des_donnees_selon_la_source(olist):
    assert agent_kpi._bornes_donnees() == ("2017-01-05", "2018-08-31")
    config.activer_source("dictionnaire")
    d1, d2 = agent_kpi._bornes_donnees()
    assert d1 and d2 and d1 < d2


# --- affichage -------------------------------------------------------------------
def test_dollar_echappe_pour_streamlit():
    from src.texte import md
    txt = "SP en tête avec 2 190 452,45 R$, suivi de RJ (901 158,52 R$)."
    assert md(txt) == "SP en tête avec 2 190 452,45 R\\$, suivi de RJ (901 158,52 R\\$)."
    assert md(md(txt)) == md(txt)                    # pas de double échappement
    assert md("CA de 1,41 M€") == "CA de 1,41 M€"    # base fictive : inchangé
    assert md(None) == ""


def test_categories_olist_en_francais(olist):
    df = db.run_select("SELECT product_category_name_fr FROM products WHERE product_category_name = 'beleza_saude' LIMIT 1")
    assert df.iloc[0, 0] == "Beauté et santé"
    n = db.run_select("SELECT COUNT(*) AS n FROM products "
                      "WHERE product_category_name IS NOT NULL AND product_category_name_fr IS NULL").n.iloc[0]
    assert n == 0                                    # toutes les catégories ont un libellé français
    c = commentary.calculer_faits("2018-08")[2]
    assert "Beauté et santé" in set(c.categorie)


def test_top1_elargi_en_top5(olist):
    sql = ("SELECT p.product_category_name_fr AS categorie, ROUND(SUM(i.price), 2) AS ca FROM order_items i "
           "JOIN products p ON p.product_id = i.product_id GROUP BY 1 ORDER BY ca DESC LIMIT 1")
    sql2, df = agent_kpi.elargir_top1(sql, db.run_select(sql))
    assert len(df) == 5 and sql2.endswith("LIMIT 5")
    assert df.categorie.iloc[0] == "Beauté et santé"
    autre = "SELECT COUNT(*) AS n FROM orders"       # une seule ligne sans LIMIT 1 : inchangé
    assert agent_kpi.elargir_top1(autre, db.run_select(autre))[0] == autre


# --- définition du CA et ambiguïté facturé / encaissé ----------------------------
@pytest.mark.parametrize("question, ambigu", [
    ("Quel est le CA et le nombre de commandes par trimestre en 2017 ?", True),
    ("Chiffre d'affaires par macro-région", True),
    ("Quel est le CA encaissé en 2017 ?", False),
    ("CA facturé avec frais de port en 2018", False),
    ("Montant des paiements par moyen de paiement", False),
    ("Note moyenne par catégorie", False),
])
def test_ambiguite_ca_signalee(olist, question, ambigu):
    msgs = catalog.ambiguites(question)
    assert bool(msgs) is ambigu
    if ambigu:
        assert "facturé produits" in msgs[0] and "encaissé" in msgs[0]


def test_definitions_du_kpi_reperees_dans_le_sql(olist):
    sql_ca = "SELECT ROUND(SUM(i.price), 2) AS ca FROM order_items i"
    assert catalog.definitions_utilisees(sql_ca) == [catalog.load()["kpi"]["ca"]["definition"]]
    sql_paye = "SELECT SUM(p.payment_value) AS montant FROM order_payments p"
    assert "encaissé" in catalog.definitions_utilisees(sql_paye)[0]
    assert len(catalog.definitions_utilisees("SELECT SUM(i.price + i.freight_value) FROM order_items i")) == 2
    assert catalog.definitions_utilisees("SELECT COUNT(*) FROM orders") == []


def test_reponse_affiche_definition_et_hypothese(olist, llm):
    r = agent_kpi.demander("Quel est le CA par macro-région ?", llm)
    assert r.ok and r.definitions and "hors frais de port" in r.definitions[0]
    assert r.ambiguites
    r2 = agent_kpi.demander("CA facturé par macro-région", llm)
    assert r2.definitions and not r2.ambiguites


# --- autres pièges Olist : clients, date, période incomplète, panier, paiements --------
SQL_DOUBLON = ("SELECT p.payment_type AS moyen, ROUND(SUM(i.price), 2) AS ca FROM order_items i "
               "JOIN order_payments p ON p.order_id = i.order_id GROUP BY 1 ORDER BY ca DESC")
SQL_SEPARE = ("SELECT p.payment_type AS moyen, ROUND(SUM(i.ca), 2) AS ca FROM order_payments p "
              "JOIN (SELECT order_id, SUM(price) AS ca FROM order_items GROUP BY order_id) i ON i.order_id = p.order_id "
              "WHERE p.payment_sequential = 1 GROUP BY 1 ORDER BY ca DESC")


def test_doublons_de_jointure_paiements_reperes(olist):
    """Le piège est réel : joindre articles et paiements gonfle le CA de plusieurs centaines de milliers de R$."""
    vrai = db.run_select("SELECT SUM(price) AS ca FROM order_items").ca.iloc[0]
    gonfle = db.run_select(SQL_DOUBLON).ca.sum()
    assert gonfle > vrai * 1.03
    assert catalog.controles_requete(SQL_DOUBLON)
    assert catalog.controles_requete(SQL_SEPARE) == []          # sous-requête agrégée à part : correct
    assert catalog.controles_requete("SELECT COUNT(*) FROM order_items i JOIN orders o ON o.order_id = i.order_id") == []


def test_clients_comptes_par_personne(olist):
    """customer_id change à chaque commande : compter les customer_id surestime le nombre de clients."""
    n = db.run_select("SELECT COUNT(DISTINCT customer_id) AS a, COUNT(DISTINCT customer_unique_id) AS b FROM customers")
    assert n.a.iloc[0] > n.b.iloc[0]
    assert catalog.controles_requete("SELECT COUNT(DISTINCT c.customer_id) AS nb_clients FROM customers c")
    assert catalog.controles_requete("SELECT COUNT(DISTINCT c.customer_unique_id) AS nb FROM customers c") == []
    defs = catalog.definitions_utilisees("SELECT COUNT(DISTINCT c.customer_unique_id) AS nb FROM customers c")
    assert defs and "une seule fois" in defs[0]


@pytest.mark.parametrize("sql, attendu", [
    ("SELECT substr(o.order_purchase_timestamp, 1, 7) AS mois, COUNT(*) AS n FROM orders o GROUP BY 1", "à l'achat"),
    ("SELECT COUNT(*) FROM orders o WHERE o.order_approved_at LIKE '2018-%'", "validation du paiement"),
    ("SELECT strftime('%Y-%m', order_delivered_customer_date) AS mois, COUNT(*) AS n FROM orders GROUP BY 1",
     "à la livraison"),
])
def test_date_de_reference_affichee(olist, sql, attendu):
    assert any(attendu in d for d in catalog.definitions_utilisees(sql))


def test_calcul_de_delai_ne_change_pas_la_date(olist):
    sql = ("SELECT AVG(julianday(o.order_delivered_customer_date) - julianday(substr(o.order_purchase_timestamp, 1, 10))) "
           "AS delai FROM orders o")
    assert catalog.definitions_utilisees(sql) == []


def test_serie_datee_a_la_livraison_sans_mois_quasi_vides(olist):
    """Datée à la livraison, la série finit par septembre (56 livraisons) et octobre 2018 (3) : les deux sont écartés,
    mais la montée en charge de début 2017 n'est pas prise pour un mois incomplet."""
    from tests.test_mois_complets import LLMScripte, _final, _sql
    sql = ("SELECT substr(order_delivered_customer_date, 1, 7) AS mois, COUNT(*) AS nb_livraisons FROM orders "
           "WHERE order_delivered_customer_date IS NOT NULL GROUP BY 1 ORDER BY 1")
    r = agent_kpi.demander("Livraisons par mois", LLMScripte([_sql(sql), _sql(sql), _final("Série des livraisons.")]))
    mois = r.resultat.mois.tolist()
    assert mois[-1] == "2018-08" and mois[0] == "2017-02"
    assert "2018-09" in r.avertissements[0] and "2018-10" in r.avertissements[0]
    assert any("à la livraison" in d for d in r.definitions)


@pytest.mark.parametrize("question, sql, resultat, avertit", [
    ("CA 2017 et 2018", "SELECT substr(order_purchase_timestamp, 1, 4) AS annee, SUM(price) AS ca FROM t GROUP BY 1",
     {"annee": ["2017", "2018"], "ca": [1.0, 2.0]}, True),
    ("CA par année", "SELECT substr(order_purchase_timestamp, 1, 4) AS annee, SUM(price) AS ca FROM t GROUP BY 1",
     {"annee": [2017, 2018], "ca": [1.0, 2.0]}, True),
    ("Top catégories en 2018", "SELECT cat, SUM(price) AS ca FROM t WHERE d LIKE '2018-%' GROUP BY 1",
     {"cat": ["a", "b"], "ca": [1.0, 2.0]}, True),
    ("CA par mois en 2018", "SELECT substr(d, 1, 7) AS mois, SUM(price) AS ca FROM t WHERE d LIKE '2018-%' GROUP BY 1",
     {"mois": ["2018-01", "2018-02"], "ca": [1.0, 2.0]}, False),
    ("CA janvier-août 2017 et 2018", "SELECT substr(d, 1, 4) AS annee, SUM(price) AS ca FROM t "
     "WHERE substr(d, 6, 2) <= '08' GROUP BY 1", {"annee": ["2017", "2018"], "ca": [1.0, 2.0]}, "périmètre égal"),
    ("CA par région", "SELECT region, SUM(price) AS ca FROM t GROUP BY 1", {"region": ["A"], "ca": [1.0]}, False),
])
def test_annee_2018_incomplete_signalee(olist, question, sql, resultat, avertit):
    msgs = catalog.periodes_incompletes(question, sql, pd.DataFrame(resultat))
    if isinstance(avertit, str):                      # mêmes mois chaque année : on dit lesquels
        assert len(msgs) == 1 and avertit in msgs[0] and "janvier à août" in msgs[0]
    else:
        assert bool(msgs) is avertit and all("2018 ne couvre" in m for m in msgs)


def test_2016_ecartee_expliquee(olist):
    assert any("janvier 2017" in m for m in catalog.ambiguites("CA de décembre 2016"))


@pytest.mark.parametrize("question, ambigu", [
    ("Évolution mensuelle du panier moyen", True),
    ("Panier moyen par client en 2018", False),
    ("Panier moyen avec frais de port", False),
])
def test_ambiguite_panier_moyen(olist, question, ambigu):
    assert any("Panier moyen" in m for m in catalog.ambiguites(question)) is ambigu


def test_panier_moyen_defini_et_pieges(olist):
    sql = ("SELECT ROUND(SUM(i.price) * 1.0 / COUNT(DISTINCT o.order_id), 2) AS panier_moyen "
           "FROM order_items i JOIN orders o ON o.order_id = i.order_id")
    assert any("par commande" in d for d in catalog.definitions_utilisees(sql))
    par_client = sql.replace("o.order_id), 2) AS panier_moyen", "c.customer_unique_id), 2) AS panier_client")
    assert not any("par commande" in d for d in catalog.definitions_utilisees(par_client))
    assert catalog.controles_requete("SELECT AVG(i.price) AS panier FROM order_items i", "Panier moyen en 2018")
    assert catalog.controles_requete("SELECT AVG(i.price) AS prix FROM order_items i", "Prix moyen des articles") == []
    assert catalog.controles_requete("SELECT AVG(p.payment_value) AS panier FROM order_payments p")


def test_agent_fait_reecrire_une_jointure_en_doublon(olist):
    from tests.test_mois_complets import LLMScripte, _final, _sql
    llm = LLMScripte([_sql(SQL_DOUBLON), _sql(SQL_SEPARE), _final("Le CA par moyen de paiement est calculé.")])
    r = agent_kpi.demander("CA par moyen de paiement", llm)
    assert "piège connu" in llm.recus[1] and "plusieurs paiements" in llm.recus[1]
    assert r.sql == SQL_SEPARE and not r.avertissements


def test_agent_previent_si_le_doublon_reste(olist):
    from tests.test_mois_complets import LLMScripte, _final, _sql
    llm = LLMScripte([_sql(SQL_DOUBLON), _sql(SQL_DOUBLON), _final("Le CA par moyen de paiement est calculé.")])
    r = agent_kpi.demander("CA par moyen de paiement", llm)
    assert r.sql == SQL_DOUBLON and any("prudence" in a for a in r.avertissements)


# --- « Compare le CA 2017 et 2018 » : périmètre affiché et graphique ------------------
SQL_JANV_AOUT = ("SELECT CAST(strftime('%Y', o.order_purchase_timestamp) AS INTEGER) AS annee, ROUND(SUM(i.price), 2) AS ca "
                 "FROM order_items i JOIN orders o ON o.order_id = i.order_id "
                 "WHERE o.order_status NOT IN ('canceled', 'unavailable') AND substr(o.order_purchase_timestamp, 6, 2) <= '08' "
                 "GROUP BY 1 ORDER BY 1")


def test_comparaison_2017_2018_dit_le_perimetre_et_trace_un_graphique(olist):
    """Cas réel : le LLM compare janvier-août (3 080 850,81 R$ pour 2017, pas 6 108 492,27 R$), choisit « aucun »
    graphique et renvoie l'année en nombre. On doit voir le périmètre comparé et un graphique."""
    from tests.test_mois_complets import LLMScripte, _sql
    fin = json.dumps({"action": "final", "reponse": "Le CA progresse.", "graphique": {"type": "aucun"}})
    r = agent_kpi.demander("Compare le CA 2017 et 2018", LLMScripte([_sql(SQL_JANV_AOUT), fin]))
    assert r.resultat.annee.tolist() == ["2017", "2018"]               # libellé, pas une mesure
    assert r.resultat.ca.iloc[0] == 3080850.81
    assert r.graphique == {"type": "barres", "x": "annee", "y": "ca", "couleur": None}
    assert any("janvier à août" in a for a in r.avertissements)


def test_regle_de_comparaison_annuelle_dans_le_prompt(olist):
    regles = catalog.render_kpi()
    assert "ca_janv_aout" in regles and "ca_annee_entiere" in regles


def test_graphique_par_defaut_seulement_si_comparable():
    une_ligne = pd.DataFrame({"region": ["A"], "ca": [1.0]})
    assert agent_kpi.valider_graphique({"type": "aucun"}, une_ligne) == {"type": "aucun"}
    serie = pd.DataFrame({"mois": ["2018-01", "2018-02", "2018-03", "2018-04"], "ca": [1.0, 2.0, 3.0, 4.0]})
    assert agent_kpi.valider_graphique({}, serie)["type"] == "ligne"
