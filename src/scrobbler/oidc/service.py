"""Turning a verified ID token into a user: sign in, create, link and unlink."""

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError

from scrobbler import metrics
from scrobbler.extensions import db
from scrobbler.models import OidcLoginCode, User, UserIdentity
from scrobbler.services import accounts

LOGIN_CODE_TTL = timedelta(seconds=60)
MAX_USERNAME_ATTEMPTS = 100


class LoginError(Exception):
    """reason: provisioning_disabled"""

    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(message)


class LinkError(Exception):
    """reason: already_linked (to another user), already_connected (this user has one)
    or password_required (unlinking would leave no way to sign in)."""

    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(message)


def _now() -> datetime:
    return datetime.now(UTC)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def find_identity(issuer: str, subject: str) -> UserIdentity | None:
    return db.session.scalar(db.select(UserIdentity).filter_by(issuer=issuer, subject=subject))


def get_identity(user: User) -> UserIdentity | None:
    return db.session.scalar(db.select(UserIdentity).filter_by(user_id=user.id))


def _claim_email(claims: dict) -> str:
    email = claims.get("email")
    return email[:255] if isinstance(email, str) else ""


# --- Sign in ---------------------------------------------------------------------


def username_candidates(claims: dict):
    """Usernames to try for a new account, best first. They always fit USERNAME_RE."""
    preferred = claims.get("preferred_username")
    email = claims.get("email")
    source = preferred if isinstance(preferred, str) and preferred else ""
    if not source and isinstance(email, str) and "@" in email:
        source = email.split("@", 1)[0]
    base = re.sub(r"[^A-Za-z0-9_.-]", "_", source.strip())[:32]
    if len(base) < 2:
        base = "user"
    yield base
    for n in range(2, MAX_USERNAME_ATTEMPTS + 2):
        suffix = str(n)
        yield base[: 32 - len(suffix)] + suffix


def sign_in(claims: dict, auto_create: bool) -> User:
    """The user behind a verified ID token's (issuer, subject), creating one if allowed.

    Never matches an existing account by email: an unverified or reassigned address
    must not be a way into someone's account. Existing users connect a provider with
    `link_identity`.
    """
    issuer, subject = claims["iss"], claims["sub"]
    identity = find_identity(issuer, subject)
    if identity is not None:
        return identity.user
    if not auto_create:
        raise LoginError("provisioning_disabled", "New accounts can't be created through SSO")
    return _create_user(issuer, subject, claims)


def _create_user(issuer: str, subject: str, claims: dict) -> User:
    for username in username_candidates(claims):
        if accounts.find_user(username) is not None:
            continue
        user = User(username=username, email=_claim_email(claims), password_hash=None)
        db.session.add(user)
        db.session.add(
            UserIdentity(user=user, issuer=issuer, subject=subject, email=_claim_email(claims))
        )
        try:
            db.session.commit()
        except IntegrityError:
            # Lost a race: someone took the username, or this subject signed in twice at once.
            db.session.rollback()
            existing = find_identity(issuer, subject)
            if existing is not None:
                return existing.user
            continue
        metrics.registrations_total.inc()
        return user
    raise LoginError("provisioning_disabled", "Couldn't find a free username")


# --- Link and unlink ---------------------------------------------------------------


def link_identity(user: User, claims: dict) -> UserIdentity:
    issuer, subject = claims["iss"], claims["sub"]
    existing = find_identity(issuer, subject)
    if existing is not None:
        if existing.user_id == user.id:
            return existing  # connecting the same account twice is a no-op
        raise LinkError("already_linked", "That SSO account is connected to another user")
    if get_identity(user) is not None:
        raise LinkError("already_connected", "You've already connected an SSO account")
    identity = UserIdentity(user=user, issuer=issuer, subject=subject, email=_claim_email(claims))
    db.session.add(identity)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise LinkError("already_linked", "That SSO account is connected to another user") from None
    return identity


def unlink_identity(user: User) -> bool:
    """Disconnect a user's SSO account. Refused if they have no password to fall back on."""
    if not user.has_password:
        raise LinkError("password_required", "Set a password before disconnecting SSO")
    result = db.session.execute(db.delete(UserIdentity).filter_by(user_id=user.id))
    db.session.commit()
    return result.rowcount > 0


# --- One-time login codes ----------------------------------------------------------
# After the callback the UI is sent back with one of these in the URL (never the
# long-lived UI token) and swaps it for a token with a POST.


def create_login_code(user: User) -> str:
    db.session.execute(db.delete(OidcLoginCode).where(OidcLoginCode.expires_at <= _now()))
    raw = secrets.token_urlsafe(32)
    db.session.add(
        OidcLoginCode(code_hash=_sha256(raw), user_id=user.id, expires_at=_now() + LOGIN_CODE_TTL)
    )
    db.session.commit()
    return raw


def redeem_login_code(raw: str) -> User | None:
    """The user a code was issued to. A code works once, and only until it expires."""
    user_id = db.session.execute(
        db.delete(OidcLoginCode)
        .where(OidcLoginCode.code_hash == _sha256(raw), OidcLoginCode.expires_at > _now())
        .returning(OidcLoginCode.user_id)
    ).scalar_one_or_none()
    db.session.commit()
    return db.session.get(User, user_id) if user_id is not None else None
