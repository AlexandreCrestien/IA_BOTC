"""Compile Tailwind CSS (static/css/tailwind.input.css -> static/css/tailwind.compiled.css), sans Node ni npm.

pytailwindcss télécharge, la première fois, l'exécutable autonome officiel de Tailwind (version fixée ci-dessous),
qui lit tailwind.config.js à la racine. À relancer après avoir ajouté ou retiré des classes Tailwind dans static/.

Lancement depuis la racine : uv run scripts/build_css.py          (--watch : recompile à chaque modification)
"""
import sys
from pathlib import Path

import pytailwindcss

TAILWIND_VERSION = "v3.4.19"  # même version que le CSS commité ; la v4 se configure autrement
ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    args = ["-i", "static/css/tailwind.input.css", "-o", "static/css/tailwind.compiled.css", "--minify"]
    if "--watch" in sys.argv[1:]:
        args.append("--watch")
    result = pytailwindcss.run(args, cwd=ROOT, live_output=True, auto_install=True, version=TAILWIND_VERSION)
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
