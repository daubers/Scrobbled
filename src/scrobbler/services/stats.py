"""Listening statistics, shared by the Last.fm user.* methods and /api/v1/me."""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Select, func, literal_column, or_, select

from scrobbler.extensions import db
from scrobbler.models import Scrobble, User

# Last.fm period names -> days (None = all time)
PERIODS: dict[str, int | None] = {
    "overall": None,
    "7day": 7,
    "1month": 30,
    "3month": 90,
    "6month": 180,
    "12month": 365,
}
BUCKETS = ("day", "week", "month")


@dataclass
class Page:
    items: list
    page: int
    per_page: int
    total: int

    @property
    def total_pages(self) -> int:
        return max(1, math.ceil(self.total / self.per_page)) if self.per_page else 1


@dataclass
class TopItem:
    rank: int
    name: str
    playcount: int
    artist: str | None = None  # for albums and tracks
    duration: int | None = None  # for tracks


def since(period: str, now: datetime | None = None) -> datetime | None:
    days = PERIODS[period]
    return None if days is None else (now or datetime.now(UTC)) - timedelta(days=days)


def _between(user: User, start: datetime | None, end: datetime | None):
    """user_id plus an optional window: start inclusive, end exclusive."""
    conditions = [Scrobble.user_id == user.id]
    if start is not None:
        conditions.append(Scrobble.played_at >= start)
    if end is not None:
        conditions.append(Scrobble.played_at < end)
    return conditions


def _user_scrobbles(user: User, period: str = "overall"):
    return _between(user, since(period), None)


def _display(column):
    """Most common spelling within a case-insensitive group. Ties go to the capitalised
    spelling: the C collation sorts uppercase first, regardless of the server locale."""
    return func.mode().within_group(column.collate("C"))


def _mode_text(column):
    """Most common non-null spelling in the group, ignoring rows where it's unset."""
    return func.mode().within_group(column.collate("C")).filter(column.is_not(None))


def _mode(column):
    """Most common non-null value in the group, ignoring rows where it's unset."""
    return func.mode().within_group(column).filter(column.is_not(None))


def _paginate(query: Select, page: int, per_page: int) -> tuple[list, int]:
    total = db.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.session.execute(query.limit(per_page).offset((page - 1) * per_page)).all()
    return rows, total


def recent(
    user: User,
    page: int = 1,
    per_page: int = 50,
    start: datetime | None = None,
    end: datetime | None = None,
    artist: str | None = None,
    track: str | None = None,
) -> Page:
    conditions = [Scrobble.user_id == user.id]
    if start:
        conditions.append(Scrobble.played_at >= start)
    if end:
        conditions.append(Scrobble.played_at <= end)
    if artist:
        conditions.append(func.lower(Scrobble.artist) == artist.lower())
    if track:
        conditions.append(func.lower(Scrobble.track) == track.lower())
    query = select(Scrobble).where(*conditions).order_by(Scrobble.played_at.desc())
    rows, total = _paginate(query, page, per_page)
    return Page([row[0] for row in rows], page, per_page, total)


def top_artists(user: User, period: str = "overall", page: int = 1, per_page: int = 50) -> Page:
    key = func.lower(Scrobble.artist)
    plays = func.count().label("plays")
    query = (
        select(_display(Scrobble.artist), plays)
        .where(*_user_scrobbles(user, period))
        .group_by(key)
        .order_by(plays.desc(), key)
    )
    rows, total = _paginate(query, page, per_page)
    offset = (page - 1) * per_page
    items = [TopItem(offset + i + 1, name, count) for i, (name, count) in enumerate(rows)]
    return Page(items, page, per_page, total)


def top_albums(user: User, period: str = "overall", page: int = 1, per_page: int = 50) -> Page:
    album_artist = func.coalesce(Scrobble.album_artist, Scrobble.artist)
    keys = (func.lower(Scrobble.album), func.lower(album_artist))
    plays = func.count().label("plays")
    query = (
        select(_display(Scrobble.album), _display(album_artist), plays)
        .where(*_user_scrobbles(user, period), Scrobble.album.is_not(None))
        .group_by(*keys)
        .order_by(plays.desc(), *keys)
    )
    rows, total = _paginate(query, page, per_page)
    offset = (page - 1) * per_page
    items = [
        TopItem(offset + i + 1, name, count, artist=artist)
        for i, (name, artist, count) in enumerate(rows)
    ]
    return Page(items, page, per_page, total)


