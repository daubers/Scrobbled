from flask import g
from flask_smorest import Blueprint, abort

from scrobbler import metrics
from scrobbler.api.decorators import authenticated
from scrobbler.schemas import (
    ErrorSchema,
    SharedYearSchema,
    YearListSchema,
    YearReportSchema,
    YearShareSchema,
)
from scrobbler.services import year_reports

blp = Blueprint(
    "Year Unwrapped",
    __name__,
    description=(
        "A report of your listening for a calendar year, built for you on 1 January in your "
        "own timezone. It can be shared through a public link."
    ),
)
public_blp = Blueprint(
    "Shared year",
    __name__,
    description=(
        "A year report someone has chosen to share. No sign-in needed: the link is the key."
    ),
)


def _own_report(year: int):
    report = year_reports.get_report(g.user, year)
    if report is None:
        abort(404, code="no_report", message=f"You have no report for {year}")
    return report


@blp.route("", methods=["GET"])
@authenticated(blp)
@blp.response(200, YearListSchema)
def list_years():
    """Years you have a report for"""
    return {"years": year_reports.list_years(g.user)}


@blp.route("/<int:year>", methods=["GET"])
@authenticated(blp)
@blp.response(200, YearReportSchema)
@blp.alt_response(404, schema=ErrorSchema, description="No report for that year")
def get_year(year):
    """Your report for a year"""
    report = _own_report(year)
    metrics.year_report_views_total.labels(kind="owner").inc()
    return {
        **report.payload,
        "generated_at": report.generated_at,
        "shared": report.share_token_hash is not None,
    }


@blp.route("/<int:year>/share", methods=["POST"])
@authenticated(blp)
@blp.response(200, YearShareSchema)
@blp.alt_response(404, schema=ErrorSchema, description="No report for that year")
def share_year(year):
    """Share a report through a public link

    Returns the secret for the link. It is shown only once; sharing again issues a new
    secret, and the old link stops working.
    """
    report = _own_report(year)
    token = year_reports.enable_share(report)
    metrics.year_report_shares_total.labels(action="enabled").inc()
    return {"token": token, "shared_at": report.shared_at}


@blp.route("/<int:year>/share", methods=["DELETE"])
@authenticated(blp)
@blp.response(204)
@blp.alt_response(404, schema=ErrorSchema, description="No report for that year")
def unshare_year(year):
    """Stop sharing a report

    The public link stops working straight away.
    """
    report = _own_report(year)
    year_reports.disable_share(report)
    metrics.year_report_shares_total.labels(action="revoked").inc()


@public_blp.after_request
def _keep_private(response):
    """A shared report is for people holding the link: keep it out of search engines and
    caches, so revoking the link takes effect at once."""
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Cache-Control"] = "no-store"
    return response


@public_blp.route("/<token>", methods=["GET"])
@public_blp.response(200, SharedYearSchema)
@public_blp.alt_response(
    404, schema=ErrorSchema, description="The link is wrong, or sharing was switched off"
)
def get_shared_year(token):
    """A shared year report

    Shows the numbers only: not whose they are.
    """
    report = year_reports.get_shared(token)
    if report is None:
        metrics.year_report_views_total.labels(kind="not_found").inc()
        abort(404, code="not_found", message="This link doesn't work any more")
    metrics.year_report_views_total.labels(kind="public").inc()
    return report.payload
