"""Year Unwrapped: the year window, the report itself, and the worker gate."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from scrobbler import worker
from scrobbler.extensions import db
from scrobbler.models import Scrobble, YearReport
from scrobbler.services import timezones, year_reports

UTC_TZ = ZoneInfo("UTC")


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def add(user, artist, track, at, album=None, duration=None):
    db.session.add(
        Scrobble(
            user_id=user.id,
            artist=artist,
            track=track,
            album=album,
            duration=duration,
            played_at=at,
        )
    )


# --- the year window -------------------------------------------------------------------


def test_year_window_in_utc():
    assert year_reports.year_window(2025, UTC_TZ) == (utc(2025, 1, 1), utc(2026, 1, 1))


def test_year_window_follows_the_local_clock():
    # New Year arrives in Auckland (+13 in January) 13 hours before it does in UTC...
    start, end = year_reports.year_window(2025, ZoneInfo("Pacific/Auckland"))
    assert (start, end) == (utc(2024, 12, 31, 11), utc(2025, 12, 31, 11))
    # ...and in New York (-5) five hours after
    start, end = year_reports.year_window(2025, ZoneInfo("America/New_York"))
    assert (start, end) == (utc(2025, 1, 1, 5), utc(2026, 1, 1, 5))


def test_year_window_is_length_exact_across_a_leap_year():
    start, end = year_reports.year_window(2024, UTC_TZ)
    assert (end - start).days == 366


def test_due_year_is_the_one_that_just_closed_within_the_grace_period():
    due = year_reports.due_year
    assert due(utc(2026, 1, 1, 0, 0), UTC_TZ) == 2025
    assert due(utc(2025, 12, 31, 23, 59), UTC_TZ) is None  # still 2025 in UTC
    assert due(utc(2026, 1, 30, 12), UTC_TZ) == 2025
    assert due(utc(2026, 2, 1, 0, 0), UTC_TZ) is None  # grace is over
    assert due(utc(2026, 7, 1), UTC_TZ) is None


def test_due_year_uses_the_users_own_new_year():
    auckland = ZoneInfo("Pacific/Auckland")
    # 11:00 UTC on 31 December is already midnight on 1 January in Auckland
    assert year_reports.due_year(utc(2025, 12, 31, 11), auckland) == 2025
    assert year_reports.due_year(utc(2025, 12, 31, 10, 59), auckland) is None
    new_york = ZoneInfo("America/New_York")
    assert year_reports.due_year(utc(2026, 1, 1, 4, 59), new_york) is None
    assert year_reports.due_year(utc(2026, 1, 1, 5, 0), new_york) == 2025


def test_timezones_validate_and_fall_back_to_utc():
    assert timezones.is_valid("Europe/London")
    assert not timezones.is_valid("Mars/Olympus_Mons")
    assert not timezones.is_valid("")
    assert timezones.resolve("Europe/London").key == "Europe/London"
    assert timezones.resolve("Mars/Olympus_Mons").key == "UTC"


# --- the report ------------------------------------------------------------------------


@pytest.fixture
def listened(user):
    add(user, "Radiohead", "Reckoner", utc(2025, 1, 10, 9), "In Rainbows", duration=290)
    add(user, "radiohead", "reckoner", utc(2025, 1, 10, 21), "in rainbows", duration=290)
    add(user, "Radiohead", "Nude", utc(2025, 1, 11, 9), "In Rainbows")
    add(user, "Björk", "Joga", utc(2025, 1, 12, 9), "Homogenic")
    add(user, "Old Band", "Song", utc(2024, 6, 1))
    add(user, "Old Band", "Song", utc(2025, 6, 1))
    add(user, "Edge", "After", utc(2026, 1, 1))
    db.session.commit()
    return user


def test_build_report_gathers_the_years_numbers(listened):
    report = year_reports.build_report(listened, 2025)
    assert report["year"] == 2025
    assert report["timezone"] == "UTC"
    assert report["plays"] == 5
    assert (report["artists"], report["tracks"]) == (3, 4)
    assert report["new_artists"] == 2  # Radiohead and Björk; Old Band was heard in 2024
    assert report["listening"] == {"seconds": 580, "timed_plays": 2}
    assert report["active_days"] == 4
    assert report["busiest_day"] == {"date": "2025-01-10", "plays": 2}
    assert report["longest_streak"] == {"days": 3, "start": "2025-01-10", "end": "2025-01-12"}
    assert report["top_artists"][0] == {"rank": 1, "name": "Radiohead", "plays": 3}
    assert report["top_albums"][0] == {
        "rank": 1,
        "name": "In Rainbows",
        "artist": "Radiohead",
        "plays": 3,
    }
    assert report["top_tracks"][0]["name"] == "Reckoner"
    assert len(report["by_hour"]) == 24 and report["by_hour"][9] == 3 and report["by_hour"][21] == 1
    assert len(report["by_weekday"]) == 7 and sum(report["by_weekday"]) == 5
    assert report["first_play"]["track"] == "Reckoner"
    assert report["first_play"]["played_at"] == "2025-01-10T09:00:00+00:00"
    assert report["last_play"]["track"] == "Song"


def test_build_report_is_cut_in_the_given_timezone(user):
    # 23:30 UTC on 31 December 2024 is already 2025 in Auckland, but not in UTC
    add(user, "A", "x", utc(2024, 12, 31, 23, 30))
    db.session.commit()
    assert year_reports.build_report(user, 2025) is None
    assert year_reports.build_report(user, 2025, "Pacific/Auckland")["plays"] == 1


def test_build_report_with_no_plays_is_none(user):
    assert year_reports.build_report(user, 2025) is None


def test_build_report_ignores_other_users(listened, make_user):
    other = make_user(username="mallory")
    add(other, "Nickelback", "Photograph", utc(2025, 2, 2))
    db.session.commit()
    assert year_reports.build_report(listened, 2025)["plays"] == 5


# --- generate --------------------------------------------------------------------------


def test_generate_stores_one_report_and_is_idempotent(listened):
    assert year_reports.generate(listened, 2025) == "generated"
    assert year_reports.generate(listened, 2025) == "exists"
    reports = db.session.scalars(db.select(YearReport)).all()
    assert len(reports) == 1
    assert (reports[0].user_id, reports[0].year, reports[0].timezone) == (listened.id, 2025, "UTC")
    assert reports[0].payload["plays"] == 5
    assert year_reports.list_years(listened) == [2025]


def test_generate_skips_a_year_with_no_plays(listened):
    assert year_reports.generate(listened, 2023) == "empty"
    assert year_reports.get_report(listened, 2023) is None


def test_a_stored_report_does_not_move_when_scrobbles_change(listened):
    year_reports.generate(listened, 2025)
    add(listened, "Late", "Import", utc(2025, 8, 8))
    db.session.commit()
    assert year_reports.generate(listened, 2025) == "exists"
    assert year_reports.get_report(listened, 2025).payload["plays"] == 5


def test_force_regenerates_and_keeps_sharing(listened):
    year_reports.generate(listened, 2025)
    report = year_reports.get_report(listened, 2025)
    token = year_reports.enable_share(report)
    add(listened, "Late", "Import", utc(2025, 8, 8))
    db.session.commit()
    assert year_reports.generate(listened, 2025, force=True) == "regenerated"
    report = year_reports.get_report(listened, 2025)
    assert report.payload["plays"] == 6
    assert year_reports.get_shared(token) is not None


def test_generate_uses_the_users_timezone(user):
    add(user, "A", "x", utc(2024, 12, 31, 23, 30))
    db.session.commit()
    assert year_reports.generate(user, 2025) == "empty"
    user.timezone = "Pacific/Auckland"
    db.session.commit()
    assert year_reports.generate(user, 2025) == "generated"
    assert year_reports.get_report(user, 2025).timezone == "Pacific/Auckland"


# --- previews: a report built before its year closed -----------------------------------


def test_a_report_built_before_the_year_closed_is_a_preview(listened):
    year_reports.generate(listened, 2025)
    report = year_reports.get_report(listened, 2025)
    assert not year_reports.is_preview(report)  # built long after 2025 ended

    report.generated_at = utc(2025, 12, 1)
    db.session.commit()
    assert year_reports.is_preview(report)


def test_a_preview_is_rebuilt_without_force_and_then_left_alone(listened, metric_delta):
    year_reports.generate(listened, 2025)
    report = year_reports.get_report(listened, 2025)
    token = year_reports.enable_share(report)
    report.generated_at = utc(2025, 12, 1)
    db.session.commit()
    add(listened, "Late", "Import", utc(2025, 12, 20))
    db.session.commit()

    rebuilt = metric_delta("scrobbler_year_reports_generated_total", result="regenerated")
    assert year_reports.generate(listened, 2025) == "regenerated"
    report = year_reports.get_report(listened, 2025)
    assert report.payload["plays"] == 6
    assert not year_reports.is_preview(report)
    assert year_reports.get_shared(token) is not None  # the link survives the rebuild
    assert year_reports.generate(listened, 2025) == "exists"
    assert rebuilt.delta == 1


def test_the_worker_finishes_a_preview_at_new_year(listened):
    year_reports.generate(listened, 2025)
    report = year_reports.get_report(listened, 2025)
    report.generated_at = utc(2025, 12, 1)
    db.session.commit()
    add(listened, "Late", "Import", utc(2025, 12, 20))
    db.session.commit()

    year_reports.check_all(utc(2026, 1, 1, 0, 5))
    assert year_reports.get_report(listened, 2025).payload["plays"] == 6


def test_generate_counts_what_it_builds(listened, metric_delta):
    built = metric_delta("scrobbler_year_reports_generated_total", result="generated")
    forced = metric_delta("scrobbler_year_reports_generated_total", result="regenerated")
    year_reports.generate(listened, 2025)
    year_reports.generate(listened, 2025)  # exists: not counted
    year_reports.generate(listened, 2025, force=True)
    assert (built.delta, forced.delta) == (1, 1)


# --- the worker gate -------------------------------------------------------------------


def test_nothing_is_built_before_new_year(listened):
    year_reports.check_all(utc(2025, 12, 31, 9))
    assert db.session.scalars(db.select(YearReport)).all() == []


def test_the_report_is_built_once_new_year_arrives(listened, metric_delta):
    built = metric_delta("scrobbler_year_reports_generated_total", result="generated")
    year_reports.check_all(utc(2026, 1, 1, 0, 5))
    year_reports.check_all(utc(2026, 1, 1, 0, 20))  # the next poll finds it already there
    assert year_reports.list_years(listened) == [2025]
    assert built.delta == 1


def test_a_worker_that_was_down_catches_up_within_the_grace_period(listened):
    year_reports.check_all(utc(2026, 1, 20))
    assert year_reports.list_years(listened) == [2025]


def test_old_years_are_not_backfilled_by_the_worker(listened):
    year_reports.check_all(utc(2026, 3, 1))
    year_reports.check_all(utc(2026, 7, 1))
    assert db.session.scalars(db.select(YearReport)).all() == []


def test_each_user_is_judged_on_their_own_new_year(listened, make_user):
    nz = make_user(username="kiwi")
    nz.timezone = "Pacific/Auckland"
    add(nz, "A", "x", utc(2025, 6, 1))
    db.session.commit()
    year_reports.check_all(utc(2025, 12, 31, 12))  # New Year has arrived in Auckland only
    assert year_reports.list_years(nz) == [2025]
    assert year_reports.list_years(listened) == []


def test_users_with_no_plays_get_no_report(user):
    year_reports.check_all(utc(2026, 1, 2))
    assert db.session.scalars(db.select(YearReport)).all() == []


def test_one_users_failure_does_not_stop_the_rest(listened, make_user, monkeypatch, metric_delta):
    other = make_user(username="bob")
    add(other, "A", "x", utc(2025, 3, 3))
    db.session.commit()
    real = year_reports.build_report

    def flaky(user, year, tz_name=None):
        if user.username == "alice":
            raise RuntimeError("boom")
        return real(user, year, tz_name)

    monkeypatch.setattr(year_reports, "build_report", flaky)
    errors = metric_delta("scrobbler_year_reports_generated_total", result="error")
    year_reports.check_all(utc(2026, 1, 2))
    assert year_reports.list_years(other) == [2025]
    assert year_reports.list_years(listened) == []
    assert errors.delta == 1


def test_the_gate_is_registered_with_the_worker(app):
    assert "year_reports" in worker.registered(app)


# --- sharing ---------------------------------------------------------------------------


def test_share_token_resolves_until_revoked(listened):
    year_reports.generate(listened, 2025)
    report = year_reports.get_report(listened, 2025)
    token = year_reports.enable_share(report)
    assert report.shared_at is not None
    assert token not in (report.share_token_hash or "")  # only a hash is stored
    assert year_reports.get_shared(token).id == report.id
    assert year_reports.get_shared("not-the-token") is None

    new_token = year_reports.enable_share(report)  # sharing again replaces the link
    assert new_token != token
    assert year_reports.get_shared(token) is None
    assert year_reports.get_shared(new_token).id == report.id

    year_reports.disable_share(report)
    assert year_reports.get_shared(new_token) is None
    assert report.shared_at is None