def top_tracks(user: User, period: str = "overall", page: int = 1, per_page: int = 50) -> Page:
    keys = (func.lower(Scrobble.track), func.lower(Scrobble.artist))
    plays = func.count().label("plays")
    query = (
        select(
            _display(Scrobble.track),
            _display(Scrobble.artist),
            func.max(Scrobble.duration),
            plays,
        )
        .where(*_user_scrobbles(user, period))
        .group_by(*keys)
        .order_by(plays.desc(), *keys)
    )
    rows, total = _paginate(query, page, per_page)
    offset = (page - 1) * per_page
    items = [
        TopItem(offset + i + 1, name, count, artist=artist, duration=duration)
        for i, (name, artist, duration, count) in enumerate(rows)
    ]
    return Page(items, page, per_page, total)


def listen_counts(
    user: User,
    period: str = "1month",
    bucket: str = "day",
    artist: str | None = None,
    track: str | None = None,
) -> list[dict]:
    """Scrobbles per bucket (UTC). Empty buckets are included for day buckets."""
    if bucket not in BUCKETS:  # interpolated into SQL below, so allow-list it
        raise ValueError(f"bucket must be one of {BUCKETS}")
    conditions = _user_scrobbles(user, period)
    if artist:
        conditions.append(func.lower(Scrobble.artist) == artist.lower())
    if track:
        conditions.append(func.lower(Scrobble.track) == track.lower())
    bucket_col = func.date_trunc(literal_column(f"'{bucket}'"), Scrobble.played_at, "UTC")
    query = (
        select(bucket_col.label("bucket"), func.count())
        .where(*conditions)
        .group_by("bucket")
        .order_by("bucket")
    )
    counts = {row[0].date(): row[1] for row in db.session.execute(query)}
    if bucket == "day" and (start := since(period)) is not None:
        day, today = start.date(), datetime.now(UTC).date()
        filled: dict[date, int] = {}
        while day <= today:
            filled[day] = counts.get(day, 0)
            day += timedelta(days=1)
        counts = filled
    return [{"start": day, "count": count} for day, count in counts.items()]


def scrobble_count_between(user: User, start: datetime, end: datetime) -> int:
    """Total plays in [start, end)."""
    return db.session.scalar(select(func.count()).where(*_between(user, start, end))) or 0


def top_artists_between(
    user: User, start: datetime, end: datetime, limit: int = 10
) -> list[TopItem]:
    """Top artists in [start, end), unpaginated (callers like weekly summaries want a
    handful, not a full listing)."""
    key = func.lower(Scrobble.artist)
    plays = func.count().label("plays")
    query = (
        select(_display(Scrobble.artist), plays)
        .where(*_between(user, start, end))
        .group_by(key)
        .order_by(plays.desc(), key)
        .limit(limit)
    )
    rows = db.session.execute(query).all()
    return [TopItem(i + 1, name, count) for i, (name, count) in enumerate(rows)]


def top_tracks_between(
    user: User, start: datetime, end: datetime, limit: int = 10
) -> list[TopItem]:
    """Top tracks in [start, end), unpaginated."""
    keys = (func.lower(Scrobble.track), func.lower(Scrobble.artist))
    plays = func.count().label("plays")
    query = (
        select(
            _display(Scrobble.track),
            _display(Scrobble.artist),
            func.max(Scrobble.duration),
            plays,
        )
        .where(*_between(user, start, end))
        .group_by(*keys)
        .order_by(plays.desc(), *keys)
        .limit(limit)
    )
    rows = db.session.execute(query).all()
    return [
        TopItem(i + 1, name, count, artist=artist, duration=duration)
        for i, (name, artist, duration, count) in enumerate(rows)
    ]


