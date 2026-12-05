"""Routes admin pour le suivi des coûts LLM (tokens, coût estimé, impact CO₂) de la partie en cours.
Coûts en dollars (LiteLLM), avec le taux EUR_PER_USD pour l'affichage en euros.
Partie en cours : en mémoire, remise à zéro au lancement de chaque partie. Parties terminées : en base
(historique, backend/server/cost_history.py)."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.ai.cost_tracker import EUR_PER_USD, tracker
from backend.server.auth import admin_user, db_session
from backend.server.cost_history import cost_history

router = APIRouter(prefix="/admin/costs", tags=["Coûts LLM"], dependencies=[Depends(admin_user)])


@router.get("")
def get_costs() -> dict:
    """Statistiques d'utilisation des LLM depuis le début de la partie en cours (ou la dernière remise à zéro)."""
    return {**tracker.snapshot(), "eur_per_usd": EUR_PER_USD}


@router.get("/history")
def get_cost_history(db: Session = Depends(db_session)) -> dict:
    """Coût moyen par partie (parties gagnées ou perdues) et coûts des dernières parties terminées."""
    return {**cost_history(db), "eur_per_usd": EUR_PER_USD}


@router.post("/reset", status_code=204)
def reset_costs() -> None:
    """Remet à zéro les compteurs en mémoire."""
    tracker.reset()
