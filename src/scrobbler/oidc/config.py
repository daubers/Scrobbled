import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

DEV_SECRET_KEY = "dev-insecure-secret"
CALLBACK_PATH = "/api/v1/auth/oidc/callback"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class OidcConfigError(ValueError):
    pass


def _flag(value) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def url_is_acceptable(url: str) -> bool:
    """https, or plain http to this machine (for a local IdP while developing)."""
    parts = urlsplit(url)
    if not parts.hostname or parts.username or parts.password or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS)


@dataclass(frozen=True)
class OidcConfig:
    enabled: bool = False
    issuer: str = ""
    client_id: str = ""
    client_secret: str = ""  # empty for a public client (PKCE only)
    scopes: tuple[str, ...] = ("openid", "profile", "email")
    auto_create: bool = True
    button_label: str = "Single sign-on"
    redirect_uri: str = ""

    @classmethod
    def from_mapping(cls, config: Mapping) -> "OidcConfig":
        """Read OIDC_* from the Flask config, falling back to the environment."""

        def get(key: str, default: str = "") -> str:
            value = config.get(key)
            return str(value if value is not None else os.environ.get(key, default)).strip()

        redirect_uri = get("OIDC_REDIRECT_URI")
        api_base_url = get("API_BASE_URL").rstrip("/")
        if not redirect_uri and api_base_url:
            redirect_uri = api_base_url + CALLBACK_PATH
        result = cls(
            enabled=_flag(get("OIDC_ENABLED", "0")),
            issuer=get("OIDC_ISSUER"),
            client_id=get("OIDC_CLIENT_ID"),
            client_secret=get("OIDC_CLIENT_SECRET"),
            scopes=tuple(get("OIDC_SCOPES", "openid profile email").split()),
            auto_create=_flag(get("OIDC_AUTO_CREATE", "1")),
            button_label=get("OIDC_BUTTON_LABEL", "Single sign-on") or "Single sign-on",
            redirect_uri=redirect_uri,
        )
        result.validate(
            secret_key=str(config.get("SECRET_KEY") or ""), testing=bool(config.get("TESTING"))
        )
        return result

    def validate(self, secret_key: str = "", testing: bool = False) -> None:
        if not self.enabled:
            return
        if not self.issuer or not url_is_acceptable(self.issuer):
            raise OidcConfigError(
                "OIDC_ISSUER must be the provider's https:// issuer URL when OIDC_ENABLED is on."
            )
        if not self.client_id:
            raise OidcConfigError("OIDC_CLIENT_ID is required when OIDC_ENABLED is on.")
        if "openid" not in self.scopes:
            raise OidcConfigError("OIDC_SCOPES must include openid.")
        if not self.redirect_uri or not url_is_acceptable(self.redirect_uri):
            raise OidcConfigError(
                f"Set API_BASE_URL (or OIDC_REDIRECT_URI) to the public https:// URL of this API; "
                f"the provider must allow {CALLBACK_PATH} under it as a redirect URI."
            )
        if not testing and (not secret_key or secret_key == DEV_SECRET_KEY):
            raise OidcConfigError(
                "SECRET_KEY must be set to a private value when OIDC_ENABLED is on; it signs "
                "the sign-in state."
            )

    def __repr__(self) -> str:  # never print the secret
        return (
            f"OidcConfig(enabled={self.enabled}, issuer={self.issuer!r}, "
            f"client_id={self.client_id!r}, client_secret=***, redirect_uri={self.redirect_uri!r})"
        )
