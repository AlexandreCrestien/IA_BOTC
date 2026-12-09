import asyncio
from unittest.mock import MagicMock

import pytest

import backend.ai.agent as agent_module
import backend.ai.llm_client as llm_client

from backend.models import Role, Team, Phase
from backend.rules import Assignment, get_role
from backend.ai.prompt_loader import PromptLoader
from backend.ai.agent import NOBODY, PASS, Agent, AgentFactory, create_all_agents
from backend.ai.memory_manager import MemoryManager


@pytest.fixture
def fake_skills_env(tmp_path):
    """
    Crée un environnement de skills factice isolé pour tester la factory sans toucher aux fichiers.
    """
    skills_dir = tmp_path / "skills"
    roles_dir = skills_dir / "roles"
    personalities_dir = skills_dir / "personalities"

    roles_dir.mkdir(parents=True)
    personalities_dir.mkdir(parents=True)

    (skills_dir / "general_rules.md").write_text("Règles générales et consignes de sécurité", encoding="utf-8")
    (roles_dir / "watchman.md").write_text("Description du rôle Watchman : protège un joueur.", encoding="utf-8")
    (personalities_dir / "paranoid.md").write_text("Personnalité Parano : tu te méfies de tout le monde.", encoding="utf-8")

    return skills_dir


@pytest.fixture
def mock_memory():
    """Mock du MemoryManager pour fournir les joueurs et le contexte."""
    memory = MagicMock(spec=MemoryManager)
    memory.player_ids = {"agent_1", "agent_2", "human_id"}
    memory.name_of.side_effect = lambda pid: pid
    memory.context_for.return_value = "Historique fictif de la partie."
    memory.name_of.side_effect = lambda player_id: player_id
    return memory


@pytest.fixture
def sample_role():
    """Un rôle valide."""
    return Role(name_FR="Veilleur", name_EN="watchman", team=Team.TOWNSFOLK, phase=Phase.NIGHT,
                description="Un protecteur nocturne.")

@pytest.fixture
def sample_personality():
    """Personnalité : nom du fichier skill."""
    return "paranoid"


def test_agent_properties(sample_role, mock_memory):
    """Vérifie que les propriétés de l'Agent restituent correctement les infos."""
    agent = Agent("j1", "mAIsie", sample_role, "paranoid", mock_memory, "Prompt système de test")

    assert agent.player_id == "j1"
    assert agent.name == "mAIsie"
    assert agent.role_name == "Veilleur"
    assert agent.personality_key == "paranoid"
    assert "agent_1" in agent._build_system_prompt()


def test_agent_factory_creates_agent_successfully(fake_skills_env, sample_role, sample_personality, mock_memory):
    """Vérifie que l'AgentFactory assemble parfaitement le tout."""
    loader = PromptLoader(base_dir=fake_skills_env)
    factory = AgentFactory(prompt_loader=loader)

    agent = factory.create_agent(
        agent_id="agent_1",
        name="IAn",
        role=sample_role,
        personality_key=sample_personality,
        memory=mock_memory
    )

    assert isinstance(agent, Agent)
    assert agent.name == "IAn"
    assert agent.role_name == "Veilleur"
    assert agent.personality_key == "paranoid"

    assert "IAn" in agent.system_prompt
    assert "Règles générales" in agent.system_prompt
    assert "Description du rôle Watchman" in agent.system_prompt
    assert "Personnalité Parano" in agent.system_prompt


def test_create_all_agents_excludes_human(fake_skills_env, sample_role, sample_personality, mock_memory):
    """Vérifie que create_all_agents génère les bons agents IA tout en excluant le joueur humain."""
    loader = PromptLoader(base_dir=fake_skills_env)
    
    assignments = {
        "human_id": Assignment("Humain", sample_role, None),
        "agent_1": Assignment("IAn", sample_role, sample_personality),
        "agent_2": Assignment("dIAna", sample_role, sample_personality)
    }

    agents = create_all_agents(
        assignments=assignments,
        memory=mock_memory,
        human_id="human_id",
        prompt_loader=loader
    )

    assert "human_id" not in agents
    assert "agent_1" in agents
    assert "agent_2" in agents
    assert isinstance(agents["agent_1"], Agent)
    assert agents["agent_1"].name == "IAn"


