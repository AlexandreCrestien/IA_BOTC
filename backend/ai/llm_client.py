import asyncio
import logging
import os
import random
import time
from types import SimpleNamespace
from weakref import WeakKeyDictionary

import litellm
from dotenv import load_dotenv
from litellm import Router
from pydantic import BaseModel, ValidationError

load_dotenv()

logger = logging.getLogger(__name__)

# Ignore les paramètres qu'un fournisseur ne supporte pas (ex. response_format) au lieu de lever une erreur
litellm.drop_params = True

JSON_ATTEMPTS = 2

# Limite de débit par fournisseur (configurable via LLM_CONCURRENCY, 1 par fournisseur par défaut) :
# Gemini (profil capable) et Groq (profil fast) peuvent ainsi répondre en parallèle sans jamais dépasser
# leurs quotas gratuits respectifs. La pause n'est appliquée qu'avant un nouvel appel trop rapproché :
# aucune attente inutile après la dernière réponse d'une phase ou pendant que le joueur écrit.
LLM_CONCURRENCY = max(1, int(os.getenv("LLM_CONCURRENCY", "1")))
CALL_PAUSE_SECONDS = 2.0  # fallback fixe (simulation ou erreur ; 0 dans les tests pour ne pas attendre)
_provider_slots: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]] = WeakKeyDictionary()
_next_allowed_at: dict[str, float] = {}

# Intervalle minimum entre appels par fournisseur = 60 s / RPM_max gratuit.
# Gemini Flash : 15 RPM → 4 s. Groq : 30 RPM mais limite stricte en pratique → 2 s.
_PROVIDER_MIN_INTERVAL: dict[str, float] = {
    "gemini":      4.0,   # 15 RPM free tier
    "groq":        2.0,   # 30 RPM free tier (limite plus stricte en pratique)
    "openrouter":  3.0,   # variable selon le modèle
    "mistral":     3.0,   # ~20 RPM sur l'offre gratuite
}
_DEFAULT_MIN_INTERVAL = 4.0


def _provider_of(model: str) -> str:
    for provider in _PROVIDER_MIN_INTERVAL:
        if provider in model:
            return provider
    return "default"


def _min_interval_for(model: str) -> float:
    return _PROVIDER_MIN_INTERVAL.get(_provider_of(model), _DEFAULT_MIN_INTERVAL)


def _slot_for(provider: str) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    slots = _provider_slots.setdefault(loop, {})
    sem = slots.get(provider)
    if sem is None:
        sem = asyncio.Semaphore(LLM_CONCURRENCY)
        slots[provider] = sem
    return sem

# Ordre de priorité (voir docs/ai.md, Choix des modèles) : les modèles gratuits d'abord, puis ceux d'OpenRouter,
# payants, en dernier recours. Groq 20b en tête du profil `fast` (latence faible, cadence 2 s) et Gemini 3.1
# en tête du profil `capable` (JSON fiable), permettant aux deux fournisseurs de travailler en parallèle.
FAST_MODELS = [
    # "mistral/mistral-small-latest",
    "groq/openai/gpt-oss-20b",
    "gemini/gemini-3.1-flash-lite",
    "groq/openai/gpt-oss-120b",
    "openrouter/mistralai/mistral-small-24b-instruct-2501",
    "openrouter/meta-llama/llama-3.1-8b-instruct",
    "openrouter/mistralai/mistral-nemo",
]

