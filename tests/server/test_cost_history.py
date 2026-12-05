"""Historique des coûts LLM : une ligne par partie terminée (invités compris, sans donnée personnelle),
moyennes par partie dans le panel admin."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.accounts import service
from backend.ai.cost_tracker import tracker
from backend.db import GameStatus, LlmGameCost, get_session
from backend.db.models import utcnow
from backend.server import game_records
from backend.server.cost_history import cost_history
from backend.server.session import GameSession


@pytest.fixture(autouse=True)
def empty_tracker():
    tracker.reset()
    yield
    tracker.reset()


def llm_call(tokens=100, model="gemini/a", cost=0.0):
    start = datetime(2026, 12, 5, 10, 0, 0)
    tracker._record({"litellm_params": {"metadata": {
                        "model_group": "fast-1",
                        "hidden_params": {"litellm_model_name": model, "response_cost": cost}}}},
                    SimpleNamespace(model=model, usage=SimpleNamespace(
                        prompt_tokens=tokens - 10, completion_tokens=10, total_tokens=tokens)),
                    start, start + timedelta(seconds=2))


def end_game(status, turns=3, user_id=None, human_id="Vesper"):
    session = GameSession(human_id=human_id, user_id=user_id)
    game_records.close_record(session, status, turns=turns)
    return session


@pytest.mark.parametrize("status", list(GameStatus)[1:])  # victoire, défaite, abandon, interruption
def test_every_ending_saves_the_costs_of_the_game(db, status):
    llm_call(100, cost=0.001)
    llm_call(300, model="groq/b")
    end_game(status, turns=4)
    row = db.query(LlmGameCost).one()
    assert (row.status, row.turns, row.calls, row.total_tokens) == (status, 4, 2, 400)
    assert (row.prompt_tokens, row.completion_tokens) == (380, 20)
    assert row.cost_usd == pytest.approx(0.001)
    assert row.duration_s == pytest.approx(4.0)
    assert {m["key"]: m["calls"] for m in row.by_model} == {"gemini/a": 1, "groq/b": 1}


def test_guest_games_are_saved_too(db):
    llm_call()
    end_game(GameStatus.WON, user_id=None)
    assert db.query(LlmGameCost).count() == 1


def test_costs_are_saved_only_once_per_game(db):
    llm_call()
    session = end_game(GameStatus.WON)
    game_records.close_record(session, GameStatus.ABANDONED)
    assert db.query(LlmGameCost).count() == 1


def test_no_personal_data_is_kept(db):
    with get_session() as s:
        user = service.register(s, "Vesper", "mot-de-passe", "vesper@exemple.fr")
        user.email_verified_at = utcnow()
        s.commit()
        user_id = user.id
    llm_call()
    end_game(GameStatus.WON, user_id=user_id)
    columns = set(LlmGameCost.__table__.columns.keys())
    assert not columns & {"user_id", "pseudo", "email", "game_id", "message"}
    row = db.query(LlmGameCost).one()
    assert "Vesper" not in str({c: getattr(row, c) for c in columns})


def test_averages_only_count_won_or_lost_games(db):
    for tokens, turns, status in [(1000, 2, GameStatus.WON), (3000, 4, GameStatus.LOST),
                                  (50, 1, GameStatus.ABANDONED), (10, 1, GameStatus.INTERRUPTED)]:
        tracker.reset()
        llm_call(tokens)
        end_game(status, turns=turns)
    history = cost_history(db)
    averages = history["averages"]
    assert averages["games"] == 2
    assert (averages["total_tokens"], averages["turns"], averages["calls"]) == (2000, 3, 1)
    assert averages["tokens_per_turn"] == round(4000 / 6)
    assert len(history["games"]) == 4  # l'historique, lui, montre toutes les parties


def test_history_without_any_game(db):
    history = cost_history(db)
    assert history["averages"]["games"] == 0 and history["averages"]["total_tokens"] is None
    assert history["games"] == []


def test_history_is_most_recent_first_and_limited(db):
    for turns in range(1, 4):
        tracker.reset()
        llm_call()
        end_game(GameStatus.WON, turns=turns)
    games = cost_history(db, limit=2)["games"]
    assert [g["turns"] for g in games] == [3, 2]


# --- Route du panel admin -----------------------------------------------------------------------

def admin(client):
    client.post("/api/auth/login", json={"login": "Gardien", "password": "mot-de-passe-admin"})
    return client


def test_admin_reads_the_cost_history(client):
    llm_call(500)
    end_game(GameStatus.WON, turns=5)
    data = admin(client).get("/admin/costs/history").json()
    assert data["averages"]["games"] == 1 and data["averages"]["tokens_per_turn"] == 100
    assert data["games"][0]["status"] == "won"


def test_cost_history_is_reserved_to_the_admin(client):
    assert client.get("/admin/costs/history").status_code == 401


def test_a_database_failure_never_stops_the_end_of_a_game(db, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from backend.server import cost_history as module

    def broken():
        raise OperationalError("INSERT", {}, Exception("base injoignable"))

    monkeypatch.setattr(module, "get_session", broken)
    llm_call()
    session = end_game(GameStatus.WON)  # ne lève rien
    assert session.outcome == GameStatus.WON and session.costs_saved