# TEST D'INTÉGRATION

def test_agent_factory_real_integration(mock_memory):
    """
    Test d'intégration réel : vérifie que l'AgentFactory fonctionne avec le vrai PromptLoader (pointant sur le vrai dossier /skills) et valide les vrais objets Pydantic.
    """
    factory = AgentFactory()

    agent = factory.create_agent(
        agent_id="player_01",
        name="dIAna",
        role=get_role("watchman"),
        personality_key="paranoid",
        memory=mock_memory
    )

    assert isinstance(agent, Agent)
    assert agent.name == "dIAna"
    assert agent.role_name == "Veilleur"
    assert agent.personality_key == "paranoid"

    assert len(agent.system_prompt) > 0
    assert "dIAna" in agent.system_prompt
    assert "veilleur" in agent.system_prompt.lower()

# --- Actions de l'agent avec un faux LLM ------------------------------------

@pytest.fixture
def fake_llm(monkeypatch):
    """Remplace le LLM par des réponses préparées, renvoyées dans l'ordre. Aucun appel réseau.
    fake_llm.calls : les messages reçus à chaque appel."""
    class FakeLLM:
        def __init__(self):
            self.replies: list[str] = []
            self.calls: list[list[dict]] = []

        async def __call__(self, profile, messages, **kwargs):
            self.calls.append(messages)
            return self.replies.pop(0)

    fake = FakeLLM()
    monkeypatch.setattr(llm_client, "ask_llm", fake)     # utilisé par ask_llm_json
    monkeypatch.setattr(agent_module, "ask_llm", fake)  # utilisé par speak_public / speak_private
    return fake


@pytest.fixture
def agent(sample_role):
    memory = MemoryManager(["ana", "bruno", "carla"])
    return Agent("ana", "ana", sample_role, "agitator", memory, "prompt")


def test_night_action_returns_legal_target(agent, fake_llm):
    fake_llm.replies = ['{"cibles": ["bruno"], "raison": "x"}']
    assert asyncio.run(agent.night_action(["bruno", "carla"])) == ["bruno"]


def test_night_action_instruction_shows_json_example(agent, fake_llm):
    """Régression : les accolades de l'exemple JSON faisaient planter la f-string."""
    fake_llm.replies = ['{"cibles": ["bruno"], "raison": "x"}']
    asyncio.run(agent.night_action(["bruno", "carla"]))
    assert '{"cibles": ["nom", ...]' in fake_llm.calls[0][-1]["content"]


def test_night_action_retries_after_illegal_target(agent, fake_llm):
    fake_llm.replies = ['{"cibles": ["zoe"], "raison": "x"}', '{"cibles": ["carla"], "raison": "x"}']
    assert asyncio.run(agent.night_action(["bruno", "carla"])) == ["carla"]
    assert "n'est pas un choix possible" in fake_llm.calls[1][-1]["content"]


def test_night_action_retries_after_wrong_number_of_targets(agent, fake_llm):
    fake_llm.replies = ['{"cibles": ["bruno"], "raison": "x"}', '{"cibles": ["bruno", "carla"], "raison": "x"}']
    assert asyncio.run(agent.night_action(["bruno", "carla"], number_of_targets=2)) == ["bruno", "carla"]
    assert "exactement 2" in fake_llm.calls[1][-1]["content"]


def test_night_action_gives_up_after_two_failures(agent, fake_llm):
    fake_llm.replies = ["nope", "nope"]
    with pytest.raises(ValueError, match="Pas de JSON valide"):
        asyncio.run(agent.night_action(["bruno", "carla"]))


