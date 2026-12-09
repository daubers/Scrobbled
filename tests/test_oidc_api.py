import dataclasses
from urllib.parse import parse_qs, urlsplit

import pytest

from scrobbler.extensions import db
from scrobbler.models import User
from scrobbler.oidc import service, state

API = "https://api.test"
BASE = "/api/v1/auth/oidc"
UI = "https://ui.test"


def query_of(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def begin(client, **query):
    response = client.get(f"{BASE}/login", query_string=query, base_url=API)
    assert response.status_code == 302, response.get_data(as_text=True)
    return response, query_of(response.location)


def finish(client, idp, params, sub="sub-1", **claims):
    """The provider sending the browser back with a code for `sub`."""
    code = f"code-{sub}"
    idp.issue_code(code, idp.id_token(params["nonce"], sub=sub, **claims))
    return client.get(
        f"{BASE}/callback", query_string={"code": code, "state": params["state"]}, base_url=API
    )


def sign_in(client, idp, sub="sub-1", **claims):
    """A full sign-in; returns the callback response."""
    _, params = begin(client)
    return finish(client, idp, params, sub, **claims)


def exchange(client, code):
    return client.post(f"{BASE}/exchange", json={"code": code}, base_url=API)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def me(client, token):
    return client.get("/api/v1/auth/me", headers=bearer(token), base_url=API).get_json()


# --- Off by default ----------------------------------------------------------------------


def test_providers_when_disabled(client):
    response = client.get(f"{BASE}/providers")
    assert response.get_json() == {"enabled": False, "label": ""}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/login"),
        ("get", "/callback"),
        ("post", "/exchange"),
        ("post", "/link"),
    ],
)
def test_everything_else_is_404_when_disabled(client, auth, method, path):
    response = getattr(client, method)(BASE + path, json={"code": "x"}, headers=auth)
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "oidc_disabled"


def test_providers_when_enabled(oidc_client, monkeypatch):
    extensions = oidc_client.application.extensions
    monkeypatch.setitem(
        extensions, "oidc", dataclasses.replace(extensions["oidc"], button_label="Acme")
    )
    assert oidc_client.get(f"{BASE}/providers").get_json() == {"enabled": True, "label": "Acme"}


# --- Starting ----------------------------------------------------------------------------


def test_login_redirects_to_the_provider_with_pkce_and_sets_the_flow_cookie(oidc_client):
    response, params = begin(oidc_client)
    assert response.location.startswith("https://idp.test/authorize?")
    assert params["client_id"] == "scrobbler-client"
    assert params["redirect_uri"] == f"{API}{BASE}/callback"
    assert params["response_type"] == "code" and params["code_challenge_method"] == "S256"
    assert params["state"] and params["nonce"] and params["code_challenge"]
    cookie = next(
        c for c in response.headers.getlist("Set-Cookie") if c.startswith(state.COOKIE_NAME)
    )
    for attribute in ("HttpOnly", "Secure", "SameSite=Lax", f"Path={BASE}", "Max-Age=600"):
        assert attribute in cookie
    assert "no-store" in response.headers["Cache-Control"]


def test_each_login_gets_fresh_state(oidc_client):
    _, first = begin(oidc_client)
    _, second = begin(oidc_client)
    assert first["state"] != second["state"] and first["nonce"] != second["nonce"]


def test_login_when_the_provider_is_unreachable(oidc_client, idp, metric_delta):
    failures = metric_delta("scrobbler_oidc_logins_total", result="idp_error")
    idp.metadata_overrides = {"jwks_uri": None}
    response = oidc_client.get(f"{BASE}/login", base_url=API)
    assert response.location == f"{UI}/login.html?error=idp_error"
    assert failures.delta == 1


# --- Signing in ----------------------------------------------------------------------------


def test_sign_in_creates_an_account_and_hands_the_ui_a_code(oidc_client, idp, metric_delta):
    successes = metric_delta("scrobbler_oidc_logins_total", result="success")
    ui_logins = metric_delta("scrobbler_ui_logins_total", result="success")
    registrations = metric_delta("scrobbler_registrations_total")
    response = sign_in(oidc_client, idp, preferred_username="carol", email="carol@example.com")
    assert response.status_code == 302
    assert response.location.startswith(f"{UI}/login.html?")
    params = query_of(response.location)
    assert set(params) == {"code"}
    # The bearer token is never in the URL, and the flow cookie is cleared.
    assert any(
        c.startswith(f"{state.COOKIE_NAME}=;") for c in response.headers.getlist("Set-Cookie")
    )
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response.headers["Cache-Control"]

    token_response = exchange(oidc_client, params["code"])
    assert token_response.status_code == 200
    body = token_response.get_json()
    assert body["user"]["username"] == "carol"
    assert body["user"]["has_password"] is False and body["user"]["oidc_linked"] is True
    assert me(oidc_client, body["token"])["username"] == "carol"
    assert (successes.delta, ui_logins.delta, registrations.delta) == (1, 1, 1)


