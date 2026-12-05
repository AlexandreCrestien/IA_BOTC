"""Partie réelle (vrais appels LLM) pour vérifier le suivi des coûts.
Limité à 2 tours pour ne pas consommer trop de quota.

Lancement depuis la racine : uv run scripts/test_costs_real.py
"""
import asyncio
import logging
import os
import random
import sys
from pathlib import Path

os.environ.setdefault("LITELLM_LOG", "ERROR")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# cost_tracker doit être importé AVANT llm_client pour enregistrer le callback
from backend.ai.cost_tracker import EUR_PER_USD, tracker  # noqa: E402

from backend.engine.config import AI_NAMES, PERSONALITY_NAMES  # noqa: E402
from backend.engine.human_port import AutoHumanPort             # noqa: E402
from backend.engine.setup import setup_game                     # noqa: E402
from backend.engine.turn import play_turn                       # noqa: E402
from backend.models import Alignment, EventType                  # noqa: E402

NAMES = {"h": "Testeur", **AI_NAMES}
HUMAN_ID = "h"
MAX_TURNS = 2
WINNER_LABELS = {Alignment.GOOD: "des Villageois", Alignment.EVIL: "des Démons"}
LITELLM_LOGGERS = ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy")


def label(state, player_id):
    return "personne" if player_id is None else state.player(player_id).name


async def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s : %(message)s")
    for name in LITELLM_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    print("\n=== Partie de test — suivi des coûts LLM ===")
    print(f"Profil de test : {MAX_TURNS} tour(s) maximum\n")

    rng = random.Random()
    state, agents, memory = setup_game(NAMES, HUMAN_ID, PERSONALITY_NAMES, rng)

    print("Rôles (visibles pour ce script, pas pour les IA) :")
    for player in state.players:
        print(f"  {player.name} : {player.role.name_FR}")

    already_shown = 0
    for _ in range(MAX_TURNS):
        snap_before = tracker.snapshot()
        current_turn = state.turn
        print(f"\n--- Tour {current_turn} (appels avant ce tour : {snap_before['total_calls']}) ---")

        result = await play_turn(state, rng, agents, memory, HUMAN_ID, AutoHumanPort())

        snap_after = tracker.snapshot()
        new_calls = snap_after["total_calls"] - snap_before["total_calls"]
        new_tokens = snap_after["total_tokens"] - snap_before["total_tokens"]
        print(f"  Appels LLM ce tour : {new_calls}  |  Tokens : {new_tokens:,}")

        messages = [e for e in memory.events_for(HUMAN_ID) if e.type == EventType.PUBLIC_MESSAGE]
        print("  Discussion :")
        for event in messages[already_shown:]:
            print(f"    {memory.name_of(event.author_id)} : {event.content[:120]}")
        already_shown = len(messages)

        # Affiche les résumés de journée (DAILY_OPINION) de chaque agent IA
        opinions_this_turn = [
            (pid, e) for pid in [p.id for p in result.state.players if p.id != HUMAN_ID]
            for e in memory.events_for(pid)
            if e.type == EventType.DAILY_OPINION and e.turn == current_turn
        ]
        if opinions_this_turn:
            print("  Opinions des agents (DAILY_OPINION) :")
            for pid, e in opinions_this_turn:
                name = NAMES.get(pid, pid)
                print(f"    {name} : {e.content[:200]}")

        morts = ", ".join(label(state, p) for p in result.night_deaths) or "personne"
        print(f"  Morts de la nuit : {morts}")
        print(f"  Exécuté : {label(state, result.executed)}")

        state = result.state
        if result.game_winner is not None:
            print(f"\n  Fin de partie : victoire {WINNER_LABELS[result.game_winner]}")
            break

    # --- Résumé des coûts ---
    snap = tracker.snapshot()
    print("\n" + "=" * 60)
    print("RÉSUMÉ DES COÛTS LLM")
    print("=" * 60)
    print(f"  Appels total     : {snap['total_calls']}")
    print(f"  Tokens total     : {snap['total_tokens']:,}")
    print(f"    dont prompt    : {snap['total_prompt_tokens']:,}")
    print(f"    dont complétion: {snap['total_completion_tokens']:,}")
    print(f"  Coût estimé (EUR): {snap['total_cost_usd'] * EUR_PER_USD:.6f} €")
    print(f"  CO₂ estimé       : {snap['total_co2_g']:.3f} g")

    if snap["by_model"]:
        print("\n  Par modèle :")
        for row in snap["by_model"]:
            cost_str = f"{row['cost_usd'] * EUR_PER_USD:.6f} €" if row["cost_usd"] > 0 else "gratuit"
            print(f"    {row['calls']:>2}× {row['key']:<52} {row['total_tokens']:>6} tokens  {cost_str}")

    if snap["by_profile"]:
        print("\n  Par profil :")
        for row in snap["by_profile"]:
            cost_str = f"{row['cost_usd'] * EUR_PER_USD:.6f} €" if row["cost_usd"] > 0 else "gratuit"
            print(f"    {row['key']:<10} {row['calls']:>2} appels  {row['total_tokens']:>6} tokens  {cost_str}")

    print("\n  Derniers appels :")
    for c in snap["recent"][:10]:
        cost_str = f"{c['cost_usd'] * EUR_PER_USD:.6f} €" if c["cost_usd"] > 0 else "gratuit"
        print(f"    [{c['profile']:<8}] {c['model']:<48} {c['total_tokens']:>5} tok  {cost_str}  {c['co2_g']:.2f}gCO₂")


if __name__ == "__main__":
    asyncio.run(main())