def test_night_action_without_options_raises(agent, fake_llm):
    with pytest.raises(ValueError, match="Aucune option"):
        asyncio.run(agent.night_action([]))
    assert fake_llm.calls == []  # aucun appel inutile


def test_vote_for_player(agent, fake_llm):
    fake_llm.replies = ['{"cible": "carla", "raison": "x"}']
    assert asyncio.run(agent.vote(["bruno", "carla"])) == "carla"
    assert '{"cible": "nom"' in fake_llm.calls[0][-1]["content"]


def test_vote_for_nobody_returns_none(agent, fake_llm):
    fake_llm.replies = [f'{{"cible": "{NOBODY}", "raison": "x"}}']
    assert asyncio.run(agent.vote(["bruno", "carla"])) is None


def test_vote_retries_after_illegal_target(agent, fake_llm):
    fake_llm.replies = ['{"cible": "zoe", "raison": "x"}', '{"cible": "bruno", "raison": "x"}']
    assert asyncio.run(agent.vote(["bruno", "carla"])) == "bruno"


@pytest.mark.parametrize("reply", [PASS, "passe", "PASSE.", "  Passe  ", "**PASSE**", "« Passe »", "Passe !"])
def test_optional_speaker_can_pass(agent, fake_llm, reply):
    fake_llm.replies = [reply]
    assert asyncio.run(agent.speak_public(optional=True)) is None
    assert PASS in fake_llm.calls[0][-1]["content"]


def test_obliged_speaker_is_not_offered_to_pass(agent, fake_llm):
    fake_llm.replies = ["Je soupçonne bruno."]
    assert asyncio.run(agent.speak_public()) == "Je soupçonne bruno."
    assert PASS not in fake_llm.calls[0][-1]["content"]


def test_optional_speaker_message_is_kept(agent, fake_llm):
    fake_llm.replies = ["Je passe mon tour de garde, mais bruno ment."]
    assert asyncio.run(agent.speak_public(optional=True)) == "Je passe mon tour de garde, mais bruno ment."


def test_speak_private_mentions_partners(agent, fake_llm):
    fake_llm.replies = ["Salut !"]
    assert asyncio.run(agent.speak_private(["bruno"])) == "Salut !"
    assert "conversation privée avec bruno" in fake_llm.calls[0][-1]["content"]


def test_create_all_agents_requires_human(fake_skills_env, sample_role, sample_personality, mock_memory):
    with pytest.raises(ValueError, match="humain"):
        create_all_agents({"agent_1": Assignment("IAn", sample_role, sample_personality)},
                          mock_memory, human_id="human_id",
                          prompt_loader=PromptLoader(base_dir=fake_skills_env))


# --- Noms affichés dans les prompts ------------------------------------------------

@pytest.fixture
def named_agent(sample_role):
    memory = MemoryManager(["p1", "p2", "p3"], names={"p1": "Ana", "p2": "Bruno", "p3": "Carla"})
    return Agent("p1", "Ana", sample_role, "agitator", memory, "prompt")


def test_system_prompt_lists_player_names(named_agent, fake_llm):
    fake_llm.replies = ["Salut."]
    asyncio.run(named_agent.speak_public())
    system = fake_llm.calls[0][0]["content"]
    assert "Joueurs présents dans la partie : Ana, Bruno, Carla." in system
    assert "p2" not in system


def test_speak_private_uses_partner_names(named_agent, fake_llm):
    fake_llm.replies = ["Salut !"]
    asyncio.run(named_agent.speak_private(["p2", "p3"]))
    assert "conversation privée avec Bruno, Carla" in fake_llm.calls[0][-1]["content"]


def test_optional_instruction_says_passing_is_normal(agent, fake_llm):
    fake_llm.replies = [PASS]
    asyncio.run(agent.speak_public(optional=True))
    assert "passer ton tour est un choix normal" in fake_llm.calls[0][-1]["content"]


