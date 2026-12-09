# Plan: OIDC as an authentication source

## Context
ScrobblingService only supports username/password login (`api/auth.py`). Login ends by issuing an opaque UI bearer token (`accounts.issue_ui_token`), which every `@authenticated` route accepts. The goal is to add OIDC (authorization-code flow with PKCE) as an additional login source. A successful OIDC login must end in the same UI token, so nothing downstream changes.

Decisions (confirmed with user): a single provider configured via env vars; auto-create accounts on first login; never auto-link by email; keep password login alongside OIDC.

## Design

**Optional module, off by default**, modelled on `federation/`: new package `src/scrobbler/oidc/` with `config.py` (an `OidcConfig` dataclass via `from_mapping`, like `federation/config.py`), `client.py` (discovery, token exchange, ID-token validation), `service.py` (find or create a user) and an `init_app` hook in `create_app`.

**Library**: `joserfc` (BSD-3, depends only on `cryptography`) for JWT/JWKS validation, asymmetric algorithms only. Outbound HTTP is a small `urllib` transport behind an `Http` protocol (so tests use a fake provider). The federation client isn't reused: its SSRF guard refuses private addresses, and an administrator-configured provider on a private network (e.g. a local Keycloak) is legitimate.

**Config** (env, in `config.py` and `.env.example`): `OIDC_ENABLED`, `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_SCOPES` (default `openid profile email`), `OIDC_AUTO_CREATE` (default on), `OIDC_BUTTON_LABEL`. The redirect URI is derived from the API base URL. `TestConfig` sets `OIDC_ENABLED="0"`. Refuse to start with OIDC enabled while `SECRET_KEY` is the dev default.

**Data model** (new Alembic migration, `down_revision = "b3e8a5d1f720"`, template `b3e8a5d1f720_user_avatar.py`):
- New table `user_identities`: `id`, `user_id` (FK, cascade), `issuer`, `subject`, `email`, `created_at`, with a unique constraint on (`issuer`, `subject`).
- `users.password_hash` becomes nullable.
- Harden `accounts.authenticate` (`services/accounts.py:65-70`) so a null hash returns failure instead of raising. This also covers `lastfm/methods/auth.py:36`.

**Flow state**: no cookie session exists today. Store `state`, `nonce` and the PKCE verifier in a short-lived signed value, using `itsdangerous` (already a Flask dependency) with `SECRET_KEY`. It is carried in an HttpOnly cookie scoped to `/api/v1/auth/oidc`. This avoids a DB table.

**Endpoints** (new blueprint under `/api/v1/auth/oidc`; `providers`, `login`, `callback` and `exchange` are public):
- (Link and unlink routes are described under "Linking for existing users" below. They are the only authenticated OIDC routes.)
- `GET /providers` returns `{enabled, label}` so the login page knows whether to show the button. The blueprint is always registered (so the UI can always ask); with OIDC off every other route answers 404 `oidc_disabled`, and `unlink` still works so a user can tidy up after an admin turns SSO off.
- `GET /login?next=` validates `next` with the same rule as the UI's `safeNext`, then returns a 302 to the IdP and sets the signed flow cookie (HttpOnly, SameSite=Lax, Secure for an https redirect URI, path `/api/v1/auth/oidc`, 10 minutes). `login` and `callback` are browser navigations, so failures are redirects to the UI (`login.html?error=<reason>`, or `account.html?oidc_error=<reason>` when linking), never JSON. Reasons: `cancelled`, `state_invalid`, `token_invalid`, `idp_error`, `provisioning_disabled`, `already_linked`, `already_connected`.
- `GET /callback` checks `state`, exchanges the code, validates the ID token (signature, `iss`, `aud`, `exp`, `nonce`), then finds or creates the user. It does not put the long-lived UI token in the URL. It creates a one-time, short-TTL login code and redirects to `UI_BASE_URL/login.html?code=...&next=...`.
- `POST /exchange` takes `{code}` and returns the usual `{token, user}` (`TokenSchema`) via `issue_ui_token`. The code is single-use. Store it hashed in a small `oidc_login_codes` table (in the same migration) with an expiry, or reuse the signed-token approach with a used-nonce check. The DB table is simpler to make single-use.

