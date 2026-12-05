"""Génère une base SQLite fictive mais réaliste (5 tables) avec des erreurs
volontaires, pour démontrer le module Qualité.

Usage : python data/generate_data.py
Sortie : data/copilot.db
"""
from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

SEED = 42
DB_PATH = Path(__file__).resolve().parent / "copilot.db"

REGIONS = ["Île-de-France", "Ouest", "Sud-Est", "Sud-Ouest", "Nord-Est"]
VILLES = {
    "Île-de-France": ["Paris", "Nanterre", "Créteil", "Versailles", "Saint-Denis"],
    "Ouest": ["Nantes", "Rennes", "Angers", "Brest", "Le Mans"],
    "Sud-Est": ["Lyon", "Marseille", "Nice", "Grenoble", "Montpellier"],
    "Sud-Ouest": ["Bordeaux", "Toulouse", "Pau", "Bayonne", "Limoges"],
    "Nord-Est": ["Lille", "Strasbourg", "Reims", "Metz", "Nancy"],
}
COMMERCIAUX = {
    "Île-de-France": ["Claire Martin", "Hugo Bernard"],
    "Ouest": ["Léa Petit", "Mathis Robert"],
    "Sud-Est": ["Inès Richard", "Lucas Durand"],
    "Sud-Ouest": ["Emma Moreau", "Nathan Simon"],
    "Nord-Est": ["Chloé Laurent", "Tom Lefebvre"],
}
CATALOGUE = {
    "Fontaines": ["Fontaine réseau", "Fontaine bonbonne", "Fontaine eau gazeuse", "Fontaine sans contact"],
    "Adoucisseurs": ["Adoucisseur résidentiel", "Adoucisseur industriel", "Adoucisseur compact"],
    "Consommables": ["Filtre charbon", "Cartouche UV", "Sel régénérant", "Kit d'entretien", "Gobelets recyclables"],
    "Services": ["Contrat maintenance", "Installation", "Analyse d'eau", "Désinfection"],
}
PREFIXES = ["Groupe", "Société", "Établissements", "Clinique", "Hôtel", "Cabinet", "Laboratoire", "Garage"]
NOMS = ["Durand", "Lumière", "Atlas", "Horizon", "Boréal", "Cèdre", "Aurore", "Rivage", "Opale",
        "Saphir", "Vauban", "Colbert", "Mistral", "Granit", "Pélican", "Olympe", "Azur", "Ébène",
        "Sequoia", "Zénith", "Calypso", "Hermine", "Orion", "Volta", "Galilée"]
SUFFIXES = ["", " SAS", " SARL", " & Fils", " Services", " Santé", " Conseil", " Industrie"]


def luhn_complete(base13: str) -> str:
    """Ajoute le chiffre de contrôle Luhn pour obtenir un SIRET valide (14 chiffres)."""
    for d in "0123456789":
        if luhn_ok(base13 + d):
            return base13 + d
    raise ValueError


