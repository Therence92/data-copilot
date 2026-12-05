"""Module 2 – Qualité des données.

Les contrôles sont DÉTERMINISTES (Python) et pilotés par le dictionnaire :
ajoutez `obligatoire`, `format`, `min`, `cles_etrangeres`... et le contrôle existe.
Des contrôles métier plus fins peuvent s'écrire en SQL dans le dictionnaire (`controles_sql:`).
Le LLM n'intervient qu'à la fin, pour expliquer et prioriser.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

import pandas as pd
from rapidfuzz import fuzz, process

from . import catalog, db
from .llm import BaseLLM

POIDS = {"critique": 3, "majeur": 2, "mineur": 1}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)


@dataclass
class Controle:
    table: str
    controle: str
    gravite: str            # critique | majeur | mineur
    lignes_testees: int
    anomalies: int
    exemples: pd.DataFrame = field(default_factory=pd.DataFrame)
    correction: str = ""

    @property
    def taux(self) -> float:
        return self.anomalies / self.lignes_testees if self.lignes_testees else 0.0


@dataclass
class RapportQualite:
    controles: list[Controle]
    score: float
    score_par_table: dict[str, float]
    synthese_llm: str = ""

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame([{
            "Table": c.table, "Contrôle": c.controle, "Gravité": c.gravite,
            "Lignes testées": c.lignes_testees, "Anomalies": c.anomalies,
            "Taux": round(c.taux, 4), "Correction proposée": c.correction,
        } for c in self.controles]).sort_values(["Anomalies"], ascending=False)

    def anomalies_detaillees(self) -> pd.DataFrame:
        parts = []
        for c in self.controles:
            if c.anomalies and not c.exemples.empty:
                ex = c.exemples.copy().astype(str)
                ex.insert(0, "contrôle", c.controle)
                ex.insert(0, "table", c.table)
                parts.append(ex)
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


# ---------------------------------------------------------------- utilitaires
def luhn_ok(s: str) -> bool:
    if not isinstance(s, str) or not s.isdigit() or len(s) != 14:
        return False
    total = 0
    for i, ch in enumerate(reversed(s)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def normaliser(txt) -> str:
    if not isinstance(txt, str):
        return ""
    txt = unicodedata.normalize("NFKD", txt).encode("ascii", "ignore").decode().lower()
    txt = re.sub(r"\b(sas|sarl|sa|eurl)\b", " ", txt)
    return re.sub(r"[^a-z0-9]+", " ", txt).strip()


def _cle_primaire(spec) -> list[str]:
    pk = spec.get("cle_primaire")
    return pk if isinstance(pk, list) else [pk] if pk else []


# ------------------------------------------------------------------ contrôles
def controles_table(table: str, spec: dict, df: pd.DataFrame) -> list[Controle]:
    out: list[Controle] = []
    n = len(df)
    pk = _cle_primaire(spec)

    if pk:
        dup = df[df.duplicated(pk, keep=False)]
        out.append(Controle(table, f"Clé primaire unique ({', '.join(pk)})", "critique", n,
                            dup[pk].drop_duplicates().shape[0], dup.head(20),
                            "Dédoublonner ou régénérer les identifiants."))

    for col, c in spec["colonnes"].items():
        if col not in df.columns:
            out.append(Controle(table, f"Colonne {col} présente", "critique", 1, 1,
                                correction="Mettre à jour le dictionnaire ou la table."))
            continue
        s = df[col]
        if c.get("obligatoire"):
            vide = s.isna() | (s.astype(str).str.strip() == "")
            out.append(Controle(table, f"{col} renseigné", "majeur", n, int(vide.sum()),
                                df[vide].head(20), f"Compléter {col} depuis la source (CRM/ERP)."))
        if c.get("format") == "siret":
            ko = s.notna() & ~s.astype(str).map(luhn_ok)
            out.append(Controle(table, f"{col} valide (14 chiffres + clé de Luhn)", "majeur", int(s.notna().sum()),
                                int(ko.sum()), df[ko].head(20), "Vérifier le SIRET sur l'annuaire des entreprises (INSEE)."))
        if c.get("format") == "email":
            ko = s.notna() & ~s.astype(str).str.match(EMAIL_RE)
            out.append(Controle(table, f"{col} au bon format", "mineur", int(s.notna().sum()),
                                int(ko.sum()), df[ko].head(20), "Corriger la saisie de l'adresse."))
        if "valeurs" in c:
            ko = s.notna() & ~s.isin(c["valeurs"])
            out.append(Controle(table, f"{col} dans la liste autorisée", "majeur", n, int(ko.sum()),
                                df[ko].head(20), "Harmoniser avec le référentiel."))
        if "min" in c or "max" in c:
            num = pd.to_numeric(s, errors="coerce")
            ko = pd.Series(False, index=df.index)
            if "min" in c:
                ko |= num < c["min"]
            if "max" in c:
                ko |= num > c["max"]
            bornes = f"[{c.get('min', '-∞')} ; {c.get('max', '+∞')}]"
            out.append(Controle(table, f"{col} dans {bornes}", "critique", n, int(ko.sum()),
                                df[ko].head(20), "Valeur aberrante : vérifier la saisie ou exclure des KPI."))
        if c.get("pas_dans_le_futur"):
            d = pd.to_datetime(s, errors="coerce")
            ko = d > pd.Timestamp(date.today())
            out.append(Controle(table, f"{col} pas dans le futur", "majeur", n, int(ko.sum()),
                                df[ko].head(20), "Corriger la date."))

    cols = spec.get("doublons_flous")
    if cols:
        out.append(doublons_flous(table, df, cols, pk))
    return out


def doublons_flous(table: str, df: pd.DataFrame, cols: list[str], pk: list[str], seuil: int = 92) -> Controle:
    """Quasi-doublons : même ville + nom très proche (après normalisation)."""
    nom_col, groupe_col = cols[0], cols[1] if len(cols) > 1 else None
    paires = []
    blocs = df.groupby(df[groupe_col].fillna("?")) if groupe_col else [("*", df)]
    for _, bloc in blocs:
        noms = bloc[nom_col].map(normaliser).tolist()
        if len(noms) < 2:
            continue
        sim = process.cdist(noms, noms, scorer=fuzz.token_sort_ratio, workers=1)
        idx = bloc.index.tolist()
        for i in range(len(noms)):
            for j in range(i + 1, len(noms)):
                if sim[i][j] >= seuil:
                    a, b = df.loc[idx[i]], df.loc[idx[j]]
                    paires.append({
                        "id_1": a[pk[0]] if pk else idx[i], "nom_1": a[nom_col],
                        "id_2": b[pk[0]] if pk else idx[j], "nom_2": b[nom_col],
                        "similarite": round(float(sim[i][j]), 1),
                    })
    return Controle(table, f"Quasi-doublons ({' + '.join(cols)})", "majeur", len(df), len(paires),
                    pd.DataFrame(paires).head(50), "Fusionner les fiches et rediriger les ventes vers la fiche conservée.")


def controles_croises(data: dict[str, pd.DataFrame]) -> list[Controle]:
    out = []
    for t, col, tt, tc in catalog.foreign_keys():
        if t not in data or tt not in data:
            continue
        s = data[t][col]
        renseigne = s.notna()
        orphelin = renseigne & ~s.isin(data[tt][tc])
        out.append(Controle(t, f"{t}.{col} existe dans {tt}", "critique", int(renseigne.sum()), int(orphelin.sum()),
                            data[t][orphelin].head(20),
                            f"Rattacher à un(e) {tt} existant(e) ou créer la fiche manquante."))
        # référentiel jamais utilisé (ex : produits jamais vendus, clients sans vente)
        inutilise = ~data[tt][tc].isin(s)
        if t == catalog.table_faits():
            out.append(Controle(tt, f"{tt} sans aucune vente", "mineur", len(data[tt]), int(inutilise.sum()),
                                data[tt][inutilise].head(20), "Vérifier si la fiche est active ou à archiver."))
    return out


def controles_sql(data: dict[str, pd.DataFrame]) -> list[Controle]:
    """Contrôles métier écrits en SQL dans le dictionnaire (`controles_sql:`) : la requête renvoie les anomalies."""
    out = []
    for c in catalog.load().get("controles_sql") or []:
        t = c["table"]
        try:
            ko = db.run_select(c["sql"], 1_000_000)
        except Exception as e:  # requête mal écrite dans le YAML : on le signale sans bloquer le rapport
            out.append(Controle(t, c["controle"], "mineur", 1, 1, correction=f"Requête du contrôle en erreur : {e}"))
            continue
        out.append(Controle(t, c["controle"], c.get("gravite", "majeur"), len(data.get(t, ko)), len(ko),
                            ko.head(20), c.get("correction", "")))
    return out


def analyser(llm: BaseLLM | None = None) -> RapportQualite:
    data = {t: db.read_table(t) for t in catalog.tables() if t in db.list_tables()}
    controles = []
    for t, spec in catalog.tables().items():
        if t in data:
            controles += controles_table(t, spec, data[t])
    controles += controles_croises(data)
    controles += controles_sql(data)

    def score(cs):
        poids = sum(POIDS[c.gravite] for c in cs)
        if not poids:
            return 100.0
        # chaque contrôle pèse selon sa gravité ; un taux d'anomalie de 10 % ou plus = 0 point
        return round(100 * sum(POIDS[c.gravite] * (1 - min(1.0, c.taux * 10)) for c in cs) / poids, 1)

    par_table = {t: score([c for c in controles if c.table == t]) for t in data}
    rapport = RapportQualite(controles, score(controles), par_table)
    if llm:
        rapport.synthese_llm = synthese(rapport, llm)
    return rapport


def synthese(rapport: RapportQualite, llm: BaseLLM) -> str:
    problemes = rapport.to_frame().query("Anomalies > 0").head(15)
    system = (
        "TACHE: QUALITE\nTu es un data analyst expert en qualité de données CRM/ERP. "
        "À partir du tableau d'anomalies fourni, propose un plan d'action priorisé (5 points maximum), "
        "en français, concret, en expliquant l'impact métier de chaque anomalie sur les KPI commerciaux. "
        "N'invente AUCUN chiffre : cite uniquement ceux du tableau."
    )
    user = f"Score global : {rapport.score}/100\n\n{problemes.to_string(index=False)}"
    return llm.complete(system, [{"role": "user", "content": user}])