**Linking for existing users** (in scope, and the only way an existing local account gets an OIDC identity, since there is no email auto-link):
- The browser can't send a bearer header on a navigation, and a cross-origin `fetch` can't set the flow cookie, so linking starts with an API call that hands over a ticket. `POST /api/v1/auth/oidc/link` is `@authenticated` and returns `{url}`: a path on the API (`/api/v1/auth/oidc/login?link_ticket=...`) holding a signed, 60-second ticket naming the user. The UI navigates the browser to the API origin plus that path. `login` verifies the ticket and starts a flow with `intent=link` and that `user_id` inside the signed cookie, so the intent can't be chosen by the caller. It answers 409 `already_connected` up front if the user already has an identity.
- The same `/callback` handles both intents. For `intent=link`, after validating the ID token it does the following:
  - If (`issuer`, `subject`) is already linked to a different user, redirect to `account.html?oidc_error=already_linked`. It never moves an identity.
  - If the user already has an identity, redirect with `oidc_error=already_connected`.
  - Otherwise insert the `user_identities` row and redirect to `UI_BASE_URL/account.html?oidc=linked`. No login code is issued, because the user is already signed in.
  - Re-check that the `user_id` in the state still exists. The signed state's short TTL limits replay.
- `DELETE /api/v1/auth/oidc/link` (`@authenticated`) disconnects. It returns 409 `password_required` if the user has no password, so they can't lock themselves out. It returns 204 otherwise, including when nothing was connected.
- `UserSchema` gains a read-only `oidc_linked` boolean.
- Account page: an "Single sign-on" section. Show "Connect <label>" when unlinked and "Disconnect" when linked (disabled with an explanation if there is no password). Read `?oidc=linked` and `?oidc_error=...` on load and show them in `#messages`, then strip them from the URL.
- Metrics: `oidc_links_total{result}` (success, unlinked, already_linked, already_connected, state_invalid, token_invalid, idp_error, cancelled).
- Tests: link success, subject already linked to another user, user already connected, unlink with and without a password, a tampered or expired state, and a link-intent state that is not accepted as a login.

**User resolution** (`oidc/service.py`), for login intent: look up (`issuer`, `subject`). If found, log that user in. Otherwise, if `OIDC_AUTO_CREATE`, create a `User` from `preferred_username` (fallback: email local-part, then `user`). Sanitize it to `USERNAME_RE` (`^[A-Za-z0-9_.-]{2,32}$`), append a numeric suffix on a case-insensitive collision, set `password_hash=None`, and insert a `user_identities` row. Never link to an existing user by email. If auto-create is off, redirect back to the UI with an error code.

**Frontend** (static, separate from the API, per project convention):
- `login.html` / `js/login.js`: fetch `/auth/oidc/providers`; if enabled, show a "Sign in with <label>" button that navigates to `/api/v1/auth/oidc/login?next=...`. On load, if `?code=` is present, POST it to `/auth/oidc/exchange`, call `setToken`, then redirect to `safeNext(next)`. Show `?error=` in `#messages`.
- Check the CSP in `deploy/nginx/default.conf.template:21`. Top-level navigation should be fine.
- `account.html` / `js/account.js`: add a "Password" section. Show "Set password" when `has_password` is false, and "Change password" (with a current-password field) when true. Follow the existing form and `#messages` patterns on that page.

**Set / change password** (in scope, so OIDC-only users can use Last.fm clients such as pylast, which authenticate through `auth.getMobileSession` with a password):
- `UserSchema` (`schemas/__init__.py:19-44`) gains a read-only `has_password` boolean, derived from `password_hash is not None`. The hash is never serialized.
- New `@authenticated` route `PUT /api/v1/auth/password` in `api/auth.py`, with a `PasswordSchema` of `new_password` and an optional `current_password`.
  - If the user has a password, `current_password` is required and checked. A mismatch returns 403 `invalid_credentials`, not 401, because the UI treats any 401 as an expired session and signs the user out.
  - If the user has no password (OIDC-only), no current password is needed, since they are already authenticated with a valid UI token.
  - Apply the same password rules as `accounts.register`. Put the shared validation and hashing in a new `accounts.set_password(user, new_password, current_password=None)`.
  - After a change, revoke the user's other UI tokens and keep the current one, so a stolen session can't outlive a password change.
  - Return 204.
