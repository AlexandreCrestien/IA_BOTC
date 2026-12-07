"""Compare les appels LLM de plusieurs versions du code (commits) sur une même partie entre IA : tokens, appels,
échecs, durée. Sert aux mesures avant / après optimisation (docs/ai.md, « Mesures avant / après »).

Usage, depuis la racine du projet (vrais appels, clés d'API du .env) :
    uv run scripts/compare_costs.py 73ae712 HEAD               2 tours par version (par défaut)
    uv run scripts/compare_costs.py 73ae712 HEAD --turns 3
    uv run scripts/compare_costs.py HEAD --allow-paid          sans --allow-paid, OpenRouter (payant) est désactivé

Pour chaque commit : extraction dans un dossier temporaire (git archive, le dépôt n'est pas modifié), puis une
partie entre IA dans un processus séparé, avec :
- la même graine (mêmes rôles et personnalités quand la distribution n'a pas changé) ;
- un joueur humain automatique (choix de nuit au hasard, abstention, aucun message) ;
- un compteur branché directement sur LiteLLM, indépendant du code mesuré : même mesure pour toutes les versions.
Résultats bruts : scripts/logs/compare_costs_<commit>.json (dossier ignoré par git).
"""
import argparse
import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "scripts" / "logs"
SEED = 42

# Versions d'avant backend/engine/config.py (même distribution des noms et personnalités)
OLD_AI_NAMES = {"p1": "marIA", "p2": "tobIAs", "p3": "mAIsie", "p4": "adrIAn", "p5": "dIAne"}
OLD_PERSONALITIES = ["agitator", "clown", "observer", "paranoid", "strategist"]


# --- Mesure d'une version (processus séparé : chaque version importe son propre code) ---------------------

def measure(tree: Path, turns: int, out: Path, allow_paid: bool) -> None:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    if not allow_paid:
        os.environ.pop("OPENROUTER_API_KEY", None)
    os.environ.pop("SIMULATE_LLM", None)
    os.environ["LITELLM_LOG"] = "ERROR"
    os.chdir(tree)
    sys.path.insert(0, str(tree))

    import logging
    import random

    import litellm

    logging.basicConfig(level=logging.ERROR)
    litellm.suppress_debug_info = True

    try:  # version actuelle
        from backend.engine.config import AI_NAMES, PERSONALITY_NAMES
        from backend.engine.human_port import AutoHumanPort
        from backend.engine.setup import setup_game
        from backend.engine.turn import play_turn

        async def play(state, rng, agents, memory):
            return await play_turn(state, rng, agents, memory, "h", AutoHumanPort())
    except ImportError:  # premières versions (backend/game_engine.py, backend/ai_turns.py)
        from backend.ai_turns import play_turn_with_ai
        from backend.game_engine import setup_game
        AI_NAMES, PERSONALITY_NAMES = OLD_AI_NAMES, OLD_PERSONALITIES

        async def play(state, rng, agents, memory):
            return await play_turn_with_ai(state, rng, agents, memory)

    class Meter(litellm.CustomLogger):
        def __init__(self):
            self.calls, self.failures, self.turn = [], [], 0

        @staticmethod
        def _profile(kwargs):
            group = ((kwargs.get("litellm_params") or {}).get("metadata") or {}).get("model_group") or ""
            return group.rsplit("-", 1)[0] if "-" in group else group

        async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
            usage = getattr(response_obj, "usage", None)
            hidden = (((kwargs.get("litellm_params") or {}).get("metadata") or {}).get("hidden_params") or {})
            self.calls.append({
                "turn": self.turn, "profile": self._profile(kwargs),
                "model": hidden.get("litellm_model_name") or getattr(response_obj, "model", "?"),
                "prompt": int(getattr(usage, "prompt_tokens", 0) or 0),
                "completion": int(getattr(usage, "completion_tokens", 0) or 0),
                "latency": (end_time - start_time).total_seconds(),
            })

        async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
            self.failures.append({"turn": self.turn, "model": kwargs.get("model"), "profile": self._profile(kwargs)})

    meter = Meter()
    if not isinstance(litellm.callbacks, list):
        litellm.callbacks = []
    litellm.callbacks.append(meter)  # après les imports : le code mesuré peut avoir remplacé la liste

    async def game():
        rng = random.Random(SEED)
        state, agents, memory = setup_game({"h": "alex", **AI_NAMES}, "h", PERSONALITY_NAMES, rng)
        roles = {p.name: p.role.name_FR for p in state.players}
        started, played, winner = time.perf_counter(), 0, None
        for _ in range(turns):
            meter.turn = state.turn
            result = await play(state, rng, agents, memory)
            played += 1
            state = result.state
            if result.game_winner is not None:
                winner = str(getattr(result.game_winner, "value", result.game_winner))
                break
        await asyncio.sleep(1)  # derniers callbacks de LiteLLM
        return {"roles": roles, "turns_played": played, "winner": winner,
                "wall_s": round(time.perf_counter() - started, 1)}

    summary = asyncio.run(game())
    out.write_text(json.dumps({**summary, "calls": meter.calls, "failures": meter.failures},
                              ensure_ascii=False, indent=1), encoding="utf-8")


