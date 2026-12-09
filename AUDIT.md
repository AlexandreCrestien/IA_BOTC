# Audit technique et conformité — Lantern Hollow

## Synthèse globale

Le dépôt d'origine est globalement **bien structuré et mature** (828 tests backend passés, `ruff check .` sans erreur, gestion sérieuse des mots de passe, des jetons, du RGPD côté backend et de la robustesse des appels LLM). Il ne présente **aucune faille critique**, mais plusieurs points **élevés et moyens** à corriger avant toute mise en production.

---

## 1. Sécurité

| Gravité | Problème | Localisation |
|---|---|---|
| **Élevée** | **Absence de vérification de l'en-tête `Origin` sur le WebSocket (risque CSWSH)** : l'endpoint WebSocket s'authentifie via le cookie `lh_session` sans contrôler l'origine de la requête ni utiliser de jeton CSRF dédié. | `backend/server/websocket_endpoint.py` (L210-L266) |
| **Moyenne** | **Cookie de session `secure=False` codé en dur** et `JWT_SECRET` optionnel (fallback aléatoire en mémoire si absent, invalidant les sessions au redémarrage). | `backend/server/auth.py` (L212-L218), `backend/accounts/tokens.py` (L26-L35) |
| **Moyenne** | **Rate-limiting incomplet et non borné en mémoire** : `LoginLimiter` et `ResetLimiter` ne filtrent pas par IP, n'ont pas de plafond de taille (risque de fuite mémoire si flood d'identifiants inconnus), et `/api/auth/register` n'a aucun rate-limit (spam d'e-mails SMTP). | `backend/server/auth.py` (L82-L118, L227-L238) |
| **Moyenne** | **Injection de prompt (Prompt Injection)** : les messages du chat humain (500 car. max) et son pseudo sont injectés dans le prompt `user` sans délimiteur ni échappement structurel ; la défense repose uniquement sur une consigne système dans `general_rules.md`. | `backend/ai/agent.py` (L38-L44), `skills/general_rules.md` (L21) |
| **Faible** | **CORS non configuré explicitement** : FastAPI n'ajoute pas `CORSMiddleware` (restrictif par défaut côté navigateur pour XHR/fetch, mais à expliciter selon l'architecture de déploiement). | `backend/server/app.py` (L49-L61) |
| **Faible** | **Audit des dépendances non automatisé** : `pip` / `pip-audit` absent du `.venv` (`uv` utilisé), versions figées dans `pyproject.toml` et `requirements.txt` sans scan CVE intégré en CI. | `pyproject.toml` (L14-L26) |

**Points positifs sécurité** : `.env` bien ignoré dans `.gitignore` et `.env.example` sans secrets, hachage `bcrypt` (12 rounds + `spend_verification_time` anti-énumération), JWT `HS256` avec `token_version` et cookie `HttpOnly` + `SameSite=Lax`, validation stricte Pydantic (`extra="forbid"`), requêtes SQLAlchemy paramétrées (aucune injection SQL), échappement `escapeHtml()` systématique dans les rendus `innerHTML` du front.

---

## 2. RGPD

| Gravité | Problème | Localisation |
|---|---|---|
| **Élevée** | **Absence de Mentions légales et d'identification du responsable de traitement** : aucun nom d'éditeur, hébergeur, ni contact/DPO pour exercer les droits RGPD dans les pages HTML. | `static/index.html` (L459-L491) |
| **Élevée** | **Information tardive et absence de consentement préalable à l'inscription / jeu** : le texte RGPD (transfert des messages vers Groq/Gemini/OpenRouter hors UE, durées de conservation) est caché dans l'onglet « Codex » *à l'intérieur* de l'écran de jeu, pas visible ni accepté au moment de l'inscription ou avant de lancer une partie invité. | `static/index.html` (L66-L131) |
| **Faible** | **Journaux console en `MAIL_MODE=console`** : affiche l'adresse e-mail en clair et le lien de réinitialisation complet dans les logs (acceptable en dev local, dangereux si activé par erreur hors dev). | `backend/mail.py` (L78-L82) |