def test_the_verifier_the_provider_receives_matches_the_challenge(oidc_client, idp):
    _, params = begin(oidc_client)
    finish(oidc_client, idp, params)
    sent = idp.posts[0][1]
    assert state.code_challenge(sent["code_verifier"]) == params["code_challenge"]
    assert sent["code"] == "code-sub-1"


def test_signing_in_again_returns_the_same_account(oidc_client, idp):
    first = query_of(sign_in(oidc_client, idp, preferred_username="carol").location)["code"]
    second = query_of(sign_in(oidc_client, idp, preferred_username="carol").location)["code"]
    one = exchange(oidc_client, first).get_json()["user"]["id"]
    two = exchange(oidc_client, second).get_json()["user"]["id"]
    assert one == two


@pytest.mark.parametrize(
    ("next_url", "expected"),
    [
        ("stats.html", "stats.html"),
        ("tracks.html?page=2&q=a%20b", "tracks.html?page=2&q=a%20b"),
        ("https://evil.example/", ""),
        ("//evil.example/x.html", ""),
        ("../x.html", ""),
        ("javascript:alert(1)", ""),
        ("stats.html\r\nSet-Cookie: x=y", ""),
    ],
)
def test_next_is_carried_through_only_if_it_is_a_ui_page(oidc_client, idp, next_url, expected):
    _, params = begin(oidc_client, next=next_url)
    response = finish(oidc_client, idp, params)
    assert query_of(response.location).get("next", "") == expected


def test_a_code_works_once(oidc_client, idp):
    code = query_of(sign_in(oidc_client, idp).location)["code"]
    assert exchange(oidc_client, code).status_code == 200
    again = exchange(oidc_client, code)
    assert again.status_code == 400
    assert again.get_json()["error"]["code"] == "invalid_code"


def test_unknown_code(oidc_client):
    assert exchange(oidc_client, "nope").status_code == 400


def test_sso_never_signs_in_to_an_existing_account_by_email(oidc_client, idp, user):
    response = sign_in(
        oidc_client, idp, preferred_username="alice", email="alice@example.com", email_verified=True
    )
    body = exchange(oidc_client, query_of(response.location)["code"]).get_json()
    assert body["user"]["id"] != user.id and body["user"]["username"] == "alice2"


def test_auto_create_off(oidc_client, idp, metric_delta, monkeypatch):
    failures = metric_delta("scrobbler_oidc_logins_total", result="provisioning_disabled")
    extensions = oidc_client.application.extensions
    monkeypatch.setitem(
        extensions, "oidc", dataclasses.replace(extensions["oidc"], auto_create=False)
    )
    response = sign_in(oidc_client, idp)
    assert response.location == f"{UI}/login.html?error=provisioning_disabled"
    assert failures.delta == 1
    assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 0


# --- Things that go wrong -----------------------------------------------------------------------


def test_callback_without_the_flow_cookie(oidc_client, idp, metric_delta):
    failures = metric_delta("scrobbler_oidc_logins_total", result="state_invalid")
    _, params = begin(oidc_client)
    oidc_client.delete_cookie(state.COOKIE_NAME, path=BASE, domain="api.test")
    response = finish(oidc_client, idp, params)
    assert response.location == f"{UI}/login.html?error=state_invalid"
    assert failures.delta == 1
    assert idp.posts == []  # we never even asked the provider


def test_callback_with_the_wrong_state(oidc_client, idp):
    _, params = begin(oidc_client)
    response = finish(oidc_client, idp, {**params, "state": "attacker-chosen"})
    assert response.location == f"{UI}/login.html?error=state_invalid"
    assert idp.posts == []


def test_callback_with_nothing(oidc_client):
    response = oidc_client.get(f"{BASE}/callback", base_url=API)
    assert response.location == f"{UI}/login.html?error=state_invalid"


def test_a_callback_cant_be_replayed(oidc_client, idp):
    _, params = begin(oidc_client)
    assert "code=" in finish(oidc_client, idp, params).location
    replay = finish(oidc_client, idp, params)
    assert replay.location == f"{UI}/login.html?error=state_invalid"


def test_the_user_declining_at_the_provider(oidc_client, metric_delta):
    cancelled = metric_delta("scrobbler_oidc_logins_total", result="cancelled")
    _, params = begin(oidc_client)
    response = oidc_client.get(
        f"{BASE}/callback",
        query_string={"error": "access_denied", "state": params["state"], "iss": "x"},
        base_url=API,
    )
    assert response.location == f"{UI}/login.html?error=cancelled"
    assert cancelled.delta == 1


