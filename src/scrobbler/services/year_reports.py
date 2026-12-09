"""Year Unwrapped: a snapshot of one user's listening for one calendar year.

A year runs from 1 January 00:00 to the next 1 January 00:00 on the clock of the user's
own timezone (computed in the zone, so it's right across a daylight-saving change). Once
it has closed, a periodic worker task builds the report and stores it; after that the
numbers are left alone, so a later import or a change of timezone can't shift them.

The worker only looks for reports to build in the weeks around New Year (`GRACE_DAYS`
after each user's own 1 January), which catches up a worker that was down over the
turn of the year but doesn't quietly back-fill old years for everyone the first time it
runs. `flask year-report generate` covers anything older.

A report can be shared behind an unguessable link. Only the sha256 of the token is
stored, so it is shown to the owner once, when sharing is switched on.
"""

import hashlib
import logging
import secrets
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError

from scrobbler import metrics
from scrobbler.extensions import db
from scrobbler.models import Scrobble, User, YearReport, utcnow
from scrobbler.services import stats, timezones

log = logging.getLogger(__name__)

# Days after a user's 1 January during which the worker will still build last year's report.
GRACE_DAYS = 31
TOP_LIMIT = 10


def year_window(year: int, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """The [start, end) UTC window of a calendar year on the clock of `tz`."""
    start = datetime(year, 1, 1, tzinfo=tz).astimezone(UTC)
    end = datetime(year + 1, 1, 1, tzinfo=tz).astimezone(UTC)
    return start, end


def due_year(now_utc: datetime, tz: ZoneInfo, grace_days: int = GRACE_DAYS) -> int | None:
    """The year whose report is due: the one that has just closed on the clock of `tz`,
    if we are still within `grace_days` of its end. None the rest of the year."""
    local_now = now_utc.astimezone(tz)
    new_year = datetime(local_now.year, 1, 1, tzinfo=tz)
    if local_now - new_year >= timedelta(days=grace_days):
        return None
    return local_now.year - 1


def _near_new_year(now_utc: datetime) -> bool:
    """A cheap test for "could anyone's report be due?", so the poll does nothing at all
    for the other months. Zones run from UTC-12 to UTC+14, so a user's 1 January starts
    on 31 December UTC at the earliest, and their grace period ends on 1 February at the
    latest."""
    return (
        now_utc.month == 1
        or (now_utc.month == 12 and now_utc.day == 31)
        or (now_utc.month == 2 and now_utc.day == 1)
    )


def get_report(user: User, year: int) -> YearReport | None:
    return db.session.scalar(db.select(YearReport).filter_by(user_id=user.id, year=year))


def list_years(user: User) -> list[int]:
    """Years with a report, newest first."""
    return list(
        db.session.scalars(
            db.select(YearReport.year).filter_by(user_id=user.id).order_by(YearReport.year.desc())
        )
    )


def _top(items: list[stats.TopItem]) -> list[dict]:
    rows = []
    for item in items:
        row = {"rank": item.rank, "name": item.name, "plays": item.playcount}
        if item.artist is not None:
            row["artist"] = item.artist
        rows.append(row)
    return rows


def _play(scrobble: Scrobble) -> dict:
    return {
        "artist": scrobble.artist,
        "track": scrobble.track,
        "album": scrobble.album,
        "played_at": scrobble.played_at.astimezone(UTC).isoformat(),
    }


def build_report(user: User, year: int, tz_name: str | None = None) -> dict | None:
    """The report for `year`, as a JSON-ready dict, or None if there were no plays."""
    tz_name = tz_name or user.timezone
    tz = timezones.resolve(tz_name)
    start, end = year_window(year, tz)
    plays = stats.scrobble_count_between(user, start, end)
    if plays == 0:
        return None

    per_day = stats.plays_per_day_between(user, start, end, tz.key)
    busiest = stats.busiest_day(per_day)
    streak = stats.longest_streak(per_day)
    first, last = stats.first_and_last_play_between(user, start, end)
    distinct = stats.distinct_counts_between(user, start, end)

    return {
        "year": year,
        "timezone": tz.key,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "plays": plays,
        "artists": distinct["artists"],
        "tracks": distinct["tracks"],
        "new_artists": stats.new_artists_between(user, start, end),
        "listening": stats.listening_time_between(user, start, end),
        "active_days": len(per_day),
        "busiest_day": _day(busiest),
        "longest_streak": _streak(streak),
        "top_artists": _top(stats.top_artists_between(user, start, end, TOP_LIMIT)),
        "top_albums": _top(stats.top_albums_between(user, start, end, TOP_LIMIT)),
        "top_tracks": _top(stats.top_tracks_between(user, start, end, TOP_LIMIT)),
        "by_hour": stats.hour_histogram_between(user, start, end, tz.key),
        "by_weekday": stats.weekday_histogram_between(user, start, end, tz.key),
        "first_play": _play(first),
        "last_play": _play(last),
    }


def _day(busiest: tuple[date, int] | None) -> dict | None:
    return None if busiest is None else {"date": busiest[0].isoformat(), "plays": busiest[1]}


def _streak(streak: tuple[int, date, date] | None) -> dict | None:
    if streak is None:
        return None
    days, first, last = streak
    return {"days": days, "start": first.isoformat(), "end": last.isoformat()}


def is_preview(report: YearReport) -> bool:
    """Whether a report was built before its year had closed, so it's only a part-year
    snapshot. (Anything made after the year ended is final.)"""
    _, end = year_window(report.year, timezones.resolve(report.timezone))
    return report.generated_at < end


def generate(user: User, year: int, force: bool = False) -> str:
    """Build and store one user's report for `year`. Returns a result:

    - generated: a new report was stored
    - regenerated: an existing one was rebuilt, because `force` was given or because it was
      only a preview (made before the year closed) and is now being finished. Its sharing
      is kept
    - exists: there is already a final report, and `force` wasn't given
    - empty: no plays that year, so there's nothing to report
    """
    existing = get_report(user, year)
    if existing is not None and not (force or is_preview(existing)):
        return "exists"
    payload = build_report(user, year)
    if payload is None:
        return "empty"

    if existing is not None:
        existing.payload = payload
        existing.timezone = payload["timezone"]
        existing.generated_at = utcnow()
        db.session.commit()
        result = "regenerated"
    else:
        db.session.add(
            YearReport(user_id=user.id, year=year, timezone=payload["timezone"], payload=payload)
        )
        try:
            db.session.commit()
        except IntegrityError:  # another pass stored it first; its report stands
            db.session.rollback()
            return "exists"
        result = "generated"
    metrics.year_reports_generated_total.labels(result=result).inc()
    return result


def check_user(user: User, now_utc: datetime) -> str:
    """Build this user's report if one is due. Returns generate()'s result, or "not_due"."""
    year = due_year(now_utc, timezones.resolve(user.timezone))
    if year is None:
        return "not_due"
    return generate(user, year)


def check_all(now_utc: datetime | None = None) -> None:
    """Worker task (periodic): build any report that has come due. One user's failure is
    logged and counted, and doesn't stop the rest."""
    now_utc = now_utc or datetime.now(UTC)
    if not _near_new_year(now_utc):
        return
    for user in db.session.scalars(db.select(User).order_by(User.id)).all():
        try:
            check_user(user, now_utc)
        except Exception:
            log.exception("year report failed for user %s", user.id)
            db.session.rollback()
            metrics.year_reports_generated_total.labels(result="error").inc()


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def enable_share(report: YearReport) -> str:
    """Publish the report behind a new token and return it. Only its hash is kept, so this
    is the one time it can be shown; switching sharing on again replaces the old link."""
    token = secrets.token_urlsafe(32)
    report.share_token_hash = _sha256(token)
    report.shared_at = utcnow()
    db.session.commit()
    return token


def disable_share(report: YearReport) -> None:
    report.share_token_hash = None
    report.shared_at = None
    db.session.commit()


def get_shared(token: str) -> YearReport | None:
    """The report published behind `token`, or None for an unknown or revoked one."""
    return db.session.scalar(db.select(YearReport).filter_by(share_token_hash=_sha256(token)))


def register_worker_tasks(app) -> None:
    from scrobbler import worker

    worker.register_periodic(app, "year_reports", app.config["YEAR_REPORT_POLL_SECONDS"], check_all)