- Metrics: `password_changes_total{kind}` with kind `set` or `change`, plus failures through the existing `auth_failures_total{reason}`.
- Add the route to OpenAPI. It is not public, so it needs the standard bearer security and 401 response.
- Docs: `docs/user-guide.md` gets a section on setting a password to use Last.fm clients with an SSO account.

**Metrics** (`metrics/__init__.py`): `oidc_logins_total{result}` (success, cancelled, state_invalid, token_invalid, provisioning_disabled, idp_error). A successful code exchange also counts in `ui_logins_total{result=success}`. Increment `registrations_total` on auto-create. Add a panel to `deploy/grafana/dashboards/usage.json`. HTTP metrics for the new routes are automatic.

**OpenAPI**: document every route with flask-smorest. Document redirects with 302 and a `Location` header. Add the four public routes (`providers`, `login`, `callback`, `exchange`) to the `public` set in `tests/test_openapi.py`. The routes are always registered, so `DocsConfig` needs no change. Regenerate with `uv run python -m scrobbler.openapi.export docs/openapi.json`.

**Docs**: `.env.example`, `docs/setup.md`, `docs/admin-guide.md` (IdP setup, redirect URI, the Last.fm password caveat), and `docs/design/oidc.md`.

## Critical files
- New: `src/scrobbler/oidc/*`, `src/scrobbler/api/oidc.py`, a migration in `migrations/versions/`, `tests/test_oidc.py`
- Modified: `models.py` (`User`, `UserIdentity`, `OidcLoginCode`), `services/accounts.py`, `config.py`, `__init__.py`, `api/__init__.py`, `metrics/__init__.py`, `schemas/__init__.py`, `pyproject.toml`/`uv.lock`, `frontend/login.html`, `frontend/js/login.js`, `frontend/account.html`, `frontend/js/account.js`, `api/auth.py`, `tests/test_openapi.py`, `openapi/export.py`

## Implementation order (commit at each checkpoint)
0. Save this plan as `docs/design/oidc.md`, next to `initial_plan.md` and the `activitypub*.md` design docs, and commit it. Plan mode only lets me edit this plan file, so this is the first step once the plan is approved. Keep the design doc in step with the implementation as it changes.
1. Migration, models, null-hash hardening, `accounts.set_password`, the `PUT /auth/password` route, `has_password`, and tests (including setting a password for a null-hash user, then `auth.getMobileSession` working).
2. OIDC config, client and service, tested against a fake IdP.
3. API blueprint (login, callback, exchange, link, unlink), metrics and OpenAPI (regenerate the spec).
4. Frontend login button and code exchange, plus the account page password and SSO connect/disconnect sections.
5. Docs and dashboard.

## Verification
- `uv run pytest`, including the new `tests/test_oidc.py`. It uses a mocked IdP: a fake discovery document, a JWKS signed with a test RSA key from `cryptography`, and a stubbed token endpoint. Cases: happy path with auto-create; repeat login reusing the identity; username collision; bad state, nonce, audience, expiry or signature; auto-create disabled; one-time code reuse and expiry; password login rejected for a null-hash user; no email auto-link; set password for an OIDC-only user without a current password; change password requires the correct current password; other UI tokens are revoked on change; the Last.fm `auth.getMobileSession` call works after a password is set.
- `tests/test_migrations.py` (upgrade and downgrade), `tests/test_openapi.py` (spec up to date), `tests/test_metrics.py`, and `uv run ruff check`.
- Manual end-to-end: run a local IdP (e.g. Keycloak or Dex in docker), enable OIDC in `.env`, and sign in from `login.html`. Confirm the user is created and `/auth/me` works with the issued token. Then register a password user, connect SSO from the account page, log out, and sign in through SSO as that same user. Disconnect and confirm it is blocked when the user has no password.
- Per workflow memory: post this plan as a comment on the YouTrack SCR ticket for this work, and add instrumentation and docs as part of the change.
