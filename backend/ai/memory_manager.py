from typing import Optional

from backend.models import EventType, GameEvent, Phase

Event = GameEvent  # le modèle d'événement vit dans backend.models

game_master = "game_master"


class MemoryManager:
    """Mémoire des événements visibles par les IA.
    L'horloge (tour, phase) n'est pas ici : elle vient toujours de GameState."""

    def __init__(self, player_ids: list[str], names: Optional[dict[str, str]] = None):
        duplicates = sorted({p for p in player_ids if player_ids.count(p) > 1})
        if duplicates:
            raise ValueError(f"Identifiants de joueurs en double : {duplicates}")
        if game_master in player_ids:
            raise ValueError(f"'{game_master}' est réservé au Maître du Jeu, pas à un joueur")
        if names is not None and set(names) != set(player_ids):
            raise ValueError("names doit contenir exactement les identifiants des joueurs")
        self.player_ids = frozenset(player_ids)
        # Noms affichés aux IA ; sans dictionnaire, on affiche les identifiants.
        self._names = dict(names) if names is not None else {p: p for p in player_ids}
        self._events: list[Event] = []
        # Conversations privées annoncées : (tour, participants). Sert à varier les duos d'agents.
        self._meetings: list[tuple[int, frozenset[str]]] = []
        # Moment courant, fixé par l'orchestrateur via set_moment (il vient de GameState).
        self.turn = 1
        self.phase = Phase.NIGHT

    def name_of(self, player_id: str) -> str:
        return self._names[player_id]

    def set_moment(self, turn: int, phase: Phase) -> None:
        """Appelé par l'orchestrateur à chaque changement de phase. Ne calcule rien."""
        self.turn = turn
        self.phase = phase

    def _check_readers(self, visible_to: frozenset[str] | None) -> None:
        if visible_to is None:
            return
        if not visible_to:
            raise ValueError("Un événement doit être visible par au moins un joueur")
        unknown = visible_to - self.player_ids
        if unknown:
            raise ValueError(f"Joueurs inconnus dans visible_to : {sorted(unknown)}")

    def _check_author(self, author: str) -> None:
        if author != game_master and author not in self.player_ids:
            raise ValueError(f"Auteur inconnu : {author}")

    def add_event(self, type: EventType, author: str, content: str, visible_to: set[str] | None) -> Event:
        """Valide et enregistre un événement au moment actuel de la partie.

        Si l'auteur est un joueur, il est ajouté automatiquement aux lecteurs."""
        self._check_author(author)
        if visible_to is not None:
            visible_to = frozenset(visible_to)
            self._check_readers(visible_to)
            if author != game_master:
                visible_to = visible_to | {author}
        event = Event(turn=self.turn, phase=self.phase, type=type,
                      author_id=None if author == game_master else author,
                      content=content, visible_to=visible_to)
        self._events.append(event)
        return event

    def add_public(self, type: EventType, author: str, content: str) -> Event:
        """Visible par tous : annonce, mort, salon public, vote, « A et B ont discuté »."""
        return self.add_event(type, author, content, visible_to=None)

    def add_private(self, type: EventType, author: str, content: str, participants: set[str]) -> Event:
        """Visible par un groupe : résumé de conversation privée, alliés entre démons."""
        return self.add_event(type, author, content, visible_to=participants)

    def add_meeting(self, participants: list[str]) -> Event:
        """Annonce publique d'une conversation privée (sans son contenu), et trace de ses participants."""
        unknown = set(participants) - self.player_ids
        if unknown:
            raise ValueError(f"Joueurs inconnus dans la conversation : {sorted(unknown)}")
        self._meetings.append((self.turn, frozenset(participants)))
        names = ", ".join(self.name_of(p) for p in participants)
        return self.add_public(EventType.PRIVATE_MEETING, game_master, f"Conversation privée entre {names}.")

    def meetings(self) -> list[tuple[int, frozenset[str]]]:
        """Conversations privées annoncées depuis le début : (tour, participants), dans l'ordre."""
        return list(self._meetings)

    def add_personal(self, type: EventType, author: str, content: str, player: str) -> Event:
        """Visible par un seul joueur : action de nuit, information de nuit, rôle."""
        return self.add_event(type, author, content, visible_to={player})

    def events_for(self, player: str) -> list[Event]:
        """Seule façon de lire la mémoire : les événements que ce joueur a le droit de voir, dans l'ordre."""
        if player not in self.player_ids:
            raise ValueError(f"Joueur inconnu : {player}")
        return [e for e in self._events if e.visible_to is None or player in e.visible_to]

    def private_partners(self, player: str) -> set[str]:
        """Les joueurs avec qui ce joueur a déjà eu une conversation privée."""
        partners = set()
        for e in self.events_for(player):
            if e.type == EventType.PRIVATE_SUMMARY:
                partners |= e.visible_to - {player}
        return partners

    def _format_event(self, player: str, e: Event) -> str:
        """Formate un événement en une ligne pour le prompt de l'agent."""
        moment = f"{'Nuit' if e.phase == Phase.NIGHT else 'Jour'} {e.turn}"
        if e.visible_to is None:
            channel = "public"
        elif e.visible_to == frozenset({player}):
            channel = "personnel"
        else:
            others = sorted(self.name_of(p) for p in e.visible_to - {player})
            channel = f"privé avec {', '.join(others)}"
        if e.author_id is None:
            author = "Maître du Jeu"
        elif e.author_id == player:
            author = "Toi"
        else:
            author = self.name_of(e.author_id)
        return f"[{moment}] ({channel}) {author} : {e.content}"

    def context_for(self, player: str) -> str:
        """Texte à injecter dans le prompt de l'agent : tout ce que ce joueur sait, en français.
        Les messages publics des tours déjà résumés (DAILY_OPINION présent) sont omis pour alléger le contexte ;
        les messages publics non résumés vieux de 2 tours ou plus (ex. agents morts qui ne résument plus)
        sont également écartés afin de borner la taille du prompt."""
        events = self.events_for(player)

        # Tours pour lesquels ce joueur a produit un résumé de journée
        summarized_turns = {
            e.turn for e in events if e.type == EventType.DAILY_OPINION
        }
        oldest_kept_public_turn = self.turn - 1

        lines = []
        for e in events:
            # Messages publics d'un tour déjà résumé → remplacés par le DAILY_OPINION
            if e.type == EventType.PUBLIC_MESSAGE and (
                e.turn in summarized_turns or e.turn < oldest_kept_public_turn
            ):
                continue
            lines.append(self._format_event(player, e))

        return "\n".join(lines) if lines else "Aucun événement pour l'instant."