def top_albums_between(
    user: User, start: datetime, end: datetime, limit: int = 10
) -> list[TopItem]:
    """Top albums in [start, end), unpaginated. Plays without an album are ignored."""
    album_artist = func.coalesce(Scrobble.album_artist, Scrobble.artist)
    keys = (func.lower(Scrobble.album), func.lower(album_artist))
    plays = func.count().label("plays")
    query = (
        select(_display(Scrobble.album), _display(album_artist), plays)
        .where(*_between(user, start, end), Scrobble.album.is_not(None))
        .group_by(*keys)
        .order_by(plays.desc(), *keys)
        .limit(limit)
    )
    rows = db.session.execute(query).all()
    return [
        TopItem(i + 1, name, count, artist=artist) for i, (name, artist, count) in enumerate(rows)
    ]


def distinct_counts_between(user: User, start: datetime, end: datetime) -> dict[str, int]:
    """How many different artists and tracks were played in [start, end)."""
    artist = func.lower(Scrobble.artist)
    row = db.session.execute(
        select(
            func.count(func.distinct(artist)),
            func.count(func.distinct(artist + "\x1f" + func.lower(Scrobble.track))),
        ).where(*_between(user, start, end))
    ).one()
    return {"artists": row[0], "tracks": row[1]}


def listening_time_between(user: User, start: datetime, end: datetime) -> dict[str, int]:
    """Seconds of music in [start, end), from the plays that recorded a duration.

    Durations are often missing, so this is a lower bound: `timed_plays` says how many
    plays contributed, for the caller to compare with the total.
    """
    row = db.session.execute(
        select(
            func.coalesce(func.sum(Scrobble.duration), 0),
            func.count(Scrobble.duration),
        ).where(*_between(user, start, end))
    ).one()
    return {"seconds": int(row[0]), "timed_plays": row[1]}


def _local(tz: str):
    """played_at as a naive timestamp on the wall clock of `tz` (an IANA name)."""
    return func.timezone(tz, Scrobble.played_at)


def plays_per_day_between(
    user: User, start: datetime, end: datetime, tz: str = "UTC"
) -> dict[date, int]:
    """Plays per calendar day (as the clock reads in `tz`) in [start, end); days with no
    plays are absent."""
    day = func.date(_local(tz)).label("day")
    query = select(day, func.count()).where(*_between(user, start, end)).group_by(day)
    return {row[0]: row[1] for row in db.session.execute(query)}


def busiest_day(per_day: dict[date, int]) -> tuple[date, int] | None:
    """The day with the most plays (the earliest on a tie), or None if there are none."""
    if not per_day:
        return None
    day = min(per_day, key=lambda d: (-per_day[d], d))
    return day, per_day[day]


def longest_streak(days: Iterable[date]) -> tuple[int, date, date] | None:
    """The longest run of consecutive days: (length, first day, last day). The earliest
    run wins a tie. None if there are no days."""
    ordered = sorted(set(days))
    if not ordered:
        return None
    best = (1, ordered[0], ordered[0])
    run_start = prev = ordered[0]
    for day in ordered[1:]:
        if day - prev != timedelta(days=1):
            run_start = day
        prev = day
        length = (day - run_start).days + 1
        if length > best[0]:
            best = (length, run_start, day)
    return best


def hour_histogram_between(
    user: User, start: datetime, end: datetime, tz: str = "UTC"
) -> list[int]:
    """Plays by hour of the day (0-23, on the clock in `tz`) in [start, end)."""
    hour = func.extract("hour", _local(tz)).label("hour")
    rows = db.session.execute(
        select(hour, func.count()).where(*_between(user, start, end)).group_by(hour)
    )
    counts = [0] * 24
    for h, n in rows:
        counts[int(h)] = n
    return counts


def weekday_histogram_between(
    user: User, start: datetime, end: datetime, tz: str = "UTC"
) -> list[int]:
    """Plays by day of the week (Monday=0 .. Sunday=6, on the clock in `tz`) in
    [start, end)."""
    weekday = func.extract("isodow", _local(tz)).label("weekday")
    rows = db.session.execute(
        select(weekday, func.count()).where(*_between(user, start, end)).group_by(weekday)
    )
    counts = [0] * 7
    for d, n in rows:
        counts[int(d) - 1] = n
    return counts


