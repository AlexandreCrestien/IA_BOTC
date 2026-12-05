"""Historique des coûts LLM, partie par partie : enregistré à la fin de chaque partie (toutes, invités compris)
depuis le suivi des coûts (backend/ai/cost_tracker.py, remis à zéro au lancement de chaque partie).

Aucune donnée personnelle (ni compte, ni pseudo, ni message) : l'historique est gardé sans limite de durée.
Une erreur de base de données est journalisée mais n'interrompt jamais la partie.
"""
import logging
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.ai.cost_tracker import tracker
from backend.db import GameStatus, LlmGameCost, get_session, iso_utc
from backend.db.models import utcnow
from backend.server.session import GameSession

logger = logging.getLogger(__name__)

# Moyennes calculées sur les parties allées au bout : un abandon au premier tour fausserait le coût moyen
COMPLETE_GAMES = (GameStatus.WON, GameStatus.LOST)
HISTORY_LIMIT = 20  # parties affichées dans le panel admin


def save_game_costs(session: GameSession, status: GameStatus, turns: int) -> None:
    """Enregistre les coûts LLM de la partie qui se termine (une seule fois par partie)."""
    if session.costs_saved:
        return
    session.costs_saved = True
    snap = tracker.snapshot()
    row = LlmGameCost(
        started_at=session.started_at,
        ended_at=session.ended_at or utcnow(),
        status=status,
        turns=turns,
        calls=snap["total_calls"],
        prompt_tokens=snap["total_prompt_tokens"],
        completion_tokens=snap["total_completion_tokens"],
        total_tokens=snap["total_tokens"],
        cost_usd=snap["total_cost_usd"],
        co2_g=snap["total_co2_g"],
        duration_s=snap["total_duration_s"],
        by_model=[{key: r[key] for key in ("key", "calls", "total_tokens", "cost_usd")} for r in snap["by_model"]],
    )
    try:
        with get_session() as db:
            db.add(row)
            db.commit()
    except SQLAlchemyError:
        logger.exception("Coûts LLM de la partie non enregistrés")


def _average(values: list[float], digits: int) -> Optional[float]:
    return round(sum(values) / len(values), digits) if values else None


def cost_history(db: Session, limit: int = HISTORY_LIMIT) -> dict:
    """Moyennes par partie (parties allées au bout) et dernières parties, de la plus récente à la plus ancienne."""
    complete = db.scalars(select(LlmGameCost).where(LlmGameCost.status.in_(COMPLETE_GAMES))).all()
    turns = sum(g.turns for g in complete)
    recent = db.scalars(select(LlmGameCost).order_by(LlmGameCost.ended_at.desc(), LlmGameCost.id.desc())
                        .limit(limit)).all()
    return {
        "averages": {
            "games": len(complete),
            "calls": _average([g.calls for g in complete], 1),
            "total_tokens": _average([g.total_tokens for g in complete], 0),
            "cost_usd": _average([g.cost_usd for g in complete], 6),
            "co2_g": _average([g.co2_g for g in complete], 3),
            "duration_s": _average([g.duration_s for g in complete], 1),
            "turns": _average([g.turns for g in complete], 1),
            "tokens_per_turn": round(sum(g.total_tokens for g in complete) / turns) if turns else None,
        },
        "games": [
            {"id": g.id, "started_at": iso_utc(g.started_at), "ended_at": iso_utc(g.ended_at),
             "status": g.status.value, "turns": g.turns, "calls": g.calls, "total_tokens": g.total_tokens,
             "prompt_tokens": g.prompt_tokens, "completion_tokens": g.completion_tokens,
             "cost_usd": round(g.cost_usd, 6), "co2_g": round(g.co2_g, 3), "duration_s": round(g.duration_s, 1),
             "by_model": g.by_model}
            for g in recent
        ],
    }
