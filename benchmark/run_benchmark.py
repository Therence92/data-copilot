"""Banc de test : compare plusieurs LLM sur les mêmes 20 questions.

Usage :
  python -m benchmark.run_benchmark --providers groq
  python -m benchmark.run_benchmark --providers groq --modeles openai/gpt-oss-120b openai/gpt-oss-20b llama-3.3-70b-versatile
  python -m benchmark.run_benchmark --providers groq claude openai
  python -m benchmark.run_benchmark --providers mock --limit 3

Mesures : taux de bonnes réponses (résultat identique à la requête de référence),
nombre d'essais SQL, temps moyen, tokens consommés. Les erreurs d'API (quota, clé...)
sont comptées à part : elles ne disent rien de la qualité du modèle.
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


def est_erreur_api(e: Exception) -> bool:
    """Quota, clé invalide, réseau : un problème d'accès à l'API, pas une mauvaise réponse du modèle."""
    texte = f"{type(e).__name__} {e}".lower()
    return any(m in texte for m in ("rate limit", "429", "401", "404", "does not exist", "api key",
                                     "connection", "timeout", "quota"))


def tableau_markdown(synthese: pd.DataFrame) -> str:
    """Tableau prêt à coller dans le README."""
    lignes = ["| Fournisseur | Modèle | Bonnes réponses | Essais SQL moyens | Secondes / question | Erreurs d'API |",
              "|---|---|---|---|---|---|"]
    for (prov, modele), r in synthese.iterrows():
        lignes.append(f"| {prov} | `{modele}` | {int(r.nb_correct)}/{int(r.nb_questions)} "
                      f"({r.taux_correct:.0%}) | {r.essais_sql_moyens:.2f} | {r.secondes_moyennes:.1f} "
                      f"| {int(r.erreurs_api)} |")
    return "\n".join(lignes)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", nargs="+", default=["mock"])
    ap.add_argument("--modeles", nargs="+", default=[None],
                    help="un ou plusieurs modèles à tester pour chaque fournisseur (défaut : celui du .env)")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--pause", type=float, default=0.0,
                    help="secondes d'attente entre deux questions (utile avec les quotas gratuits)")
    args = ap.parse_args()

    questions = yaml.safe_load(open(HERE / "questions.yaml", encoding="utf-8"))[: args.limit]
    lignes = []
    for prov in args.providers:
        for modele in args.modeles:
            llm = get_llm(prov, modele)
            for q in questions:
                ref = db.run_select(q["sql"], 10000)
                t0 = time.perf_counter()
                erreur_api = False
                try:
                    r = agent_kpi.demander(q["question"], llm)
                    ok, err = (meme_resultat(ref, r.resultat), r.erreur)
                except Exception as e:  # erreur d'API, quota...
                    r, ok, err, erreur_api = None, False, str(e), est_erreur_api(e)
                lignes.append({
                    "fournisseur": prov, "modele": llm.model, "id": q["id"], "question": q["question"],
                    "correct": ok, "erreur_api": erreur_api, "essais_sql": r.essais if r else 0,
                    "secondes": round(time.perf_counter() - t0, 2),
                    "erreur": err, "sql_agent": r.sql if r else "", "reponse": r.reponse if r else "",
                })
                signe = "✔" if ok else ("⚠ API" if erreur_api else "✘")
                print(f"[{prov} {llm.model}] {q['id']} {signe} {q['question']}")
                if args.pause:
                    time.sleep(args.pause)
            lignes[-1]["tokens_entree_total"] = llm.stats.tokens_entree
            lignes[-1]["tokens_sortie_total"] = llm.stats.tokens_sortie

    df = pd.DataFrame(lignes)
    out = HERE / f"resultats_{time.strftime('%Y%m%d_%H%M')}.csv"
    df.to_csv(out, index=False, sep=";", encoding="utf-8-sig")
    synthese = df.groupby(["fournisseur", "modele"], sort=False).agg(
        nb_questions=("correct", "size"), nb_correct=("correct", "sum"),
        taux_correct=("correct", "mean"), erreurs_api=("erreur_api", "sum"),
        essais_sql_moyens=("essais_sql", "mean"), secondes_moyennes=("secondes", "mean"),
        tokens_entree=("tokens_entree_total", "sum"), tokens_sortie=("tokens_sortie_total", "sum"),
    ).round(2)
    print("\n", synthese.to_string())
    if synthese.erreurs_api.sum():
        print("\n⚠ Des questions ont échoué à cause de l'API (quota, clé...) : relancez avec --pause 20.")
    print("\nTableau pour le README :\n")
    print(tableau_markdown(synthese))
    print(f"\nDétail : {out}")


if __name__ == "__main__":
    main()