def new_artists_between(user: User, start: datetime, end: datetime) -> int:
    """Artists whose first-ever play (across all history) falls in [start, end)."""
    first = func.min(Scrobble.played_at)
    firsts = (
        select(first.label("first"))
        .where(Scrobble.user_id == user.id)
        .group_by(func.lower(Scrobble.artist))
        .having(first >= start, first < end)
        .subquery()
    )
    return db.session.scalar(select(func.count()).select_from(firsts)) or 0


def first_and_last_play_between(
    user: User, start: datetime, end: datetime
) -> tuple[Scrobble, Scrobble] | None:
    """The first and the last play in [start, end), or None if there were none."""
    conditions = _between(user, start, end)
    first = db.session.scalar(
        select(Scrobble).where(*conditions).order_by(Scrobble.played_at, Scrobble.id).limit(1)
    )
    if first is None:
        return None
    last = db.session.scalar(
        select(Scrobble)
        .where(*conditions)
        .order_by(Scrobble.played_at.desc(), Scrobble.id.desc())
        .limit(1)
    )
    return first, last


@dataclass
class TrackMetadata:
    artist: str
    track: str
    album: str | None
    album_artist: str | None
    track_number: int | None
    duration: int | None
    mbid: str | None
    playcount: int
    first_played_at: datetime
    last_played_at: datetime


def track_metadata(user: User, artist: str, track: str) -> TrackMetadata | None:
    """Canonical name and aggregated metadata for one song, or None if never played.

    Each metadata field is the most common non-null value recorded for it; an exact tie
    is resolved by mode()'s own (unspecified) ordering rather than a hand-rolled tiebreak.
    """
    row = db.session.execute(
        select(
            _display(Scrobble.artist),
            _display(Scrobble.track),
            _mode_text(Scrobble.album),
            _mode_text(Scrobble.album_artist),
            _mode(Scrobble.track_number),
            _mode(Scrobble.duration),
            _mode_text(Scrobble.mbid),
            func.count(),
            func.min(Scrobble.played_at),
            func.max(Scrobble.played_at),
        ).where(
            Scrobble.user_id == user.id,
            func.lower(Scrobble.artist) == artist.lower(),
            func.lower(Scrobble.track) == track.lower(),
        )
    ).one()
    playcount = row[7]
    if not playcount:
        return None
    return TrackMetadata(
        artist=row[0],
        track=row[1],
        album=row[2],
        album_artist=row[3],
        track_number=row[4],
        duration=row[5],
        mbid=row[6],
        playcount=playcount,
        first_played_at=row[8],
        last_played_at=row[9],
    )


def track_search(user: User, q: str, limit: int = 20) -> list[TopItem]:
    """Tracks whose name or artist contains q (case-insensitive), ranked by playcount."""
    q = q.strip().lower()
    if not q:
        return []
    keys = (func.lower(Scrobble.track), func.lower(Scrobble.artist))
    plays = func.count().label("plays")
    query = (
        select(_display(Scrobble.track), _display(Scrobble.artist), plays)
        .where(
            Scrobble.user_id == user.id,
            or_(func.lower(Scrobble.track).contains(q), func.lower(Scrobble.artist).contains(q)),
        )
        .group_by(*keys)
        .order_by(plays.desc(), *keys)
        .limit(limit)
    )
    rows = db.session.execute(query).all()
    return [
        TopItem(i + 1, name, count, artist=artist) for i, (name, artist, count) in enumerate(rows)
    ]


def summary(user: User) -> dict:
    row = db.session.execute(
        select(
            func.count(),
            func.count(func.distinct(func.lower(Scrobble.artist))),
            func.count(
                func.distinct(func.lower(Scrobble.artist) + "\x1f" + func.lower(Scrobble.track))
            ),
            func.min(Scrobble.played_at),
        ).where(Scrobble.user_id == user.id)
    ).one()
    return {
        "scrobbles": row[0],
        "artists": row[1],
        "tracks": row[2],
        "first_scrobble_at": row[3],
    }