def test_long_message_starting_with_passe_is_kept(agent, fake_llm):
    fake_llm.replies = ["Passe-moi le relais : bruno ment."]
    assert asyncio.run(agent.speak_public(optional=True)) == "Passe-moi le relais : bruno ment."


# --- Modèle qui a écrit la réponse (signalements des joueurs) -------------------------------------

def _response(content, model, hidden=None):
    from types import SimpleNamespace
    response = SimpleNamespace(model=model, usage=SimpleNamespace(total_tokens=1),
                               choices=[SimpleNamespace(message=SimpleNamespace(content=content))])
    if hidden is not None:
        response._hidden_params = hidden
    return response


@pytest.mark.parametrize("hidden, expected", [
    # Après une bascule, le modèle configuré qui a vraiment répondu (tel qu'écrit dans PROFILES)
    ({"litellm_model_name": "groq/openai/gpt-oss-20b"}, "groq/openai/gpt-oss-20b"),
    (None, "gpt-oss-20b"),  # sans information du routeur : le nom renvoyé par le fournisseur
])
def test_ask_llm_returns_the_text_with_the_model_that_answered(monkeypatch, hidden, expected):
    async def fake_acompletion(model, messages, **kwargs):
        return _response("Bonsoir.", "gpt-oss-20b", hidden)

    monkeypatch.setattr(llm_client.router, "acompletion", fake_acompletion)
    monkeypatch.setattr(llm_client, "CALL_PAUSE_SECONDS", 0)
    text = asyncio.run(llm_client.ask_llm("fast", [{"role": "user", "content": "?"}]))
    assert text == "Bonsoir." and isinstance(text, str)
    assert text.model == expected


# --- Résumé du jour et vote, en un seul appel ---------------------------------------------------

def day_reply(cible="bruno", score=4, resume="Bruno accuse sans preuve.", extra=None):
    suspicions = {"bruno": {"score": score, "raison": "accuse sans preuve"},
                  "carla": {"score": 2, "raison": "discrète"}}
    suspicions.update(extra or {})
    import json
    return json.dumps({"resume": resume, "suspicions": suspicions, "cible": cible, "raison": "le plus suspect"})


def test_summarize_and_vote_returns_the_summary_with_suspicions_and_the_vote(agent, fake_llm):
    fake_llm.replies = [day_reply()]
    text, target = asyncio.run(agent.summarize_and_vote(["bruno", "carla"], ["bruno", "carla"], turn=2))
    assert target == "bruno"
    assert text.startswith("[Résumé jour 2] Bruno accuse sans preuve.")
    assert "bruno (4/5 : accuse sans preuve)" in text and "carla (2/5 : discrète)" in text


def test_summarize_and_vote_ignores_suspicions_on_players_who_are_not_alive(agent, fake_llm):
    fake_llm.replies = [day_reply(extra={"zoé": {"score": 5, "raison": "inventée"}})]
    text, _ = asyncio.run(agent.summarize_and_vote(["bruno", "carla"], ["bruno", "carla"], turn=2))
    assert "zoé" not in text


def test_summarize_and_vote_for_nobody_returns_none(agent, fake_llm):
    fake_llm.replies = [day_reply(cible=NOBODY)]
    _, target = asyncio.run(agent.summarize_and_vote(["bruno", "carla"], ["bruno", "carla"], turn=2))
    assert target is None


@pytest.mark.parametrize("bad", [day_reply(cible="zoé"), day_reply(score=7), day_reply(score=0)])
def test_summarize_and_vote_asks_again_after_an_illegal_answer(agent, fake_llm, bad):
    """Cible hors des options, ou soupçon hors de 1 à 5 : redemandé, comme un vote seul."""
    fake_llm.replies = [bad, day_reply()]
    _, target = asyncio.run(agent.summarize_and_vote(["bruno", "carla"], ["bruno", "carla"], turn=2))
    assert target == "bruno" and len(fake_llm.calls) == 2


