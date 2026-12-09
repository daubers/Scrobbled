"""The windowed queries behind the Year Unwrapped report."""

from datetime import UTC, date, datetime

import pytest

from scrobbler.extensions import db
from scrobbler.models import Scrobble
from scrobbler.services import stats

START = datetime(2025, 1, 1, tzinfo=UTC)
END = datetime(2026, 1, 1, tzinfo=UTC)


def add(user, artist, track, at, album=None, album_artist=None, duration=None):
    db.session.add(
        Scrobble(
            user_id=user.id,
            artist=artist,
            track=track,
            album=album,
            album_artist=album_artist,
            duration=duration,
            played_at=at,
        )
    )


def at(month, day, hour=12, minute=0, year=2025):
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


@pytest.fixture
def year(user, make_user):
    add(user, "Radiohead", "Reckoner", at(1, 10), "In Rainbows", duration=290)
    add(user, "radiohead", "reckoner", at(1, 10, 13), "in rainbows", duration=290)
    add(user, "Radiohead", "Reckoner", at(3, 1), "In Rainbows")
    add(user, "Radiohead", "Nude", at(3, 2), "In Rainbows", duration=255)
    add(user, "Björk", "Joga", at(3, 3), "Homogenic", album_artist="Björk")
    add(user, "Björk", "Hyperballad", at(3, 3, 23, 30))
    # An artist heard before the year: not "new" in 2025
    add(user, "Old Band", "Song", at(6, 1, year=2024))
    add(user, "Old Band", "Song", at(6, 1))
    # Edges: the last minute of 2024 and the first instant of 2026 are both outside
    add(user, "Edge", "Before", datetime(2024, 12, 31, 23, 59, 59, tzinfo=UTC))
    add(user, "Edge", "After", END)
    add(user, "Edge", "Start", START)
    other = make_user(username="mallory")
    add(other, "Nickelback", "Photograph", at(2, 2), "All the Right Reasons", duration=100)
    db.session.commit()
    return user


def test_top_albums_between_ranks_within_the_window_and_skips_albumless_plays(year):
    albums = stats.top_albums_between(year, START, END)
    assert [(a.rank, a.name, a.artist, a.playcount) for a in albums] == [
        (1, "In Rainbows", "Radiohead", 4),
        (2, "Homogenic", "Björk", 1),
    ]
    assert [a.name for a in stats.top_albums_between(year, START, END, limit=1)] == ["In Rainbows"]


def test_distinct_counts_merge_capitalisation(year):
    # Radiohead, Björk, Old Band, Edge (Start) -> 4 artists
    # Reckoner, Nude, Joga, Hyperballad, Song, Start -> 6 tracks
    assert stats.distinct_counts_between(year, START, END) == {"artists": 4, "tracks": 6}


def test_listening_time_is_a_lower_bound_from_timed_plays(year):
    assert stats.listening_time_between(year, START, END) == {
        "seconds": 290 + 290 + 255,
        "timed_plays": 3,
    }


def test_listening_time_with_no_plays_is_zero(user):
    assert stats.listening_time_between(user, START, END) == {"seconds": 0, "timed_plays": 0}


def test_window_is_start_inclusive_end_exclusive(year):
    assert stats.scrobble_count_between(year, START, END) == 8  # not Before, not After


def test_plays_per_day_buckets_on_the_local_clock(user):
    # 02:00 UTC on 1 Jan is still 31 Dec in New York, but already 15:00 on 1 Jan in Auckland
    add(user, "A", "x", datetime(2025, 1, 1, 2, tzinfo=UTC))
    db.session.commit()
    assert stats.plays_per_day_between(user, START, END) == {date(2025, 1, 1): 1}
    assert stats.plays_per_day_between(user, START, END, "America/New_York") == {
        date(2024, 12, 31): 1
    }
    assert stats.plays_per_day_between(user, START, END, "Pacific/Auckland") == {
        date(2025, 1, 1): 1
    }


def test_plays_per_day_counts_each_day(year):
    per_day = stats.plays_per_day_between(year, START, END)
    assert per_day[date(2025, 1, 10)] == 2
    assert per_day[date(2025, 3, 3)] == 2
    assert date(2025, 1, 2) not in per_day


def test_busiest_day_is_the_earliest_on_a_tie(year):
    per_day = stats.plays_per_day_between(year, START, END)
    assert stats.busiest_day(per_day) == (date(2025, 1, 10), 2)
    assert stats.busiest_day({}) is None


def test_longest_streak():
    d = date
    assert stats.longest_streak([]) is None
    assert stats.longest_streak([d(2025, 5, 5)]) == (1, d(2025, 5, 5), d(2025, 5, 5))
    days = [d(2025, 1, 1), d(2025, 1, 2), d(2025, 3, 1), d(2025, 3, 2), d(2025, 3, 3)]
    assert stats.longest_streak(days) == (3, d(2025, 3, 1), d(2025, 3, 3))
    # Duplicates and disorder don't matter; the earliest run wins a tie
    days = [d(2025, 3, 2), d(2025, 3, 1), d(2025, 3, 1), d(2025, 1, 2), d(2025, 1, 1)]
    assert stats.longest_streak(days) == (2, d(2025, 1, 1), d(2025, 1, 2))
    # A month boundary and a year boundary are just days
    assert stats.longest_streak([d(2024, 12, 31), d(2025, 1, 1)]) == (
        2,
        d(2024, 12, 31),
        d(2025, 1, 1),
    )


def test_hour_histogram_uses_the_local_clock(user):
    add(user, "A", "x", datetime(2025, 6, 1, 23, tzinfo=UTC))
    add(user, "A", "y", datetime(2025, 6, 1, 23, 30, tzinfo=UTC))
    db.session.commit()
    utc = stats.hour_histogram_between(user, START, END)
    assert len(utc) == 24 and utc[23] == 2 and sum(utc) == 2
    # 23:00 UTC is 09:00 the next day in Brisbane (+10, no DST)
    brisbane = stats.hour_histogram_between(user, START, END, "Australia/Brisbane")
    assert brisbane[9] == 2 and sum(brisbane) == 2


def test_weekday_histogram_is_monday_first(user):
    add(user, "A", "mon", datetime(2025, 6, 2, 12, tzinfo=UTC))  # a Monday
    add(user, "A", "sun", datetime(2025, 6, 8, 12, tzinfo=UTC))  # a Sunday
    add(user, "A", "sun2", datetime(2025, 6, 8, 13, tzinfo=UTC))
    db.session.commit()
    assert stats.weekday_histogram_between(user, START, END) == [1, 0, 0, 0, 0, 0, 2]
    # 12:00 UTC Monday is already Tuesday in Auckland
    assert stats.weekday_histogram_between(user, START, END, "Pacific/Auckland")[1] == 1


def test_new_artists_are_those_first_heard_in_the_window(year):
    # Radiohead, Björk, Edge (first play is Before, in 2024, so not new) -> Radiohead, Björk
    assert stats.new_artists_between(year, START, END) == 2


def test_first_and_last_play(year):
    first, last = stats.first_and_last_play_between(year, START, END)
    assert (first.track, last.track) == ("Start", "Song")
    assert (
        stats.first_and_last_play_between(
            year, datetime(2030, 1, 1, tzinfo=UTC), datetime(2031, 1, 1, tzinfo=UTC)
        )
        is None
    )
