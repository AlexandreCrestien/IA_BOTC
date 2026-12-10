"""Routes des comptes : inscription, connexion (pseudo ou e-mail), déconnexion, mot de passe oublié, profil.

La connexion est un JWT dans un cookie HttpOnly (illisible par le JavaScript de la page) et SameSite=Lax
(pas envoyé par les requêtes POST d'un autre site). Les dépendances current_user et admin_user
protègent les autres routes (administration, statistiques…).
"""
import asyncio
import logging
import os
import time
from collections import deque
from typing import Iterator, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.accounts import emails, service
from backend.accounts.passwords import verify_password
from backend.accounts.service import AccountError
from backend.accounts.tokens import COOKIE_NAME, TOKEN_LIFETIME, create_token
from backend.db import User, get_session
from backend.db.models import utcnow
from backend.mail import app_url, mask_email, send_mail
from backend.server.account_removal import remove_account
from backend.server.game_records import claim_guest_game
from backend.server.session import current_session

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["Comptes"])

NOT_LOGGED_IN = "Vous n'êtes pas connecté."
EMAIL_NOT_VERIFIED = "Confirmez d'abord votre adresse e-mail (lien envoyé à l'inscription)."
VERIFICATION_SENT = "Un lien de confirmation vient d'être envoyé à {email} (valable 24 heures)."
EMAIL_VERIFIED = "Adresse e-mail confirmée."
ADMIN_ONLY = "Accès réservé à l'administrateur."
BAD_CREDENTIALS = "Identifiant ou mot de passe incorrect."
TOO_MANY_ATTEMPTS = "Trop de tentatives de connexion. Réessayez dans quelques minutes."
TOO_MANY_REGISTRATIONS = "Trop d'inscriptions depuis cette adresse. Réessayez plus tard."
PSEUDO_LOCKED = "Impossible de changer de pseudo pendant une partie en cours."
# Même réponse que l'adresse existe ou non : la page ne révèle pas qui a un compte
RESET_REQUESTED = ("Si un compte existe avec cette adresse, un e-mail vient d'y être envoyé avec un lien "
                   "pour choisir un nouveau mot de passe (valable 30 minutes).")
PASSWORD_RESET_DONE = "Mot de passe modifié. Vous pouvez vous connecter avec le nouveau."


# --- Dépendances --------------------------------------------------------------------

def db_session() -> Iterator[Session]:
    with get_session() as db:
        yield db


def optional_user(request: Request, db: Session = Depends(db_session)) -> Optional[User]:
    """Compte connecté (cookie valide), ou None."""
    token = request.cookies.get(COOKIE_NAME)
    return service.user_from_token(db, token) if token else None


def current_user(user: Optional[User] = Depends(optional_user)) -> User:
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_LOGGED_IN)
    return user


def verified_user(user: User = Depends(current_user)) -> User:
    """Compte dont l'adresse est vérifiée (l'admin en est dispensé) : tableau de bord, parties, profil.
    Un compte non vérifié peut seulement se connecter, voir son compte, corriger son adresse, redemander
    le lien, télécharger ses données et supprimer son compte."""
    if not user.email_verified and not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, EMAIL_NOT_VERIFIED)
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, ADMIN_ONLY)
    return user


# --- Limitation des tentatives de connexion -------------------------------------------

class LoginLimiter:
    """Au-delà de MAX_FAILURES échecs en WINDOW secondes pour une même clé (compte ou IP), l'accès est
    refusé jusqu'à ce que les plus anciens échecs sortent de la fenêtre (protection contre
    l'essai de mots de passe en série et le spam). Taille bornée à MAX_KEYS en mémoire."""
    MAX_FAILURES = 5
    WINDOW = 300
    MAX_KEYS = 10_000

    def __init__(self):
        self.failures: dict[str, deque[float]] = {}

    def _prune_key(self, key: str, now: float) -> deque[float] | None:
        attempts = self.failures.get(key)
        if attempts is None:
            return None
        while attempts and now - attempts[0] > self.WINDOW:
            attempts.popleft()
        if not attempts:
            self.failures.pop(key, None)
            return None
        return attempts

    def _purge_expired(self, now: float) -> None:
        for key in list(self.failures):
            self._prune_key(key, now)

    def _recent(self, key: str) -> deque[float]:
        return self._prune_key(key, time.monotonic()) or deque()

    def blocked(self, key: str) -> bool:
        return len(self._recent(key)) >= self.MAX_FAILURES

    def failed(self, key: str) -> None:
        now = time.monotonic()
        attempts = self._prune_key(key, now)
        if attempts is None:
            if len(self.failures) >= self.MAX_KEYS:
                self._purge_expired(now)
            if len(self.failures) >= self.MAX_KEYS:
                oldest_key = next(iter(self.failures))
                self.failures.pop(oldest_key, None)
            attempts = deque()
            self.failures[key] = attempts
        attempts.append(now)

    def succeeded(self, key: str) -> None:
        self.failures.pop(key, None)


