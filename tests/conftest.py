import pytest
from flask_migrate import downgrade, upgrade
from prometheus_client import REGISTRY
from sqlalchemy import text

from scrobbler import create_app
from scrobbler.config import TestConfig
from scrobbler.extensions import db


@pytest.fixture(scope="session")
def app():
    app = create_app(TestConfig)
    with app.app_context():
        downgrade(revision="base")  # clean slate if a previous run was interrupted
        upgrade(revision="heads")  # core and federation branches
        yield app
        db.session.remove()
        downgrade(revision="base")


@pytest.fixture(autouse=True)
def _clean_tables(app):
    yield
    db.session.rollback()
    tables = ", ".join(t.name for t in db.metadata.sorted_tables)
    db.session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    db.session.commit()
    db.session.remove()  # drop identities that pointed at truncated rows


@pytest.fixture
def client(app):
    return app.test_client()


class MetricDelta:
    """Reads a metric sample now and later, so tests can assert on the increase."""

    def __init__(self, name: str, **labels: str):
        self.name, self.labels = name, labels
        self.start = self._value()

    def _value(self) -> float:
        return REGISTRY.get_sample_value(self.name, self.labels) or 0.0

    @property
    def delta(self) -> float:
        return self._value() - self.start


@pytest.fixture
def metric_delta():
    return MetricDelta


# --- Factories ------------------------------------------------------------------

import secrets  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402

from werkzeug.security import generate_password_hash  # noqa: E402

from scrobbler.lastfm.signature import sign  # noqa: E402
from scrobbler.models import ApiApp, Session, User  # noqa: E402


@pytest.fixture
def make_user():
    def make(username="alice", password="hunter22", email=None):
        user = User(
            username=username,
            email=email or f"{username}@example.com",
            password_hash=generate_password_hash(password),
        )
        db.session.add(user)
        db.session.commit()
        return user

    return make


@pytest.fixture
def make_app(make_user):
    def make(owner=None, name="Test Player"):
        app_ = ApiApp(
            api_key=secrets.token_hex(16),
            shared_secret=secrets.token_hex(16),
            name=name,
            owner=owner or make_user(username=f"owner{secrets.token_hex(3)}"),
        )
        db.session.add(app_)
        db.session.commit()
        return app_

    return make


@pytest.fixture
def make_session():
    def make(user, api_app):
        session = Session(session_key=secrets.token_hex(16), user=user, api_app=api_app)
        db.session.add(session)
        db.session.commit()
        return session

    return make


@pytest.fixture
def user(make_user):
    return make_user()


@pytest.fixture
def api_app(make_app, user):
    return make_app(owner=user)


@pytest.fixture
def session_key(make_session, user, api_app):
    return make_session(user, api_app).session_key


def signed(params: dict, secret: str) -> dict:
    """Return params plus a valid api_sig."""
    return {**params, "api_sig": sign(params, secret)}


def days_ago(days: float) -> int:
    return int((datetime.now(UTC) - timedelta(days=days)).timestamp())


@pytest.fixture
def ui_token(user):
    from scrobbler.services.accounts import issue_ui_token

    return issue_ui_token(user)


@pytest.fixture
def auth(ui_token):
    """Authorization headers for the default user."""
    return {"Authorization": f"Bearer {ui_token}"}


# --- Federation ---------------------------------------------------------------------

from scrobbler.config import TestConfig as _TestConfig  # noqa: E402

# --- OIDC ---------------------------------------------------------------------------


class OidcTestConfig(_TestConfig):
    OIDC_ENABLED = "1"
    OIDC_ISSUER = "https://idp.test"
    OIDC_CLIENT_ID = "scrobbler-client"
    OIDC_CLIENT_SECRET = "s3cret/with+chars"
    API_BASE_URL = "https://api.test"
    UI_BASE_URL = "https://ui.test"


