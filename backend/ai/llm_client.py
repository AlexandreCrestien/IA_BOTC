import asyncio
import logging
import os
import random
import time
from types import SimpleNamespace

import litellm
from dotenv import load_dotenv
from litellm import Router
from pydantic import BaseModel, ValidationError

load_dotenv()

logger = logging.getLogger(__name__)

# Ignore les paramètres qu'un fournisseur ne supporte pas (ex. response_format) au lieu de lever une erreur
litellm.drop_params = True

JSON_ATTEMPTS = 2

# Limite de débit, pour toute l'application : un appel à la fois, avec une pause adaptative après chacun.
# La pause = max(0.1, intervalle_min_provider - durée_réseau) pour respecter les RPM gratuits sans
# sur-attendre quand l'appel est déjà lent.
LLM_CONCURRENCY = 1
CALL_PAUSE_SECONDS = 2.0  # fallback fixe (simulation ou provider inconnu)
_llm_slot = asyncio.Semaphore(LLM_CONCURRENCY)

# Intervalle minimum entre appels par fournisseur = 60 s / RPM_max gratuit.
# Gemini Flash : 15 RPM → 4 s. Groq : 30 RPM mais limite stricte en pratique → 2 s.
_PROVIDER_MIN_INTERVAL: dict[str, float] = {
    "gemini":      4.0,   # 15 RPM free tier
    "groq":        2.0,   # 30 RPM free tier (limite plus stricte en pratique)
    "openrouter":  3.0,   # variable selon le modèle
    "mistral":     3.0,   # ~20 RPM sur l'offre gratuite
}
_DEFAULT_MIN_INTERVAL = 4.0


def _min_interval_for(model: str) -> float:
    for provider, interval in _PROVIDER_MIN_INTERVAL.items():
        if provider in model:
            return interval
    return _DEFAULT_MIN_INTERVAL

# Ordre de priorité : voir docs/ai.md (Choix des modèles)
# Mistral en direct (clé MISTRAL_API_KEY) : essai d'un collègue, désactivé. Décommenter les deux lignes
# « mistral/mistral-small-latest » ci-dessous pour le remettre en tête (et ajouter la clé au .env).
FAST_MODELS = [
    # "mistral/mistral-small-latest",
    "gemini/gemini-3.1-flash-lite",
    "groq/openai/gpt-oss-20b",
    "openrouter/mistralai/mistral-small-24b-instruct-2501",
    "groq/openai/gpt-oss-120b",
    "openrouter/meta-llama/llama-3.1-8b-instruct",
    "openrouter/mistralai/mistral-nemo",
]

CAPABLE_MODELS = [
    # "mistral/mistral-small-latest",
    "groq/openai/gpt-oss-120b",
    "gemini/gemini-3.1-flash-lite",
    "openrouter/deepseek/deepseek-v4.1-flash-1017",
    "groq/openai/gpt-oss-20b",
    "openrouter/z-ai/glm-5.3-flash",
    "gemini/gemini-3.5-flash-lite",
    "openrouter/xiaomi/mimo-v2.6-flash",
]

PROFILES = {
    "fast": {"models": FAST_MODELS, "timeout": 10, "max_tokens": 1000},
    "capable": {"models": CAPABLE_MODELS, "timeout": 25, "max_tokens": 2000},
}


def build_model_list_and_fallbacks():
    model_list = []
    fallbacks = []
    for profile_name, config in PROFILES.items():
        nicknames = []
        for position, model in enumerate(config["models"], start=1):
            nickname = f"{profile_name}-{position}"
            nicknames.append(nickname)
            model_list.append({
                "model_name": nickname,
                "litellm_params": {
                    "model": model,
                    "timeout": config["timeout"],
                    "max_tokens": config["max_tokens"],
                },
            })
        fallbacks.append({nicknames[0]: nicknames[1:]})
    return model_list, fallbacks


_model_list, _fallbacks = build_model_list_and_fallbacks()

router = Router(
    model_list=_model_list,
    fallbacks=_fallbacks,
    num_retries=0,  # pas de nouvel essai sur un modèle en échec : on passe directement au suivant
    allowed_fails=2,
    cooldown_time=60,
)

# Mode simulation : aucun appel réel, aucun token consommé. Activé avec SIMULATE_LLM=1.
SIMULATE_LLM = os.getenv("SIMULATE_LLM") == "1"


async def _simulated_acompletion(model, messages, **kwargs):
    """Même forme de réponse que LiteLLM, sans réseau. Les réponses JSON sont vides."""
    wants_json = kwargs.get("response_format") is not None
    content = "{}" if wants_json else "Message simulé."
    return SimpleNamespace(
        model=f"simulated/{model}",
        usage=SimpleNamespace(total_tokens=0),
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
    )