def luhn_ok(num: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(num)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def build() -> dict[str, pd.DataFrame]:
    random.seed(SEED)
    rng = np.random.default_rng(SEED)

    # --- groupes (Grands Comptes) ---------------------------------------
    groupes = pd.DataFrame({
        "groupe_id": [f"G{i:03d}" for i in range(1, 16)],
        "nom_groupe": [f"{n} Group" for n in random.sample(NOMS, 15)],
        "segment": ["Grand Compte"] * 8 + ["ETI"] * 7,
        "responsable_gc": [random.choice(sum(COMMERCIAUX.values(), [])) for _ in range(15)],
    })

    # --- produits ---------------------------------------------------------
    rows = []
    pid = 1
    for cat, items in CATALOGUE.items():
        for item in items:
            for gamme, coef in [("Standard", 1.0), ("Premium", 1.6)]:
                base = {"Fontaines": 650, "Adoucisseurs": 1400, "Consommables": 45, "Services": 320}[cat]
                prix = round(base * coef * rng.uniform(0.7, 1.3), 2)
                marge = {"Fontaines": 0.38, "Adoucisseurs": 0.32, "Consommables": 0.55, "Services": 0.62}[cat]
                rows.append({
                    "produit_id": f"P{pid:03d}", "nom_produit": f"{item} {gamme}",
                    "categorie": cat, "gamme": gamme, "prix_unitaire": prix,
                    "cout_unitaire": round(prix * (1 - marge * rng.uniform(0.85, 1.15)), 2),
                })
                pid += 1
    produits = pd.DataFrame(rows)

    # --- clients ----------------------------------------------------------
    rows = []
    used = set()
    for cid in range(1, 421):
        region = random.choice(REGIONS)
        while True:
            nom = f"{random.choice(PREFIXES)} {random.choice(NOMS)}{random.choice(SUFFIXES)}"
            if nom not in used:
                used.add(nom)
                break
        rows.append({
            "client_id": f"C{cid:04d}", "raison_sociale": nom,
            "siret": luhn_complete("".join(random.choices("0123456789", k=13))),
            "ville": random.choice(VILLES[region]), "region": region,
            "groupe_id": random.choice(groupes.groupe_id) if random.random() < 0.35 else None,
            "commercial": random.choice(COMMERCIAUX[region]),
            "email": f"contact@{nom.split()[1].lower()}{cid}.fr",
            "date_creation": (date(2019, 1, 1) + timedelta(days=random.randint(0, 2000))).isoformat(),
        })
    clients = pd.DataFrame(rows)

    # --- ventes -----------------------------------------------------------
    start, end = date(2024, 1, 1), date(2026, 9, 30)
    days = (end - start).days
    n = 16000
    cli = clients.sample(n, replace=True, random_state=SEED, weights=rng.pareto(1.5, len(clients)) + 0.1)
    prd = produits.sample(n, replace=True, random_state=SEED + 1)
    dates = [start + timedelta(days=int(d)) for d in rng.integers(0, days + 1, n)]
    qte = rng.choice([1, 1, 1, 2, 2, 3, 5, 10], n)
    qte = np.where(prd.categorie.values == "Consommables", qte * 4, qte)
    remise = rng.choice([0, 0, 0, 0.05, 0.10, 0.15], n)
    # tendance : +6 %/an, saisonnalité été, Ouest plus dynamique en 2026
    trend = np.array([1 + 0.06 * ((d - start).days / 365) for d in dates])
    season = np.array([1.25 if d.month in (6, 7, 8) else 1.0 for d in dates])
    boost = np.where((cli.region.values == "Ouest") & (np.array([d.year for d in dates]) == 2026), 1.15, 1.0)
    prix = prd.prix_unitaire.values * trend * season * boost
    ca = np.round(qte * prix * (1 - remise), 2)
    cout = np.round(qte * prd.cout_unitaire.values * trend, 2)
    ventes = pd.DataFrame({
        "vente_id": [f"V{i:06d}" for i in range(1, n + 1)],
        "date_vente": [d.isoformat() for d in dates],
        "client_id": cli.client_id.values, "produit_id": prd.produit_id.values,
        "quantite": qte, "remise": remise, "ca": ca, "cout": cout,
    }).sort_values("date_vente").reset_index(drop=True)

    # --- objectifs (mensuels par région) ----------------------------------
    real = ventes.merge(clients[["client_id", "region"]], on="client_id")
    real["mois"] = real.date_vente.str[:7]
    obj = real.groupby(["mois", "region"], as_index=False).ca.sum()
    obj["objectif_ca"] = (obj.ca * rng.uniform(0.95, 1.10, len(obj))).round(-2)
    objectifs = obj[["mois", "region", "objectif_ca"]]

    inject_errors(clients, ventes, rng)
    return {"groupes": groupes, "produits": produits, "clients": clients,
            "ventes": ventes, "objectifs": objectifs}


def inject_errors(clients: pd.DataFrame, ventes: pd.DataFrame, rng) -> None:
    """Erreurs volontaires, typiques d'une base CRM réelle."""
    random.seed(SEED + 7)
    # 1) quasi-doublons : même client saisi deux fois avec une variante
    next_id = len(clients) + 1
    for idx in random.sample(range(len(clients)), 14):
        src = clients.loc[idx].copy()
        variants = [src.raison_sociale.upper(), src.raison_sociale.replace("É", "E"),
                    src.raison_sociale + " ", src.raison_sociale.replace(" SAS", "")]
        src["raison_sociale"] = random.choice(variants).strip() + random.choice(["", "."])
        src["client_id"] = f"C{next_id:04d}"
        next_id += 1
        clients.loc[len(clients)] = src
    # 2) SIRET invalides (faute de frappe sur un chiffre)
    for idx in random.sample(range(len(clients)), 18):
        s = list(clients.at[idx, "siret"])
        pos = random.randrange(14)
        s[pos] = str((int(s[pos]) + random.randint(1, 8)) % 10)
        clients.at[idx, "siret"] = "".join(s)
    # 3) champs vides
    for idx in random.sample(range(len(clients)), 22):
        clients.at[idx, "email"] = None
    for idx in random.sample(range(len(clients)), 9):
        clients.at[idx, "ville"] = None
    # 4) e-mails mal formés
    for idx in random.sample(range(len(clients)), 7):
        if clients.at[idx, "email"]:
            clients.at[idx, "email"] = clients.at[idx, "email"].replace("@", " at ")
    # 5) rattachement à un groupe inexistant
    for idx in random.sample(range(len(clients)), 8):
        clients.at[idx, "groupe_id"] = random.choice(["G099", "G100", "G016"])
    # 6) ventes orphelines (client inconnu) et quantités négatives
    for idx in random.sample(range(len(ventes)), 25):
        ventes.at[idx, "client_id"] = random.choice(["C9001", "C9002", "C9003"])
    for idx in random.sample(range(len(ventes)), 9):
        ventes.at[idx, "quantite"] = -abs(int(ventes.at[idx, "quantite"]))


def main() -> None:
    tables = build()
    if DB_PATH.exists():
        DB_PATH.unlink()
    with sqlite3.connect(DB_PATH) as con:
        for name, df in tables.items():
            df.to_sql(name, con, index=False)
        con.executescript("""
            CREATE INDEX idx_ventes_date ON ventes(date_vente);
            CREATE INDEX idx_ventes_client ON ventes(client_id);
            CREATE INDEX idx_ventes_produit ON ventes(produit_id);
        """)
    for name, df in tables.items():
        print(f"{name:<10} {len(df):>6} lignes")
    print(f"Base créée : {DB_PATH}")


if __name__ == "__main__":
    main()
