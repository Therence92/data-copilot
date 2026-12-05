"""Configuration centralisée (lue depuis .env)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DB_PATH = Path(os.getenv("DB_PATH", ROOT / "data" / "copilot.db"))
DICTIONNAIRE_PATH = Path(os.getenv("DICTIONNAIRE_PATH", ROOT / "config" / "dictionnaire.yaml"))
EXPORT_DIR = ROOT / "exports"

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "mock").lower()   # claude | openai | groq | mock
LLM_MODEL = os.getenv("LLM_MODEL", "")                       # vide = modèle par défaut du fournisseur
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0"))

MAX_LIGNES_RESULTAT = int(os.getenv("MAX_LIGNES_RESULTAT", "500"))
MAX_ESSAIS_SQL = int(os.getenv("MAX_ESSAIS_SQL", "3"))
SEUIL_SELECTION_TABLES = int(os.getenv("SEUIL_SELECTION_TABLES", "8"))
MAX_QUESTIONS_PAR_SESSION = int(os.getenv("MAX_QUESTIONS_PAR_SESSION", "30"))
