"""Construit la base SQLite allégée `data/olist.db` à partir du dataset public Olist.

Source : « Brazilian E-Commerce Public Dataset by Olist » (Kaggle, licence CC BY-NC-SA 4.0)
https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce

Usage (le zip téléchargé sur Kaggle, ou le dossier décompressé) :
    python data/build_olist.py chemin/vers/archive.zip

Allègements (pour tenir dans GitHub et Streamlit Cloud), tous reproductibles :
  - période limitée aux mois complets janvier 2017 → août 2018 (les mois de 2016 et de fin 2018
    ne comptent que quelques commandes) ;
  - identifiants hexadécimaux de 32 caractères remplacés par des numéros entiers
    (attribués dans l'ordre alphabétique des identifiants d'origine, donc reproductibles) ;
  - dates réduites au jour (AAAA-MM-JJ), sauf l'horodatage de la commande ;
  - table de géolocalisation (1 million de lignes) et textes libres des avis non repris ;
  - traductions anglaise (fournie par Olist) et française (data/olist_categories_fr.csv)
    des catégories ajoutées à la table products ;
  - macro-région brésilienne (IBGE) ajoutée aux clients et aux vendeurs à partir de l'État.
Les données elles-mêmes ne sont PAS nettoyées : les anomalies réelles restent visibles
dans le module Qualité.
"""
from __future__ import annotations

import argparse
import io
import lzma
import shutil
import sqlite3
import zipfile
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "olist.db"
# Version compressée (xz), seule versionnée dans Git : l'application la décompresse au premier lancement.
ARCHIVE_PATH = HERE / "olist.db.xz"
# Traduction française des catégories (écrite pour ce projet, versionnée avec le script)
CATEGORIES_FR = HERE / "olist_categories_fr.csv"

MOIS_DEBUT, MOIS_FIN = "2017-01", "2018-08"

# Macro-régions officielles de l'IBGE
REGIONS = {
    "Norte": ["AC", "AP", "AM", "PA", "RO", "RR", "TO"],
    "Nordeste": ["AL", "BA", "CE", "MA", "PB", "PE", "PI", "RN", "SE"],
    "Centro-Oeste": ["DF", "GO", "MT", "MS"],
    "Sudeste": ["ES", "MG", "RJ", "SP"],
    "Sul": ["PR", "RS", "SC"],
}
REGION_PAR_ETAT = {uf: r for r, ufs in REGIONS.items() for uf in ufs}

FICHIERS = {
    "customers": "olist_customers_dataset.csv",
    "orders": "olist_orders_dataset.csv",
    "order_items": "olist_order_items_dataset.csv",
    "order_payments": "olist_order_payments_dataset.csv",
    "order_reviews": "olist_order_reviews_dataset.csv",
    "products": "olist_products_dataset.csv",
    "sellers": "olist_sellers_dataset.csv",
    "traduction": "product_category_name_translation.csv",
}
DTYPE_TEXTE = {c: str for c in ("customer_zip_code_prefix", "seller_zip_code_prefix")}


def lire_csv(source: Path) -> dict[str, pd.DataFrame]:
    """Lit les CSV depuis le zip Kaggle ou depuis un dossier."""
    out = {}
    if source.is_file() and zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as z:
            noms = {Path(n).name: n for n in z.namelist()}
            for cle, f in FICHIERS.items():
                if f not in noms:
                    raise FileNotFoundError(f"{f} absent de {source}")
                out[cle] = pd.read_csv(io.BytesIO(z.read(noms[f])), dtype=DTYPE_TEXTE, encoding="utf-8-sig")
    else:
        for cle, f in FICHIERS.items():
            out[cle] = pd.read_csv(source / f, dtype=DTYPE_TEXTE, encoding="utf-8-sig")
    return out


def renumeroter(df_cols: list[tuple[pd.DataFrame, str]]) -> None:
    """Remplace un identifiant hexadécimal (32 caractères) par un numéro entier 1, 2, 3...

    Les numéros suivent l'ordre alphabétique des identifiants d'origine : le résultat est
    identique à chaque exécution, et les jointures entre tables sont conservées.
    """
    valeurs = sorted(pd.unique(pd.concat([d[c] for d, c in df_cols]).dropna()))
    numero = {v: i for i, v in enumerate(valeurs, start=1)}
    for d, c in df_cols:
        d[c] = d[c].map(numero).astype("Int64")


