FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

# Utilisateur non-root (UID 1000) pour exécuter le conteneur de manière sécurisée
RUN useradd -m -u 1000 user && mkdir -p /home/user/app && chown -R user:user /home/user/app
USER user

WORKDIR /home/user/app

ENV PATH="/home/user/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PORT=8080

# Dépendances figées via uv.lock (hors paquets de dev)
COPY --chown=user:user pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Code applicatif, prompts, migrations et interface statique
COPY --chown=user:user alembic.ini ./
COPY --chown=user:user backend ./backend
COPY --chown=user:user skills ./skills
COPY --chown=user:user static ./static

EXPOSE 8080

CMD ["sh", "-c", "uvicorn backend.server.app:app --host 0.0.0.0 --port ${PORT:-8080}"]
