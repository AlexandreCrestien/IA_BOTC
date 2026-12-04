"""Test du suivi des coûts LLM — sans appel réel, sans Docker.

Vérifie :
- que les callbacks LiteLLM enregistrent les appels dans le tracker ;
- que les calculs (tokens, coût, CO₂) sont corrects ;
- que les routes /admin/costs et /admin/costs/reset répondent bien.

Lancement depuis la racine : uv run scripts/test_costs.py
"""
import os
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# SQLite en mémoire : pas de Docker, pas de base persistante
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("MAIL_MODE", "console")

# --- 1. Test du tracker seul ------------------------------------------------

from backend.ai.cost_tracker import tracker, _CO2_G_PER_1K  # noqa: E402

print("=== 1. Test du tracker (callbacks) ===\n")

def _fake_response(model: str, prompt_tokens: int, completion_tokens: int):
    """Objet de réponse LiteLLM minimal."""
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )
    return SimpleNamespace(
        model=model,
        usage=usage,
        _hidden_params={"litellm_model_name": model},
    )


def simulate_call(profile: str, model: str, prompt_tokens: int, completion_tokens: int,
                  cost_usd: float = 0.0):
    """Simule un appel LiteLLM avec la structure de métadonnées réelle du Router."""
    kwargs = {
        "litellm_params": {
            "metadata": {
                "model_group": f"{profile}-1",
                "hidden_params": {
                    "litellm_model_name": model,
                    "response_cost": cost_usd,
                },
            }
        }
    }
    tracker.log_success_event(kwargs, _fake_response(model, prompt_tokens, completion_tokens),
                              datetime.now(), datetime.now())


# Cinq appels simulés (mix fast / capable, gratuits et payants)
calls = [
    ("fast",    "gemini/gemini-3.1-flash-lite",                       450, 120, 0.0),
    ("fast",    "groq/openai/gpt-oss-20b",                            380,  95, 0.0),
    ("capable", "groq/openai/gpt-oss-120b",                           500, 200, 0.0),
    ("capable", "openrouter/deepseek/deepseek-v4.1-flash-1017",       600, 150, 0.000432),
    ("fast",    "openrouter/mistralai/mistral-small-24b-instruct-2501", 300,  80, 0.000085),
]
for profile, model, pt, ct, cost in calls:
    simulate_call(profile, model, pt, ct, cost)

snap = tracker.snapshot()

assert snap["total_calls"] == len(calls), f"total_calls = {snap['total_calls']}, attendu {len(calls)}"

expected_tokens = sum(pt + ct for _, _, pt, ct, _ in calls)
assert snap["total_tokens"] == expected_tokens, f"tokens = {snap['total_tokens']}, attendu {expected_tokens}"

expected_cost = round(sum(cost for *_, cost in calls), 6)
assert abs(snap["total_cost_usd"] - expected_cost) < 1e-9, \
    f"coût = {snap['total_cost_usd']}, attendu {expected_cost}"

expected_co2 = round(expected_tokens / 1000 * _CO2_G_PER_1K, 3)
assert snap["total_co2_g"] == expected_co2, f"CO₂ = {snap['total_co2_g']}, attendu {expected_co2}"

print(f"  ✓ Appels enregistrés : {snap['total_calls']}")
print(f"  ✓ Tokens             : {snap['total_tokens']:,}")
print(f"  ✓ Coût estimé (USD)  : ${snap['total_cost_usd']:.6f}")
print(f"  ✓ CO₂ estimé         : {snap['total_co2_g']:.3f} g")
print()
print("  Par modèle :")
for row in snap["by_model"]:
    cost_str = f"${row['cost_usd']:.6f}" if row["cost_usd"] > 0 else "gratuit"
    print(f"    {row['key']:<55} {row['total_tokens']:>5} tokens  {cost_str}")
print()
print("  Par profil :")
for row in snap["by_profile"]:
    print(f"    {row['key']:<10} {row['calls']} appels  {row['total_tokens']:>5} tokens")

# --- 2. Test des routes HTTP (TestClient, SQLite en mémoire) ----------------

print("\n=== 2. Test des routes HTTP ===\n")

from fastapi.testclient import TestClient  # noqa: E402
from backend.server.app import app         # noqa: E402

with TestClient(app) as client:
    # Login admin
    resp = client.post("/api/auth/login",
                       json={"login": "admin", "password": "lantern-admin"})
    assert resp.status_code == 200, f"Login échoué ({resp.status_code}) : {resp.text}"
    print("  ✓ Login admin réussi")

    # GET /admin/costs
    resp = client.get("/admin/costs")
    assert resp.status_code == 200, f"GET /admin/costs → {resp.status_code}"
    data = resp.json()
    assert data["total_calls"] == len(calls), \
        f"total_calls via HTTP = {data['total_calls']}, attendu {len(calls)}"
    print(f"  ✓ GET /admin/costs → 200  (total_calls={data['total_calls']}, "
          f"total_tokens={data['total_tokens']}, cost=${data['total_cost_usd']:.6f})")

    # POST /admin/costs/reset
    resp = client.post("/admin/costs/reset")
    assert resp.status_code == 204, f"POST /admin/costs/reset → {resp.status_code}"
    print("  ✓ POST /admin/costs/reset → 204")

    # Vérification après reset
    resp = client.get("/admin/costs")
    data = resp.json()
    assert data["total_calls"] == 0, \
        f"Après reset, total_calls = {data['total_calls']} (attendu 0)"
    print("  ✓ Remise à zéro confirmée (total_calls=0)")

    # Route sans cookie : doit renvoyer 401
    with TestClient(app) as anon_client:
        resp = anon_client.get("/admin/costs")
        assert resp.status_code == 401, f"Sans cookie → {resp.status_code} (attendu 401)"
    print("  ✓ Accès non authentifié → 401")

print("\n✓ Tous les tests passés !\n")
