# Database and application core

`config.py`, `web.py`, `schema.py`, `migrations/` and the entry point `app.py`: where state lives, the one Flask app every module registers routes on, the per-request database connection with its guards, and bringing the database to the current schema at start-up.

## Public interface

### app.py

- `gunicorn app:app` in the container (2 workers, 4 threads, port 8080); `python app.py` starts Flask's debug server on 0.0.0.0:8080. It re-exports `ophir_figures.app` and calls `web.require_secret_key`: imported (gunicorn, `python -c "import app"` in docker-entrypoint.sh) it exits without a `SECRET_KEY`, run as the debug server it only logs a warning. The tests and the demo server (tests/frontend/serve.py) import `ophir_figures` directly and are not checked.
- Importing `ophir_figures` (or any submodule) imports every route module and calls `schema.init_database()`.

### config.py

Imports nothing from the package.

- `ROOT` - repository root; `DB_PATH` - env `DATABASE_PATH`, default `<ROOT>/ophir-figures.db`; `DATA_DIR` - its directory; `IMAGE_DIR` (`figure-images/`) and `THUMB_DIR` (`figure-thumbnails/`) next to it.
- `OAUTH_CONFIG_PATH`, `OAUTH_PROVIDER_KEY = "generic"`, `OAUTH_CONFIG_DEFAULTS` (see auth.md); `APP_NAME`; `CURRENCY = "EUR"` (every amount a user enters).
- `now_iso()` (UTC, whole seconds, ISO 8601 with offset: the format of every `*_at` column), `today_iso()`, `jload(value, default)`, `slug(text)`.

### web.py

- `app` - the single Flask app (`OphirFigures`, `root_path=ROOT`). `db()` - one connection per app context: `sqlite3.Row`, `PRAGMA foreign_keys = ON`, `busy_timeout` 10 s, SQL function `search_score`. Nothing auto-commits.
- `login_required`, `admin_required`, `user_id()` - as in DeckLedger: a stale session is cleared; `/api/...` gets 401/403 JSON.
- `asset_url(filename)` (Jinja global) - static URL with `?v=<12 hex of the content hash>`; such a URL is cached for a year. Text files and JSON/HTML answers are gzipped.
- Hooks: `reject_cross_site_writes` (403 for a write whose `Sec-Fetch-Site` is not `same-origin`/`none`, or whose `Origin` is another host), `compress_answer`, `IntegrityError` -> 400 JSON on `/api/...`.
- Settings: `SECRET_KEY` from env, empty or missing falls back to the public `DEVELOPMENT_SECRET_KEY`; `require_secret_key(debug=False)` raises `SystemExit` with a German message while that fallback is in use (with `debug=True` it logs a warning instead); `TRUST_PROXY_HEADERS` in (`1`, `true`, `yes`) wraps the app in `behind_proxy`, `ProxyFix(x_for=1, x_proto=1, x_host=1, x_prefix=1)`: `X-Forwarded-Prefix` (a proxy serving the app under a path it strips, e.g. `/figures`) becomes the script root that `url_for` and the templates' `<html data-root>` carry; `SESSION_COOKIE_SAMESITE = "Lax"`; the session cookie is `ophir_figures_session`, signed by `SessionCookies` with the salt `ophir-figures-session` instead of Flask's default (see auth.md).
- `GET /health` (no auth) - `{"status", "database", "schema_version", "schema_expected"}`.

### schema.py

- `init_database()` - WAL mode, `migrations.migrate()`, then under `BEGIN IMMEDIATE`: `seed_database()` (the account `admin`/`admin` on an empty database, nothing else) and `ensure_user_lists()`.
- `ensure_user_lists(connection, user_id=None)` - gives every account (or one) its default wishlist `Wunschliste` if it has none. Called after an account is created (admin, SSO auto-provisioning, restore).

### migrations/

- `MIGRATIONS` - the ordered list: `m0001_baseline` creates the tables below, `m0002_login_failures` the login throttle's table, `m0003_shared_sign_in` the column `users.auth_subject`, `m0004_figure_brand` the column `figures.brand`, `m0005_line_presets` the table `line_presets`, `m0006_account_numbers` makes `users.id` `AUTOINCREMENT`. `migrate(connection, path)` applies each missing one in its own transaction and records it in `schema_migrations`; safe with several processes starting together; refuses a database with a version it does not know; copies an existing database first (`<db>.before-migration-NNNN`, two kept). `status(connection)` - (version, expected).

## Tables (m0001 to m0006)

| Table | Holds | Notes |
| --- | --- | --- |
| `users`, `user_settings`, `app_settings` | accounts, per-account JSON settings, app-wide settings (`oauth_config`) | `(oauth_provider, oauth_subject)` unique when linked; `users.auth_subject` (m0003, `TEXT NOT NULL DEFAULT ''`, unique where not empty): the master's account id a slave account is linked to ([shared-auth.md](shared-auth.md)); `users.id` is `AUTOINCREMENT` (m0006) |
| `figures` | the shared catalogue | `created_by` SET NULL when the account goes; `attributes` JSON of extra imported fields; `brand` (m0004, `TEXT NOT NULL DEFAULT ''`, empty for figures from before it) |
| `line_presets` (m0005) | what a product line fixes: `line`, `manufacturer`, `brand`, `category`, `scale`, `material` ([catalog.md](catalog.md)) | `line` unique without regard to (ASCII) case; `created_by` SET NULL when the account goes |
| `price_observations` | market values per figure, newest = current | CASCADE with the figure; `user_id` SET NULL |
| `collection_entries` | copies: quantity (>0), condition (`sealed`/`boxed`/`loose`/`damaged`), purchase data, location, notes, `preorder_id` | CASCADE with the user; `preorder_id` SET NULL |
| `watchlists`, `watchlist_entries` | wishlists (one `is_default` per account), entries with `target_price`, `note` | entries CASCADE with their list |
| `preorders`, `preorder_events` | preorders (status CHECK), their history (`created`/`status`/`release`/`paid`) | CASCADE with the user / the preorder |
| `import_operations` | restores with the ids they added, for undo | CASCADE with the user |
| `login_failures` (m0002) | failed password sign-ins: `ip`, `username` (lower case), `failed_at` | indexes on `(ip, failed_at)` and `(username, failed_at)`; no foreign key (unknown usernames count too); rows older than 15 min are deleted on the next failure ([auth.md](auth.md)) |

Deleting an account therefore needs no code beyond `DELETE FROM users` (foreign keys are on in every request connection).

## Dependencies

- `ophir_figures.search` - `score` registered as `search_score`
- Flask, orjson, werkzeug (password hashes, ProxyFix)

## Decisions and assumptions

- A fresh baseline instead of DeckLedger's sixteen migrations: there is no older Ophir Figures database to upgrade.
- An account number is never given out twice (m0006): sessions, the shared sign-in cookie and a slave's `auth_subject` name an account by nothing but its number.
- Every user-entered amount is in EUR; only the retail price (MSRP) keeps its own currency, as catalogue data.
- No background jobs: catalogue data comes from users, not from feeds, so nothing needs refreshing on a schedule.