class FederatedTestConfig(_TestConfig):
    FEDERATION_ENABLED = "1"
    FEDERATION_DOMAIN = "scrobble.test"
    FEDERATION_BASE_URL = "https://scrobble.test"
    FEDERATION_KEY_SECRET = "test-only-federation-key-secret-0123456789"
    # Lets tests federate with servers on 127.0.0.1 over http (allowed for .test only).
    FEDERATION_INSECURE_TESTING = "1"


@pytest.fixture(scope="session")
def fed_app(app):
    """A second app, with federation on, sharing the test database."""
    return create_app(FederatedTestConfig)


@pytest.fixture
def fed_client(fed_app):
    return fed_app.test_client()


@pytest.fixture
def fed_ctx(fed_app):
    """Run the test inside the federation app's context (for services using current_app)."""
    with fed_app.app_context():
        yield
        db.session.remove()


@pytest.fixture
def sharing_user(fed_ctx, user):
    """The default user, with sharing switched on."""
    from scrobbler.federation import sharing

    sharing.update(user.id, {"enabled": True, "display_name": "Alice", "bio": "Listening."})
    return user


class FakeRemote:
    """A tiny HTTP server standing in for another fediverse server.

    `routes[path] = (status, headers, body)` or a function(request) returning that;
    `requests` records what it received.
    """

    def __init__(self):
        import threading

        from werkzeug.serving import make_server
        from werkzeug.wrappers import Request, Response

        self.routes: dict = {}
        self.requests: list = []

        @Request.application
        def app(request):
            self.requests.append(
                {
                    "method": request.method,
                    "path": request.full_path.rstrip("?"),
                    "headers": dict(request.headers),
                    "body": request.get_data(),
                }
            )
            route = self.routes.get(request.path, (404, {}, b"not found"))
            # A route is (status, headers, body), or a function of the request returning one
            status, headers, body = route(request) if callable(route) else route
            if isinstance(body, dict | list):
                import json as _json

                body, headers = (
                    _json.dumps(body).encode(),
                    {"Content-Type": "application/activity+json", **headers},
                )
            return Response(body, status=status, headers=headers)

        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        # A short poll interval: shutdown() waits for the next poll
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()

    def url(self, path: str) -> str:
        return self.base + path

    def close(self):
        self.server.shutdown()


@pytest.fixture
def remote():
    server = FakeRemote()
    yield server
    server.close()


# --- Fast RSA keys --------------------------------------------------------------------------
# Generating 2048-bit keys dominates federation test time. Tests only need distinct valid
# keys, so hand out a pool generated once per run (cycling; 16 is plenty per test).

_KEY_POOL: list = []


def _pooled_rsa_key(public_exponent=65537, key_size=2048, backend=None):

    if len(_KEY_POOL) < 16:
        _KEY_POOL.append(_ORIGINAL_GENERATE(public_exponent=public_exponent, key_size=key_size))
        return _KEY_POOL[-1]
    _KEY_POOL.append(_KEY_POOL.pop(0))
    return _KEY_POOL[-1]


from cryptography.hazmat.primitives.asymmetric import rsa as _rsa_module  # noqa: E402

_ORIGINAL_GENERATE = _rsa_module.generate_private_key


@pytest.fixture(autouse=True)
def _fast_rsa_keys(monkeypatch):
    import federation_helpers
    from scrobbler.federation import keys as federation_keys

    monkeypatch.setattr(federation_keys.rsa, "generate_private_key", _pooled_rsa_key)
    monkeypatch.setattr(federation_helpers.rsa, "generate_private_key", _pooled_rsa_key)


@pytest.fixture(scope="session")
def oidc_app(app):
    """A second app, with single sign-on on, sharing the test database."""
    return create_app(OidcTestConfig)


@pytest.fixture
def idp(oidc_app):
    """A fake OpenID provider, wired in as the oidc_app's provider for one test."""
    from oidc_helpers import FakeIdp

    fake = FakeIdp()
    oidc_app.extensions["oidc_client"] = fake.client(oidc_app.extensions["oidc"])
    return fake


@pytest.fixture
def oidc_client(oidc_app, idp):
    return oidc_app.test_client()
