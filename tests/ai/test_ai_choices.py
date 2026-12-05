import asyncio

import pytest

from backend.ai.choices import (
    collect_ai_night_choices,
    collect_ai_votes,
)
from backend.engine.setup import check_unique_names
from backend.models import GameState, Phase, Player
from backend.rules import get_role

NAMES = {"a": "Ada", "b": "Bob", "c": "Cléo", "d": "Dan", "e": "Eva", "f": "Fay"}
ROLES = {"a": "reaper", "b": "apothecary", "c": "watchman", "d": "medium", "e": "inquisitor", "f": "valet"}


def night_game() -> GameState:
    players = tuple(Player(id=pid, name=NAMES[pid], role=get_role(ROLES[pid])) for pid in NAMES)
    return GameState(turn=2, phase=Phase.NIGHT, players=players)


class FakeAgent:
    def __init__(self, pid, night=None, vote=None, speak=None):
        self.player_id = pid
        self.personality_key = "observer"
        self.night_reply = night
        self.vote_reply = vote
        self.speak_reply = speak
        self.seen_options = None

    async def night_action(self, options, count=1, situation=""):
        self.seen_options = options
        if self.night_reply is None:
            raise RuntimeError("panne")
        return self.night_reply(options, count)

    async def vote(self, options):
        if self.vote_reply is None:
            raise RuntimeError("panne")
        return self.vote_reply(options)

    async def speak_public(self, optional=False):
        if self.speak_reply is None:
            return None
        return self.speak_reply()


def first_options(options, count):
    return list(options[:count])


def everyone(**kwargs):
    return {pid: FakeAgent(pid, **kwargs) for pid in NAMES}


def test_options_are_names_and_choice_is_an_id():
    agent = FakeAgent("a", night=first_options)
    choices = asyncio.run(collect_ai_night_choices(night_game(), {"a": agent}))
    assert "Ada" not in agent.seen_options
    assert "Bob" in agent.seen_options
    assert choices["a"] == ("b",)


def test_failing_night_agent_gives_empty_choice_and_is_reported():
    failures = []
    choices = asyncio.run(collect_ai_night_choices(night_game(), {"a": FakeAgent("a")}, failures=failures))
    assert choices["a"] == ()  # le moteur tirera un choix au hasard
    assert failures == ["a"]


def test_successful_night_choice_is_not_reported():
    failures = []
    asyncio.run(collect_ai_night_choices(night_game(), {"a": FakeAgent("a", night=first_options)}, failures=failures))
    assert failures == []


def test_vote_names_become_ids():
    votes = asyncio.run(collect_ai_votes(night_game(), everyone(vote=lambda options: "Cléo")))
    assert set(votes.values()) == {"c"}


def test_abstention_is_none():
    votes = asyncio.run(collect_ai_votes(night_game(), everyone(vote=lambda options: None)))
    assert all(target is None for target in votes.values())


def test_failing_voter_abstains_and_is_reported():
    failures = []
    agents = {"a": FakeAgent("a"), "b": FakeAgent("b", vote=lambda options: None)}
    votes = asyncio.run(collect_ai_votes(night_game(), agents, failures=failures))
    assert votes == {"a": None, "b": None}
    assert failures == ["a"]  # b s'abstient volontairement : ce n'est pas un échec


def test_duplicate_names_are_refused():
    with pytest.raises(ValueError):
        check_unique_names({"a": "Ada", "b": "Ada"})

def test_ai_vote_options_exclude_the_voter():
    seen = {}

    def remember(pid):
        def vote(options):
            seen[pid] = options
            return None
        return vote

    agents = {pid: FakeAgent(pid, vote=remember(pid)) for pid in NAMES}
    asyncio.run(collect_ai_votes(night_game(), agents))
    for pid, options in seen.items():
        assert NAMES[pid] not in options
        assert len(options) == len(NAMES) - 1


# --- Résumé du jour et vote, en un seul appel par agent vivant ----------------------------------------