def test_summarize_and_vote_gives_up_after_two_illegal_answers(agent, fake_llm):
    fake_llm.replies = [day_reply(cible="zoé"), day_reply(cible="zoé")]
    with pytest.raises(ValueError):
        asyncio.run(agent.summarize_and_vote(["bruno", "carla"], ["bruno", "carla"], turn=2))


# --- llm_client : réponse vide, pause par fournisseur, simulation ------------------------------------

@pytest.fixture
def no_pause(monkeypatch):
    """Pauses du client LLM enregistrées au lieu d'être attendues."""
    pauses = []

    async def fake_sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(llm_client, "_next_allowed_at", {})
    monkeypatch.setattr(llm_client.asyncio, "sleep", fake_sleep)
    return pauses


def scripted_router(monkeypatch, contents, model="gemini/gemini-3.1-flash-lite"):
    """Le Router renvoie ces contenus l'un après l'autre ; renvoie la liste des arguments reçus."""
    received = []

    async def fake_acompletion(model_name=None, messages=None, **kwargs):
        received.append(kwargs)
        return _response(contents.pop(0), "x", {"litellm_model_name": model})

    monkeypatch.setattr(llm_client.router, "acompletion",
                        lambda model, messages, **kw: fake_acompletion(model, messages, **kw))
    return received


def test_empty_answer_is_asked_again_once(monkeypatch, no_pause):
    received = scripted_router(monkeypatch, ["", "Bonsoir."])
    text = asyncio.run(llm_client.ask_llm("fast", [{"role": "user", "content": "?"}], max_tokens=200))
    assert text == "Bonsoir." and len(received) == 2
    assert all("_empty_retry" not in kw for kw in received)  # paramètre interne, jamais envoyé au fournisseur
    assert all(kw.get("max_tokens") == 200 for kw in received)  # le nouvel essai garde les mêmes paramètres


def test_two_empty_answers_raise(monkeypatch, no_pause):
    received = scripted_router(monkeypatch, ["", ""])
    with pytest.raises(ValueError):
        asyncio.run(llm_client.ask_llm("fast", [{"role": "user", "content": "?"}]))
    assert len(received) == 2  # pas de troisième essai


@pytest.mark.parametrize("model, interval", [
    ("gemini/gemini-3.1-flash-lite", 4.0), ("groq/openai/gpt-oss-20b", 2.0),
    ("openrouter/deepseek/deepseek-v4.1-flash-1017", 3.0), ("inconnu/modele", 4.0),
])
def test_pause_depends_on_the_provider(model, interval):
    assert llm_client._min_interval_for(model) == interval


def test_pause_after_a_call_deducts_the_network_time(monkeypatch, no_pause):
    """Le temps passé à attendre le fournisseur compte dans l'intervalle avant l'appel suivant (0 s après un appel seul)."""
    scripted_router(monkeypatch, ["Bonsoir.", "Encore."], model="groq/openai/gpt-oss-20b")
    now = [10.0]
    monkeypatch.setattr(llm_client.time, "monotonic", lambda: now[0])
    asyncio.run(llm_client.ask_llm("fast", [{"role": "user", "content": "?"}]))
    assert no_pause == []  # aucune attente bloquante après le premier appel
    now[0] = 10.5  # 0,5 s écoulé depuis le début du premier appel
    asyncio.run(llm_client.ask_llm("fast", [{"role": "user", "content": "?"}]))
    assert no_pause == [1.5]  # 2 s pour Groq - 0,5 s déjà écoulés


def test_simulation_answers_the_summary_and_vote_schema(monkeypatch, no_pause):
    """Mode simulation (SIMULATE_LLM=1) : une réponse valide pour le schéma fusionné, cible parmi les options."""
    from backend.ai.agent import DaySummaryAndVote
    monkeypatch.setattr(llm_client, "SIMULATE_LLM", True)
    result = asyncio.run(llm_client.ask_llm_json("capable", [], DaySummaryAndVote,
                                                 context={"options": ["bruno", "carla", NOBODY]}))
    assert result.cible in ["bruno", "carla", NOBODY] and result.resume
