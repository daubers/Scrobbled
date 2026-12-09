"""A fake OpenID provider for tests: no network, a real RSA key, real signed tokens."""

import time

from joserfc import jwt
from joserfc.jwk import RSAKey

from scrobbler.oidc.client import OidcClient, OidcError
from scrobbler.oidc.config import OidcConfig

ISSUER = "https://idp.test"
CLIENT_ID = "scrobbler-client"
CLIENT_SECRET = "s3cret/with+chars"
REDIRECT_URI = "https://api.test/api/v1/auth/oidc/callback"


def make_config(**overrides) -> OidcConfig:
    values = {
        "enabled": True,
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "redirect_uri": REDIRECT_URI,
    }
    return OidcConfig(**{**values, **overrides})


def new_key(kid: str = "key-1") -> RSAKey:
    return RSAKey.generate_key(2048, parameters={"kid": kid, "use": "sig"})


class FakeIdp:
    """Implements the client's Http protocol and records what it was asked."""

    def __init__(self, issuer: str = ISSUER):
        self.issuer = issuer
        self.key = new_key()
        self.published_keys = [self.key]
        self.metadata_overrides: dict = {}
        self.token_status = 200
        self.token_body_override: dict | None = None
        self.codes: dict[str, str] = {}  # authorization code -> id token
        self.gets: list[str] = []
        self.posts: list[tuple[str, dict, dict]] = []

    # -- the Http protocol --------------------------------------------------------

    def metadata(self) -> dict:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/jwks",
            **self.metadata_overrides,
        }

    def get_json(self, url: str) -> dict:
        self.gets.append(url)
        if url.endswith("/.well-known/openid-configuration"):
            return self.metadata()
        if url == f"{self.issuer}/jwks":
            return {"keys": [k.as_dict(private=False) for k in self.published_keys]}
        raise OidcError("idp_error", f"{url} answered 404")

    def post_form(self, url: str, data: dict, headers: dict) -> tuple[int, dict]:
        self.posts.append((url, dict(data), dict(headers)))
        if self.token_body_override is not None:
            return self.token_status, self.token_body_override
        id_token = self.codes.get(data.get("code", ""))
        if self.token_status != 200 or id_token is None:
            return (self.token_status if self.token_status != 200 else 400), {
                "error": "invalid_grant"
            }
        return 200, {"id_token": id_token, "access_token": "unused", "token_type": "Bearer"}

    # -- issuing tokens -----------------------------------------------------------

    def id_token(
        self,
        nonce: str,
        sub: str = "sub-1",
        key: RSAKey | None = None,
        alg: str = "RS256",
        **claims,
    ) -> str:
        now = int(time.time())
        body = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "sub": sub,
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            **claims,
        }
        body = {k: v for k, v in body.items() if v is not None}  # None removes a claim
        signing_key = key or self.key
        header = {"alg": alg, "kid": signing_key.kid}
        return jwt.encode(header, body, signing_key)

    def issue_code(self, code: str, id_token: str) -> str:
        self.codes[code] = id_token
        return code

    def client(self, config: OidcConfig | None = None, **kwargs) -> OidcClient:
        return OidcClient(config or make_config(), http=self, **kwargs)
