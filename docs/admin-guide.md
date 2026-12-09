# Admin guide

Running a real Scrobbled instance: architecture, installation, configuration, TLS,
fediverse sharing, monitoring, backups, upgrades and troubleshooting. If you're using an
instance someone else runs, see the [user guide](user-guide.md) instead. If you're
working on Scrobbled's own code, see [setup.md](setup.md).

## Architecture

```
players / scrobblers ──►  API  /2.0/      Last.fm-compatible
web UI (static files) ──►  API  /api/v1/   JSON API for the UI
                           API ──► PostgreSQL
Prometheus ◄── API :9100/metrics, postgres-exporter ──► Grafana
```

- **`api`**: Flask under gunicorn. API-only; it serves no HTML pages.
- **`ui`**: nginx serving the static frontend (`frontend/`, no build step).
- **`worker`**: `flask worker` — history imports, resolving and downloading album art
  (MusicBrainz + Cover Art Archive), and background tasks for optional modules
  (federation's deliveries, scheduled posts, and so on). This is the only service that
  makes outbound calls to third-party APIs (Last.fm, MusicBrainz, Cover Art Archive, and
  remote fediverse servers with federation on) — worth knowing if you're restricting
  egress.
- **`db`**: PostgreSQL.
- With the `monitoring` profile: `prometheus`, `grafana`, `postgres-exporter`.

Everything Scrobbled needs to run is in these five services plus optional monitoring —
there's no separate cache, queue or search service to operate.

## Installing

```sh
cp .env.example .env   # then set SECRET_KEY and POSTGRES_PASSWORD
SCROBBLER_IMAGE_TAG=main docker compose up -d --no-build   # or drop --no-build to build locally
```

Open `http://localhost:8080`, create an account, then open **Apps** from the account menu (top right) and create an app
for each player. Add `--profile monitoring` for Prometheus and Grafana.

Published images: `pkgs.daubney.dev/scrobbler/scrobbler-api` and
`pkgs.daubney.dev/scrobbler/scrobbler-ui`, tagged `main` (latest push to `main`),
`sha-<commit>`, and `<version>`/`latest` for tagged releases.

This is enough for evaluating Scrobbled. Before putting it in front of real users, also
read **Putting it behind TLS** below — the quick start above serves plain HTTP only.

## Configuration

| Variable | Used by | Default | Purpose |
|---|---|---|---|
| `DATABASE_URL` | api | local Postgres | SQLAlchemy URL (`postgresql+psycopg://…`) |
| `SECRET_KEY` | api | `dev-insecure-secret` | Flask secret — set a real one |
| `CORS_ORIGINS` | api | `http://localhost:8080` | Comma-separated origins allowed to call `/api/v1`: wherever browsers actually load the UI from |
| `UI_BASE_URL` | api | `http://localhost:8080` | Where `/api/auth/` sends users to approve desktop sign-ins, and (with federation on) the public identity users are found under |
| `OPENAPI_DOCS_ENABLED` | api | `1` | Set to `0` to hide `/api/docs` and `/api/redoc` |
| `LOG_LEVEL` | api, worker | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. The worker logs each task pass that did work at `INFO` (with its duration); idle polls show at `DEBUG` |
| `LOG_FORMAT` | api, worker | `text` | `json` writes one JSON object per line (with `task` and `duration_ms` fields for worker tasks), for log aggregators |
| `METRICS_PORT` | api | `9100` | Prometheus metrics port — keep it off the public network |
| `WEB_CONCURRENCY` | api | `2` | gunicorn workers |
| `RUN_MIGRATIONS` | api image | `1` | Apply database migrations on start |
| `LASTFM_API_KEY` | api, worker | *(unset)* | Enables importing straight from Last.fm ([get a key](https://www.last.fm/api/account/create)) |
| `MUSICBRAINZ_CONTACT` | api, worker | `UI_BASE_URL` | Contact URL/email sent to MusicBrainz for album art lookups (no key needed, but they ask for one) |
| `ART_STORAGE_DIR` | api, worker | `var/album-art` | Where downloaded album art is stored; the worker writes it, the api serves it — both need access to the same directory (`docker compose` mounts a shared volume there) |
| `AVATAR_UPLOAD_MAX_BYTES` | api | 2 MB | Largest profile image a user may upload (a reverse proxy needs a body limit at least this large too). Images are stored in `avatars/` inside `ART_STORAGE_DIR` |
| `AVATAR_GRAVATAR_ENABLED` | api | off | Lets users use their Gravatar as their profile image. The api then calls gravatar.com (outbound HTTPS needed), sending it a SHA-256 hash of the user's email address; browsers never contact Gravatar |
| `ART_UPLOAD_MAX_BYTES` | api | 5 MB | Largest image a user may upload as their own album art. A reverse proxy in front of the api needs a body limit at least this large |
| `IMPORT_MAX_BYTES` | api | 200 MB | Largest export file accepted |
| `YEAR_REPORT_POLL_SECONDS` | worker | `900` | How often the worker looks for a Year Unwrapped report that has come due. Each user's report for the year just ended is built after their own 1 January (their account timezone, UTC by default) and only in the following 31 days, so the poll does nothing the rest of the year. Older years are built by hand with `flask year-report generate` |
| `WORKER_METRICS_PORT` | worker | `9101` | The worker's Prometheus metrics port |
| `API_BASE_URL` | ui image | `http://localhost:5050` | Where the browser reaches the API — written into `config.js` and the CSP |

In `docker compose`, host ports are set with `DB_PORT`, `API_PORT`, `UI_PORT`,
`PROMETHEUS_PORT` and `GRAFANA_PORT`.

`CORS_ORIGINS` and `UI_BASE_URL` answer different questions and can differ: the first is
*which browser origins may call the JSON API*, the second is *where the public identity
and sign-in redirects point*. Don't assume setting one sets the other —
`docker-compose.yml` passes them through independently, and forgetting to set
`CORS_ORIGINS` to your real public origin is the single most common cause of "the UI
can't reach the API" once you're off `localhost` (see Troubleshooting).

### Fediverse sharing (optional)

Off unless the server enables it, and then off for each user until they turn it on:

1. Set on the **api** and **worker**:
   - `FEDERATION_ENABLED=1`
   - `FEDERATION_DOMAIN`: the UI's host, e.g. `scrobble.example`
   - `FEDERATION_BASE_URL`: the UI's origin, e.g. `https://scrobble.example`
   - `FEDERATION_KEY_SECRET`: 32+ random characters
2. Give the **ui** container `API_INTERNAL_URL` (compose sets `http://api:8000`). It
   forwards these paths to the API: `/.well-known/webfinger`, `/.well-known/nodeinfo`,
   `/.well-known/host-meta`, `/nodeinfo/`, `/users/`, `/inbox` and `/actor`.
3. Serve the UI over **real HTTPS** on that domain — other fediverse servers only talk to
   HTTPS, and won't accept a self-signed certificate.

Handles and actor URLs **can't change once anyone follows a user**, so choose the domain
carefully before enabling this in production.

`FEDERATION_KEY_SECRET` encrypts every user's signing key. **Back it up, and never
change it**: losing it means users' keys can't be read, and followers would have to
follow again.

Optional: `FEDERATION_BLOCKED_DOMAINS` (comma-separated, subdomains included),
`FEDERATION_DELIVERY_CONCURRENCY` (default 4), `FEDERATION_SIGNATURE_SCHEMES` (default
`draft-cavage,rfc9421`). The `worker` service must be running — it delivers outgoing
activities and processes incoming ones.

Once it's on, tell your users: they still need to opt in themselves under **Sharing** in
the web UI — see the [user guide](user-guide.md#sharing-on-the-fediverse).

### Year Unwrapped

Each user gets a report of their listening for the year just ended. The `worker` service
builds it automatically: a user's report for year *N* is built after 1 January *N+1* in
their own timezone (**Account**; UTC until they set one), and only during the following 31
days, so a worker that was down over New Year catches up but nothing is quietly back-filled
for old years. Reports are stored once built, so later imports don't change them.

To build reports yourself — an older year, a failed one, or a preview of a year that isn't
over — run the command in the `api` container:

```sh
docker compose exec api flask --app scrobbler year-report generate --user alice --year 2025
docker compose exec api flask --app scrobbler year-report generate --all --year 2025
```

An existing finished report is left alone unless you add `--force`, which rebuilds it and
keeps any share link. A report for a year that hasn't ended only covers the year so far; it
is marked as a preview and the worker rebuilds it on its own once the year closes.
`YEAR_REPORT_POLL_SECONDS` sets how often the worker looks, and failures raise the
`YearReportErrors` alert.

## Putting it behind TLS

Scrobbled itself only speaks plain HTTP; something in front of it needs to terminate
TLS. Any reverse proxy works — nginx, Caddy, or a tunnel like Cloudflare Tunnel for
testing without a public IP (see `docs/design/activitypub-phase4.md` for how the
project's own manual federation test used one).

Caddy, proxying everything to the `ui` container (which itself forwards the fediverse
paths to `api`), gets you a certificate automatically with no extra steps:

```
scrobble.example {
    reverse_proxy localhost:8080
}
```

nginx with certbot, doing the same job:

```nginx
server {
    listen 80;
    server_name scrobble.example;
    location / { return 301 https://$host$request_uri; }
}

server {
    listen 443 ssl;
    server_name scrobble.example;
    ssl_certificate     /etc/letsencrypt/live/scrobble.example/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/scrobble.example/privkey.pem;

    location / {
        proxy_pass http://localhost:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

```sh
certbot --nginx -d scrobble.example
```

Point `UI_BASE_URL`/`FEDERATION_BASE_URL`/`FEDERATION_DOMAIN` at that same public
`https://scrobble.example` origin. The API (`API_PORT`, default 5050) doesn't need its
own public hostname unless you want browsers to reach it directly instead of through the
UI's proxy — set `API_BASE_URL` accordingly either way, since the browser calls it
directly for `/api/v1`, and make sure `CORS_ORIGINS` includes `https://scrobble.example`
regardless of which layout you pick.

## Monitoring

The API serves Prometheus metrics on `METRICS_PORT`, summed across gunicorn workers. All
series are prefixed `scrobbler_`: HTTP request rate/errors/latency, Last.fm calls and
auth failures, scrobble outcomes, database query latency and pool use, and gauges for
registered/active/currently-listening users. Labels never contain usernames, API keys or
track names.

With `--profile monitoring`, Grafana (`GRAFANA_ADMIN_PASSWORD`) provisions a
**Scrobbled** folder with dashboards for API overview, Last.fm API, usage, database and
(with federation on) federation. Alert rules live in `deploy/prometheus/alerts.yml` —
evaluated by Prometheus and visible in Grafana, but nothing routes them anywhere without
Alertmanager.

## Backups and restore

Back up, at minimum:

- The Postgres database (all scrobble history, accounts, federation state).
- `FEDERATION_KEY_SECRET`, if federation is on — it's the only thing that can decrypt
  stored signing keys, and it's never derivable from the database alone.
- Your `.env` (or equivalent secrets store), so `SECRET_KEY` and the rest survive a
  rebuild without inventing new ones.

```sh
docker compose exec db pg_dump -U scrobbler scrobbler | gzip > backup-$(date +%F).sql.gz
```

To restore onto a fresh `db` volume:

```sh
gunzip -c backup-2026-01-01.sql.gz | docker compose exec -T db psql -U scrobbler scrobbler
```

Restoring an older dump with federation on will leave followers pointed at posts that no
longer exist and profile data that's gone stale — expected after any point-in-time
restore, not a sign anything's broken.

The `album-art-data` volume holds two kinds of file. Cover art the worker downloaded is a
disposable cache — it's simply re-downloaded the next time it's requested. Images users
**upload** (and the art from their manual corrections) live under `user/` in the same
volume and can't be re-created, so include the volume in your backups. The database rows
that point at them are in `user_album_art`; restore the two together.

Profile images (uploads, and copies of users' Gravatars) are in `avatars/` in that volume,
one file per user id, and likewise belong in your backups. The `users` table records
which users have one (`avatar_source`); a missing file just shows as no image. Gravatar
copies can be re-fetched by their users, but uploads can't be re-created.

## Upgrades

```sh
docker compose pull                 # or set SCROBBLER_IMAGE_TAG to a specific version
docker compose up -d
```

Migrations run automatically on API container start (`RUN_MIGRATIONS=1`, the default).
Take a database backup first for anything beyond a patch version — check
`docs/design/` and the Gitea release notes for the version you're jumping to if it spans
a major version.

## Releases

Gitea Actions (`.gitea/workflows/ci.yml`) builds and publishes on every push to `main`
and on `v*` tags, once lint, tests and the Prometheus config checks all pass:

- Both images push to the ProGet `scrobbler` Docker feed.
- The OpenAPI spec, dashboards and Prometheus config upload to the `scrobbler-assets`
  feed.
- `v*` tags also publish the wheel/sdist to the `scrobbler-python` PyPI feed (as
  `scrobby`; `scrobbler` on public PyPI is an unrelated project).

To release: tag `vX.Y.Z` on `main` and push the tag. That tag sets both the package and
image version. See [setup.md](setup.md) for the secrets/variables the workflow needs and
how to run it locally before tagging.

## Troubleshooting

**The web UI loads but can't reach the API ("Can't reach the Scrobbled API at …" or
requests failing silently).** Almost always `CORS_ORIGINS` on the `api` service not
listing the exact origin the browser loads the UI from (scheme and host both have to
match — `https://scrobble.example` is not the same origin as `http://scrobble.example`
or `www.scrobble.example`). Check with:

```sh
curl -i -X OPTIONS https://scrobble.example/api/v1/auth/me \
  -H "Origin: https://scrobble.example" -H "Access-Control-Request-Method: GET"
```

A missing `access-control-allow-origin` header in the response confirms it. This is
separate from `UI_BASE_URL` — setting one does not set the other.

**Federation looks enabled but the "Sharing" page/nav link doesn't appear for a user.**
First confirm federation is actually on server-side, independent of what any log line
says (gunicorn drops `log.info` by default unless something configures logging):

```sh
curl -o /dev/null -w '%{http_code}\n' https://scrobble.example/actor   # 200 = federation is on
```

If that's `200`, the server is fine and the problem is client-side: the web UI caches
whether federation is available in the browser's `sessionStorage` for the tab, and
caches static JS in the ordinary browser cache. Ask the user to hard-refresh
(Ctrl/Cmd+Shift+R) or try a private window — if it works there, it's a stale cache, not
a server problem.

**A fediverse profile 404s from a specific remote server (e.g. mastodon.social) right
after you enable sharing, even though WebFinger looks correct from curl.** Large
instances cache a *negative* WebFinger lookup for a while. Confirm the server's own
response is correct first:

```sh
curl -H 'Accept: application/jrd+json' \
  'https://scrobble.example/.well-known/webfinger?resource=acct:name@scrobble.example'
```

If that's correct, the fix is time (or trying a smaller/different instance to confirm
it's not a Scrobbled-side problem) — there's nothing to change on the server.

**A legacy scrobbler client (e.g. VLC's built-in scrobbler) fails to connect at all.**
Scrobbled implements the Last.fm 2.0 API only, not the legacy 1.2 Audioscrobbler
handshake (`hs=true&p=1.2&...`). Clients that only speak 1.2 can't be pointed at
Scrobbled regardless of configuration — point users at a client with 2.0 support
instead.