**Points positifs RGPD** : durées de conservation implémentées et purgées automatiquement (`purge_periodically` : 72 h comptes non vérifiés, 6 mois `GameDetail` / signalements traités / commentaires d'évaluation, 1 an `AccountEvent` et comptes inactifs après avertissement à 11 mois), droit d'accès JSON (`/api/me/export`), droit à l'effacement réel avec anonymisation des statistiques (`delete_account`), remplacement du pseudo par `[joueur]` dans les signalements/notes.

---

## 3. AI Act

| Gravité | Problème | Localisation |
|---|---|---|
| **Faible** | **Transparence en place dès l'accueil et dans le Codex** : l'écran d'accueil indique explicitement que le joueur affronte cinq IA, et le Codex détaille le fonctionnement et les fournisseurs (Groq, Google Gemini, OpenRouter). Seule l'absence de mention avant soumission du formulaire d'inscription (cf. RGPD) gagnerait à être harmonisée. | `static/index.html` (L38-L40, L461-L468) |

---

## 4. Fonctionnel (Règles, Fuites d'information, Validation IA, Robustesse)

| Gravité | Problème | Localisation |
|---|---|---|
| **Élevée** | **Risque de fuite d'informations dans `write_whisper_summaries`** : un seul appel LLM reçoit les **vrais rôles et mémoires privées des deux agents** pour générer leurs deux résumés (`resume_1`, `resume_2`). Aucun contrôle post-génération ne vérifie que le résumé d'un joueur du Bien ne révèle pas le rôle secret de son interlocuteur Démon/Complice. | `backend/ai/agent_whispers.py` (L73-L119) |
| **Moyenne** | **Absence de filtrage post-génération sur les messages des agents (`speak_public` / `speak_private`)** : le texte brut du LLM est envoyé au joueur sans vérifier qu'il ne contient pas de fuite de rôle/personnalité, d'instructions système, ou de dépassement de format. | `backend/ai/agent.py` (L46-L77) |
| **Moyenne** | **Cibles en double non bloquées pour le Médium IA** : `NightAction` et `_is_valid_choice` vérifient le nombre de cibles et leur légalité, mais **pas leur unicité** (`len(set(cibles)) == len(cibles)`), contrairement à la validation du joueur humain dans `websocket_endpoint.py`. Une IA Médium peut donc sonder deux fois le même joueur. | `backend/ai/agent.py` (L202-L208), `backend/engine/steps.py` (L46-L48) |
| **Moyenne** | **Architecture mono-session globale** : une seule partie à la fois sur tout le serveur (`_current` dans `session.py`), bloquant tout autre joueur avec `REFUSED_BUSY`. | `backend/server/session.py` (L98-L108), `backend/server/game_runner.py` (L118-L121) |
| **Faible** | **Erreurs Pydantic brutes renvoyées au client WebSocket** : `e.errors()` est sérialisé tel quel dans le message `Error` envoyé au front. | `backend/server/websocket_endpoint.py` (L243) |

**Points positifs fonctionnels** : bascule multi-modèles LiteLLM (`Router`), filets de sécurité complets (choix aléatoire légal la nuit, abstention au vote, silence en discussion), reprise après reconnexion WebSocket, règles du Valet/Médium/Apothicaire bien testées.

---

## 5. Qualité du code

| Gravité | Problème | Localisation |
|---|---|---|
| **Faible** | **Frontend en scripts globaux non modulaires** : les fichiers `static/js/*.js` partagent l'état via des variables globales (`core.js`), ce qui complique la maintenabilité à grande échelle (assumé dans les commentaires). | `static/js/core.js` (L1-L20) |
| **Faible** | **Tests E2E Playwright non exécutés dans cet audit** : les tests backend passent (`828 passed in 25.98s`), `ruff check .` passe (`All checks passed!`), mais `tests/frontend` n'a pas été lancé. | `pyproject.toml` (L42-L55) |

**Points positifs qualité** : architecture backend très propre et modulaire (`models`, `rules`, `engine`, `ai`, `server`, `accounts`, `db`, `stats`), `.gitignore` complet (exclut `.env`, `data/`, `histories/`, `.venv`), `README.md` et `docs/` détaillés et à jour, docstrings et commentaires pertinents.

---

## 6. Coûts et performances

| Gravité | Problème | Localisation |
|---|---|---|
| **Moyenne** | **Aucun garde-fou technique sur le budget de tokens** : le budget recommandé de 200 000 tokens/partie est uniquement un `TODO` dans le `README.md` ; aucune alerte ni coupure automatique n'existe dans `cost_tracker.py` ou `game_runner.py` si une partie s'éternise. | `README.md` (L147), `backend/ai/cost_tracker.py` (L84-L150) |
| **Moyenne** | **Sérialisation stricte de tous les appels LLM (`LLM_CONCURRENCY = 1`)** : le sémaphore global englobe la pause adaptative de 2 à 4 s après chaque appel, même lors des phases parallélisables (`collect_ai_night_choices`, `collect_ai_summaries_and_votes`, `private_replies`). Une partie de 2 tours prend ~3 minutes (documenté dans `docs/ai.md`). | `backend/ai/llm_client.py` (L25-L27, L156-L165) |
| **Faible** | **Contexte non compressé pour les agents morts** : un agent mort ne résume plus ses journées (`summarize_day`), son historique de `PUBLIC_MESSAGE` continue donc de croître jusqu'à la fin de la partie. | `backend/ai/memory_manager.py` (L131-L141), `docs/ai.md` (L176) |

---

## Plan d'action prioritaire recommandé

1. **Court terme (Élevé)** : ajouter la vérification `Origin` sur `/ws/{player_id}`, ajouter les Mentions légales + consentement/info RGPD & AI Act dès l'accueil/inscription, et renforcer `write_whisper_summaries` (ou séparer les appels) contre les fuites de rôle.
2. **Moyen terme (Moyen)** : interdire les cibles en double dans `NightAction`/`_is_valid_choice`, implémenter l'alerte/plafond de budget tokens, ajouter un rate-limit par IP + borne mémoire sur `auth.py`, et passer `secure=True` en production HTTPS.
