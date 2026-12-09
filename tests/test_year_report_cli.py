from datetime import UTC, datetime

import pytest

from scrobbler.extensions import db
from scrobbler.models import Scrobble
from scrobbler.services import year_reports


def add(user, at, artist="Radiohead", track="Reckoner"):
    db.session.add(Scrobble(user_id=user.id, artist=artist, track=track, played_at=at))


def run(app, *args):
    return app.test_cli_runner().invoke(args=["year-report", "generate", *args])


@pytest.fixture
def listened(user):
    add(user, datetime(2025, 3, 3, 12, tzinfo=UTC))
    db.session.commit()
    return user


def test_generate_for_one_user(app, listened):
    result = run(app, "--user", "alice", "--year", "2025")
    assert result.exit_code == 0, result.output
    assert "alice: generated" in result.output
    assert year_reports.list_years(listened) == [2025]


def test_the_username_is_not_case_sensitive(app, listened):
    assert run(app, "--user", "ALICE", "--year", "2025").exit_code == 0
    assert year_reports.list_years(listened) == [2025]


def test_an_existing_report_is_left_alone_unless_forced(app, listened):
    run(app, "--user", "alice", "--year", "2025")
    assert "alice: exists" in run(app, "--user", "alice", "--year", "2025").output
    add(listened, datetime(2025, 4, 4, tzinfo=UTC))
    db.session.commit()
    run(app, "--user", "alice", "--year", "2025")
    assert year_reports.get_report(listened, 2025).payload["plays"] == 1

    result = run(app, "--user", "alice", "--year", "2025", "--force")
    assert "alice: regenerated" in result.output
    assert year_reports.get_report(listened, 2025).payload["plays"] == 2


def test_a_year_with_no_plays_builds_nothing(app, listened):
    result = run(app, "--user", "alice", "--year", "2020")
    assert result.exit_code == 0
    assert "alice: empty" in result.output
    assert year_reports.list_years(listened) == []


def test_all_builds_for_everyone_and_summarises(app, listened, make_user):
    add(make_user(username="bob"), datetime(2025, 5, 5, tzinfo=UTC))
    make_user(username="quiet")  # never listened
    db.session.commit()
    result = run(app, "--all", "--year", "2025")
    assert result.exit_code == 0, result.output
    assert "alice: generated" in result.output and "bob: generated" in result.output
    assert "quiet" not in result.output  # users with nothing to report aren't listed
    assert "1 empty, 2 generated" in result.output

    again = run(app, "--all", "--year", "2025")
    assert "1 empty, 2 exists" in again.output


def test_an_open_year_is_a_preview_that_is_flagged(app, listened):
    add(listened, datetime(2999, 3, 3, tzinfo=UTC))
    db.session.commit()
    result = run(app, "--user", "alice", "--year", "2999")
    assert result.exit_code == 0, result.output
    assert "a preview" in result.output
    assert year_reports.is_preview(year_reports.get_report(listened, 2999))


def test_one_users_failure_is_reported_and_does_not_stop_the_rest(
    app, listened, make_user, monkeypatch
):
    add(make_user(username="bob"), datetime(2025, 5, 5, tzinfo=UTC))
    db.session.commit()
    real = year_reports.build_report

    def flaky(user, year, tz_name=None):
        if user.username == "alice":
            raise RuntimeError("boom")
        return real(user, year, tz_name)

    monkeypatch.setattr(year_reports, "build_report", flaky)
    result = run(app, "--all", "--year", "2025")
    assert result.exit_code != 0
    assert "alice: failed: boom" in result.output
    assert "bob: generated" in result.output
    assert "1 report(s) failed" in result.output


def test_bad_arguments_are_refused(app, listened):
    assert run(app, "--year", "2025").exit_code == 2  # neither --user nor --all
    assert run(app, "--user", "alice", "--all", "--year", "2025").exit_code == 2  # both
    assert run(app, "--user", "alice").exit_code == 2  # no year
    assert run(app, "--user", "alice", "--year", "20").exit_code == 2  # not a year
    missing = run(app, "--user", "nobody", "--year", "2025")
    assert missing.exit_code == 1
    assert "No such user: nobody" in missing.output
    assert year_reports.list_years(listened) == []
