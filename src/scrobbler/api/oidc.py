"""Single sign-on through an OpenID Connect provider.

`login` and `callback` are browser navigations, not API calls: the user's browser goes
to the provider and comes back, so they answer with redirects, and with errors as a
`?error=` on a UI page rather than JSON. The UI then swaps the one-time `code` it was
sent back with for a bearer token at `exchange`.
"""

import logging
import re
from urllib.parse import urlencode

from flask import current_app, g, redirect, request, url_for
from flask_smorest import Blueprint, abort

from scrobbler import metrics, oidc
from scrobbler.api.decorators import authenticated
from scrobbler.oidc import service, state
from scrobbler.oidc.client import OidcError
from scrobbler.schemas import (
    ErrorSchema,
    OidcCallbackQuerySchema,
    OidcExchangeSchema,
    OidcLinkStartSchema,
    OidcLoginQuerySchema,
    OidcProvidersSchema,
    TokenSchema,
)
from scrobbler.services import accounts

log = logging.getLogger(__name__)

blp = Blueprint("OIDC", __name__, description="Sign in through an OpenID Connect provider")

COOKIE_PATH = "/api/v1/auth/oidc"
# The same rule as safeNext() in the UI: a page of the UI, never an arbitrary URL.
NEXT_RE = re.compile(r"^[a-z]+\.html(\?[\w=&%.-]*)?$")

_REDIRECT_HEADERS = {"Location": {"description": "Where to go next", "schema": {"type": "string"}}}


def _config():
    return oidc.get_config(current_app)


def _require_enabled() -> None:
    if not _config().enabled:
        abort(404, code="oidc_disabled", message="Single sign-on isn't enabled")


def _ui_url(page: str, **params: str) -> str:
    query = urlencode({k: v for k, v in params.items() if v})
    return f"{current_app.config['UI_BASE_URL']}/{page}" + (f"?{query}" if query else "")


def _done(response):
    """Finish a browser navigation: forget the flow cookie and keep this out of caches."""
    response.delete_cookie(state.COOKIE_NAME, path=COOKIE_PATH)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"  # the URL may carry a login code
    return response


def _fail(intent: str, reason: str):
    """Send the browser back to the UI page it started from, with the reason."""
    if intent == state.LINK:
        metrics.oidc_links_total.labels(result=reason).inc()
        return _done(redirect(_ui_url("account.html", oidc_error=reason)))
    metrics.oidc_logins_total.labels(result=reason).inc()
    return _done(redirect(_ui_url("login.html", error=reason)))


@blp.route("/providers", methods=["GET"])
@blp.response(200, OidcProvidersSchema)
def providers():
    """Is single sign-on offered?

    The login page uses this to decide whether to show a sign-in button.
    """
    config = _config()
    return {"enabled": config.enabled, "label": config.button_label if config.enabled else ""}


