"""Le Valet vote après son maître, et seulement si celui-ci a voté : aucun vote à annuler,
donc aucune mention qui révélerait son rôle, et pas d'appel LLM inutile."""
import asyncio

from backend.ai.memory_manager import MemoryManager
from backend.engine.turn import _collect_votes
from backend.models import GameState, Phase, Player
from backend.rules import get_role

NAMES = {"h": "Alex", "a": "Ada", "b": "Bob", "c": "Cléo", "v": "Val"}
ROLES = {"h": "medium", "a": "reaper", "b": "apothecary", "c": "watchman", "v": "valet"}


def game(master="a", human_role="medium", phase=Phase.DISCUSSION):
    roles = dict(ROLES, h=human_role)
    if human_role == "valet":
        roles["v"] = "inquisitor"
    players = []
    for pid in NAMES:
        links = {"master": master} if roles[pid] == "valet" else {}
        players.append(Player(id=pid, name=NAMES[pid], role=get_role(roles[pid]), links=links))
    return GameState(turn=2, phase=phase, players=tuple(players))


def states(master="a", human_role="medium"):
    """Retourne (discussion=Phase.DISCUSSION, day_state=Phase.VOTE) pour _collect_votes."""
    discussion = game(master=master, human_role=human_role, phase=Phase.DISCUSSION)
    day_state = game(master=master, human_role=human_role, phase=Phase.VOTE)
    return discussion, day_state


def memory():
    return MemoryManager(list(NAMES), names=NAMES)


class Agent:
    def __init__(self, pid, choice, calls):
        self.player_id, self.choice, self.calls = pid, choice, calls

    @property
    def name(self):
        return NAMES[self.player_id]

    async def vote(self, options):
        self.calls.append(self.player_id)
        return self.choice

    async def summarize_and_vote(self, alive_names, vote_options, turn):
        self.calls.append(self.player_id)
        return "Simulé.", self.choice

    async def summarize_day(self, alive_names, turn):
        self.calls.append(f"résumé {self.player_id}")
        if self.choice == "panne":
            raise RuntimeError("tous les modèles ont échoué")
        return f"[Résumé jour {turn}] avis de {self.name}"


class Human:
    def __init__(self, choice=None):
        self.choice, self.asked, self.blocked_by = choice, False, None

    async def vote(self, state, player_id):
        self.asked = True
        return self.choice

    async def show_valet_blocked(self, state, master_id):
        self.blocked_by = master_id

    async def show_agent_unavailable(self, state, agent_id, step):
        pass


def agents(choices, calls):
    return {pid: Agent(pid, choice, calls) for pid, choice in choices.items()}


def test_blocked_ai_valet_does_not_vote_but_writes_his_daily_summary():
    """Son maître s'abstient : pas d'appel de vote pour le Valet, seulement son résumé du jour (soupçons)."""
    from backend.models import EventType
    calls, mem = [], memory()
    discussion, day_state = states()
    votes, failures = asyncio.run(_collect_votes(discussion, day_state,
                                                 agents({"a": None, "b": "Cléo", "c": "Bob", "v": "Cléo"}, calls),
                                                 "h", Human(), mem))
    assert votes["v"] is None
    assert "v" not in calls and "résumé v" in calls  # aucun vote demandé, mais le résumé oui
    opinions = [e.content for e in mem.events_for("v") if e.type == EventType.DAILY_OPINION]
    assert opinions == ["[Résumé jour 2] avis de Val"]
    assert failures == []


def test_blocked_ai_valet_whose_summary_fails_just_has_no_summary():
    """Résumé en échec : la partie continue, sans message au joueur (ce n'est pas un vote)."""
    from backend.models import EventType
    calls, mem = [], memory()
    discussion, day_state = states()
    votes, failures = asyncio.run(_collect_votes(discussion, day_state,
                                                 agents({"a": None, "b": "Cléo", "c": "Bob", "v": "panne"}, calls),
                                                 "h", Human(), mem))
    assert votes["v"] is None and failures == []
    assert all(e.type != EventType.DAILY_OPINION for e in mem.events_for("v"))


def test_ai_valet_votes_after_his_master():
    calls = []
    discussion, day_state = states()
    votes, _ = asyncio.run(_collect_votes(discussion, day_state,
                                          agents({"a": "Cléo", "b": "Cléo", "c": "Bob", "v": "Cléo"}, calls),
                                          "h", Human(), memory()))
    assert votes["v"] == "c"
    assert calls[-1] == "v" and calls.index("a") < calls.index("v")


def test_ai_valet_whose_master_is_the_human_waits_for_the_human_vote():
    calls = []
    human = Human(choice="b")
    discussion, day_state = states(master="h")
    votes, _ = asyncio.run(_collect_votes(discussion, day_state,
                                          agents({"a": None, "b": None, "c": None, "v": "Bob"}, calls),
                                          "h", human, memory()))
    assert human.asked and votes["h"] == "b"
    assert votes["v"] == "b"


def test_human_valet_is_told_privately_and_not_asked_when_his_master_abstains():
    human = Human(choice="a")
    discussion, day_state = states(human_role="valet")
    votes, _ = asyncio.run(_collect_votes(discussion, day_state,
                                          agents({"a": None, "b": None, "c": None, "v": None}, []),
                                          "h", human, memory()))
    assert not human.asked
    assert human.blocked_by == "a"
    assert votes["h"] is None


def test_human_valet_votes_when_his_master_voted():
    human = Human(choice="a")
    discussion, day_state = states(human_role="valet", master="b")
    votes, _ = asyncio.run(_collect_votes(discussion, day_state,
                                          agents({"a": None, "b": "Ada", "c": None, "v": None}, []),
                                          "h", human, memory()))
    assert human.asked and votes["h"] == "a"


def test_ai_valet_also_writes_his_daily_summary():
    """Le Valet vote après son maître, mais comme les autres agents : résumé du jour et vote en un seul appel."""
    from backend.models import EventType
    calls, mem = [], memory()
    discussion, day_state = states()
    asyncio.run(_collect_votes(discussion, day_state, agents({"a": "Cléo", "b": "Cléo", "c": "Bob", "v": "Cléo"}, calls),
                               "h", Human(), mem))
    assert [e.type for e in mem.events_for("v") if e.type == EventType.DAILY_OPINION] == [EventType.DAILY_OPINION]
