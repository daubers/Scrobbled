"""Talking to the OpenID provider: discovery, the code exchange and ID-token validation.

The provider is one the administrator configured, so (unlike federation, which fetches
arbitrary remote servers) there's no SSRF guard here, and a provider on a private
network works. Every URL still has to be https (or http to localhost).
"""

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from base64 import b64encode
from collections.abc import Callable
from typing import Protocol
from urllib.parse import urlencode, urlsplit, urlunsplit

from joserfc import jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import KeySet

from scrobbler.oidc.config import OidcConfig, url_is_acceptable

MAX_BYTES = 1024 * 1024
TIMEOUT_SECONDS = 10
METADATA_TTL = 3600
JWKS_TTL = 3600
JWKS_REFRESH_MIN_INTERVAL = 60  # an unknown key id may refetch the keys, but not more often
CLOCK_LEEWAY_SECONDS = 60
# Asymmetric algorithms only: never "none", and never HMAC (which would let a token be
# "signed" with the public key).
ALLOWED_ALGORITHMS = [
    "RS256",
    "RS384",
    "RS512",
    "PS256",
    "PS384",
    "PS512",
    "ES256",
    "ES384",
    "ES512",
    "EdDSA",
]


class OidcError(Exception):
    """reason: idp_error (the provider or its documents misbehaved) or token_invalid."""

    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(message)


class Http(Protocol):
    def get_json(self, url: str) -> dict: ...

    def post_form(
        self, url: str, data: dict[str, str], headers: dict[str, str]
    ) -> tuple[int, dict]: ...


class UrllibHttp:
    """The real transport. Tests substitute a fake provider."""

    def _open(self, request: urllib.request.Request) -> tuple[int, dict]:
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                status, body = response.status, response.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as err:
            status, body = err.code, err.read(MAX_BYTES + 1)
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise OidcError("idp_error", f"can't reach {request.full_url}: {err}") from err
        if len(body) > MAX_BYTES:
            raise OidcError("idp_error", f"{request.full_url} sent too much data")
        try:
            document = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            document = {}
        return status, document if isinstance(document, dict) else {}

    def get_json(self, url: str) -> dict:
        status, document = self._open(
            urllib.request.Request(url, headers={"Accept": "application/json"})
        )
        if status != 200:
            raise OidcError("idp_error", f"{url} answered {status}")
        return document

    def post_form(
        self, url: str, data: dict[str, str], headers: dict[str, str]
    ) -> tuple[int, dict]:
        request = urllib.request.Request(
            url,
            data=urlencode(data).encode(),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
                **headers,
            },
            method="POST",
        )
        return self._open(request)


