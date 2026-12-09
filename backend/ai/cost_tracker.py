"""Suivi des coûts LLM en mémoire : tokens, coût (calculé par LiteLLM), impact CO₂.
S'enregistre automatiquement dans les callbacks LiteLLM à l'import — aucun appel externe ajouté."""
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock

import litellm

logger = logging.getLogger(__name__)

# ~0,3 gCO₂e par 1 000 tokens, ordre de grandeur pour l'inférence cloud.
_CO2_G_PER_1K = 0.3

# Taux de conversion pour l'affichage en euros : LiteLLM calcule les coûts en dollars (tarifs publics).
# Les montants restent enregistrés en dollars ; seul le panel admin les convertit.
EUR_PER_USD = float(os.getenv("EUR_PER_USD", "0.92"))

# Plafond recommandé par partie (0 pour désactiver) et seuil d'alerte préventive (80 %).
TOKEN_BUDGET_PER_GAME = int(os.getenv("TOKEN_BUDGET_PER_GAME", "200000"))
_BUDGET_WARN_RATIO = 0.8

_MAX_RECENT = 50  # appels récents conservés pour l'admin


@dataclass
class _Call:
    model: str
    profile: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    co2_g: float
    latency_s: float  # durée réseau seule (sans pause de débit)
    ts: str  # ISO 8601


def _accum(groups: dict, key: str, call: _Call) -> None:
    g = groups.setdefault(key, {
        "calls": 0, "total_tokens": 0,
        "prompt_tokens": 0, "completion_tokens": 0,
        "cost_usd": 0.0,
    })
    g["calls"] += 1
    g["total_tokens"] += call.total_tokens
    g["prompt_tokens"] += call.prompt_tokens
    g["completion_tokens"] += call.completion_tokens
    g["cost_usd"] += call.cost_usd


def _format_groups(groups: dict) -> list[dict]:
    return sorted(
        [{"key": k, **v, "cost_usd": round(v["cost_usd"], 6)} for k, v in groups.items()],
        key=lambda r: -r["total_tokens"],
    )


def _extract_profile(kwargs: dict) -> str:
    """Extrait le profil ('fast' ou 'capable') depuis les métadonnées du Router LiteLLM.
    metadata['model_group'] vaut 'fast-1', 'capable-2', etc."""
    metadata = kwargs.get("litellm_params", {}).get("metadata", {})
    model_group = metadata.get("model_group") or metadata.get("original_model_group") or ""
    if model_group and model_group[-1].isdigit() and "-" in model_group:
        return model_group.rsplit("-", 1)[0]
    return model_group or "unknown"


def _extract_model(kwargs: dict, response_obj) -> str:
    """Nom complet du modèle ayant répondu, avec préfixe fournisseur."""
    metadata = kwargs.get("litellm_params", {}).get("metadata", {})
    # hidden_params dans metadata (Router) > _hidden_params du response (fallback)
    hidden_meta = metadata.get("hidden_params", {})
    hidden_resp = getattr(response_obj, "_hidden_params", {}) or {}
    return (hidden_meta.get("litellm_model_name")
            or hidden_resp.get("litellm_model_name")
            or response_obj.model
            or "unknown")


def _extract_cost(kwargs: dict) -> float:
    """Coût USD calculé par LiteLLM (0.0 pour les offres gratuites)."""
    metadata = kwargs.get("litellm_params", {}).get("metadata", {})
    return float(metadata.get("hidden_params", {}).get("response_cost") or 0.0)


