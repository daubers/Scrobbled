import base64
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from oidc_helpers import (
    CLIENT_ID,
    CLIENT_SECRET,
    ISSUER,
    REDIRECT_URI,
    FakeIdp,
    make_config,
    new_key,
)
from scrobbler.oidc import state
from scrobbler.oidc.client import METADATA_TTL, OidcError


@pytest.fixture
def idp():
    return FakeIdp()


NONCE = "the-nonce"


# --- Discovery -------------------------------------------------------------------


def test_discovery_is_fetched_once_and_cached(idp):
    client = idp.client()
    client.metadata()
    client.metadata()
    assert idp.gets == [f"{ISSUER}/.well-known/openid-configuration"]


def test_discovery_is_refetched_after_its_ttl(idp):
    now = [time.time()]
    client = idp.client(clock=lambda: now[0])
    client.metadata()
    now[0] += METADATA_TTL + 1
    client.metadata()
    assert len(idp.gets) == 2


def test_issuer_with_trailing_slash(idp):
    other = FakeIdp("https://idp.test/realm/")
    other.metadata_overrides = {"issuer": "https://idp.test/realm/"}
    client = other.client(make_config(issuer="https://idp.test/realm/"))
    client.metadata()
    assert other.gets == ["https://idp.test/realm/.well-known/openid-configuration"]


def test_discovery_for_a_different_issuer_is_refused(idp):
    idp.metadata_overrides = {"issuer": "https://evil.test"}
    with pytest.raises(OidcError) as err:
        idp.client().metadata()
    assert err.value.reason == "idp_error"


@pytest.mark.parametrize("missing", ["authorization_endpoint", "token_endpoint", "jwks_uri"])
def test_discovery_needs_the_endpoints(idp, missing):
    idp.metadata_overrides = {missing: None}
    with pytest.raises(OidcError):
        idp.client().metadata()


def test_discovered_endpoints_must_be_https(idp):
    idp.metadata_overrides = {"token_endpoint": "http://idp.test/token"}
    with pytest.raises(OidcError):
        idp.client().metadata()


def test_a_local_provider_may_use_http():
    local = FakeIdp("http://localhost:8081/realms/dev")
    client = local.client(make_config(issuer="http://localhost:8081/realms/dev"))
    assert client.metadata()["token_endpoint"].startswith("http://localhost:8081")


# --- Authorization URL ---------------------------------------------------------------


def test_authorization_url(idp):
    challenge = state.code_challenge("v" * 64)
    url = idp.client().authorization_url("st", NONCE, challenge)
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{ISSUER}/authorize"
    query = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert query == {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": "openid profile email",
        "state": "st",
        "nonce": NONCE,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }


def test_authorization_url_keeps_the_endpoints_own_query(idp):
    idp.metadata_overrides = {"authorization_endpoint": f"{ISSUER}/authorize?tenant=a"}
    query = parse_qs(urlsplit(idp.client().authorization_url("s", "n", "c")).query)
    assert query["tenant"] == ["a"]
    assert query["state"] == ["s"]


# --- Code exchange -------------------------------------------------------------------


def test_exchange_sends_the_verifier_and_basic_credentials(idp):
    id_token = idp.id_token(NONCE)
    idp.issue_code("abc", id_token)
    assert idp.client().exchange_code("abc", "verifier-123") == id_token
    url, data, headers = idp.posts[0]
    assert url == f"{ISSUER}/token"
    assert data == {
        "grant_type": "authorization_code",
        "code": "abc",
        "redirect_uri": REDIRECT_URI,
        "code_verifier": "verifier-123",
    }
    # RFC 6749 2.3.1: id and secret are form-urlencoded before the base64
    expected = base64.b64encode(f"{CLIENT_ID}:s3cret%2Fwith%2Bchars".encode()).decode()
    assert headers == {"Authorization": f"Basic {expected}"}


def test_exchange_uses_post_credentials_when_only_that_is_offered(idp):
    idp.metadata_overrides = {"token_endpoint_auth_methods_supported": ["client_secret_post"]}
    idp.issue_code("abc", idp.id_token(NONCE))
    idp.client().exchange_code("abc", "v")
    _, data, headers = idp.posts[0]
    assert data["client_id"] == CLIENT_ID and data["client_secret"] == CLIENT_SECRET
    assert "Authorization" not in headers


def test_public_client_sends_only_its_id(idp):
    idp.issue_code("abc", idp.id_token(NONCE))
    idp.client(make_config(client_secret="")).exchange_code("abc", "v")
    _, data, headers = idp.posts[0]
    assert data["client_id"] == CLIENT_ID
    assert "client_secret" not in data and headers == {}


