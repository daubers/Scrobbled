from datetime import UTC, datetime

import pytest

from scrobbler.extensions import db
from scrobbler.models import Scrobble
from scrobbler.services import year_reports

YEAR = "/api/v1/me/year"
PUBLIC = "/api/v1/public/year"


def add(user, artist, track, at, album=None):
    db.session.add(
        Scrobble(
            user_id=user.id,
            artist=artist,
            track=track,
            album=album,
            played_at=at,
        )
    )


@pytest.fixture
def report(user):
    add(user, "Radiohead", "Reckoner", datetime(2025, 1, 10, 9, tzinfo=UTC), "In Rainbows")
    add(user, "Radiohead", "Nude", datetime(2025, 1, 11, 9, tzinfo=UTC), "In Rainbows")
    db.session.commit()
    assert year_reports.generate(user, 2025) == "generated"
    return year_reports.get_report(user, 2025)


@pytest.fixture
def other_auth(make_user, client):
    make_user(username="mallory", password="hunter22")
    token = client.post(
        "/api/v1/auth/login", json={"username": "mallory", "password": "hunter22"}
    ).get_json()["token"]
    return {"Authorization": f"Bearer {token}"}


# --- your own reports ------------------------------------------------------------------


def test_reports_need_a_bearer_token(client, report):
    assert client.get(YEAR).status_code == 401
    assert client.get(f"{YEAR}/2025").status_code == 401
    assert client.post(f"{YEAR}/2025/share").status_code == 401
    assert client.delete(f"{YEAR}/2025/share").status_code == 401


def test_list_years(client, auth, report):
    assert client.get(YEAR, headers=auth).get_json() == {"years": [2025]}


def test_list_years_is_empty_without_reports(client, auth):
    assert client.get(YEAR, headers=auth).get_json() == {"years": []}


def test_get_a_report(client, auth, report, metric_delta):
    views = metric_delta("scrobbler_year_report_views_total", kind="owner")
    body = client.get(f"{YEAR}/2025", headers=auth).get_json()
    assert body["year"] == 2025
    assert body["plays"] == 2
    assert body["timezone"] == "UTC"
    assert body["shared"] is False
    assert body["top_artists"] == [{"rank": 1, "name": "Radiohead", "plays": 2}]
    assert body["top_albums"][0]["artist"] == "Radiohead"
    assert len(body["by_hour"]) == 24 and len(body["by_weekday"]) == 7
    assert body["longest_streak"] == {"days": 2, "start": "2025-01-10", "end": "2025-01-11"}
    assert body["first_play"]["track"] == "Reckoner"
    assert views.delta == 1


def test_a_missing_report_is_404(client, auth, report):
    response = client.get(f"{YEAR}/2024", headers=auth)
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "no_report"
    assert client.post(f"{YEAR}/2024/share", headers=auth).status_code == 404
    assert client.delete(f"{YEAR}/2024/share", headers=auth).status_code == 404


def test_another_users_report_is_not_reachable(client, other_auth, report):
    assert client.get(YEAR, headers=other_auth).get_json() == {"years": []}
    assert client.get(f"{YEAR}/2025", headers=other_auth).status_code == 404
    assert client.post(f"{YEAR}/2025/share", headers=other_auth).status_code == 404
    assert client.delete(f"{YEAR}/2025/share", headers=other_auth).status_code == 404
    assert year_reports.get_report(report.user, 2025).share_token_hash is None


# --- sharing ---------------------------------------------------------------------------


