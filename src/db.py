"""Accès base en LECTURE SEULE avec garde-fous sur le SQL généré par le LLM."""
from __future__ import annotations

import importlib
import lzma
import os
import re
import shutil
import sqlite3
from pathlib import Path

import pandas as pd

from . import config

INTERDITS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|reindex|truncate)\b",
    re.I,
)


class SQLRefuse(ValueError):
    """Requête refusée par les garde-fous."""


def preparer_base(cle: str | None = None) -> Path:
    """Rend la base de la source disponible au premier lancement (ex. sur Streamlit Cloud).

    Selon le bloc `source:` du dictionnaire : décompresse l'`archive` (.xz) versionnée dans Git,
    ou lance le `generateur` (module Python qui crée la base fictive).
    """
    chemin = config.db_path(cle)
    if chemin.exists():
        return chemin
    info = config.info_source(cle)
    if info.get("archive"):
        archive = config.ROOT / info["archive"]
        tmp = chemin.with_name(f"{chemin.name}.{os.getpid()}.tmp")
        with lzma.open(archive, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst)
        os.replace(tmp, chemin)      # atomique : deux visiteurs simultanés ne voient jamais une base à moitié écrite
    elif info.get("generateur"):
        importlib.import_module(info["generateur"]).main()
    return chemin


def connect() -> sqlite3.Connection:
    # mode=ro : même si une requête dangereuse passait le filtre, SQLite la refuserait.
    return sqlite3.connect(f"file:{config.db_path()}?mode=ro", uri=True)


def verifier_sql(sql: str) -> str:
    sql = sql.strip().rstrip(";").strip()
    sans_chaines = re.sub(r"'[^']*'", "''", sql)
    if ";" in sans_chaines:
        raise SQLRefuse("Une seule requête à la fois.")
    if not re.match(r"^(select|with)\b", sans_chaines, re.I):
        raise SQLRefuse("Seules les requêtes SELECT (ou WITH ... SELECT) sont autorisées.")
    if INTERDITS.search(sans_chaines):
        raise SQLRefuse("Mot-clé interdit détecté (écriture ou administration).")
    return sql


def run_select(sql: str, max_lignes: int | None = None) -> pd.DataFrame:
    sql = verifier_sql(sql)
    max_lignes = max_lignes or config.MAX_LIGNES_RESULTAT
    with connect() as con:
        df = pd.read_sql_query(f"SELECT * FROM ({sql}) LIMIT {max_lignes + 1}", con)
    df.attrs["tronque"] = len(df) > max_lignes
    return df.head(max_lignes)


def read_table(table: str) -> pd.DataFrame:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        raise SQLRefuse("Nom de table invalide")
    with connect() as con:
        return pd.read_sql_query(f"SELECT * FROM {table}", con)


def list_tables() -> list[str]:
    with connect() as con:
        rows = con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    return [r[0] for r in rows]
