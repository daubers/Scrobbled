"""Marshmallow schemas for the /api/v1 JSON API. They drive both request
validation and the generated OpenAPI document."""

from flask import current_app
from flask_smorest.fields import Upload
from marshmallow import EXCLUDE, Schema, ValidationError, fields, validate, validates_schema


class ErrorDetailSchema(Schema):
    code = fields.String(required=True, metadata={"example": "invalid_credentials"})
    message = fields.String(required=True, metadata={"example": "Wrong username or password"})
    details = fields.Dict(metadata={"description": "Per-field validation errors, if any"})


class ErrorSchema(Schema):
    error = fields.Nested(ErrorDetailSchema, required=True)


class UserSchema(Schema):
    id = fields.Integer(dump_only=True)
    username = fields.String(dump_only=True, metadata={"example": "alice"})
    email = fields.String(dump_only=True, metadata={"example": "alice@example.com"})
    created_at = fields.DateTime(dump_only=True)
    has_avatar = fields.Boolean(
        dump_only=True, metadata={"description": "Whether you have a profile image"}
    )
    has_password = fields.Boolean(
        dump_only=True,
        metadata={"description": "Whether you have a password (accounts made via SSO may not)"},
    )
    avatar_source = fields.String(
        dump_only=True,
        validate=validate.OneOf(["none", "upload", "gravatar"]),
        metadata={"description": "Where your profile image comes from"},
    )
    avatar_updated_at = fields.DateTime(
        dump_only=True, allow_none=True, metadata={"description": "When it last changed"}
    )
    timezone = fields.String(
        dump_only=True,
        metadata={
            "example": "Europe/London",
            "description": "IANA timezone that decides where your listening year starts and ends",
        },
    )
    oidc_linked = fields.Method(
        "_oidc_linked",
        metadata={
            "type": "boolean",
            "description": "Whether a single sign-on account is connected to yours",
        },
    )
    gravatar_enabled = fields.Method(
        "_gravatar_enabled",
        metadata={"type": "boolean", "description": "Whether this server offers Gravatar"},
    )

    def _gravatar_enabled(self, _user) -> bool:
        return bool(current_app.config["AVATAR_GRAVATAR_ENABLED"])

    def _oidc_linked(self, user) -> bool:
        from scrobbler.oidc import service

        return service.get_identity(user) is not None


class RegisterSchema(Schema):
    username = fields.String(required=True, validate=validate.Length(min=2, max=32))
    email = fields.Email(required=True)
    password = fields.String(required=True, load_only=True, validate=validate.Length(min=8))


class LoginSchema(Schema):
    username = fields.String(required=True)
    password = fields.String(required=True, load_only=True)


class PasswordSchema(Schema):
    new_password = fields.String(
        required=True, load_only=True, validate=validate.Length(min=8, max=255)
    )
    current_password = fields.String(
        load_only=True,
        metadata={"description": "Required if you already have a password"},
    )


class OidcProvidersSchema(Schema):
    enabled = fields.Boolean(required=True, metadata={"description": "Whether SSO is offered"})
    label = fields.String(
        required=True,
        metadata={"description": "Name for the sign-in button; empty when not enabled"},
    )


class OidcLoginQuerySchema(Schema):
    next = fields.String(
        metadata={"description": "UI page to land on afterwards, e.g. `stats.html`"}
    )
    link_ticket = fields.String(
        metadata={"description": "From `POST /auth/oidc/link`; connects instead of signing in"}
    )


class OidcCallbackQuerySchema(Schema):
    class Meta:
        unknown = EXCLUDE  # providers add parameters of their own (iss, session_state, ...)

    code = fields.String(metadata={"description": "Authorization code"})
    state = fields.String()
    error = fields.String(metadata={"description": "Set by the provider if sign-in failed"})
    error_description = fields.String()


class OidcExchangeSchema(Schema):
    code = fields.String(
        required=True,
        load_only=True,
        metadata={"description": "The one-time `code` the UI was sent back with"},
    )


class OidcLinkStartSchema(Schema):
    url = fields.String(
        required=True,
        metadata={
            "description": "Path on this API (add the API's origin) to send the browser to",
            "example": "/api/v1/auth/oidc/login?link_ticket=...",
        },
    )