if SIMULATE_LLM:
    router.acompletion = _simulated_acompletion
    CALL_PAUSE_SECONDS = 0.5  # assez court pour aller vite, assez long pour voir le front se mettre à jour
    logger.warning("SIMULATE_LLM=1 : aucun appel réel aux modèles, aucun token consommé.")


class LLMText(str):
    """Texte d'une réponse, qui garde le modèle qui l'a écrite (après une éventuelle bascule) :
    les messages des agents signalés par les joueurs indiquent ainsi leur modèle (panel admin)."""
    model: str

    def __new__(cls, text: str, model: str):
        instance = super().__new__(cls, text)
        instance.model = model
        return instance


def _model_used(response) -> str:
    """Modèle qui a vraiment répondu, tel qu'écrit dans PROFILES (ex. "groq/openai/gpt-oss-20b")."""
    hidden = getattr(response, "_hidden_params", None) or {}
    return hidden.get("litellm_model_name") or response.model


async def ask_llm(profile: str, messages: list[dict], **kwargs) -> LLMText:
    """Envoie les messages au premier modèle du profil ("fast" ou "capable") et renvoie le texte,
    avec le modèle qui a répondu (LLMText.model).

    Un seul appel à la fois (voir LLM_CONCURRENCY). La pause après chaque appel est adaptative :
    max(0.1, intervalle_min_provider - durée_réseau), ce qui respecte les RPM gratuits sans
    sur-attendre quand l'appel était déjà lent. En cas d'échec : pause fixe CALL_PAUSE_SECONDS.
    Si tous les modèles du profil échouent, l'exception remonte.
    """
    async with _llm_slot:
        t0 = time.perf_counter()
        try:
            response = await router.acompletion(model=f"{profile}-1", messages=messages, **kwargs)
        except Exception:
            await asyncio.sleep(CALL_PAUSE_SECONDS)
            raise
        network_s = time.perf_counter() - t0
        pause_s = CALL_PAUSE_SECONDS if SIMULATE_LLM else max(0.1, _min_interval_for(_model_used(response)) - network_s)
        await asyncio.sleep(pause_s)
    model = _model_used(response)
    logger.info("profil=%s modèle=%s réseau=%.2fs pause=%.2fs tokens=%s",
                profile, model, network_s, pause_s, response.usage.total_tokens)
    content = response.choices[0].message.content
    if not content:
        # Arrive avec les modèles de raisonnement quand max_tokens est épuisé avant la réponse
        raise ValueError(f"Réponse vide du modèle {model}")
    return LLMText(content, model)


def _strip_code_fences(text: str) -> str:
    """Retire les balises ```json ... ``` que certains modèles ajoutent autour du JSON."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


def _simulated_answer[T: BaseModel](schema: type[T], context: dict) -> T:
    """Simulation : réponse fictive mais valide, tirée au sort parmi les options légales."""
    options = context["options"]
    if "number_of_targets" in context:
        data = {"cibles": random.sample(options, context["number_of_targets"]), "raison": "simulé"}
    else:
        data = {"cible": random.choice(options), "raison": "simulé"}
    return schema.model_validate(data, context=context)


async def ask_llm_json[T: BaseModel](profile: str, messages: list[dict], schema: type[T],
                                      context: dict | None = None, **kwargs) -> T:
    """Comme ask_llm, mais renvoie un objet Pydantic validé.

    context est transmis aux validateurs du schéma (ex. les options légales).
    Si la réponse n'est pas un JSON valide pour le schéma (ou si le modèle refuse),
    on redemande en expliquant l'erreur. Après JSON_ATTEMPTS échecs, ValueError remonte.
    En simulation (SIMULATE_LLM=1), la réponse est tirée au sort parmi les options légales.
    kwargs (ex. max_tokens) sont transmis à ask_llm et surchargent les valeurs du profil.
    """
    if SIMULATE_LLM and context and "options" in context:
        await asyncio.sleep(CALL_PAUSE_SECONDS)
        return _simulated_answer(schema, context)
    if SIMULATE_LLM and all(field.annotation is str for field in schema.model_fields.values()):
        # Réponse libre sans options (ex. résumés d'une conversation simulée) : texte fictif
        await asyncio.sleep(CALL_PAUSE_SECONDS)
        return schema.model_validate({name: "Réponse simulée." for name in schema.model_fields})

    for attempt in range(1, JSON_ATTEMPTS + 1):
        text = await ask_llm(profile, messages, response_format={"type": "json_object"}, **kwargs)
        try:
            return schema.model_validate_json(_strip_code_fences(text), context=context)
        except ValidationError as e:
            logger.warning("JSON invalide (essai %d/%d) : %s", attempt, JSON_ATTEMPTS, text[:200])
            messages = messages + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": f"Réponse invalide : {e.errors()[0]['msg']}. "
                                            "Réponds uniquement avec le JSON demandé, sans texte autour."},
            ]
    raise ValueError(f"Pas de JSON valide après {JSON_ATTEMPTS} essais")