CAPABLE_MODELS = [
    # "mistral/mistral-small-latest",
    "gemini/gemini-3.1-flash-lite",   # JSON fiable, rapide
    "groq/openai/gpt-oss-20b",        # rapide ; autre fournisseur que le n° 1 (si Gemini sature)
    "gemini/gemini-3.5-flash-lite",   # bonnes réponses, plus lent que 3.1 et souvent surchargé (503) : après Groq 20b
    "groq/openai/gpt-oss-120b",       # réponses souvent inadaptées (JSON) : dernier des gratuits
    "openrouter/deepseek/deepseek-v4.1-flash-1017",
    "openrouter/z-ai/glm-5.3-flash",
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
    allowed_fails=3,   # 3 échecs HTTP consécutifs avant cooldown (au lieu de 2)
    cooldown_time=30,  # récupération en 30 s au lieu de 60 s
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

    Le débit est cadencé par fournisseur (Gemini et Groq peuvent travailler en parallèle).
    L'attente anti-quota n'a lieu qu'avant un appel trop rapproché sur le même fournisseur :
    la réponse est renvoyée immédiatement dès qu'elle arrive (aucune pause inutile en fin de phase).
    Si tous les modèles du profil échouent, l'exception remonte.
    """
    # Poppé ici avant de passer kwargs au routeur, pour ne pas lui envoyer un param inconnu.
    allow_retry = kwargs.pop("_empty_retry", True)
    slot_key = _provider_of(PROFILES[profile]["models"][0])
    wait_s = 0.0
    async with _slot_for(slot_key):
        if CALL_PAUSE_SECONDS > 0:
            wait_s = max(0.0, _next_allowed_at.get(slot_key, 0.0) - time.monotonic())
            if wait_s > 0:
                await asyncio.sleep(wait_s)
        t_mono = time.monotonic()
        t0 = time.perf_counter()
        try:
            response = await router.acompletion(model=f"{profile}-1", messages=messages, **kwargs)
        except Exception:
            if CALL_PAUSE_SECONDS > 0:
                _next_allowed_at[slot_key] = time.monotonic() + CALL_PAUSE_SECONDS
            raise
        network_s = time.perf_counter() - t0
        model = _model_used(response)
        if CALL_PAUSE_SECONDS > 0:
            interval = CALL_PAUSE_SECONDS if SIMULATE_LLM else _min_interval_for(model)
            actual_provider = _provider_of(model)
            deadline = t_mono + interval
            _next_allowed_at[slot_key] = max(_next_allowed_at.get(slot_key, 0.0), deadline)
            _next_allowed_at[actual_provider] = max(_next_allowed_at.get(actual_provider, 0.0), deadline)
    logger.info("profil=%s modèle=%s réseau=%.2fs attente=%.2fs tokens=%s",
                profile, model, network_s, wait_s, response.usage.total_tokens)
    content = response.choices[0].message.content
    if not content:
        # Certains modèles de raisonnement renvoient un contenu vide quand max_tokens est épuisé.
        # On tente un second appel (le routeur peut basculer sur un autre modèle) avant d'abandonner.
        if allow_retry:
            logger.warning("Réponse vide du modèle %s, nouvel essai", model)
            return await ask_llm(profile, messages, _empty_retry=False, **kwargs)
        raise ValueError(f"Réponse vide du modèle {model} (après 2 essais)")
    return LLMText(content, model)


def _strip_code_fences(text: str) -> str:
    """Retire les balises ```json ... ``` que certains modèles ajoutent autour du JSON."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


def _simulated_answer[T: BaseModel](schema: type[T], context: dict) -> T:
    """Simulation : réponse fictive mais valide, tirée au sort parmi les options légales.
    Les champs supplémentaires requis par certains schémas (ex. DaySummaryAndVote) sont remplis
    avec des valeurs neutres."""
    options = context["options"]
    if "number_of_targets" in context:
        data: dict = {"cibles": random.sample(options, context["number_of_targets"]), "raison": "simulé"}
    else:
        data = {"cible": random.choice(options), "raison": "simulé"}
    for name, field in schema.model_fields.items():
        if name not in data:
            ann = field.annotation
            origin = getattr(ann, "__origin__", None)
            if ann is str:
                data[name] = "Simulé."
            elif origin is dict:
                data[name] = {}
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
    if SIMULATE_LLM:
        await asyncio.sleep(CALL_PAUSE_SECONDS)
        if context and "options" in context:
            return _simulated_answer(schema, context)
        # Fallback général : champs str→"Simulé.", dict/list→vides
        data: dict = {}
        for name, field in schema.model_fields.items():
            ann = field.annotation
            origin = getattr(ann, "__origin__", None)
            if ann is str:
                data[name] = "Simulé."
            elif origin is dict:
                data[name] = {}
            elif origin is list:
                data[name] = []
        return schema.model_validate(data)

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