class TokenSchema(Schema):
    token = fields.String(
        required=True, metadata={"description": "Bearer token for the Authorization header"}
    )
    user = fields.Nested(UserSchema, required=True)


class ApiAppSchema(Schema):
    name = fields.String(dump_only=True, metadata={"example": "Living room player"})
    api_key = fields.String(dump_only=True, metadata={"example": "a" * 32})
    shared_secret = fields.String(dump_only=True, metadata={"example": "b" * 32})
    created_at = fields.DateTime(dump_only=True)


class ApiAppCreateSchema(Schema):
    name = fields.String(required=True, validate=validate.Length(min=1, max=100))


class SessionSchema(Schema):
    id = fields.Integer(dump_only=True)
    app_name = fields.String(
        dump_only=True, attribute="api_app.name", metadata={"example": "Pano Scrobbler"}
    )
    created_at = fields.DateTime(dump_only=True)


class AuthTokenInfoSchema(Schema):
    app_name = fields.String(
        dump_only=True, attribute="api_app.name", metadata={"example": "Pano Scrobbler"}
    )
    approved = fields.Boolean(dump_only=True)


class ApproveTokenSchema(Schema):
    token = fields.String(required=True, metadata={"description": "Token from auth.getToken"})


PERIODS = ["overall", "7day", "1month", "3month", "6month", "12month"]


class PageArgsSchema(Schema):
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    limit = fields.Integer(load_default=50, validate=validate.Range(min=1, max=200))


class TopArgsSchema(PageArgsSchema):
    period = fields.String(load_default="7day", validate=validate.OneOf(PERIODS))


class CountsArgsSchema(Schema):
    period = fields.String(load_default="1month", validate=validate.OneOf(PERIODS))
    bucket = fields.String(load_default="day", validate=validate.OneOf(["day", "week", "month"]))


class PageMetaSchema(Schema):
    page = fields.Integer()
    per_page = fields.Integer()
    total = fields.Integer()
    total_pages = fields.Integer()


class ScrobbleSchema(Schema):
    artist = fields.String()
    track = fields.String()
    album = fields.String(allow_none=True)
    album_artist = fields.String(allow_none=True)
    duration = fields.Integer(allow_none=True)
    played_at = fields.DateTime()


class RecentPageSchema(PageMetaSchema):
    items = fields.List(fields.Nested(ScrobbleSchema))


class NowPlayingTrackSchema(Schema):
    artist = fields.String()
    track = fields.String()
    album = fields.String(allow_none=True)
    duration = fields.Integer(allow_none=True)
    started_at = fields.DateTime()
    expires_at = fields.DateTime()


class NowPlayingSchema(Schema):
    now_playing = fields.Nested(
        NowPlayingTrackSchema, allow_none=True, metadata={"description": "null when idle"}
    )


class TopItemSchema(Schema):
    rank = fields.Integer()
    name = fields.String()
    artist = fields.String(allow_none=True, metadata={"description": "Albums and tracks only"})
    playcount = fields.Integer()


class TopPageSchema(PageMetaSchema):
    period = fields.String()
    items = fields.List(fields.Nested(TopItemSchema))


class CountSchema(Schema):
    start = fields.Date(metadata={"description": "First day of the bucket (UTC)"})
    count = fields.Integer()


class TrackSearchArgsSchema(Schema):
    q = fields.String(required=True, validate=validate.Length(min=1, max=200))
    limit = fields.Integer(load_default=20, validate=validate.Range(min=1, max=50))


class TrackSearchResultSchema(Schema):
    artist = fields.String()
    track = fields.String(attribute="name")
    playcount = fields.Integer()


class TrackDetailArgsSchema(PageArgsSchema):
    artist = fields.String(required=True, validate=validate.Length(min=1, max=500))
    track = fields.String(required=True, validate=validate.Length(min=1, max=500))


class AlbumArtArgsSchema(Schema):
    artist = fields.String(required=True, validate=validate.Length(min=1, max=500))
    album = fields.String(required=True, validate=validate.Length(min=1, max=500))


class AlbumArtUploadSchema(Schema):
    file = Upload(required=True, metadata={"description": "A JPEG, PNG or WebP image"})


class AvatarUploadSchema(Schema):
    file = Upload(required=True, metadata={"description": "A JPEG, PNG or WebP image"})


