"""Routes admin pour le suivi des coûts LLM (tokens, coût estimé, impact CO₂) de la partie en cours.
Données en mémoire uniquement, sans base de données ; remises à zéro au lancement de chaque partie."""
from fastapi import APIRouter, Depends

from backend.ai.cost_tracker import tracker
from backend.server.auth import admin_user

router = APIRouter(prefix="/admin/costs", tags=["Coûts LLM"], dependencies=[Depends(admin_user)])


@router.get("")
def get_costs() -> dict:
    """Statistiques d'utilisation des LLM depuis le début de la partie en cours (ou la dernière remise à zéro)."""
    return tracker.snapshot()


@router.post("/reset", status_code=204)
def reset_costs() -> None:
    """Remet à zéro les compteurs en mémoire."""
    tracker.reset()
