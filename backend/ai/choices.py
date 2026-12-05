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


async def record_ai_day_summary(discussion: GameState, agent: Any, memory: MemoryManager) -> None:
    """Résumé du jour seul, sans vote (profil fast) : pour un Valet IA vivant qui ne peut pas voter (son maître
    n'a pas voté). Il garde ainsi ses soupçons et sa mémoire compressée comme les autres agents.
    Un échec n'est pas signalé au joueur : ce n'est pas un vote, l'agent n'a simplement pas de résumé ce jour-là."""
    if not discussion.player(agent.player_id).alive:
        return  # comme pour les autres agents : un mort ne résume pas sa journée
    alive_names = [p.name for p in discussion.alive_players() if p.id != agent.player_id]
    try:
        summary = await agent.summarize_day(alive_names, discussion.turn)
    except Exception:
        logger.exception("%s n'a pas pu résumer sa journée", agent.player_id)
        return
    memory.add_personal(EventType.DAILY_OPINION, game_master, summary, agent.player_id)


async def collect_ai_summaries_and_votes(
    discussion: GameState,
    day_state: GameState,
    agents: dict[str, Any],
    memory: MemoryManager,
    failures: Optional[list[str]] = None,
) -> dict[str, Optional[str]]:
    """Résumé et vote fusionnés en un seul appel par agent vivant (profil capable).
    Les agents morts pouvant encore voter font uniquement un appel vote.
    Économise N appels fast par tour (un par agent vivant) par rapport aux deux fonctions séparées."""
    alive_names = [p.name for p in discussion.alive_players()]
    alive_ids = {p.id for p in discussion.alive_players()}
    can_vote_ids = {p.id for p in day_state.players if p.can_vote}

    async def _do(pid: str):
        agent = agents[pid]
        options = [day_state.player(t).name for t in vote_targets(day_state, pid)]
        try:
            if pid in alive_ids:
                summary, vote_name = await agent.summarize_and_vote(
                    [n for n in alive_names if n != agent.name], options, discussion.turn
                )
                memory.add_personal(EventType.DAILY_OPINION, game_master, summary, pid)
            else:
                vote_name = await agent.vote(options)
            return (_id_of(day_state, vote_name) if vote_name else None), False
        except Exception:
            logger.exception("%s n'a pas pu résumer/voter", pid)
            return None, True

    agent_ids = [pid for pid in agents if pid in alive_ids or pid in can_vote_ids]
    results = await asyncio.gather(*(_do(pid) for pid in agent_ids))
    if failures is not None:
        failures.extend(pid for pid, (_, failed) in zip(agent_ids, results) if failed)
    return {pid: vote for pid, (vote, _) in zip(agent_ids, results)}


async def collect_ai_votes(state: GameState, agents: dict[str, Any],
                           failures: Optional[list[str]] = None) -> dict[str, Optional[str]]:
    """Votes des agents IA, demandés ensemble (llm_client limite le nombre d'appels simultanés).
    Un agent en erreur s'abstient ; failures reçoit ces agents."""
    ids = [player.id for player in state.players if player.can_vote and player.id in agents]
    results = await asyncio.gather(*(_vote(agents[pid], state, pid) for pid in ids))
    if failures is not None:
        failures.extend(pid for pid, (_, failed) in zip(ids, results) if failed)
    return {pid: target for pid, (target, _) in zip(ids, results)}
