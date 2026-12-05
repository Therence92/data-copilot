"""Accès base en LECTURE SEULE avec garde-fous sur le SQL généré par le LLM."""
from __future__ import annotations

import re
import sqlite3

import pandas as pd

from . import config

INTERDITS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|reindex|truncate)\b",
    re.I,
)


class SQLRefuse(ValueError):
    """Requête refusée par les garde-fous."""


def connect() -> sqlite3.Connection:
    # mode=ro : même si une requête dangereuse passait le filtre, SQLite la refuserait.
    return sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True)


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