@blp.route("/login", methods=["GET"])
@blp.arguments(OidcLoginQuerySchema, location="query")
@blp.response(302, description="To the provider's sign-in page", headers=_REDIRECT_HEADERS)
@blp.alt_response(404, schema=ErrorSchema, description="Single sign-on isn't enabled")
def login(args):
    """Start signing in

    Send the browser here. It is redirected to the provider and, afterwards, to
    `callback`. With a `link_ticket` (from `POST /auth/oidc/link`) it connects the
    provider to that user's account instead of signing in.
    """
    _require_enabled()
    secret = current_app.config["SECRET_KEY"]
    if ticket := args.get("link_ticket"):
        try:
            user_id = state.read_link_ticket(ticket, secret)
        except state.StateError:
            return _fail(state.LINK, "state_invalid")
        if accounts.get_user(user_id) is None:
            return _fail(state.LINK, "state_invalid")
        flow = state.new_flow(state.LINK, user_id=user_id)
    else:
        next_url = args.get("next", "")
        flow = state.new_flow(state.LOGIN, next_url=next_url if NEXT_RE.match(next_url) else "")
    try:
        target = oidc.get_client(current_app).authorization_url(
            flow.state, flow.nonce, state.code_challenge(flow.verifier)
        )
    except OidcError as err:
        log.warning("OIDC can't start: %s", err)
        return _fail(flow.intent, "idp_error")
    response = redirect(target)
    response.set_cookie(
        state.COOKIE_NAME,
        state.dumps(flow, secret),
        max_age=state.MAX_AGE_SECONDS,
        path=COOKIE_PATH,
        httponly=True,
        secure=_config().redirect_uri.startswith("https://"),
        samesite="Lax",  # the provider's redirect back is a cross-site top-level GET
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@blp.route("/callback", methods=["GET"])
@blp.arguments(OidcCallbackQuerySchema, location="query")
@blp.response(
    302,
    description=(
        "To the UI. Signing in: `login.html?code=...` on success, or `login.html?error=...`. "
        "Connecting: `account.html?oidc=linked` or `account.html?oidc_error=...`. Errors are "
        "one of `cancelled`, `state_invalid`, `token_invalid`, `idp_error`, "
        "`provisioning_disabled`, `already_linked` or `already_connected`."
    ),
    headers=_REDIRECT_HEADERS,
)
@blp.alt_response(404, schema=ErrorSchema, description="Single sign-on isn't enabled")
def callback(args):
    """Where the provider sends the browser back to

    Register this URL as the redirect URI at the provider. It checks the sign-in state,
    exchanges the code, verifies the ID token and then either signs the user in (handing
    the UI a one-time code to swap for a bearer token) or connects the provider to the
    account that asked to.
    """
    _require_enabled()
    try:
        flow = state.loads(
            request.cookies.get(state.COOKIE_NAME),
            current_app.config["SECRET_KEY"],
            args.get("state"),
        )
    except state.StateError as err:
        log.info("OIDC callback with bad state: %s", err)
        return _fail(state.LOGIN, "state_invalid")  # we don't know what it was for
    if error := args.get("error"):
        log.info("OIDC provider answered %s: %s", error, args.get("error_description", ""))
        return _fail(flow.intent, "cancelled" if error == "access_denied" else "idp_error")
    if not args.get("code"):
        return _fail(flow.intent, "idp_error")
    client = oidc.get_client(current_app)
    try:
        claims = client.validate_id_token(
            client.exchange_code(args["code"], flow.verifier), flow.nonce
        )
    except OidcError as err:
        log.warning("OIDC %s failed (%s): %s", flow.intent, err.reason, err)
        return _fail(flow.intent, err.reason)
    if flow.intent == state.LINK:
        return _connect(flow, claims)
    return _sign_in(flow, claims)


def _sign_in(flow: state.Flow, claims: dict):
    try:
        user = service.sign_in(claims, _config().auto_create)
    except service.LoginError as err:
        return _fail(state.LOGIN, err.reason)
    code = service.create_login_code(user)
    metrics.oidc_logins_total.labels(result="success").inc()
    return _done(redirect(_ui_url("login.html", code=code, next=flow.next)))


def _connect(flow: state.Flow, claims: dict):
    user = accounts.get_user(flow.user_id) if flow.user_id is not None else None
    if user is None:
        return _fail(state.LINK, "state_invalid")
    try:
        service.link_identity(user, claims)
    except service.LinkError as err:
        return _fail(state.LINK, err.reason)
    metrics.oidc_links_total.labels(result="success").inc()
    return _done(redirect(_ui_url("account.html", oidc="linked")))


@blp.route("/exchange", methods=["POST"])
@blp.arguments(OidcExchangeSchema)
@blp.response(200, TokenSchema)
@blp.alt_response(400, schema=ErrorSchema, description="Unknown, already used or expired code")
@blp.alt_response(404, schema=ErrorSchema, description="Single sign-on isn't enabled")
def exchange(body):
    """Swap a sign-in code for a bearer token

    The code comes from the redirect back to the UI. It works once and expires after a
    minute. The response is the same as `POST /auth/login`.
    """
    _require_enabled()
    user = service.redeem_login_code(body["code"])
    if user is None:
        abort(400, code="invalid_code", message="That sign-in code is invalid or has expired")
    metrics.ui_logins_total.labels(result="success").inc()
    return {"token": accounts.issue_ui_token(user), "user": user}


@blp.route("/link", methods=["POST"])
@authenticated(blp)
@blp.response(200, OidcLinkStartSchema)
@blp.alt_response(404, schema=ErrorSchema, description="Single sign-on isn't enabled")
@blp.alt_response(409, schema=ErrorSchema, description="A provider is already connected")
def start_link():
    """Start connecting your account to the provider

    Returns a path on this API. Navigate the browser to it (the API's origin plus this
    path): it signs in at the provider and comes back to the account page. The path is
    valid for a minute.
    """
    _require_enabled()
    if service.get_identity(g.user) is not None:
        abort(409, code="already_connected", message="You've already connected an SSO account")
    ticket = state.make_link_ticket(g.user.id, current_app.config["SECRET_KEY"])
    return {"url": url_for("OIDC.login", link_ticket=ticket)}


@blp.route("/link", methods=["DELETE"])
@authenticated(blp)
@blp.response(204)
@blp.alt_response(409, schema=ErrorSchema, description="You'd have no way left to sign in")
def unlink():
    """Disconnect your single sign-on account

    You must have a password to fall back on; set one first with `PUT /auth/password`.
    """
    try:
        removed = service.unlink_identity(g.user)
    except service.LinkError as err:
        abort(409, code=err.reason, message=str(err))
    if removed:
        metrics.oidc_links_total.labels(result="unlinked").inc()