# --- Orchestration : extraction de chaque commit, mesure, tableau ---------------------------------------

def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True).stdout


def report(ref: str, data: dict) -> dict:
    calls = data["calls"]
    per_turn = defaultdict(lambda: {"calls": 0, "prompt": 0})
    for c in calls:
        per_turn[c["turn"]]["calls"] += 1
        per_turn[c["turn"]]["prompt"] += c["prompt"]
    return {
        "ref": ref,
        "turns": data["turns_played"],
        "calls": len(calls),
        "failures": len(data["failures"]),
        "prompt": sum(c["prompt"] for c in calls),
        "completion": sum(c["completion"] for c in calls),
        "context_per_call": {t: round(v["prompt"] / v["calls"]) for t, v in sorted(per_turn.items()) if v["calls"]},
        "wall_s": data["wall_s"],
        "roles": data["roles"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("refs", nargs="*", help="commits à comparer, du plus ancien au plus récent")
    parser.add_argument("--turns", type=int, default=2, help="tours au plus par partie (défaut : 2)")
    parser.add_argument("--allow-paid", action="store_true", help="autoriser OpenRouter (modèles payants)")
    parser.add_argument("--run", nargs=2, metavar=("DOSSIER", "SORTIE"), help=argparse.SUPPRESS)  # usage interne
    args = parser.parse_args()

    if args.run:
        measure(Path(args.run[0]), args.turns, Path(args.run[1]), args.allow_paid)
        return
    if not args.refs:
        parser.error("indiquer au moins un commit")

    LOGS.mkdir(parents=True, exist_ok=True)
    rows = []
    for ref in args.refs:
        sha = git("rev-parse", "--short", ref).decode().strip()
        tree = Path(tempfile.mkdtemp(prefix=f"compare_costs_{sha}_"))
        try:
            with tarfile.open(fileobj=io.BytesIO(git("archive", sha))) as archive:
                archive.extractall(tree, filter="data")
            out = LOGS / f"compare_costs_{sha}.json"
            print(f"Mesure de {sha} ({args.turns} tour(s) au plus, vrais appels)…", flush=True)
            command = [sys.executable, str(Path(__file__).resolve()), "--run", str(tree), str(out),
                       "--turns", str(args.turns)] + (["--allow-paid"] if args.allow_paid else [])
            subprocess.run(command, check=True)
            rows.append(report(sha, json.loads(out.read_text(encoding="utf-8"))))
        finally:
            shutil.rmtree(tree, ignore_errors=True)

    print()
    for r in rows:
        total = r["prompt"] + r["completion"]
        print(f"{r['ref']} : {r['turns']} tour(s), {r['calls']} appels, {r['failures']} échecs, "
              f"{total} tokens ({r['prompt']} envoyés, {r['completion']} reçus), {r['wall_s']} s ; "
              f"contexte moyen par appel et par tour : {r['context_per_call']}")
    # Même graine : même distribution, mais les rôles ont pu être renommés entre les versions
    for r in rows:
        print(f"Rôles de {r['ref']} : " + ", ".join(f"{name} {role}" for name, role in r["roles"].items()))


if __name__ == "__main__":
    main()
