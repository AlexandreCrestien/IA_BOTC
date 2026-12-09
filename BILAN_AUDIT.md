# Bilan des corrections d'audit — Lantern Hollow

Date : 2026-12-09  
Source : `AUDIT.md`

---

## Synthèse

| Priorité | Total constaté | Résolus | Différés (chantiers structurants / environnement) |
|---|---:|---:|---:|
| **Élevée** | 4 | **4** | 0 |
| **Moyenne** | 8 | **7** *(dont 1 configurable)* | **1** *(mono-session globale)* |
| **Faible** | 7 | **4** | **3** *(scan CVE CI, JS non modulaire, Chromium Playwright)* |

- **Tests backend (`pytest`)** : **846 / 846 passés** (+18 nouveaux tests de non-régression dans `tests/server/test_audit_remediation.py`).
- **Qualité / Lint (`ruff check .`)** : **0 erreur** (`All checks passed!`).
- **Syntaxe JS (`node --check`)** : **OK** sur tous les scripts modifiés (`connection.js`, `account.js`, `main.js`).

---

## 1. Corrections de priorité Élevée

| # | Domaine | Constat (`AUDIT.md`) | Statut | Correction appliquée | Fichiers |
|---|---|---|---|---|---|
| H1 | Sécurité | Absence de vérification de l'en-tête `Origin` sur `/ws/{player_id}` (risque CSWSH) | **Résolu** | Ajout de `_is_origin_allowed()` vérifiant `ALLOWED_ORIGINS` (si défini) ou la correspondance même origine (`Host` / `APP_URL`), avec rejet avant `accept()` (`code=1008`). | `backend/server/websocket_endpoint.py` |
| H2 | Fonctionnel | Risque de fuite de rôle secret dans `write_whisper_summaries` | **Résolu** | Renforcement du prompt + garde-fou déterministe post-génération `_leaks_secret_role()` qui détecte toute mention du vrai rôle maléfique (ex. Faucheur/Apothicaire/Démon/Complice) ou termes méta dans le résumé d'un joueur du Bien et bascule vers `NEUTRAL_SUMMARY`. | `backend/ai/agent_whispers.py` |
| H3 | RGPD | Absence de Mentions légales et d'identification du responsable de traitement | **Résolu** | Ajout d'une modale dédiée `#modal-legal` accessible dès l'écran d'accueil (`Mentions légales · RGPD & Transparence IA`) et d'une carte dédiée dans l'onglet Données du Codex (éditeur, hébergeur, contact/DPO via `CONTACT_EMAIL`, droits RGPD et recours CNIL). | `static/index.html`, `static/js/main.js` |
| H4 | RGPD & AI Act | Information tardive et absence de consentement préalable à l'inscription / jeu invité | **Résolu** | Ajout d'une information claire (5 IA, transferts hors UE vers Groq/Google Gemini/OpenRouter, durées de conservation 72 h / 6 mois / 1 an) et d'une case à cocher obligatoire sur le formulaire invité (`#welcome-consent`) et le formulaire d'inscription (`#register-consent`), avec validation côté JS et mise à jour des tests Playwright. | `static/index.html`, `static/js/connection.js`, `static/js/account.js`, `tests/frontend/conftest.py`, `tests/frontend/test_ui_welcome.py`, `tests/frontend/test_ui_accounts.py` |

---

## 2. Corrections de priorité Moyenne

| # | Domaine | Constat (`AUDIT.md`) | Statut | Correction appliquée | Fichiers |
|---|---|---|---|---|---|
| M1 | Sécurité | Cookie `secure=False` codé en dur et `JWT_SECRET` optionnel | **Résolu** | Ajout de `_cookie_secure()` (contrôlé par `COOKIE_SECURE` ou auto-détecté via `APP_URL` en `https://`) appliqué sur `set_cookie` et `delete_cookie`. En `APP_ENV=production`, `tokens._secret()` exige un vrai `JWT_SECRET` (≥ 32 car., différent de la clé de démo) sous peine de `RuntimeError`. | `backend/server/auth.py`, `backend/accounts/tokens.py`, `.env.example` |
| M2 | Sécurité | Rate-limiting non borné en mémoire, sans filtrage IP et absent sur `/api/auth/register` | **Résolu** | Plafonnement de `LoginLimiter` (`MAX_KEYS = 10_000`) avec purge des entrées expirées et éviction de la clé la plus ancienne ; ajout de limiteurs par IP sur `/api/auth/login` (`IpLoginLimiter`), `/api/auth/forgot-password` (`IpResetLimiter`) et `/api/auth/register` (`RegisterLimiter`). | `backend/server/auth.py`, `tests/conftest.py` |
| M3 | Sécurité | Injection de prompt sur les messages humains et pseudos | **Résolu** | Encadrement structurel du contexte par les balises `<historique_partie>…</historique_partie>`, échappement des balises/caractères de contrôle via `_escape_for_prompt()`, et mise à jour de la règle anti-manipulation dans `skills/general_rules.md`. | `backend/ai/agent.py`, `skills/general_rules.md` |
| M4 | Fonctionnel | Cibles en double non bloquées pour le Médium IA | **Résolu** | Vérification d'unicité `len(set(cibles)) == len(cibles)` ajoutée dans `NightAction._check_targets` et dans `steps._is_valid_choice`. | `backend/ai/agent.py`, `backend/engine/steps.py` |
| M5 | Fonctionnel | Absence de filtrage post-génération sur `speak_public` / `speak_private` | **Résolu** | Ajout de `_sanitize_speech()` : suppression des blocs `<think>…</think>`, filtrage des fuites méta/IA/clé de personnalité (repli sûr en conservant `LLMText.model`), et troncature au-delà de `MAX_SPEECH_LENGTH` (600 car.). | `backend/ai/agent.py` |
| M6 | Coûts | Aucun garde-fou technique sur le budget de tokens | **Résolu** | Ajout de `TOKEN_BUDGET_PER_GAME` (défaut `200000`, configurable via `.env`), alerte journalisée à 80 %, indicateurs `token_budget` et `budget_exceeded` dans `tracker.snapshot()`, et arrêt préventif propre dans `game_runner.run_game()`. | `backend/ai/cost_tracker.py`, `backend/server/game_runner.py`, `.env.example` |
| M7 | Performances | Sérialisation stricte `LLM_CONCURRENCY = 1` | **Résolu (configurable)** | `LLM_CONCURRENCY` est désormais configurable via la variable d'environnement `LLM_CONCURRENCY` (défaut `1` conservé pour respecter les quotas gratuits). | `backend/ai/llm_client.py`, `.env.example` |
| M8 | Fonctionnel | Architecture mono-session globale (`_current` dans `session.py`) | **Différé** | Nécessite une refonte architecturale multi-sessions (routage WebSocket, suivi de coûts et cycle de vie isolés par partie), hors périmètre d'une remédiation ciblée. | `backend/server/session.py`, `backend/server/game_runner.py` |

