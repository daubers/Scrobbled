"""OpenID Connect sign-in: optional and self-contained.

The rest of Scrobbled only calls `init_app(app)` (from `create_app`). With OIDC_ENABLED
off (the default) nothing is registered. See docs/design/oidc.md.
"""

import logging

from flask import Flask

from scrobbler.oidc.client import OidcClient
from scrobbler.oidc.config import OidcConfig

log = logging.getLogger(__name__)


def init_app(app: Flask) -> None:
    config = OidcConfig.from_mapping(app.config)
    app.extensions["oidc"] = config
    if not config.enabled:
        return
    # The provider is only contacted when someone signs in, so a provider that is down
    # at startup doesn't stop the API from starting.
    app.extensions["oidc_client"] = OidcClient(config)
    log.info("OIDC enabled: issuer %s, redirect URI %s", config.issuer, config.redirect_uri)


def get_config(app: Flask) -> OidcConfig:
    return app.extensions["oidc"]


def get_client(app: Flask) -> OidcClient | None:
    return app.extensions.get("oidc_client")
