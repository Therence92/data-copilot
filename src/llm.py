"""Couche LLM multi-fournisseurs.

Toute l'application ne dépend que de `get_llm().complete(system, messages)`,
qui renvoie du texte. Changer de fournisseur = changer LLM_PROVIDER dans .env.

- claude : SDK Anthropic
- openai : SDK OpenAI
- groq   : API compatible OpenAI (gratuite avec quotas)
- mock   : réponses scriptées, pour tester sans clé ni coût
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

from . import config

# Modèles par défaut : à adapter, les catalogues évoluent souvent.
# Vérifiez les noms à jour sur la documentation de chaque fournisseur.
DEFAULT_MODELS = {
    "claude": "claude-sonnet-4-5",
    "openai": "gpt-4o",
    "groq": "openai/gpt-oss-120b",   # 20/20 au banc de test (décembre 2026)
    "mock": "mock",
}


@dataclass
class LLMStats:
    appels: int = 0
    secondes: float = 0.0
    tokens_entree: int = 0
    tokens_sortie: int = 0


@dataclass
class BaseLLM:
    model: str
    temperature: float = 0.0
    stats: LLMStats = field(default_factory=LLMStats)

    name = "base"

    def __post_init__(self):  # redéfini par les fournisseurs qui créent un client API
        pass

    def complete(self, system: str, messages: list[dict]) -> str:
        t0 = time.perf_counter()
        text = self._complete(system, messages)
        self.stats.appels += 1
        self.stats.secondes += time.perf_counter() - t0
        return text

    def _complete(self, system: str, messages: list[dict]) -> str:  # pragma: no cover
        raise NotImplementedError


class ClaudeLLM(BaseLLM):
    name = "claude"

    def __post_init__(self):
        import anthropic
        self.client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"],
                                          max_retries=config.LLM_MAX_RETRIES)

    def _complete(self, system, messages):
        resp = self.client.messages.create(
            model=self.model, system=system, messages=messages,
            max_tokens=2000,  # les versions récentes du SDK n'acceptent plus "temperature"
        )
        self.stats.tokens_entree += resp.usage.input_tokens
        self.stats.tokens_sortie += resp.usage.output_tokens
        return "".join(b.text for b in resp.content if b.type == "text")


class OpenAICompatibleLLM(BaseLLM):
    name = "openai"
    base_url: str | None = None
    key_env = "OPENAI_API_KEY"

    def __post_init__(self):
        from openai import OpenAI
        # max_retries : en cas de quota dépassé (erreur 429), le SDK attend le délai indiqué
        # par l'API puis réessaie, au lieu d'échouer (cas fréquent avec l'offre gratuite de Groq).
        self.client = OpenAI(api_key=os.environ[self.key_env], base_url=self.base_url,
                             max_retries=config.LLM_MAX_RETRIES)

    def _complete(self, system, messages):
        from openai import BadRequestError
        for essai in range(3):
            try:
                resp = self.client.chat.completions.create(
                    model=self.model, temperature=self.temperature, max_tokens=2000,
                    messages=[{"role": "system", "content": system}, *messages],
                )
                break
            except BadRequestError as e:
                # Les modèles gpt-oss appellent parfois un « outil » qui n'existe pas : l'API refuse
                # la réponse (erreur 400). Un nouvel essai suffit en général.
                if "called a tool" not in str(e) or essai == 2:
                    raise
        if resp.usage:
            self.stats.tokens_entree += resp.usage.prompt_tokens
            self.stats.tokens_sortie += resp.usage.completion_tokens
        return resp.choices[0].message.content or ""


class GroqLLM(OpenAICompatibleLLM):
    name = "groq"
    base_url = "https://api.groq.com/openai/v1"
    key_env = "GROQ_API_KEY"


class MockLLM(BaseLLM):
    """Réponses déterministes : permet de faire tourner l'appli et les tests sans clé."""
    name = "mock"

    def _complete(self, system, messages):
        from . import catalog  # import local : catalog dépend de la source active
        demo = catalog.load().get("demo_mock") or {}
        last = messages[-1]["content"]
        if "TACHE: SELECTION_TABLES" in system:
            return json.dumps({"tables": demo.get("tables", ["ventes", "clients", "produits"])})
        if "TACHE: COPILOTE_KPI" in system:
            if "RESULTAT_SQL" in last or "ERREUR_SQL" in last:
                return json.dumps({
                    "action": "final",
                    "reponse": demo.get("reponse", "Réponse de démonstration (mode mock) : voici le CA par région, "
                                                   "hors ventes en anomalie."),
                    "graphique": demo.get("graphique", {"type": "barres", "x": "region", "y": "ca"}),
                })
            return json.dumps({
                "action": "sql",
                "requete": demo.get("requete", "SELECT c.region, ROUND(SUM(v.ca), 2) AS ca FROM ventes v "
                                               "JOIN clients c ON c.client_id = v.client_id WHERE v.quantite > 0 "
                                               "GROUP BY c.region ORDER BY ca DESC"),
            })
        if "TACHE: COMMENTAIRE" in system:
            faits = json.loads(re.search(r"FAITS:\s*(\{.*\})", last, re.S).group(1))
            p = faits["periode"]
            return (f"- {p['libelle']} : CA de {faits['global']['ca_fmt']}, "
                    f"{faits['global']['var_m1_fmt']} sur un mois.\n"
                    "- Commentaire de démonstration (mode mock) : branchez un vrai LLM pour l'analyse.")
        if "TACHE: QUALITE" in system:
            return demo.get("plan_qualite", "1. Corriger d'abord les ventes rattachées à des clients inconnus : "
                                            "elles faussent le CA par région.\n"
                                            "2. Fusionner les quasi-doublons clients.\n"
                                            "(Texte de démonstration, mode mock.)")
        return "OK"


def get_llm(provider: str | None = None, model: str | None = None) -> BaseLLM:
    provider = (provider or config.LLM_PROVIDER).lower()
    classes = {"claude": ClaudeLLM, "openai": OpenAICompatibleLLM, "groq": GroqLLM, "mock": MockLLM}
    if provider not in classes:
        raise ValueError(f"Fournisseur inconnu : {provider}. Choix : {', '.join(classes)}")
    model = model or config.LLM_MODEL or DEFAULT_MODELS[provider]
    return classes[provider](model=model, temperature=config.LLM_TEMPERATURE)


def extract_json(text: str) -> dict:
    """Extrait le premier objet JSON d'une réponse (tolère ```json ... ``` et du texte autour)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)  # raisonnement visible (Qwen...)
    text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    if start < 0:
        raise ValueError("Aucun JSON dans la réponse du modèle")
    depth, in_str, esc = 0, False, False
    for i, ch in enumerate(text[start:], start):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("JSON incomplet dans la réponse du modèle")