---

## 3. Corrections de priorité Faible

| # | Domaine | Constat (`AUDIT.md`) | Statut | Correction appliquée | Fichiers |
|---|---|---|---|---|---|
| L1 | Fonctionnel | Erreurs Pydantic brutes renvoyées au client WebSocket | **Résolu** | Remplacement de `f"Action non valide : {e.errors()}"` par `"Action non valide."` (les détails techniques restent uniquement dans les journaux serveur sans les valeurs utilisateur). | `backend/server/websocket_endpoint.py` |
| L2 | Sécurité | CORS non configuré explicitement | **Résolu** | Ajout de `CORSMiddleware` dans FastAPI, alimenté par `ALLOWED_ORIGINS` (ou `[app_url()]` par défaut) avec `allow_credentials=True` et méthodes/en-têtes explicites. | `backend/server/app.py`, `.env.example` |
| L3 | RGPD | Journaux console en clair en `MAIL_MODE=console` | **Résolu** | Si `APP_ENV=production` et `MAIL_MODE=console`, l'e-mail complet et le lien de réinitialisation ne sont plus journalisés (seule l'adresse masquée apparaît dans un avertissement, retour `False`). Le comportement local reste inchangé. | `backend/mail.py` |
| L4 | Coûts / Perf | Contexte non compressé pour les agents morts | **Résolu** | Dans `MemoryManager.context_for()`, les `PUBLIC_MESSAGE` non résumés datant de plus d'un tour (`e.turn < self.turn - 1`) sont écartés du prompt tout en conservant les votes, annonces et résumés privés. | `backend/ai/memory_manager.py` |
| L5 | Sécurité | Audit CVE des dépendances non automatisé en CI | **Différé** | Dépend de la chaîne CI/CD retenue ; recommandation : ajouter `uv run --with pip-audit pip-audit` en étape CI. | `pyproject.toml` |
| L6 | Qualité | Frontend en scripts globaux non modulaires | **Différé** | Choix d'architecture assumé dans le projet (`static/js/core.js`) ; migration vers modules ES / bundler hors périmètre. | `static/js/core.js` |
| L7 | Qualité | Tests E2E Playwright non exécutés | **Différé (environnement)** | Le binaire Chromium de Playwright n'est pas installé sur cette machine ; les tests frontend ont été mis à jour pour les nouvelles cases de consentement RGPD/IA. | `tests/frontend/` |

---

## 4. Commandes de vérification exécutées

```bash
# Suite complète backend (828 existants + 18 nouveaux tests d'audit)
uv run pytest --ignore=tests/frontend -q
# Résultat : 846 passed, 10 warnings in 17.59s

# Linter Python
uv run ruff check .
# Résultat : All checks passed!

# Vérification syntaxique des scripts JavaScript modifiés
node --check static/js/connection.js && node --check static/js/account.js && node --check static/js/main.js
# Résultat : JS_SYNTAX_OK
```

---

## 5. Actions manuelles restantes avant mise en production

1. **Compléter les Mentions légales** dans `static/index.html` (`#modal-legal` et `#codex-tab-data`) avec la raison sociale, l'adresse physique de l'éditeur, les coordonnées de l'hébergeur réel et l'adresse e-mail définitive du contact RGPD / DPO.
2. **Configurer les variables d'environnement de production** dans `.env` :
   - `APP_ENV=production`
   - `JWT_SECRET` généré aléatoirement (`openssl rand -hex 32`)
   - `APP_URL=https://votre-domaine.tld` (active automatiquement `COOKIE_SECURE=true`)
   - `ALLOWED_ORIGINS=https://votre-domaine.tld`
   - `MAIL_MODE=smtp` avec un vrai serveur SMTP
   - Ajuster `TOKEN_BUDGET_PER_GAME` et `LLM_CONCURRENCY` selon le budget et les quotas retenus.
3. **Exécuter les tests E2E Playwright** après installation de Chromium :
   ```bash
   uv run playwright install chromium
   uv run pytest tests/frontend -q
   ```
4. **Automatiser l'audit CVE des dépendances** dans votre workflow CI (`uv run --with pip-audit pip-audit`).
