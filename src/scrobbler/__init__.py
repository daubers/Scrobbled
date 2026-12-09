"""Self-hosted, Last.fm-compatible music scrobbling service."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("scrobby")  # distribution name; set from the release tag at build time
except PackageNotFoundError:  # running from a source tree without installing
    __version__ = "0.0.0+unknown"


def create_app(config_object=None):
    from flask import Flask

    from scrobbler import models  # noqa: F401  (register models with SQLAlchemy)
    from scrobbler.config import Config
    from scrobbler.extensions import db, migrate
    from scrobbler.metrics import http as http_metrics

    app = Flask(__name__, static_folder=None)  # API only: the UI is hosted separately
    app.config.from_object(config_object or Config)

    from scrobbler.logsetup import configure_logging

    configure_logging(app.config["LOG_LEVEL"], app.config["LOG_FORMAT"])

    db.init_app(app)
    migrate.init_app(app, db, directory=_migrations_dir())
    http_metrics.init_app(app)

    from flask_cors import CORS

    from scrobbler import api
    from scrobbler.lastfm import bp as lastfm_bp

    app.register_blueprint(lastfm_bp)
    api.init_app(app)

    from scrobbler import federation  # the only place the core touches federation

    federation.init_app(app)

    from scrobbler import oidc  # optional sign-in provider; off unless OIDC_ENABLED

    oidc.init_app(app)
    CORS(
        app,
        resources={r"/api/v1/*": {"origins": app.config["CORS_ORIGINS"]}},
        allow_headers=["Authorization", "Content-Type"],
        max_age=600,
    )

    from scrobbler.cli import imports_cli, worker_command, year_report_cli
    from scrobbler.services import art as art_service
    from scrobbler.services import imports as import_service
    from scrobbler.services import year_reports as year_report_service

    app.cli.add_command(worker_command)
    app.cli.add_command(imports_cli)
    app.cli.add_command(year_report_cli)
    import_service.register_worker_tasks(app)
    art_service.register_worker_tasks(app)
    year_report_service.register_worker_tasks(app)

    from scrobbler.metrics import db as db_metrics

    with app.app_context():
        db_metrics.instrument(db.engine)

    if app.config["START_METRICS_SERVER"]:
        from scrobbler.metrics.server import start_metrics_server

        start_metrics_server(app.config["METRICS_PORT"], app.config["SQLALCHEMY_DATABASE_URI"])

    return app


def _migrations_dir() -> str:
    from pathlib import Path

    return str(Path(__file__).resolve().parent / "migrations")