def test_provider_error(oidc_client):
    _, params = begin(oidc_client)
    response = oidc_client.get(
        f"{BASE}/callback",
        query_string={"error": "server_error", "state": params["state"]},
        base_url=API,
    )
    assert response.location == f"{UI}/login.html?error=idp_error"


def test_callback_without_a_code(oidc_client):
    _, params = begin(oidc_client)
    response = oidc_client.get(
        f"{BASE}/callback", query_string={"state": params["state"]}, base_url=API
    )
    assert response.location == f"{UI}/login.html?error=idp_error"


def test_token_for_a_different_nonce(oidc_client, idp, metric_delta):
    failures = metric_delta("scrobbler_oidc_logins_total", result="token_invalid")
    _, params = begin(oidc_client)
    code = idp.issue_code("c", idp.id_token("not-the-nonce-we-sent"))
    response = oidc_client.get(
        f"{BASE}/callback", query_string={"code": code, "state": params["state"]}, base_url=API
    )
    assert response.location == f"{UI}/login.html?error=token_invalid"
    assert failures.delta == 1


def test_token_signed_by_another_key(oidc_client, idp):
    from oidc_helpers import new_key

    _, params = begin(oidc_client)
    idp.issue_code("c", idp.id_token(params["nonce"], key=new_key("key-1")))
    response = oidc_client.get(
        f"{BASE}/callback", query_string={"code": "c", "state": params["state"]}, base_url=API
    )
    assert response.location == f"{UI}/login.html?error=token_invalid"


def test_token_endpoint_failure(oidc_client, idp):
    idp.token_status = 500
    _, params = begin(oidc_client)
    response = finish(oidc_client, idp, params)
    assert response.location == f"{UI}/login.html?error=idp_error"


def test_failures_create_no_accounts(oidc_client, idp):
    _, params = begin(oidc_client)
    idp.issue_code("c", idp.id_token("wrong"))
    oidc_client.get(
        f"{BASE}/callback", query_string={"code": "c", "state": params["state"]}, base_url=API
    )
    assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 0


# --- Connecting an existing account ----------------------------------------


def start_link(client, auth):
    response = client.post(f"{BASE}/link", headers=auth, base_url=API)
    assert response.status_code == 200, response.get_data(as_text=True)
    path = response.get_json()["url"]
    assert path.startswith(f"{BASE}/login?link_ticket=")  # a path on the API, not a full URL
    return path


def connect(client, idp, auth, sub="sub-1", **claims):
    """Run the whole link flow; returns the callback response."""
    path = start_link(client, auth)
    response = client.get(path, base_url=API)
    assert response.status_code == 302 and response.location.startswith("https://idp.test/")
    return finish(client, idp, query_of(response.location), sub, **claims)


def test_link_an_existing_account(oidc_client, idp, user, auth, metric_delta):
    linked = metric_delta("scrobbler_oidc_links_total", result="success")
    response = connect(oidc_client, idp, auth)
    assert response.location == f"{UI}/account.html?oidc=linked"
    assert "code" not in response.location  # connecting doesn't sign anyone in
    assert linked.delta == 1
    assert service.get_identity(user).subject == "sub-1"
    assert me(oidc_client, auth["Authorization"].split()[1])["oidc_linked"] is True

    # ...and signing in through the provider now gives that same account, password intact.
    code = query_of(sign_in(oidc_client, idp).location)["code"]
    body = exchange(oidc_client, code).get_json()
    assert body["user"]["id"] == user.id and body["user"]["has_password"] is True


def test_link_needs_a_bearer_token(oidc_client):
    assert oidc_client.post(f"{BASE}/link", base_url=API).status_code == 401


def test_link_when_already_connected(oidc_client, idp, user, auth):
    connect(oidc_client, idp, auth)
    response = oidc_client.post(f"{BASE}/link", headers=auth, base_url=API)
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "already_connected"


def test_identity_belonging_to_someone_else_is_not_moved(
    oidc_client, idp, user, auth, make_user, metric_delta
):
    refused = metric_delta("scrobbler_oidc_links_total", result="already_linked")
    other = make_user("bob")
    service.link_identity(other, {"iss": "https://idp.test", "sub": "sub-1"})
    response = connect(oidc_client, idp, auth, sub="sub-1")
    assert response.location == f"{UI}/account.html?oidc_error=already_linked"
    assert refused.delta == 1
    assert service.get_identity(user) is None
    assert service.get_identity(other).subject == "sub-1"