from backend.ai.choices import collect_ai_summaries_and_votes  # noqa: E402
from backend.ai.memory_manager import MemoryManager  # noqa: E402
from backend.models import EventType  # noqa: E402


class DayAgent:
    """Agent du vote : summarize_and_vote s'il est vivant, vote seul s'il est mort (voix d'outre-tombe)."""
    def __init__(self, pid, target="Cléo", fails=False):
        self.player_id, self.name, self.target, self.fails = pid, NAMES[pid], target, fails
        self.calls = []

    async def summarize_and_vote(self, alive_names, vote_options, turn):
        self.calls.append(("summarize_and_vote", alive_names, vote_options))
        if self.fails:
            raise RuntimeError("panne")
        return f"[Résumé jour {turn}] avis de {self.name}", self.target

    async def vote(self, options):
        self.calls.append(("vote", options))
        return self.target


def day_states(dead=(), ghost_used=()):
    players = []
    for pid in NAMES:
        player = Player(id=pid, name=NAMES[pid], role=get_role(ROLES[pid]))
        if pid in dead:
            player = player.die()
            if pid in ghost_used:
                player = player.use_ghost_vote()
        players.append(player)
    discussion = GameState(turn=2, phase=Phase.DISCUSSION, players=tuple(players))
    return discussion, discussion.next_phase()


def day_memory():
    return MemoryManager(list(NAMES), names=NAMES)


def test_living_agents_summarize_and_vote_in_one_call():
    discussion, day = day_states()
    agents = {pid: DayAgent(pid) for pid in ("a", "b")}
    votes = asyncio.run(collect_ai_summaries_and_votes(discussion, day, agents, day_memory()))
    assert votes == {"a": "c", "b": "c"}
    method, alive_names, options = agents["a"].calls[0]
    assert len(agents["a"].calls) == 1 and method == "summarize_and_vote"
    assert "Ada" not in alive_names and "Bob" in alive_names  # soupçons sur les autres vivants seulement
    assert "Ada" not in options                                # jamais voter contre soi


def test_the_summary_goes_to_the_agent_own_memory_only():
    discussion, day = day_states()
    memory = day_memory()
    asyncio.run(collect_ai_summaries_and_votes(discussion, day, {"a": DayAgent("a")}, memory))
    opinions = [e for e in memory.events_for("a") if e.type == EventType.DAILY_OPINION]
    assert [e.content for e in opinions] == ["[Résumé jour 2] avis de Ada"]
    assert all(e.type != EventType.DAILY_OPINION for e in memory.events_for("b"))


def test_dead_agent_with_a_ghost_vote_only_votes():
    discussion, day = day_states(dead=("b",))
    agents = {"a": DayAgent("a"), "b": DayAgent("b")}
    memory = day_memory()
    votes = asyncio.run(collect_ai_summaries_and_votes(discussion, day, agents, memory))
    assert votes["b"] == "c"
    assert [c[0] for c in agents["b"].calls] == ["vote"]  # pas de résumé pour un mort
    assert all(e.type != EventType.DAILY_OPINION for e in memory.events_for("b"))


def test_dead_agent_without_ghost_vote_is_not_asked():
    discussion, day = day_states(dead=("b",), ghost_used=("b",))
    agents = {"a": DayAgent("a"), "b": DayAgent("b")}
    votes = asyncio.run(collect_ai_summaries_and_votes(discussion, day, agents, day_memory()))
    assert "b" not in votes and agents["b"].calls == []


def test_failing_agent_abstains_is_reported_and_keeps_no_summary():
    discussion, day = day_states()
    failures = []
    memory = day_memory()
    agents = {"a": DayAgent("a", fails=True), "b": DayAgent("b", target=None)}
    votes = asyncio.run(collect_ai_summaries_and_votes(discussion, day, agents, memory, failures=failures))
    assert votes == {"a": None, "b": None}
    assert failures == ["a"]  # b s'abstient volontairement : ce n'est pas un échec
    assert all(e.type != EventType.DAILY_OPINION for e in memory.events_for("a"))
