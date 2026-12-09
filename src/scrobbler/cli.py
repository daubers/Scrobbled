import logging

import click
from flask import current_app
from flask.cli import AppGroup, with_appcontext


def _run_worker(once: bool, poll: float, serve_metrics: bool) -> None:
    from scrobbler import worker

    if serve_metrics:
        from scrobbler.metrics.server import start_metrics_server

        start_metrics_server(current_app.config["WORKER_METRICS_PORT"])
    logging.getLogger(__name__).info("worker tasks: %s", ", ".join(worker.registered()))
    worker.run(poll_seconds=poll, once=once)


def _worker_options(fn):
    fn = click.option(
        "--metrics/--no-metrics", "serve_metrics", default=True, help="Serve Prometheus metrics."
    )(fn)
    fn = click.option(
        "--poll", default=2.0, show_default=True, help="Seconds between checks when idle."
    )(fn)
    return click.option("--once", is_flag=True, help="Do all waiting work, then exit.")(fn)


@click.command("worker")
@_worker_options
@with_appcontext
def worker_command(once: bool, poll: float, serve_metrics: bool) -> None:
    """Run background work: imports, and tasks registered by optional modules."""
    _run_worker(once, poll, serve_metrics)


imports_cli = AppGroup("imports", help="History imports.")


@imports_cli.command("worker")
@_worker_options
def imports_worker(once: bool, poll: float, serve_metrics: bool) -> None:
    """Alias for `flask worker` (kept for existing deployments)."""
    _run_worker(once, poll, serve_metrics)


year_report_cli = AppGroup("year-report", help="Year Unwrapped reports.")


@year_report_cli.command("generate")
@click.option("--user", "username", help="Build the report for this user.")
@click.option("--all", "everyone", is_flag=True, help="Build it for every user.")
@click.option(
    "--year",
    required=True,
    type=click.IntRange(1900, 2999),
    help="The calendar year, cut on each user's own timezone.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Rebuild a report that already exists (any sharing link is kept).",
)
@with_appcontext
def year_report_generate(username: str | None, everyone: bool, year: int, force: bool) -> None:
    """Build Year Unwrapped reports by hand.

    The worker builds each user's report for the year just ended, in the month after their
    New Year. Use this for older years, to re-run one that failed, or to preview a year that
    hasn't finished: such a report only covers the year so far, and is rebuilt on its own
    when the year closes. Without --force an existing final report is left alone.
    """
    from datetime import UTC, datetime

    from scrobbler.extensions import db
    from scrobbler.models import User
    from scrobbler.services import accounts, timezones, year_reports

    if bool(username) == everyone:
        raise click.UsageError("Give exactly one of --user or --all.")
    if everyone:
        users = db.session.scalars(db.select(User).order_by(User.id)).all()
    else:
        user = accounts.find_user(username)
        if user is None:
            raise click.ClickException(f"No such user: {username}")
        users = [user]

    now = datetime.now(UTC)
    counts: dict[str, int] = {}
    for user in users:
        _, end = year_reports.year_window(year, timezones.resolve(user.timezone))
        try:
            result = year_reports.generate(user, year, force=force)
        except Exception as err:
            db.session.rollback()
            result = "error"
            click.echo(f"{user.username}: failed: {err}", err=True)
        else:
            note = " (a preview: the year isn't over yet)" if end > now else ""
            if not everyone or result != "empty":
                click.echo(f"{user.username}: {result}{note}")
        counts[result] = counts.get(result, 0) + 1

    if everyone:
        click.echo(", ".join(f"{n} {result}" for result, n in sorted(counts.items())))
    if counts.get("error"):
        raise click.ClickException(f"{counts['error']} report(s) failed.")