def construire(t: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    orders = t["orders"]
    orders = orders[orders.order_purchase_timestamp.str[:7].between(MOIS_DEBUT, MOIS_FIN)].copy()
    ids = set(orders.order_id)
    items = t["order_items"][t["order_items"].order_id.isin(ids)].copy()
    payments = t["order_payments"][t["order_payments"].order_id.isin(ids)].copy()
    reviews = t["order_reviews"][t["order_reviews"].order_id.isin(ids)].drop(
        columns=["review_comment_title", "review_comment_message"])
    customers = t["customers"][t["customers"].customer_id.isin(orders.customer_id)].copy()
    customers["customer_region"] = customers.customer_state.map(REGION_PAR_ETAT)

    products = (t["products"].merge(t["traduction"], on="product_category_name", how="left")
                .merge(pd.read_csv(CATEGORIES_FR), on="product_category_name", how="left")
                .rename(columns={"categorie_fr": "product_category_name_fr"}))
    products = products[products.product_id.isin(items.product_id)].copy()
    products = products.drop(columns=["product_name_lenght", "product_description_lenght"])
    sellers = t["sellers"][t["sellers"].seller_id.isin(items.seller_id)].copy()
    sellers["seller_region"] = sellers.seller_state.map(REGION_PAR_ETAT)

    renumeroter([(orders, "order_id"), (items, "order_id"), (payments, "order_id"), (reviews, "order_id")])
    renumeroter([(orders, "customer_id"), (customers, "customer_id")])
    renumeroter([(customers, "customer_unique_id")])
    renumeroter([(items, "product_id"), (products, "product_id")])
    renumeroter([(items, "seller_id"), (sellers, "seller_id")])
    renumeroter([(reviews, "review_id")])

    # Seul l'horodatage de commande garde l'heure ; pour les autres dates, le jour suffit
    # (délais de livraison, retards) et divise leur poids par deux.
    for df, cols in ((orders, ["order_approved_at", "order_delivered_carrier_date",
                               "order_delivered_customer_date", "order_estimated_delivery_date"]),
                     (items, ["shipping_limit_date"]),
                     (reviews, ["review_creation_date", "review_answer_timestamp"])):
        for c in cols:
            df[c] = df[c].str[:10]
    return {"orders": orders, "order_items": items, "order_payments": payments, "order_reviews": reviews,
            "customers": customers, "products": products, "sellers": sellers}


def ecrire(tables: dict[str, pd.DataFrame], chemin: Path = DB_PATH) -> None:
    if chemin.exists():
        chemin.unlink()
    with sqlite3.connect(chemin) as con:
        for nom, df in tables.items():
            df.to_sql(nom, con, index=False)
        con.executescript("""
            CREATE INDEX idx_orders_id ON orders(order_id);
            CREATE INDEX idx_orders_customer ON orders(customer_id);
            CREATE INDEX idx_items_order ON order_items(order_id);
            CREATE INDEX idx_items_product ON order_items(product_id);
            CREATE INDEX idx_customers_id ON customers(customer_id);
            CREATE INDEX idx_products_id ON products(product_id);
        """)
    with sqlite3.connect(chemin) as con:
        con.execute("VACUUM")


def compresser(chemin: Path = DB_PATH, archive: Path = ARCHIVE_PATH) -> None:
    with open(chemin, "rb") as src, lzma.open(archive, "wb", preset=9) as dst:
        shutil.copyfileobj(src, dst)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", type=Path, help="archive.zip Kaggle ou dossier contenant les CSV Olist")
    p.add_argument("--sortie", type=Path, default=DB_PATH)
    p.add_argument("--archive", type=Path, default=ARCHIVE_PATH, help="copie compressée .xz (vide = aucune)")
    a = p.parse_args(argv)
    tables = construire(lire_csv(a.source))
    ecrire(tables, a.sortie)
    for nom, df in tables.items():
        print(f"{nom:15s} {len(df):>8,d} lignes".replace(",", " "))
    print(f"Base créée : {a.sortie} ({a.sortie.stat().st_size / 1e6:.1f} Mo)")
    if str(a.archive):
        compresser(a.sortie, a.archive)
        print(f"Archive créée : {a.archive} ({a.archive.stat().st_size / 1e6:.1f} Mo)")


if __name__ == "__main__":
    main()
