"""Configuration centralisée (lue depuis .env).

Sources de données : chaque fichier `config/*.yaml` qui contient un bloc `source:` est une source
sélectionnable dans l'application (base SQLite + dictionnaire). Ajouter une base = ajouter un YAML.
"""
from __future__ import annotations

import os
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

CONFIG_DIR = ROOT / "config"
EXPORT_DIR = ROOT / "exports"

# Source utilisée par défaut (nom du fichier YAML sans extension) : la base fictive.
SOURCE_DEFAUT = os.getenv("SOURCE_DEFAUT", "dictionnaire")
# Surcharges historiques : elles s'appliquent à la source par défaut uniquement.
_DB_PATH_ENV = os.getenv("DB_PATH")
_DICTIONNAIRE_PATH_ENV = os.getenv("DICTIONNAIRE_PATH")

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "mock").lower()   # claude | openai | groq | mock
LLM_MODEL = os.getenv("LLM_MODEL", "")                       # vide = modèle par défaut du fournisseur
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0"))
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "6"))     # nouvelles tentatives si quota dépassé (429)

MAX_LIGNES_RESULTAT = int(os.getenv("MAX_LIGNES_RESULTAT", "500"))
MAX_ESSAIS_SQL = int(os.getenv("MAX_ESSAIS_SQL", "3"))
SEUIL_SELECTION_TABLES = int(os.getenv("SEUIL_SELECTION_TABLES", "8"))
MAX_QUESTIONS_PAR_SESSION = int(os.getenv("MAX_QUESTIONS_PAR_SESSION", "30"))

# Source active. Une ContextVar (et non une simple variable globale) : sous Streamlit, chaque
# visiteur est servi dans son propre fil d'exécution, donc chacun garde sa propre source.
_source_active: ContextVar[str] = ContextVar("source_active", default="")


@lru_cache
def sources() -> dict[str, dict]:
    """{cle: bloc `source` du YAML}, triées par `ordre` puis par nom de fichier."""
    out = {}
    for f in sorted(CONFIG_DIR.glob("*.yaml")):
        with open(f, encoding="utf-8") as fh:
            src = (yaml.safe_load(fh) or {}).get("source")
        if isinstance(src, dict):
            out[f.stem] = {"nom": f.stem, **src}
    return dict(sorted(out.items(), key=lambda kv: (kv[1].get("ordre", 99), kv[0])))


def source_active() -> str:
    return _source_active.get() or SOURCE_DEFAUT


def activer_source(cle: str) -> None:
    if cle not in sources():
        raise ValueError(f"Source inconnue : {cle}. Choix : {', '.join(sources())}")
    _source_active.set(cle)


def info_source(cle: str | None = None) -> dict:
    return sources().get(cle or source_active(), {})


def dictionnaire_path(cle: str | None = None) -> Path:
    cle = cle or source_active()
    if cle == SOURCE_DEFAUT and _DICTIONNAIRE_PATH_ENV:
        return Path(_DICTIONNAIRE_PATH_ENV)
    return CONFIG_DIR / f"{cle}.yaml"


def db_path(cle: str | None = None) -> Path:
    cle = cle or source_active()
    if cle == SOURCE_DEFAUT and _DB_PATH_ENV:
        return Path(_DB_PATH_ENV)
    return ROOT / info_source(cle).get("base", "data/copilot.db")