class ResetLimiter(LoginLimiter):
    """Demandes d'e-mail (mot de passe oublié, nouveau lien de vérification) : 3 au plus par adresse ou par
    compte en 15 minutes (évite d'inonder une boîte mail)."""
    MAX_FAILURES = 3
    WINDOW = 900


class IpLoginLimiter(LoginLimiter):
    """Échecs de connexion par adresse IP : limite le bourrage d'identifiants sur plusieurs comptes."""
    MAX_FAILURES = 20
    WINDOW = 300


class IpResetLimiter(LoginLimiter):
    """Demandes de réinitialisation par adresse IP : limite le spam SMTP sur plusieurs adresses."""
    MAX_FAILURES = 10
    WINDOW = 900


class RegisterLimiter(LoginLimiter):
    """Inscriptions par adresse IP : 10 au plus en 15 minutes (limite le spam de comptes et d'e-mails)."""
    MAX_FAILURES = 10
    WINDOW = 900


def _client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client and request.client.host else "unknown"


def _cookie_secure() -> bool:
    """Cookie Secure : explicite via COOKIE_SECURE, sinon True automatiquement quand APP_URL est en HTTPS."""
    raw = os.getenv("COOKIE_SECURE", "").strip().lower()
    if raw in ("1", "true", "yes"):
        return True
    if raw in ("0", "false", "no"):
        return False
    return app_url().startswith("https://")


login_limiter = LoginLimiter()
ip_login_limiter = IpLoginLimiter()
reset_limiter = ResetLimiter()
ip_reset_limiter = IpResetLimiter()
verification_limiter = ResetLimiter()
register_limiter = RegisterLimiter()


# --- Schémas --------------------------------------------------------------------------

# Longueurs maximales larges : les vraies règles sont vérifiées par le service (messages en français).
# guest_token : invité qui s'inscrit ou se connecte pendant sa partie, ou sur l'écran de fin ; jeton reçu
# à la connexion WebSocket (message guest_session) pour rattacher la partie à son compte.
class Registration(BaseModel):
    pseudo: str = Field(max_length=100)
    email: str = Field(max_length=300)
    password: str = Field(max_length=200)
    guest_token: Optional[str] = Field(default=None, max_length=100)


class Credentials(BaseModel):
    login: str = Field(max_length=300)  # pseudo ou adresse e-mail
    password: str = Field(max_length=200)
    guest_token: Optional[str] = Field(default=None, max_length=100)


class ForgotPassword(BaseModel):
    email: str = Field(max_length=300)


class PasswordReset(BaseModel):
    token: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


class EmailChange(BaseModel):
    current_password: str = Field(max_length=200)
    email: str = Field(max_length=300)


class PseudoChange(BaseModel):
    current_password: str = Field(max_length=200)
    pseudo: str = Field(max_length=100)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


class AccountDeletion(BaseModel):
    current_password: str = Field(max_length=200)


class UserOut(BaseModel):
    id: int
    pseudo: str
    email: Optional[str]
    email_verified: bool
    pending_email: Optional[str] = None  # nouvelle adresse en attente de confirmation
    is_admin: bool


class VerifyEmail(BaseModel):
    token: str = Field(max_length=200)


class LoginOut(UserOut):
    game_claimed: bool = False  # la partie de l'invité a été rattachée au compte
    # Partie déjà terminée rattachée depuis l'écran de fin : succès qu'elle vient de débloquer
    achievements: list[dict] = []


def user_out(user: User, pending_email: Optional[str] = None) -> UserOut:
    return UserOut(id=user.id, pseudo=user.pseudo, email=user.email, email_verified=user.email_verified,
                   pending_email=pending_email, is_admin=user.is_admin)


async def notify_password_changed(user: User, how: str) -> None:
    """Prévient le joueur que son mot de passe a changé (adresse vérifiée seulement), avec qui contacter
    si ce n'est pas lui."""
    if user.email and user.email_verified:
        subject, text = emails.password_changed(user.pseudo, utcnow(), how)
        await asyncio.to_thread(send_mail, user.email, subject, text)