def test_exchange_failures_are_idp_errors(idp):
    with pytest.raises(OidcError) as err:
        idp.client().exchange_code("never-issued", "v")
    assert err.value.reason == "idp_error"


def test_exchange_without_an_id_token(idp):
    idp.token_body_override = {"access_token": "x"}
    with pytest.raises(OidcError) as err:
        idp.client().exchange_code("abc", "v")
    assert err.value.reason == "idp_error"


# --- ID token validation ---------------------------------------------------------------


def validate(idp, token, nonce=NONCE, client=None):
    return (client or idp.client()).validate_id_token(token, nonce)


def rejected(idp, token, **kwargs):
    with pytest.raises(OidcError) as err:
        validate(idp, token, **kwargs)
    assert err.value.reason == "token_invalid"
    return err.value


def test_valid_token(idp):
    claims = validate(idp, idp.id_token(NONCE, sub="alice-123", preferred_username="alice"))
    assert claims["sub"] == "alice-123" and claims["preferred_username"] == "alice"


def test_signature_from_another_key(idp):
    rejected(idp, idp.id_token(NONCE, key=new_key("key-1")))  # same kid, different key


def test_unknown_key_id(idp):
    rejected(idp, idp.id_token(NONCE, key=new_key("rotated-away")))


def test_wrong_issuer(idp):
    rejected(idp, idp.id_token(NONCE, iss="https://evil.test"))


def test_wrong_audience(idp):
    rejected(idp, idp.id_token(NONCE, aud="someone-else"))


def test_audience_list_including_this_client(idp):
    token = idp.id_token(NONCE, aud=[CLIENT_ID, "other"], azp=CLIENT_ID)
    assert validate(idp, token)["sub"] == "sub-1"


def test_audience_list_needs_matching_azp(idp):
    rejected(idp, idp.id_token(NONCE, aud=[CLIENT_ID, "other"]))
    rejected(idp, idp.id_token(NONCE, aud=[CLIENT_ID, "other"], azp="other"))


def test_expired(idp):
    rejected(idp, idp.id_token(NONCE, exp=1))


def test_clock_leeway_allows_a_little_skew(idp):
    assert validate(idp, idp.id_token(NONCE, exp=int(time.time()) - 30))


def test_missing_exp(idp):
    rejected(idp, idp.id_token(NONCE, exp=None))


def test_wrong_nonce(idp):
    rejected(idp, idp.id_token("some-other-nonce"))


def test_missing_nonce(idp):
    rejected(idp, idp.id_token(None))


def test_missing_subject(idp):
    rejected(idp, idp.id_token(NONCE, sub=None))


def test_non_string_subject(idp):
    rejected(idp, idp.id_token(NONCE, sub=12345))


def test_garbage(idp):
    rejected(idp, "not.a.jwt")
    rejected(idp, "")


def test_alg_none_is_refused(idp):
    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = b64(b'{"alg":"none","typ":"JWT","kid":"key-1"}')
    body = b64(
        b'{"iss":"https://idp.test","aud":"scrobbler-client","sub":"x","nonce":"the-nonce",'
        b'"exp":4102444800}'
    )
    rejected(idp, f"{header}.{body}.")


def test_hmac_signed_with_the_public_key_is_refused(idp):
    # The classic confusion attack: sign with HS256 using the (public) key as the secret.
    # joserfc won't build such a token for us, so assemble it by hand.
    import hashlib
    import hmac
    import json

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": "key-1"}).encode())
    body = b64(
        json.dumps(
            {"iss": ISSUER, "aud": CLIENT_ID, "sub": "x", "nonce": NONCE, "exp": 4102444800}
        ).encode()
    )
    signature = hmac.new(
        idp.key.as_pem(private=False), f"{header}.{body}".encode(), hashlib.sha256
    ).digest()
    rejected(idp, f"{header}.{body}.{b64(signature)}")


def test_a_rotated_key_is_picked_up_by_refetching_the_key_set(idp):
    now = [time.time()]
    client = idp.client(clock=lambda: now[0])
    validate(idp, idp.id_token(NONCE), client=client)  # primes the cache with key-1
    rotated = new_key("key-2")
    idp.published_keys = [rotated]
    now[0] += 120  # past the minimum refetch interval
    assert validate(idp, idp.id_token(NONCE, key=rotated), client=client)["sub"] == "sub-1"


def test_unknown_keys_cant_make_us_refetch_in_a_loop(idp):
    now = [time.time()]
    client = idp.client(clock=lambda: now[0])
    validate(idp, idp.id_token(NONCE), client=client)
    fetches = idp.gets.count(f"{ISSUER}/jwks")
    for _ in range(5):
        rejected(idp, idp.id_token(NONCE, key=new_key("bogus")), client=client)
    assert idp.gets.count(f"{ISSUER}/jwks") == fetches  # all within the interval