def test_connecting_while_already_connected_by_a_race(oidc_client, idp, user, auth):
    path = start_link(oidc_client, auth)
    response = oidc_client.get(path, base_url=API)
    service.link_identity(user, {"iss": "https://idp.test", "sub": "first"})  # meanwhile
    result = finish(oidc_client, idp, query_of(response.location), sub="second")
    assert result.location == f"{UI}/account.html?oidc_error=already_connected"
    assert service.get_identity(user).subject == "first"


def test_a_link_flow_never_signs_anyone_in(oidc_client, idp, user, auth):
    response = connect(oidc_client, idp, auth)
    assert "login.html" not in response.location
    assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 1


def test_forged_link_ticket(oidc_client, metric_delta):
    failures = metric_delta("scrobbler_oidc_links_total", result="state_invalid")
    response = oidc_client.get(
        f"{BASE}/login", query_string={"link_ticket": "forged"}, base_url=API
    )
    assert response.location == f"{UI}/account.html?oidc_error=state_invalid"
    assert failures.delta == 1


def test_link_ticket_signed_with_another_key(oidc_client, user):
    ticket = state.make_link_ticket(user.id, "some-other-secret")
    response = oidc_client.get(f"{BASE}/login", query_string={"link_ticket": ticket}, base_url=API)
    assert response.location == f"{UI}/account.html?oidc_error=state_invalid"


def test_expired_link_ticket(oidc_client, auth, monkeypatch):
    path = start_link(oidc_client, auth)
    monkeypatch.setattr(state, "LINK_TICKET_MAX_AGE_SECONDS", -1)
    response = oidc_client.get(path, base_url=API)
    assert response.location == f"{UI}/account.html?oidc_error=state_invalid"


def test_link_ticket_for_a_deleted_user(oidc_client, user, auth):
    path = start_link(oidc_client, auth)
    db.session.delete(user)
    db.session.commit()
    response = oidc_client.get(path, base_url=API)
    assert response.location == f"{UI}/account.html?oidc_error=state_invalid"


def test_a_login_cookie_cant_be_turned_into_a_link(oidc_client, idp, user):
    # The flow's intent lives inside the signed cookie, not in anything the caller sends.
    _, params = begin(oidc_client)
    response = finish(oidc_client, idp, params)
    assert response.location.startswith(f"{UI}/login.html?code=")
    assert service.get_identity(user) is None


# --- Disconnecting ----------------------------------------


def test_unlink(oidc_client, idp, user, auth, metric_delta):
    unlinked = metric_delta("scrobbler_oidc_links_total", result="unlinked")
    connect(oidc_client, idp, auth)
    assert oidc_client.delete(f"{BASE}/link", headers=auth, base_url=API).status_code == 204
    assert service.get_identity(user) is None
    assert unlinked.delta == 1
    # Idempotent
    assert oidc_client.delete(f"{BASE}/link", headers=auth, base_url=API).status_code == 204
    assert unlinked.delta == 1
    # and the provider no longer leads into the account
    code = query_of(sign_in(oidc_client, idp).location)["code"]
    assert exchange(oidc_client, code).get_json()["user"]["id"] != user.id


def test_unlink_needs_a_password(oidc_client, idp):
    code = query_of(sign_in(oidc_client, idp, preferred_username="carol").location)["code"]
    token = exchange(oidc_client, code).get_json()["token"]
    response = oidc_client.delete(f"{BASE}/link", headers=bearer(token), base_url=API)
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "password_required"
    # Once a password is set, they can disconnect.
    put = oidc_client.put(
        "/api/v1/auth/password",
        json={"new_password": "a fresh password"},
        headers=bearer(token),
        base_url=API,
    )
    assert put.status_code == 204
    assert (
        oidc_client.delete(f"{BASE}/link", headers=bearer(token), base_url=API).status_code == 204
    )


def test_unlink_needs_a_bearer_token(oidc_client):
    assert oidc_client.delete(f"{BASE}/link", base_url=API).status_code == 401


def test_sso_user_can_use_lastfm_clients_after_setting_a_password(oidc_client, idp, make_app):
    import xml.etree.ElementTree as ET

    from conftest import signed

    code = query_of(sign_in(oidc_client, idp, preferred_username="carol").location)["code"]
    body = exchange(oidc_client, code).get_json()
    oidc_client.put(
        "/api/v1/auth/password",
        json={"new_password": "a fresh password"},
        headers=bearer(body["token"]),
        base_url=API,
    )
    api_app = make_app(owner=db.session.get(User, body["user"]["id"]))
    params = signed(
        {
            "method": "auth.getMobileSession",
            "api_key": api_app.api_key,
            "username": "carol",
            "password": "a fresh password",
        },
        api_app.shared_secret,
    )
    root = ET.fromstring(oidc_client.post("/2.0/", data=params).data)
    assert root.find("session/name").text == "carol"
