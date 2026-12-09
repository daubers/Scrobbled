import pytest
from itsdangerous import URLSafeTimedSerializer

from scrobbler.oidc import state
from scrobbler.oidc.config import OidcConfig, OidcConfigError

SECRET = "a-test-secret-key"


def test_pkce_challenge_matches_the_rfc_7636_example():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert state.code_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_new_flows_are_random_and_pkce_sized():
    a, b = state.new_flow(), state.new_flow()
    assert a.state != b.state and a.nonce != b.nonce and a.verifier != b.verifier
    assert 43 <= len(a.verifier) <= 128


def test_round_trip():
    flow = state.new_flow(state.LINK, user_id=7, next_url="account.html")
    assert state.loads(state.dumps(flow, SECRET), SECRET, flow.state) == flow


def test_state_must_match_the_callback():
    flow = state.new_flow()
    with pytest.raises(state.StateError):
        state.loads(state.dumps(flow, SECRET), SECRET, "a-different-state")


def test_missing_cookie_or_state_param():
    flow = state.new_flow()
    with pytest.raises(state.StateError):
        state.loads(None, SECRET, flow.state)
    with pytest.raises(state.StateError):
        state.loads(state.dumps(flow, SECRET), SECRET, None)


def test_tampered_or_wrongly_signed():
    flow = state.new_flow()
    cookie = state.dumps(flow, SECRET)
    with pytest.raises(state.StateError):
        state.loads(cookie[:-2] + "xx", SECRET, flow.state)
    with pytest.raises(state.StateError):
        state.loads(cookie, "another-secret", flow.state)


def test_other_signed_values_are_not_flows():
    # A token signed with the same secret but another salt (or shape) must not be accepted.
    flow = state.new_flow()
    other = URLSafeTimedSerializer(SECRET, salt="something-else").dumps({"state": flow.state})
    with pytest.raises(state.StateError):
        state.loads(other, SECRET, flow.state)
    same_salt_wrong_shape = URLSafeTimedSerializer(SECRET, salt="scrobbler-oidc-flow").dumps(
        {"state": flow.state}
    )
    with pytest.raises(state.StateError):
        state.loads(same_salt_wrong_shape, SECRET, flow.state)


def test_expired(monkeypatch):
    flow = state.new_flow()
    cookie = state.dumps(flow, SECRET)
    monkeypatch.setattr(state, "MAX_AGE_SECONDS", -1)
    with pytest.raises(state.StateError):
        state.loads(cookie, SECRET, flow.state)


# --- Config ----------------------------------------------------------------------------


def config(**overrides):
    values = {
        "OIDC_ENABLED": "1",
        "OIDC_ISSUER": "https://idp.test",
        "OIDC_CLIENT_ID": "client",
        "API_BASE_URL": "https://api.test/",
        "SECRET_KEY": SECRET,
        **overrides,
    }
    return OidcConfig.from_mapping(values)


def test_off_by_default_and_unvalidated():
    assert OidcConfig.from_mapping({"OIDC_ENABLED": "0", "OIDC_ISSUER": "junk"}).enabled is False


def test_redirect_uri_is_derived_from_the_api_base_url():
    assert config().redirect_uri == "https://api.test/api/v1/auth/oidc/callback"
    explicit = config(OIDC_REDIRECT_URI="https://api.test/cb")
    assert explicit.redirect_uri == "https://api.test/cb"


def test_defaults():
    result = config()
    assert result.scopes == ("openid", "profile", "email")
    assert result.auto_create is True
    assert config(OIDC_AUTO_CREATE="0").auto_create is False
    assert config(OIDC_SCOPES="openid email").scopes == ("openid", "email")


@pytest.mark.parametrize(
    "overrides",
    [
        {"OIDC_ISSUER": ""},
        {"OIDC_ISSUER": "http://idp.example.com"},  # plain http to a remote host
        {"OIDC_ISSUER": "https://user:pw@idp.test"},
        {"OIDC_CLIENT_ID": ""},
        {"OIDC_SCOPES": "profile email"},
        {"API_BASE_URL": ""},
        {"API_BASE_URL": "http://api.example.com"},
        {"SECRET_KEY": ""},
        {"SECRET_KEY": "dev-insecure-secret"},
    ],
)
def test_invalid_config_is_refused_at_startup(overrides):
    with pytest.raises(OidcConfigError):
        config(**overrides)


def test_http_is_fine_for_localhost():
    result = config(
        OIDC_ISSUER="http://localhost:8081/realms/dev", API_BASE_URL="http://localhost:5050"
    )
    assert result.enabled


def test_dev_secret_is_tolerated_under_test():
    assert config(SECRET_KEY="dev-insecure-secret", TESTING=True).enabled


def test_repr_hides_the_secret():
    assert "hunter2" not in repr(config(OIDC_CLIENT_SECRET="hunter2"))