class OidcClient:
    def __init__(
        self,
        config: OidcConfig,
        http: Http | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.config = config
        self.http = http or UrllibHttp()
        self.clock = clock
        self._lock = threading.Lock()
        self._metadata: dict | None = None
        self._metadata_at = 0.0
        self._keys: KeySet | None = None
        self._keys_at = 0.0

    # --- Discovery ----------------------------------------------------------------

    def metadata(self) -> dict:
        with self._lock:
            if self._metadata is None or self.clock() - self._metadata_at > METADATA_TTL:
                self._metadata = self._discover()
                self._metadata_at = self.clock()
            return self._metadata

    def _discover(self) -> dict:
        url = self.config.issuer.rstrip("/") + "/.well-known/openid-configuration"
        document = self.http.get_json(url)
        if document.get("issuer") != self.config.issuer:
            raise OidcError(
                "idp_error",
                f"discovery document is for {document.get('issuer')!r}, not {self.config.issuer!r}",
            )
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = document.get(key)
            if not isinstance(value, str) or not url_is_acceptable(value):
                raise OidcError("idp_error", f"discovery document has no usable {key}")
        return document

    def _keyset(self, force: bool = False) -> KeySet:
        """The provider's signing keys. `force` refetches (a token named an unknown key)."""
        uri = self.metadata()["jwks_uri"]
        with self._lock:
            age = self.clock() - self._keys_at
            stale = self._keys is None or age > JWKS_TTL
            if stale or (force and age > JWKS_REFRESH_MIN_INTERVAL):
                try:
                    self._keys = KeySet.import_key_set(self.http.get_json(uri))
                except (JoseError, ValueError, KeyError, TypeError) as err:
                    raise OidcError("idp_error", f"{uri} isn't a usable key set") from err
                self._keys_at = self.clock()
            return self._keys

    # --- Authorization code flow --------------------------------------------------

    def authorization_url(self, state: str, nonce: str, code_challenge: str) -> str:
        endpoint = urlsplit(self.metadata()["authorization_endpoint"])
        params = urllib.parse.parse_qsl(endpoint.query)
        params += [
            ("response_type", "code"),
            ("client_id", self.config.client_id),
            ("redirect_uri", self.config.redirect_uri),
            ("scope", " ".join(self.config.scopes)),
            ("state", state),
            ("nonce", nonce),
            ("code_challenge", code_challenge),
            ("code_challenge_method", "S256"),
        ]
        return urlunsplit(endpoint._replace(query=urlencode(params)))

    def exchange_code(self, code: str, code_verifier: str) -> str:
        """Swap an authorization code for the ID token (a compact JWT string)."""
        metadata = self.metadata()
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.config.redirect_uri,
            "code_verifier": code_verifier,
        }
        headers: dict[str, str] = {}
        methods = metadata.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if self.config.client_secret and (
            "client_secret_basic" in methods or "client_secret_post" not in methods
        ):
            quoted = (
                urllib.parse.quote(self.config.client_id, safe=""),
                urllib.parse.quote(self.config.client_secret, safe=""),
            )
            headers["Authorization"] = "Basic " + b64encode(":".join(quoted).encode()).decode()
        else:
            data["client_id"] = self.config.client_id
            if self.config.client_secret:
                data["client_secret"] = self.config.client_secret
        status, body = self.http.post_form(metadata["token_endpoint"], data, headers)
        if status != 200:
            raise OidcError(
                "idp_error",
                f"token endpoint answered {status}: {body.get('error', 'no error given')}",
            )
        id_token = body.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OidcError("idp_error", "token response has no id_token")
        return id_token

    # --- ID token -----------------------------------------------------------------

    def validate_id_token(self, id_token: str, nonce: str) -> dict:
        """Verify the signature and the claims, and return them."""
        token = None
        for attempt in (0, 1):
            try:
                token = jwt.decode(
                    id_token, self._keyset(force=attempt == 1), algorithms=ALLOWED_ALGORITHMS
                )
                break
            except InvalidKeyIdError as err:
                if attempt == 1:  # the keys were just refetched and still don't have it
                    raise OidcError("token_invalid", "signed with an unknown key") from err
            except (JoseError, ValueError) as err:
                raise OidcError("token_invalid", f"can't verify the ID token: {err}") from err
        claims = token.claims
        registry = jwt.JWTClaimsRegistry(
            now=int(self.clock()),
            leeway=CLOCK_LEEWAY_SECONDS,
            iss={"essential": True, "value": self.config.issuer},
            aud={"essential": True, "value": self.config.client_id},
            sub={"essential": True},
            exp={"essential": True},
            nonce={"essential": True, "value": nonce},
        )
        try:
            registry.validate(claims)
        except JoseError as err:
            raise OidcError("token_invalid", f"bad ID token claims: {err}") from err
        if not isinstance(claims["sub"], str) or not claims["sub"] or len(claims["sub"]) > 255:
            raise OidcError("token_invalid", "bad subject")
        audience = claims["aud"]
        if (
            isinstance(audience, list)
            and len(audience) > 1
            and (claims.get("azp") != self.config.client_id)
        ):
            raise OidcError("token_invalid", "multiple audiences but azp isn't this client")
        return claims