class AlbumArtCorrectionSchema(AlbumArtArgsSchema):
    search_artist = fields.String(
        validate=validate.Length(min=1, max=500),
        metadata={"description": "Artist text to search MusicBrainz for, if it differs"},
    )
    search_album = fields.String(
        validate=validate.Length(min=1, max=500),
        metadata={"description": "Album text to search MusicBrainz for, if it differs"},
    )
    release_group_mbid = fields.UUID(
        metadata={"description": "A MusicBrainz release-group ID; skips the search"}
    )
    release_mbid = fields.UUID(
        metadata={
            "description": "A MusicBrainz release ID, as an alternative to a release-group ID; "
            "skips the search"
        }
    )

    @validates_schema
    def _needs_a_correction(self, data, **kwargs):
        ids = ("release_group_mbid", "release_mbid")
        if not any(k in data for k in ("search_artist", "search_album", *ids)):
            raise ValidationError(
                "Give a search_artist, search_album, release_group_mbid or release_mbid"
            )
        if all(k in data for k in ids):
            raise ValidationError("Give a release_group_mbid or a release_mbid, not both")


class AlbumArtOverrideSchema(Schema):
    kind = fields.String(metadata={"description": "upload or correction"})
    status = fields.String(metadata={"description": "pending, found or error"})
    error_code = fields.String(allow_none=True)
    search_artist = fields.String(allow_none=True)
    search_album = fields.String(allow_none=True)
    release_group_mbid = fields.String(allow_none=True)
    release_mbid = fields.String(allow_none=True)


class AlbumArtFailureSchema(Schema):
    artist = fields.String()
    album = fields.String()
    scrobbles = fields.Integer(metadata={"description": "Your scrobbles of this album"})
    status = fields.String(
        metadata={"description": "The shared lookup: pending, not_found or error"}
    )
    error_code = fields.String(allow_none=True)
    checked_at = fields.DateTime(allow_none=True)
    override = fields.Nested(
        AlbumArtOverrideSchema, allow_none=True, metadata={"description": "Your own fix, if any"}
    )


class AlbumArtFailuresPageSchema(PageMetaSchema):
    items = fields.List(fields.Nested(AlbumArtFailureSchema))


class TrackMetadataSchema(Schema):
    album = fields.String(allow_none=True)
    album_artist = fields.String(allow_none=True)
    track_number = fields.Integer(allow_none=True)
    duration = fields.Integer(allow_none=True)
    mbid = fields.String(allow_none=True)
    playcount = fields.Integer()
    first_played_at = fields.DateTime()
    last_played_at = fields.DateTime()


class TrackDetailSchema(PageMetaSchema):
    artist = fields.String()
    track = fields.String()
    metadata = fields.Nested(TrackMetadataSchema)
    items = fields.List(fields.Nested(ScrobbleSchema))
    counts = fields.List(
        fields.Nested(CountSchema), metadata={"description": "Daily plays over the last 90 days"}
    )


class SummarySchema(Schema):
    scrobbles = fields.Integer()
    artists = fields.Integer()
    tracks = fields.Integer()
    first_scrobble_at = fields.DateTime(allow_none=True)


IMPORT_SOURCES = ["csv", "json", "lastfm"]
IMPORT_STATUSES = ["pending", "running", "completed", "failed", "cancelled"]


class ImportOptionsSchema(Schema):
    sources = fields.List(
        fields.String(validate=validate.OneOf(IMPORT_SOURCES)),
        metadata={"description": "`lastfm` is only listed when the server has a Last.fm API key"},
    )
    max_upload_bytes = fields.Integer()


class ImportJobSchema(Schema):
    id = fields.Integer()
    source = fields.String(validate=validate.OneOf(IMPORT_SOURCES))
    status = fields.String(validate=validate.OneOf(IMPORT_STATUSES))
    filename = fields.String(allow_none=True)
    lastfm_username = fields.String(allow_none=True)
    total = fields.Integer(
        allow_none=True, metadata={"description": "Rows or tracks to process, once known"}
    )
    processed = fields.Integer()
    imported = fields.Integer(metadata={"description": "New scrobbles added"})
    duplicates = fields.Integer(metadata={"description": "Already in your history"})
    skipped = fields.Integer(metadata={"description": "No artist/track, bad date, or future"})
    error = fields.String(allow_none=True)
    created_at = fields.DateTime()
    started_at = fields.DateTime(allow_none=True)
    finished_at = fields.DateTime(allow_none=True)


