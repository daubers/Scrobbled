from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from scrobbler.extensions import db


def utcnow() -> datetime:
    return datetime.now(UTC)


class User(db.Model):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    email: Mapped[str] = mapped_column(String(255))
    # None for accounts created through OIDC that haven't set a password.
    password_hash: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # The profile image: none, upload or gravatar. Any image's bytes sit on disk (see
    # services/avatars.py); these columns just say whether there is one, and what it is.
    avatar_source: Mapped[str] = mapped_column(String(16), default="none", server_default="none")
    avatar_content_type: Mapped[str | None] = mapped_column(String(32))
    avatar_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # IANA zone name; decides where a "year" starts and ends for the Year Unwrapped report.
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")

    __table_args__ = (Index("uq_users_username_lower", func.lower(username), unique=True),)

    @property
    def has_avatar(self) -> bool:
        return self.avatar_source != "none"

    @property
    def has_password(self) -> bool:
        return self.password_hash is not None


class UserIdentity(db.Model):
    """An external (OIDC) identity linked to a user: the provider's issuer and subject."""

    __tablename__ = "user_identities"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    issuer: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User] = relationship()

    __table_args__ = (UniqueConstraint("issuer", "subject", name="uq_user_identities_subject"),)


class OidcLoginCode(db.Model):
    """One-time code handed to the UI after an OIDC callback, exchanged for a UI token.
    Only the sha256 of the code is stored."""

    __tablename__ = "oidc_login_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship()


class ApiApp(db.Model):
    """A client application; scrobblers authenticate with its key and secret."""

    __tablename__ = "api_apps"

    id: Mapped[int] = mapped_column(primary_key=True)
    api_key: Mapped[str] = mapped_column(String(32), unique=True)
    shared_secret: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(100))
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    owner: Mapped[User] = relationship()


class UiToken(db.Model):
    """Bearer token for the web UI. Only the sha256 of the token is stored."""

    __tablename__ = "ui_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship()


class AuthToken(db.Model):
    """Last.fm desktop-auth token: issued unapproved, approved by a user in the UI."""

    __tablename__ = "auth_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(32), unique=True)
    api_app_id: Mapped[int] = mapped_column(ForeignKey("api_apps.id", ondelete="CASCADE"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    api_app: Mapped[ApiApp] = relationship()
    user: Mapped[User | None] = relationship()


class Session(db.Model):
    """Last.fm session key granting a client app access to a user's account."""

    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_key: Mapped[str] = mapped_column(String(32), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    api_app_id: Mapped[int] = mapped_column(ForeignKey("api_apps.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User] = relationship()
    api_app: Mapped[ApiApp] = relationship()


class Scrobble(db.Model):
    __tablename__ = "scrobbles"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    artist: Mapped[str] = mapped_column(Text)
    track: Mapped[str] = mapped_column(Text)
    album: Mapped[str | None] = mapped_column(Text)
    album_artist: Mapped[str | None] = mapped_column(Text)
    track_number: Mapped[int | None] = mapped_column(Integer)
    duration: Mapped[int | None] = mapped_column(Integer)
    mbid: Mapped[str | None] = mapped_column(String(36))
    played_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    api_app_id: Mapped[int | None] = mapped_column(ForeignKey("api_apps.id", ondelete="SET NULL"))

    __table_args__ = (
        UniqueConstraint("user_id", "played_at", "artist", "track", name="uq_scrobbles_dedupe"),
        Index("ix_scrobbles_user_played_at", "user_id", played_at.desc()),
    )


class NowPlaying(db.Model):
    __tablename__ = "now_playing"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    artist: Mapped[str] = mapped_column(Text)
    track: Mapped[str] = mapped_column(Text)
    album: Mapped[str | None] = mapped_column(Text)
    album_artist: Mapped[str | None] = mapped_column(Text)
    duration: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ImportJob(db.Model):
    """A history import: an uploaded export file, or a pull from the Last.fm API.

    Created by the API and processed by the import worker (`flask imports worker`).
    """

    __tablename__ = "import_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(16))  # csv, json or lastfm
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    filename: Mapped[str | None] = mapped_column(String(255))
    lastfm_username: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)  # gzipped upload
    total: Mapped[int | None] = mapped_column(Integer)  # rows or tracks, once known
    processed: Mapped[int] = mapped_column(Integer, default=0)
    imported: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    # Last.fm pulls resume from here, and only fetch scrobbles before pull_until.
    next_page: Mapped[int | None] = mapped_column(Integer)
    pull_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AlbumArt(db.Model):
    """Cached MusicBrainz + Cover Art Archive lookup for one (artist, album).

    Global, not per-user: this is data about the real-world release, not a user's own data.
    A row always exists once looked up — a miss or an error is cached too, so repeat requests
    for an album with no art skip the upstream calls until due for a recheck.
    """

    __tablename__ = "album_art"

    id: Mapped[int] = mapped_column(primary_key=True)
    artist: Mapped[str] = mapped_column(Text)
    album: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))  # found, not_found or error
    image_url: Mapped[str | None] = mapped_column(Text)  # set iff status == "found"
    release_group_mbid: Mapped[str | None] = mapped_column(String(36))
    error_code: Mapped[str | None] = mapped_column(String(64))  # set iff status == "error"
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        Index(
            "uq_album_art_artist_album_lower", func.lower(artist), func.lower(album), unique=True
        ),
    )


class UserAlbumArt(db.Model):
    """One user's own art for (artist, album): an uploaded image, or a manual correction.

    Takes precedence over the global `AlbumArt` cache for that user only. A correction
    (a different search text and/or a MusicBrainz release-group ID) is resolved by the
    worker, never by the request that asked for it; an upload is `found` immediately.
    The image bytes live on disk, named by this row's id.
    """

    __tablename__ = "user_album_art"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    artist: Mapped[str] = mapped_column(Text)
    album: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16))  # upload or correction
    status: Mapped[str] = mapped_column(String(16))  # pending, found or error
    search_artist: Mapped[str | None] = mapped_column(Text)  # correction inputs
    search_album: Mapped[str | None] = mapped_column(Text)
    release_group_mbid: Mapped[str | None] = mapped_column(String(36))
    release_mbid: Mapped[str | None] = mapped_column(String(36))  # alternative to the group ID
    content_type: Mapped[str | None] = mapped_column(String(32))  # set iff status == "found"
    error_code: Mapped[str | None] = mapped_column(String(64))  # set iff status == "error"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        Index(
            "uq_user_album_art_user_artist_album_lower",
            user_id,
            func.lower(artist),
            func.lower(album),
            unique=True,
        ),
    )


class YearReport(db.Model):
    """A snapshot of one user's listening for one calendar year ("Year Unwrapped").

    Built once the year has closed (in the user's timezone) and then left alone, so later
    imports or edits don't shift the numbers. Sharing publishes it behind an unguessable
    token; only the sha256 of the token is stored, so it can be shown to the owner once.
    """

    __tablename__ = "year_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    year: Mapped[int] = mapped_column(Integer)
    # The zone the year was cut in, kept so a later change of users.timezone can't alter it.
    timezone: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    share_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    shared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship()

    __table_args__ = (UniqueConstraint("user_id", "year", name="uq_year_reports_user_year"),)
