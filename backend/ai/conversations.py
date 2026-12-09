
import asyncio
import logging
import os
from typing import Awaitable, Callable, Optional

from backend.ai.agent import Agent
from backend.ai.memory_manager import MemoryManager
from backend.models import EventType

logger = logging.getLogger(__name__)

# 6 messages par défaut (1 tour de table complet + 1 relance) : plus rythmé et ~40 % moins coûteux.
MAX_PUBLIC_MESSAGES = max(1, int(os.getenv("MAX_PUBLIC_MESSAGES", "6")))

# Ordre de parole et obligation de parler, par personnalité (clé = nom du fichier skill).
personalities = [
    {"personality": "agitator", "order": 1, "is_obliged": True},
    {"personality": "paranoid", "order": 2, "is_obliged": True},
    {"personality": "clown", "order": 3, "is_obliged": True},
    {"personality": "strategist", "order": 4, "is_obliged": False},
    {"personality": "observer", "order": 5, "is_obliged": False},
]

# Personnalité absente du tableau : parle en dernier, sans obligation.
DEFAULT_RULE = {"order": 99, "is_obliged": False}


def _rule_for(agent: Agent) -> dict:
    """Retrouve la ligne du tableau correspondant à la personnalité de l'agent."""
    for rule in personalities:
        if agent.personality_key == rule["personality"]:
            return rule
    return DEFAULT_RULE


async def public_conversation(
    agents: list[Agent],
    memory: MemoryManager,
    max_messages: int = MAX_PUBLIC_MESSAGES,
    failures: Optional[list[tuple[int, str]]] = None,
    on_message: Optional[Callable[[str, str], Awaitable[None]]] = None,
    on_failure: Optional[Callable[[str], Awaitable[None]]] = None,
) -> list[tuple[str, str]]:
    """Phase de conversation publique entre les agents IA (l'humain n'est pas dans `agents`).

    Les agents parlent à tour de rôle dans l'ordre des personnalités, jusqu'à max_messages au total.
    Les personnalités non obligées peuvent passer leur tour.
    Chaque message est enregistré tout de suite dans la mémoire, pour que le suivant le voie,
    et transmis immédiatement au callback `on_message` s'il est fourni (affichage au fil de l'eau).

    Renvoie la liste des messages (id_joueur, texte), dans l'ordre, pour l'affichage.
    failures reçoit (position dans les messages, id) pour chaque agent dont l'IA n'a pas répondu :
    il ne reparle plus de cette discussion (une seule annonce, pas d'attente inutile).
    """
    speakers = sorted(agents, key=lambda agent: _rule_for(agent)["order"])
    said: list[tuple[str, str]] = []
    failed: set[str] = set()

    while len(said) < max_messages:
        said_this_round = 0
        for agent in speakers:
            if len(said) >= max_messages:
                break
            if agent.player_id in failed:
                continue
            try:
                text = await agent.speak_public(optional=not _rule_for(agent)["is_obliged"])
            except Exception:
                # Filet de sécurité : si le LLM échoue, l'agent ne parle pas et la partie continue.
                logger.exception("%s n'a pas pu parler", agent.player_id)
                failed.add(agent.player_id)
                if failures is not None:
                    failures.append((len(said), agent.player_id))
                if on_failure is not None:
                    await on_failure(agent.player_id)
                continue
            if text is None:
                logger.info("%s passe son tour", agent.player_id)
                continue
            memory.add_public(EventType.PUBLIC_MESSAGE, agent.player_id, text)
            said.append((agent.player_id, text))
            if on_message is not None:
                await on_message(agent.player_id, text)
            said_this_round += 1
        if said_this_round == 0:
            break  # tout le monde a passé (ou échoué) : la discussion est finie

    return said


# Conversation privée

def choose_agent_for_human(agents: list[Agent], human_id: str, memory: MemoryManager) -> Agent:
    """Choisit l'agent qui va proposer une conversation privée à l'humain (quand l'humain n'a choisi personne).

    Priorité aux agents qui n'ont jamais discuté en privé avec l'humain ;
    parmi eux, la personnalité la plus bavarde (ordre du tableau).
    Les agents morts restent candidats. Le rôle n'entre pas en compte : ce serait un indice pour l'humain.
    """
    if not agents:
        raise ValueError("Aucun agent disponible pour une conversation privée")
    already_talked = memory.private_partners(human_id)
    candidates = [a for a in agents if a.player_id not in already_talked] or agents
    return min(candidates, key=lambda agent: _rule_for(agent)["order"])


def _check_partners(human_id: str, partners: list[Agent]) -> None:
    if not 1 <= len(partners) <= 2:
        raise ValueError(f"Une conversation privée se fait avec 1 ou 2 agents, pas {len(partners)}")
    if any(agent.player_id == human_id for agent in partners):
        raise ValueError("L'humain ne peut pas être son propre interlocuteur")


async def private_replies(human_id: str, partners: list[Agent], memory: MemoryManager,
                          opening: bool = False, failures: Optional[list[str]] = None) -> list[tuple[str, str]]:
    """Réponses des agents du salon privé de l'humain. Les agents répondent en même temps,
    à partir du même contexte ; les réponses sont enregistrées ensuite, dans l'ordre des partenaires.
    opening=True : les agents ouvrent la conversation (l'humain n'a encore rien dit).
    Un agent en échec ne répond pas, les autres répondent quand même ; failures reçoit son id."""
    participants = {human_id} | {agent.player_id for agent in partners}

    async def ask(agent: Agent) -> str | None:
        # speak_private attend des identifiants et récupère les noms lui-même
        others = sorted(participants - {agent.player_id})
        try:
            if opening:
                return await agent.speak_private(others, opening=True)
            return await agent.speak_private(others)
        except Exception:
            logger.exception("%s n'a pas pu répondre en privé", agent.player_id)
            return None

    texts = await asyncio.gather(*(ask(agent) for agent in partners))
    replies = []
    for agent, text in zip(partners, texts):
        if text is None:
            if failures is not None:
                failures.append(agent.player_id)
            continue
        memory.add_private(EventType.PRIVATE_SUMMARY, agent.player_id, text, participants)
        replies.append((agent.player_id, text))
    return replies


async def start_private_conversation(human_id: str, partners: list[Agent], memory: MemoryManager,
                                     agent_speaks_first: bool = False,
                                     failures: Optional[list[str]] = None) -> list[tuple[str, str]]:
    """Ouvre une conversation privée entre l'humain et 1 ou 2 agents.

    Annonce publiquement que la conversation a lieu (sans son contenu).
    agent_speaks_first=True : l'agent ouvre la conversation (cas où l'humain n'a choisi personne).
    Renvoie les messages des agents (id_joueur, texte), vide si l'humain parle en premier.
    """
    _check_partners(human_id, partners)
    memory.add_meeting([human_id] + [agent.player_id for agent in partners])
    if agent_speaks_first:
        return await private_replies(human_id, partners, memory, opening=True, failures=failures)
    return []