async def send_verification(db: Session, user: User, token: str, email: str) -> None:
    """Envoie le lien de vérification à `email` (adresse du compte, ou nouvelle adresse à confirmer)."""
    hours = int(service.VERIFY_TOKEN_LIFETIME.total_seconds() // 3600)
    subject, text = emails.email_verification(user.pseudo, token, hours, change=user.email_verified)
    await asyncio.to_thread(send_mail, email, subject, text)  # SMTP : sans bloquer le serveur


def login_out(user: User, guest_token: Optional[str]) -> LoginOut:
    claimed = claim_guest_game(user.id, guest_token)
    session = current_session()
    achievements = session.unlocked if claimed and session is not None and not session.running else []
    return LoginOut(**user_out(user).model_dump(), game_claimed=claimed, achievements=achievements)


def set_login_cookie(response: Response, user: User) -> None:
    response.set_cookie(
        COOKIE_NAME, create_token(user.id, user.token_version),
        max_age=int(TOKEN_LIFETIME.total_seconds()), httponly=True, samesite="lax",
        secure=_cookie_secure(),
        path="/",
    )


def _refuse(error: AccountError):
    raise HTTPException(error.status, error.message)


# --- Routes ---------------------------------------------------------------------------

@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
async def register(body: Registration, request: Request, response: Response,
                   db: Session = Depends(db_session)) -> LoginOut:
    """Crée le compte, envoie le lien de vérification de l'adresse et connecte le joueur
    (avec guest_token : rattache aussi sa partie d'invité). Jusqu'à la vérification, le tableau de bord
    et les nouvelles parties avec ce compte sont bloqués."""
    ip_key = f"ip:{_client_ip(request)}"
    if register_limiter.blocked(ip_key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY_REGISTRATIONS)
    register_limiter.failed(ip_key)
    try:
        user = service.register(db, body.pseudo, body.password, body.email)
    except AccountError as error:
        _refuse(error)
    await send_verification(db, user, service.create_verification_token(db, user), user.email)
    set_login_cookie(response, user)
    return login_out(user, body.guest_token)


@router.post("/auth/login")
def login(body: Credentials, request: Request, response: Response,
          db: Session = Depends(db_session)) -> LoginOut:
    """Connexion avec le pseudo ou l'adresse e-mail."""
    # Échecs comptés par compte et par IP : alterner pseudo et e-mail ne donne pas plus d'essais
    target = service.find_by_login(db, body.login)
    key = f"compte:{target.id}" if target is not None else f"inconnu:{body.login.strip().casefold()}"
    ip_key = f"ip:{_client_ip(request)}"
    if login_limiter.blocked(key) or ip_login_limiter.blocked(ip_key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY_ATTEMPTS)
    user = service.authenticate(db, body.login, body.password)
    if user is None:
        login_limiter.failed(key)
        ip_login_limiter.failed(ip_key)
        # Adresse masquée : les journaux ne gardent pas les adresses e-mail en clair
        shown = mask_email(body.login) if "@" in body.login else body.login
        logger.warning("Échec de connexion pour %r", shown)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, BAD_CREDENTIALS)
    login_limiter.succeeded(key)
    set_login_cookie(response, user)
    return login_out(user, body.guest_token)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax", secure=_cookie_secure())


