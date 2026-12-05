"""Coûts LLM dans le panel admin : routes réservées au compte admin, remise à zéro, compteurs propres à chaque partie."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.ai.cost_tracker import EUR_PER_USD, tracker
from backend.accounts import service
from backend.db import get_session
from backend.db.models import utcnow


@pytest.fixture(autouse=True)
def empty_tracker():
    tracker.reset()
    yield
    tracker.reset()


def one_call():
    start = datetime(2026, 12, 5, 10, 0, 0)
    tracker._record({"litellm_params": {"metadata": {"model_group": "fast-1",
                                                     "hidden_params": {"litellm_model_name": "gemini/a"}}}},
                    SimpleNamespace(model="a", usage=SimpleNamespace(prompt_tokens=90, completion_tokens=10,
                                                                     total_tokens=100)),
                    start, start + timedelta(seconds=1))


def admin(client):
    client.post("/api/auth/login", json={"login": "Gardien", "password": "mot-de-passe-admin"})
    return client


def test_admin_reads_the_costs(client):
    one_call()
    data = admin(client).get("/admin/costs").json()
    assert (data["total_calls"], data["total_tokens"]) == (1, 100)
    assert data["by_profile"][0]["key"] == "fast"
    assert data["eur_per_usd"] == EUR_PER_USD
    assert admin(client).get("/admin/costs/history").json()["eur_per_usd"] == EUR_PER_USD


def test_admin_resets_the_costs(client):
    one_call()
    assert admin(client).post("/admin/costs/reset").status_code == 204
    assert client.get("/admin/costs").json()["total_calls"] == 0


def test_cost_routes_are_reserved_to_the_admin(client):
    assert client.get("/admin/costs").status_code == 401
    assert client.post("/admin/costs/reset").status_code == 401
    with get_session() as db:
        user = service.register(db, "Joueur", "mot-de-passe", "joueur@exemple.fr")
        user.email_verified_at = utcnow()
        db.commit()
    client.post("/api/auth/login", json={"login": "Joueur", "password": "mot-de-passe"})
    assert client.get("/admin/costs").status_code == 403
    assert client.post("/admin/costs/reset").status_code == 403