class ImportFileSchema(Schema):
    file = Upload(
        required=True,
        metadata={"description": "CSV or JSON export, optionally gzipped"},
    )


class ImportFormatSchema(Schema):
    format = fields.String(
        load_default="auto",
        validate=validate.OneOf(["auto", "csv", "json"]),
        metadata={"description": "Detected from the file name and contents when `auto`"},
    )


class LastfmImportSchema(Schema):
    username = fields.String(
        required=True, validate=validate.Length(min=1, max=64), metadata={"example": "rj"}
    )


class TimezoneSchema(Schema):
    timezone = fields.String(
        required=True,
        validate=validate.Length(min=1, max=64),
        metadata={"example": "Europe/London", "description": "An IANA timezone name"},
    )


class YearListSchema(Schema):
    years = fields.List(
        fields.Integer(), metadata={"description": "Years you have a report for, newest first"}
    )


class YearTopItemSchema(Schema):
    rank = fields.Integer()
    name = fields.String()
    artist = fields.String(required=False, metadata={"description": "Albums and tracks only"})
    plays = fields.Integer()


class YearListeningSchema(Schema):
    seconds = fields.Integer(
        metadata={
            "description": "Seconds of music from the plays that recorded a length. Lengths "
            "are often missing, so this is a lower bound"
        }
    )
    timed_plays = fields.Integer(metadata={"description": "How many plays had a length"})


class YearBusiestDaySchema(Schema):
    date = fields.String(metadata={"format": "date"})
    plays = fields.Integer()


class YearStreakSchema(Schema):
    days = fields.Integer()
    start = fields.String(metadata={"format": "date"})
    end = fields.String(metadata={"format": "date"})


class YearPlaySchema(Schema):
    artist = fields.String()
    track = fields.String()
    album = fields.String(allow_none=True)
    played_at = fields.String(metadata={"format": "date-time"})


class YearStatsSchema(Schema):
    """The numbers of a year in music."""

    year = fields.Integer(metadata={"example": 2025})
    plays = fields.Integer(metadata={"description": "Scrobbles in the year"})
    artists = fields.Integer(metadata={"description": "Different artists played"})
    tracks = fields.Integer(metadata={"description": "Different tracks played"})
    new_artists = fields.Integer(
        metadata={"description": "Artists whose first-ever play was this year"}
    )
    listening = fields.Nested(YearListeningSchema)
    active_days = fields.Integer(metadata={"description": "Days with at least one play"})
    busiest_day = fields.Nested(YearBusiestDaySchema, allow_none=True)
    longest_streak = fields.Nested(
        YearStreakSchema,
        allow_none=True,
        metadata={"description": "Longest run of days in a row with a play"},
    )
    top_artists = fields.List(fields.Nested(YearTopItemSchema))
    top_albums = fields.List(fields.Nested(YearTopItemSchema))
    top_tracks = fields.List(fields.Nested(YearTopItemSchema))
    by_hour = fields.List(
        fields.Integer(), metadata={"description": "Plays for each hour of the day, 0 to 23"}
    )
    by_weekday = fields.List(
        fields.Integer(), metadata={"description": "Plays for each day of the week, Monday first"}
    )
    first_play = fields.Nested(YearPlaySchema)
    last_play = fields.Nested(YearPlaySchema)


class YearReportSchema(YearStatsSchema):
    timezone = fields.String(
        metadata={"description": "The timezone the year was cut in", "example": "Europe/London"}
    )
    start = fields.String(
        metadata={"format": "date-time", "description": "When the year began (UTC)"}
    )
    end = fields.String(
        metadata={"format": "date-time", "description": "When the year ended (UTC, exclusive)"}
    )
    generated_at = fields.DateTime()
    shared = fields.Boolean(metadata={"description": "Whether a public link is switched on"})


class SharedYearSchema(YearStatsSchema):
    """What a public link shows: the numbers, and nothing about whose they are."""


class YearShareSchema(Schema):
    token = fields.String(
        metadata={
            "description": "Secret for the public link. It is shown only once: sharing again "
            "issues a new one and the old link stops working"
        }
    )
    shared_at = fields.DateTime()
