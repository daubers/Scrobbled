import xml.etree.ElementTree as ET

from conftest import signed
from scrobbler.extensions import db
from scrobbler.models import UiToken, User
from scrobbler.services import accounts


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def put_password(client, token, **body):
    return client.put("/api/v1/auth/password", json=body, headers=bearer(token))


def make_passwordless_user(make_user):
    """A user as OIDC auto-provisioning creates one: no password."""
    user = make_user("sso_user")
    user.password_hash = None
    db.session.commit()
    return user


def test_me_reports_has_password(client, auth, user):
    assert client.get("/api/v1/auth/me", headers=auth).get_json()["has_password"] is True
    user.password_hash = None
    db.session.commit()
    assert client.get("/api/v1/auth/me", headers=auth).get_json()["has_password"] is False


def test_authenticate_rejects_user_without_password(make_user):
    make_passwordless_user(make_user)
    assert accounts.authenticate("sso_user", "") is None
    assert accounts.authenticate("sso_user", "anything at all") is None


def test_passwordless_user_cannot_log_in(client, make_user):
    make_passwordless_user(make_user)
    response = client.post("/api/v1/auth/login", json={"username": "sso_user", "password": "x"})
    assert response.status_code == 401


def test_set_password_without_current(client, make_user, metric_delta):
    changes = metric_delta("scrobbler_password_changes_total", kind="set")
    user = make_passwordless_user(make_user)
    token = accounts.issue_ui_token(user)
    assert put_password(client, token, new_password="a fresh password").status_code == 204
    assert accounts.authenticate("sso_user", "a fresh password") is not None
    assert changes.delta == 1


def test_change_password_needs_current(client, user, ui_token, metric_delta):
    failures = metric_delta("scrobbler_auth_failures_total", reason="wrong_current_password")
    missing = put_password(client, ui_token, new_password="brand new pass")
    assert missing.status_code == 403
    wrong = put_password(client, ui_token, new_password="brand new pass", current_password="nope")
    assert wrong.status_code == 403
    assert wrong.get_json()["error"]["code"] == "invalid_credentials"
    assert accounts.authenticate("alice", "hunter22") is not None
    assert failures.delta == 2


def test_change_password(client, user, ui_token, metric_delta):
    changes = metric_delta("scrobbler_password_changes_total", kind="change")
    response = put_password(
        client, ui_token, new_password="brand new pass", current_password="hunter22"
    )
    assert response.status_code == 204
    assert accounts.authenticate("alice", "hunter22") is None
    assert accounts.authenticate("alice", "brand new pass") is not None
    assert changes.delta == 1


def test_short_password_is_rejected(client, user, ui_token):
    response = put_password(client, ui_token, new_password="short", current_password="hunter22")
    assert response.status_code == 422
    with_service = None
    try:
        accounts.set_password(user, "short", "hunter22")
    except accounts.AccountError as err:
        with_service = err.code
    assert with_service == "weak_password"


def test_changing_password_signs_out_other_sessions(client, user, ui_token):
    other = accounts.issue_ui_token(user)
    put_password(client, ui_token, new_password="brand new pass", current_password="hunter22")
    assert client.get("/api/v1/auth/me", headers=bearer(ui_token)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=bearer(other)).status_code == 401
    assert db.session.scalar(db.select(db.func.count()).select_from(UiToken)) == 1


def test_password_route_requires_auth(client):
    assert (
        client.put("/api/v1/auth/password", json={"new_password": "whatever pass"}).status_code
        == 401
    )


def test_lastfm_mobile_session_works_once_password_is_set(client, make_user, make_app):
    user = make_passwordless_user(make_user)
    api_app = make_app(owner=user)

    def mobile_session():
        params = {
            "method": "auth.getMobileSession",
            "api_key": api_app.api_key,
            "username": "sso_user",
            "password": "a fresh password",
        }
        data = signed(params, api_app.shared_secret)
        return ET.fromstring(client.post("/2.0/", data=data).data)

    assert mobile_session().find("error") is not None
    accounts.set_password(db.session.get(User, user.id), "a fresh password")
    assert mobile_session().find("session/name").text == "sso_user"