def test_share_then_view_publicly_then_revoke(client, auth, report, metric_delta):
    enabled = metric_delta("scrobbler_year_report_shares_total", action="enabled")
    revoked = metric_delta("scrobbler_year_report_shares_total", action="revoked")
    public = metric_delta("scrobbler_year_report_views_total", kind="public")
    gone = metric_delta("scrobbler_year_report_views_total", kind="not_found")

    shared = client.post(f"{YEAR}/2025/share", headers=auth)
    assert shared.status_code == 200
    token = shared.get_json()["token"]
    assert len(token) >= 40
    assert client.get(f"{YEAR}/2025", headers=auth).get_json()["shared"] is True

    seen = client.get(f"{PUBLIC}/{token}")  # no Authorization header
    assert seen.status_code == 200
    assert seen.get_json()["plays"] == 2
    assert seen.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert seen.headers["Cache-Control"] == "no-store"

    assert client.delete(f"{YEAR}/2025/share", headers=auth).status_code == 204
    assert client.get(f"{YEAR}/2025", headers=auth).get_json()["shared"] is False
    assert client.get(f"{PUBLIC}/{token}").status_code == 404

    assert (enabled.delta, revoked.delta, public.delta, gone.delta) == (1, 1, 1, 1)


def test_the_public_view_shows_the_numbers_and_nothing_about_whose(client, auth, report):
    token = client.post(f"{YEAR}/2025/share", headers=auth).get_json()["token"]
    body = client.get(f"{PUBLIC}/{token}").get_json()
    assert body["year"] == 2025 and body["plays"] == 2
    for private in ("username", "email", "user_id", "timezone", "shared", "generated_at"):
        assert private not in body
    assert "alice" not in client.get(f"{PUBLIC}/{token}").get_data(as_text=True)


def test_sharing_again_replaces_the_link(client, auth, report):
    first = client.post(f"{YEAR}/2025/share", headers=auth).get_json()["token"]
    second = client.post(f"{YEAR}/2025/share", headers=auth).get_json()["token"]
    assert first != second
    assert client.get(f"{PUBLIC}/{first}").status_code == 404
    assert client.get(f"{PUBLIC}/{second}").status_code == 200


def test_an_unknown_link_is_404_with_the_privacy_headers(client, report):
    response = client.get(f"{PUBLIC}/not-a-real-token")
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "not_found"
    assert response.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert response.headers["Cache-Control"] == "no-store"


def test_an_unshared_report_is_not_public(client, report):
    assert client.get(f"{PUBLIC}/{report.id}").status_code == 404


def test_only_the_owner_can_revoke(client, auth, other_auth, report):
    token = client.post(f"{YEAR}/2025/share", headers=auth).get_json()["token"]
    assert client.delete(f"{YEAR}/2025/share", headers=other_auth).status_code == 404
    assert client.get(f"{PUBLIC}/{token}").status_code == 200


# --- timezone --------------------------------------------------------------------------


def test_set_timezone(client, auth, user):
    assert client.get("/api/v1/auth/me", headers=auth).get_json()["timezone"] == "UTC"
    response = client.put(
        "/api/v1/auth/timezone", json={"timezone": "Pacific/Auckland"}, headers=auth
    )
    assert response.status_code == 200
    assert response.get_json()["timezone"] == "Pacific/Auckland"
    assert client.get("/api/v1/auth/me", headers=auth).get_json()["timezone"] == "Pacific/Auckland"
    db.session.refresh(user)
    assert user.timezone == "Pacific/Auckland"


def test_a_bad_timezone_is_rejected(client, auth, user):
    for bad in ("Mars/Olympus_Mons", "../etc/passwd", "x" * 65):
        response = client.put("/api/v1/auth/timezone", json={"timezone": bad}, headers=auth)
        assert response.status_code in (400, 422), bad
    response = client.put(
        "/api/v1/auth/timezone", json={"timezone": "Mars/Olympus_Mons"}, headers=auth
    )
    assert response.get_json()["error"]["code"] == "invalid_timezone"
    db.session.refresh(user)
    assert user.timezone == "UTC"


def test_timezone_needs_a_bearer_token(client):
    assert client.put("/api/v1/auth/timezone", json={"timezone": "UTC"}).status_code == 401


def test_changing_timezone_leaves_built_reports_alone(client, auth, report, user):
    client.put("/api/v1/auth/timezone", json={"timezone": "Pacific/Auckland"}, headers=auth)
    assert client.get(f"{YEAR}/2025", headers=auth).get_json()["timezone"] == "UTC"
