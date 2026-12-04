"""Choix des agents IA pendant un tour (nuit, vote, résumé de journée), demandés ensemble.
Les agents parlent en noms ; ces fonctions traduisent en identifiants pour le moteur (backend/engine/turn.py)."""
import asyncio
import logging
from typing import Any, Optional

from backend.models import EventType, GameState
from backend.ai.memory_manager import MemoryManager, game_master
from backend.rules import legal_actions, night_steps, vote_targets

logger = logging.getLogger(__name__)

def _name_of(state: GameState, player_id: str) -> str:
    return state.player(player_id).name


def _id_of(state: GameState, name: str) -> str:
    for player in state.players:
        if player.name == name:
            return player.id
    raise ValueError(f"nom inconnu : {name}")


def night_situation(state: GameState) -> str:
    alive = ", ".join(p.name for p in state.alive_players())
    return (f"Joueurs vivants : {alive}. "
            "Ce que tu sais contient tes choix des nuits précédentes : ne répète pas un choix sans information nouvelle.")


async def _night_choice(agent: Any, state: GameState, player_id: str) -> Optional[tuple[str, ...]]:
    legal = legal_actions(state, player_id)
    options = [_name_of(state, target) for target in legal.targets]
    try:
        names = await agent.night_action(options, legal.count, night_situation(state))
        return tuple(_id_of(state, name) for name in names)
    except Exception:
        logger.exception("%s n'a pas pu choisir cette nuit", player_id)
        return None  # échec : distingué d'un choix vide


async def collect_ai_night_choices(state: GameState, agents: dict[str, Any],
                                   failures: Optional[list[str]] = None) -> dict[str, tuple[str, ...]]:
    """Choix de nuit des agents IA, demandés ensemble (llm_client limite le nombre d'appels simultanés).
    Les choix sont secrets et indépendants : leurs effets sont appliqués ensuite par resolve_night.
    failures : reçoit les agents dont l'IA n'a pas répondu (leur choix est alors tiré au hasard)."""
    ids = [player_id for player_id, needs_choice in night_steps(state)
           if needs_choice and player_id in agents]
    results = await asyncio.gather(*(_night_choice(agents[pid], state, pid) for pid in ids))
    if failures is not None:
        failures.extend(pid for pid, choice in zip(ids, results) if choice is None)
    return {pid: choice or () for pid, choice in zip(ids, results)}


async def _vote(agent: Any, state: GameState, player_id: str) -> tuple[Optional[str], bool]:
    """(cible ou None, échec de l'IA)."""
    options = [state.player(target).name for target in vote_targets(state, player_id)]
    try:
        name = await agent.vote(options)
        return (None if name is None else _id_of(state, name)), False
    except Exception:
        logger.exception("%s n'a pas pu voter", player_id)
        return None, True


async def collect_ai_day_summaries(
    state: GameState,
    agents: dict[str, Any],
    memory: MemoryManager,
) -> None:
    """Résumé de fin de journée pour chaque agent IA (en parallèle).
    Chaque agent note ses observations et soupçons ; le texte est stocké dans sa mémoire personnelle.
    Un agent qui ne répond pas ne reçoit pas de résumé (pas de fallback : ses votes du tour restent valides)."""
    alive_names = [p.name for p in state.alive_players()]
    alive_ids = {p.id for p in state.alive_players()}
    agent_ids = [pid for pid in agents if pid in alive_ids]
    summaries = await asyncio.gather(
        *(agents[pid].summarize_day(
            [n for n in alive_names if n != agents[pid].name],
            state.turn,
        ) for pid in agent_ids),
        return_exceptions=True,
    )
    for pid, result in zip(agent_ids, summaries):
        if isinstance(result, Exception):
            logger.warning("Résumé du jour de %s impossible : %s", pid, result)
            continue
        memory.add_personal(EventType.DAILY_OPINION, game_master, result, pid)


async def collect_ai_votes(state: GameState, agents: dict[str, Any],
                           failures: Optional[list[str]] = None) -> dict[str, Optional[str]]:
    """Votes des agents IA, demandés ensemble (llm_client limite le nombre d'appels simultanés).
    Un agent en erreur s'abstient ; failures reçoit ces agents."""
    ids = [player.id for player in state.players if player.can_vote and player.id in agents]
    results = await asyncio.gather(*(_vote(agents[pid], state, pid) for pid in ids))
    if failures is not None:
        failures.extend(pid for pid, (_, failed) in zip(ids, results) if failed)
    return {pid: target for pid, (target, _) in zip(ids, results)}
