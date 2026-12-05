"""Banc de test : compare plusieurs LLM sur les mêmes 20 questions.

Usage :
  python -m benchmark.run_benchmark --providers groq claude openai
  python -m benchmark.run_benchmark --providers mock --limit 3

Mesures : taux de bonnes réponses (résultat identique à la requête de référence),
nombre d'essais SQL, temps moyen, tokens consommés.
"""
from __future__ import annotations

import argparse
import math
import time
from pathlib import Path

import pandas as pd
import yaml

from src import agent_kpi, db
from src.llm import get_llm

HERE = Path(__file__).resolve().parent


def nombres(df: pd.DataFrame) -> list[float]:
    vals = []
    for c in df.columns:
        if pd.api.types.is_numeric_dtype(df[c]):
            vals += [float(v) for v in df[c].dropna()]
    return sorted(vals)


def proches(a: float, b: float, tol: float = 0.005) -> bool:
    if a == b:
        return True
    # tolérance : 0,5 % relatif, ou écart d'arrondi (ex. taux en % vs ratio)
    return math.isclose(a, b, rel_tol=tol, abs_tol=0.011) or math.isclose(a, b * 100, rel_tol=tol) \
        or math.isclose(a * 100, b, rel_tol=tol)


def meme_resultat(ref: pd.DataFrame, res: pd.DataFrame) -> bool:
    """Toutes les valeurs numériques de la référence se retrouvent dans le résultat de l'agent."""
    if res.empty or len(res) != len(ref):
        return False
    attendues = nombres(ref)
    obtenues = nombres(res)
    restantes = list(obtenues)
    for v in attendues:
        trouve = next((i for i, o in enumerate(restantes) if proches(o, v)), None)
        if trouve is None:
            return False
        restantes.pop(trouve)
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", nargs="+", default=["mock"])
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    questions = yaml.safe_load(open(HERE / "questions.yaml", encoding="utf-8"))[: args.limit]
    lignes = []
    for prov in args.providers:
        llm = get_llm(prov)
        for q in questions:
            ref = db.run_select(q["sql"], 10000)
            t0 = time.perf_counter()
            try:
                r = agent_kpi.demander(q["question"], llm)
                ok, err = (meme_resultat(ref, r.resultat), r.erreur)
            except Exception as e:  # erreur d'API, quota...
                r, ok, err = None, False, str(e)
            lignes.append({
                "fournisseur": prov, "modele": llm.model, "id": q["id"], "question": q["question"],
                "correct": ok, "essais_sql": r.essais if r else 0, "secondes": round(time.perf_counter() - t0, 2),
                "erreur": err, "sql_agent": r.sql if r else "",
            })
            print(f"[{prov}] {q['id']} {'✔' if ok else '✘'} {q['question']}")
        lignes[-1]["tokens_entree_total"] = llm.stats.tokens_entree
        lignes[-1]["tokens_sortie_total"] = llm.stats.tokens_sortie

    df = pd.DataFrame(lignes)
    out = HERE / f"resultats_{time.strftime('%Y%m%d_%H%M')}.csv"
    df.to_csv(out, index=False, sep=";", encoding="utf-8-sig")
    synthese = df.groupby(["fournisseur", "modele"]).agg(
        taux_correct=("correct", "mean"), essais_sql_moyens=("essais_sql", "mean"),
        secondes_moyennes=("secondes", "mean"),
        tokens_entree=("tokens_entree_total", "sum"), tokens_sortie=("tokens_sortie_total", "sum"),
    ).round(2)
    print("\n", synthese.to_string())
    print(f"\nDétail : {out}")


if __name__ == "__main__":
    main()
