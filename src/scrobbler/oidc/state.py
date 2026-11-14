"""The state carried through an OIDC round trip, in a signed short-lived cookie.

There is no server-side session, so what the callback needs to remember (the `state`
and `nonce` we sent, the PKCE verifier, whether this is a login or a link and for
whom) is signed with SECRET_KEY and kept in an HttpOnly cookie on the browser.
"""

import base64
import hashlib
import hmac
import secrets
from dataclasses import asdict, dataclass

from itsdangerous import BadData, URLSafeTimedSerializer

COOKIE_NAME = "scrobbler_oidc_flow"
MAX_AGE_SECONDS = 600
_SALT = "scrobbler-oidc-flow"

LOGIN = "login"
LINK = "link"


class StateError(Exception):
    """The flow cookie is missing, tampered with, expired, or doesn't match the callback."""


@dataclass(frozen=True)
class Flow:
    state: str
    nonce: str
    verifier: str
    intent: str = LOGIN
    user_id: int | None = None  # who is linking, for the link intent
    next: str = ""  # where the UI should go afterwards


def new_flow(intent: str = LOGIN, user_id: int | None = None, next_url: str = "") -> Flow:
    return Flow(
        state=secrets.token_urlsafe(24),
        nonce=secrets.token_urlsafe(24),
        verifier=secrets.token_urlsafe(48),  # 64 characters, within RFC 7636's 43-128
        intent=intent,
        user_id=user_id,
        next=next_url,
    )


def code_challenge(verifier: str) -> str:
    """The S256 PKCE challenge for a verifier (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _serializer(secret_key: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret_key, salt=_SALT)


def dumps(flow: Flow, secret_key: str) -> str:
    return _serializer(secret_key).dumps(asdict(flow))


def loads(value: str | None, secret_key: str, state_param: str | None) -> Flow:
    """The flow behind a cookie, checked against the `state` the provider sent back."""
    if not value or not state_param:
        raise StateError("missing state")
    try:
        data = _serializer(secret_key).loads(value, max_age=MAX_AGE_SECONDS)
        flow = Flow(**data)
    except (BadData, TypeError) as err:
        raise StateError("invalid or expired state") from err
    if not hmac.compare_digest(flow.state.encode(), state_param.encode()):
        raise StateError("state mismatch")
    return flow