@router.post("/auth/forgot-password")
async def forgot_password(body: ForgotPassword, request: Request, db: Session = Depends(db_session)) -> dict:
    """Envoie un lien pour choisir un nouveau mot de passe. Réponse identique que l'adresse existe ou non."""
    email = service.normalize_email(body.email)
    ip_key = f"ip:{_client_ip(request)}"
    if reset_limiter.blocked(email) or ip_reset_limiter.blocked(ip_key):
        logger.info("Mot de passe oublié ignoré (rate-limit) pour %s", mask_email(email))
        return {"message": RESET_REQUESTED}
    reset_limiter.failed(email)  # chaque demande compte
    ip_reset_limiter.failed(ip_key)
    user = service.find_by_email(db, email)
    # Jamais de lien vers une adresse non vérifiée : une faute de frappe donnerait le compte à un inconnu
    if user is None or not user.email_verified:
        logger.info("Mot de passe oublié ignoré (compte inconnu ou e-mail non vérifié) pour %s", mask_email(email))
        return {"message": RESET_REQUESTED}
    token = service.create_reset_token(db, user)
    minutes = int(service.RESET_TOKEN_LIFETIME.total_seconds() // 60)
    subject, text = emails.password_reset(user.pseudo, token, minutes)
    await asyncio.to_thread(send_mail, user.email, subject, text)  # SMTP : sans bloquer le serveur
    return {"message": RESET_REQUESTED}


@router.post("/auth/reset-password")
async def reset_password(body: PasswordReset, db: Session = Depends(db_session)) -> dict:
    """Nouveau mot de passe choisi depuis le lien reçu par e-mail. Tous les appareils sont déconnectés,
    et le joueur en est prévenu par e-mail."""
    try:
        user = service.reset_password_with_token(db, body.token, body.new_password)
    except AccountError as error:
        _refuse(error)
    await notify_password_changed(user, "avec le lien « mot de passe oublié »")
    return {"message": PASSWORD_RESET_DONE}


@router.post("/auth/verify-email")
async def verify_email(body: VerifyEmail, db: Session = Depends(db_session)) -> dict:
    """Lien de vérification ouvert (sans besoin d'être connecté : il peut l'être sur un autre appareil).
    Changement d'adresse : l'ancienne adresse est prévenue (si ce n'est pas le joueur, il peut réagir)."""
    try:
        user, previous_email = service.verify_email(db, body.token)
    except AccountError as error:
        _refuse(error)
    if previous_email:
        subject, text = emails.email_changed(user.pseudo, user.email, utcnow())
        await asyncio.to_thread(send_mail, previous_email, subject, text)
    return {"message": EMAIL_VERIFIED, "pseudo": user.pseudo, "email": user.email}


@router.post("/account/verification-email")
async def resend_verification(user: User = Depends(current_user), db: Session = Depends(db_session)) -> dict:
    """Nouveau lien de vérification (adresse du compte non vérifiée, ou nouvelle adresse en attente)."""
    target = service.verification_target(db, user)
    if target is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, service.ALREADY_VERIFIED)
    key = f"compte:{user.id}"
    if verification_limiter.blocked(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            "Plusieurs liens viennent d'être envoyés. Vérifiez vos e-mails, puis réessayez plus tard.")
    verification_limiter.failed(key)
    await send_verification(db, user, service.create_verification_token(db, user, target), target)
    return {"message": VERIFICATION_SENT.format(email=target)}


@router.get("/auth/me")
def me(user: User = Depends(current_user), db: Session = Depends(db_session)) -> UserOut:
    return user_out(user, service.pending_email(db, user))


@router.patch("/account/pseudo")
def change_pseudo(body: PseudoChange, user: User = Depends(verified_user),
                  db: Session = Depends(db_session)) -> UserOut:
    """Interdit pendant une partie en cours du compte : le pseudo y sert d'identifiant du joueur."""
    session = current_session()
    if session is not None and session.running and session.user_id == user.id:
        raise HTTPException(status.HTTP_409_CONFLICT, PSEUDO_LOCKED)
    try:
        service.change_pseudo(db, user, body.current_password, body.pseudo)
    except AccountError as error:
        _refuse(error)
    return user_out(user)


@router.patch("/account/email")
async def change_email(body: EmailChange, user: User = Depends(current_user),
                       db: Session = Depends(db_session)) -> UserOut:
    """Nouvelle adresse : un lien de confirmation y est envoyé. Si l'adresse actuelle est vérifiée, elle reste
    en place jusqu'à la confirmation (pending_email) ; sinon (faute de frappe à l'inscription), elle est remplacée."""
    try:
        token = service.change_email(db, user, body.current_password, body.email)
    except AccountError as error:
        _refuse(error)
    target = service.verification_target(db, user)
    await send_verification(db, user, token, target)
    return user_out(user, service.pending_email(db, user))


@router.patch("/account/password")
async def change_password(body: PasswordChange, response: Response, user: User = Depends(verified_user),
                          db: Session = Depends(db_session)) -> UserOut:
    """Les autres appareils sont déconnectés ; celui-ci reçoit un nouveau jeton. Le joueur est prévenu par e-mail."""
    try:
        service.change_password(db, user, body.current_password, body.new_password)
    except AccountError as error:
        _refuse(error)
    set_login_cookie(response, user)
    await notify_password_changed(user, "depuis votre profil")
    return user_out(user)


@router.delete("/account", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_account(body: AccountDeletion, response: Response, user: User = Depends(current_user),
                            db: Session = Depends(db_session)) -> None:
    """Le joueur supprime son compte (mot de passe actuel demandé) : compte et succès effacés, parties gardées
    anonymement. Sa partie en cours est arrêtée, et il est déconnecté."""
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_403_FORBIDDEN, service.WRONG_PASSWORD)
    try:
        await remove_account(db, user, reason="à sa demande")
    except AccountError as error:
        _refuse(error)
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax", secure=_cookie_secure())

