"""Suivi des coûts LLM (backend/ai/cost_tracker.py) : ce que le callback LiteLLM enregistre, les totaux, la remise à
zéro. Aucun appel réseau : les réponses sont fabriquées, ou simulées par LiteLLM (mock_response)."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.ai import llm_client
from backend.ai.cost_tracker import _CO2_G_PER_1K, _MAX_RECENT, _CostTracker, tracker


def kwargs(model_group="fast-1", model="gemini/gemini-3.1-flash-lite", cost=0.0):
    """Arguments du callback, tels que LiteLLM les donne après un appel par le Router."""
    return {"litellm_params": {"metadata": {
        "model_group": model_group,
        "hidden_params": {"litellm_model_name": model, "response_cost": cost},
    }}}


def response(prompt=100, completion=20, model="gemini-3.1-flash-lite"):
    return SimpleNamespace(model=model, usage=SimpleNamespace(
        prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion))


def record(t, latency=1.5, **kw):
    start = datetime(2026, 12, 5, 10, 0, 0)
    t._record(kwargs(**kw), response(), start, start + timedelta(seconds=latency))


@pytest.fixture
def t():
    return _CostTracker()


def test_a_call_is_recorded_with_model_profile_tokens_cost_and_latency(t):
    record(t, model_group="capable-2", model="groq/openai/gpt-oss-20b", cost=0.0004)
    snap = t.snapshot()
    assert (snap["total_calls"], snap["total_tokens"]) == (1, 120)
    assert (snap["total_prompt_tokens"], snap["total_completion_tokens"]) == (100, 20)
    assert snap["total_cost_usd"] == 0.0004
    assert snap["total_co2_g"] == round(120 / 1000 * _CO2_G_PER_1K, 3)
    assert (snap["avg_latency_s"], snap["total_duration_s"]) == (1.5, 1.5)
    recent = snap["recent"][0]
    assert (recent["model"], recent["profile"]) == ("groq/openai/gpt-oss-20b", "capable")  # profil sans le n° du modèle


def test_totals_are_grouped_by_model_and_by_profile(t):
    record(t, model_group="fast-1", model="gemini/a")
    record(t, model_group="fast-2", model="groq/b")
    record(t, model_group="capable-1", model="gemini/a")
    snap = t.snapshot()
    assert {r["key"]: r["calls"] for r in snap["by_profile"]} == {"fast": 2, "capable": 1}
    assert {r["key"]: r["calls"] for r in snap["by_model"]} == {"gemini/a": 2, "groq/b": 1}
    assert snap["by_model"][0]["key"] == "gemini/a"  # du plus gros consommateur de tokens au plus petit


def test_model_name_falls_back_on_the_response(t):
    t._record({"litellm_params": {"metadata": {}}}, response(model="gpt-oss-20b"))
    assert t.snapshot()["recent"][0]["model"] == "gpt-oss-20b"
    assert t.snapshot()["recent"][0]["profile"] == "unknown"


def test_recent_calls_are_limited_and_most_recent_first(t):
    for i in range(_MAX_RECENT + 5):
        record(t, model=f"m{i}")
    recent = t.snapshot()["recent"]
    assert len(recent) == _MAX_RECENT
    assert recent[0]["model"] == f"m{_MAX_RECENT + 4}"


def test_reset_clears_everything(t):
    record(t)
    t.reset()
    snap = t.snapshot()
    assert (snap["total_calls"], snap["total_tokens"], snap["recent"]) == (0, 0, [])


def test_a_malformed_callback_never_breaks_the_game(t):
    t._record({"litellm_params": {"metadata": {}}}, object())  # réponse sans usage ni modèle
    t._record(None, None)
    assert t.snapshot()["total_calls"] <= 1  # rien n'a levé d'exception


def test_the_router_feeds_the_tracker_without_any_network_call():
    """Chemin réel : Router de llm_client -> callback LiteLLM -> tracker (réponse simulée par LiteLLM)."""
    tracker.reset()

    async def scenario():
        await llm_client.router.acompletion(model="capable-1", messages=[{"role": "user", "content": "?"}],
                                            mock_response="Bonsoir")
        await asyncio.sleep(0.2)  # les callbacks asynchrones de LiteLLM passent après la réponse

    asyncio.run(scenario())
    snap = tracker.snapshot()
    tracker.reset()
    assert snap["total_calls"] == 1
    assert snap["recent"][0]["profile"] == "capable"
    assert snap["recent"][0]["model"] == llm_client.CAPABLE_MODELS[0]
    assert snap["total_tokens"] > 0