class _CostTracker(litellm.CustomLogger):
    """Callback LiteLLM enregistré à l'import : intercepte chaque appel réussi."""

    def __init__(self, token_budget: int | None = None):
        self._calls: list[_Call] = []
        self._lock = Lock()
        self._token_budget = TOKEN_BUDGET_PER_GAME if token_budget is None else token_budget
        self._budget_warned = False
        self._budget_exceeded_logged = False

    # ── Callbacks LiteLLM (synchrone et asynchrone) ──────────────────────────

    def log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._record(kwargs, response_obj, start_time, end_time)

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._record(kwargs, response_obj, start_time, end_time)

    def _record(self, kwargs, response_obj, start_time=None, end_time=None) -> None:
        try:
            model = _extract_model(kwargs, response_obj)
            profile = _extract_profile(kwargs)
            cost_usd = _extract_cost(kwargs)

            usage = getattr(response_obj, "usage", None)
            prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
            total_tokens = int(getattr(usage, "total_tokens", 0) or prompt_tokens + completion_tokens)

            co2_g = total_tokens / 1000 * _CO2_G_PER_1K

            if start_time and end_time:
                latency_s = (end_time - start_time).total_seconds()
            else:
                latency_s = 0.0

            call = _Call(
                model=model, profile=profile,
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                total_tokens=total_tokens, cost_usd=cost_usd, co2_g=co2_g,
                latency_s=latency_s,
                ts=datetime.now(timezone.utc).isoformat(),
            )
            with self._lock:
                self._calls.append(call)
                if len(self._calls) > 10_000:  # plafond mémoire
                    self._calls = self._calls[-5_000:]
                total_so_far = sum(c.total_tokens for c in self._calls)
                budget = self._token_budget
                if budget > 0:
                    if total_so_far >= budget and not self._budget_exceeded_logged:
                        self._budget_exceeded_logged = True
                        self._budget_warned = True
                        logger.warning(
                            "cost_tracker: plafond de tokens par partie atteint (%d / %d tokens)",
                            total_so_far, budget,
                        )
                    elif total_so_far >= int(budget * _BUDGET_WARN_RATIO) and not self._budget_warned:
                        self._budget_warned = True
                        logger.warning(
                            "cost_tracker: 80%% du budget de tokens atteint (%d / %d tokens)",
                            total_so_far, budget,
                        )
        except Exception:
            logger.exception("cost_tracker: erreur lors de l'enregistrement d'un appel")

    # ── API publique ──────────────────────────────────────────────────────────

    @property
    def total_tokens(self) -> int:
        with self._lock:
            return sum(c.total_tokens for c in self._calls)

    @property
    def budget_exceeded(self) -> bool:
        return self._token_budget > 0 and self.total_tokens >= self._token_budget

    def snapshot(self) -> dict:
        """Résumé de tous les appels depuis la dernière remise à zéro (début de la partie en cours, game_runner.py)."""
        with self._lock:
            calls = list(self._calls)

        total_tokens = sum(c.total_tokens for c in calls)
        total_cost = sum(c.cost_usd for c in calls)
        total_co2 = total_tokens / 1000 * _CO2_G_PER_1K

        by_model: dict[str, dict] = {}
        by_profile: dict[str, dict] = {}
        for c in calls:
            _accum(by_model, c.model, c)
            _accum(by_profile, c.profile, c)

        latencies = [c.latency_s for c in calls if c.latency_s > 0]
        avg_latency_s = sum(latencies) / len(latencies) if latencies else 0.0
        total_duration_s = sum(latencies)

        recent = [
            {
                "ts": c.ts, "model": c.model, "profile": c.profile,
                "prompt_tokens": c.prompt_tokens, "completion_tokens": c.completion_tokens,
                "total_tokens": c.total_tokens, "cost_usd": round(c.cost_usd, 6),
                "co2_g": round(c.co2_g, 3), "latency_s": round(c.latency_s, 2),
            }
            for c in reversed(calls[-_MAX_RECENT:])
        ]

        budget = self._token_budget
        return {
            "total_calls": len(calls),
            "total_tokens": total_tokens,
            "total_prompt_tokens": sum(c.prompt_tokens for c in calls),
            "total_completion_tokens": sum(c.completion_tokens for c in calls),
            "total_cost_usd": round(total_cost, 6),
            "total_co2_g": round(total_co2, 3),
            "avg_latency_s": round(avg_latency_s, 2),
            "total_duration_s": round(total_duration_s, 1),
            "token_budget": budget,
            "budget_exceeded": budget > 0 and total_tokens >= budget,
            "by_model": _format_groups(by_model),
            "by_profile": _format_groups(by_profile),
            "recent": recent,
        }

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()
            self._budget_warned = False
            self._budget_exceeded_logged = False


# ── Enregistrement automatique ────────────────────────────────────────────────
tracker = _CostTracker()
litellm.callbacks = [tracker]
logger.info("cost_tracker: callback LiteLLM enregistré")
