# Web UI deployment - reverse proxy and hardening

Appendix to the web UI plan (W5) - 18 October 2026

## Topology

```
Internet ──► reverse proxy (TLS, rate limiting, durcissement réseau)
                 │
                 └──► web:8000 (FastAPI : API + assets `webui/dist`)
                          │
                          └──► postgres (source de vérité) · temporal (traduction durable)
```

Division of responsibilities (web UI plan section 7):

| Layer | Application (`factory/web/`) | Reverse proxy |
|---|---|---|
| HTTPS / TLS | `Secure`, `SameSite=Lax` cookies | ✓ |
| Rate limiting (login, API) | - | ✓ |
| Authentication | ✓ (argon2, revocable sessions) | - |
| Authorization (roles) | ✓ (per endpoint, matrix section 5) | - |
| CSRF | ✓ (double-submit bound to the session) | - |
| Input validation | ✓ (pydantic, size bounds, 413 beyond 64 KiB) | second line |
| Security headers | ✓ (CSP, `nosniff`, `Referrer-Policy`, `X-Frame-Options`, `Permissions-Policy`) | complement |
| Traceability | ✓ (`audit_log` + `llm_calls`) | access logs |
| Secrets | `.env` outside the repository | - |

## Startup

  ```bash
  docker compose up -d postgres
  uv run translate-factory migrate    # migrations PostgreSQL (idempotent)
  docker compose up -d web
  uv run translate-factory web-user admin --role admin --password <nouveau>
  ```

The `admin`/`admin` seed is created only on the very first startup (no other default
account); the password change is forced at first login.
`translate-factory web-user` (W5) creates or updates accounts outside the UI
(seeds, role migration, session revocation in case of reset).

## Caddy example

```caddyfile
# /etc/caddy/Caddyfile
example.com {
    encode zstd gzip

    # Rate limiting en amont (login et API) — via `rate-limit` (Caddy ≥ 2.8) ou
    # un module externe ; complément de la validation applicative.
    @api path /api/*
    handle @api {
        reverse_proxy web:8000
    }

    handle {
        # SPA : assets servis par FastAPI (webui/dist) ; le proxy ne fait que
        # transmettre (TLS + compression ici).
        reverse_proxy web:8000
    }

    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        Referrer-Policy "no-referrer"
        X-Frame-Options "DENY"
    }
}
```

## nginx example

```nginx
server {
    listen 443 ssl http2;
    server_name example.com;

    ssl_certificate     /etc/ssl/certs/example.com.pem;
    ssl_certificate_key /etc/ssl/private/example.com.key;

    # Rate limiting : zone partagée, appliquée au login et à l'API.
    limit_req_zone $binary_remote_addr zone=api:10m rate=10r/s;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "no-referrer" always;
    add_header X-Frame-Options "DENY" always;

    client_max_body_size 64k;   # cohérent avec la borne applicative (413)

    location /api/ {
        limit_req zone=api burst=20 nodelay;
        proxy_pass         http://web:8000;
        proxy_set_header   Host $host;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_buffering    off;   # requis pour le flux SSE (progression des jobs)
    }

    location / {
        proxy_pass       http://web:8000;
        proxy_set_header Host $host;
    }
}
```

## Interface languages

The interface ships **in English only**. One language = one JSON
file (`locales/<code>.json`, `FACTORY_LOCALES_DIR`, copied into the image);
English (`locales/en.json`) is the source language, the only bundle shipped. Other
languages are generated on demand from the System screen.

- The language list and bundle reading are **public** (the login
  screen chooses its language before any authentication); no secret appears there.
- Adding a language from **System -> interface languages** (editor+ role):
  the source bundle is translated by the configured model (`translator` role),
  in batches, then written to `locales/<code>.json`. The operation takes a few
  minutes, costs a few model calls (visible in the cost log)
  and resumes already-paid calls if relaunched. Deleting a
  generated language is reserved for the administrator.
- Bundles are **read/written** by the `web` service: the `locales/` volume
  must therefore be persistent if you want to keep the languages
  added between two image rebuilds (otherwise they are written into the
  container layer and lost on `--build`).

## Database backup and restore

PostgreSQL is the pipeline's source of truth. Both operations rely
on `pg_dump` / `pg_restore` (`postgresql-client` package): no hot copy
of the server files.

Use a client of the same major version as the server. A `pg_dump` 18
produces a `SET transaction_timeout` that PostgreSQL 16 rejects, which makes
the restore fail (`--single-transaction` rolls everything back). On a 16 server,
put the 16 client at the head of `PATH` (for example
`export PATH=/usr/lib/postgresql/16/bin:$PATH`) or install
`postgresql-client-16` from the PGDG repository. Check with `pg_dump --version`
before the drill.

### Backup

```bash
# FACTORY_DB_URL, destination par defaut artifacts/backups
bash scripts/backup_db.sh

# Base et destination explicites
bash scripts/backup_db.sh --database-url "$FACTORY_DB_URL" --dest /srv/backups/factory

# Verification a blanc : chemin absolu et commande, sans creer ni ecrire
bash scripts/backup_db.sh --dest /srv/backups/factory --dry-run
```

The dump is in custom format, timestamped in UTC (`factory-YYYYmmddTHHMMSSZ.dump`),
and its absolute path is printed on the last line. The script refuses to overwrite
an existing file, creates the file with `umask 077` and masks the URL's password
in its messages; it fails cleanly if `pg_dump` is absent or if
the dump fails.

Daily scheduling by systemd timer (recommended: the secret stays in
an environment file outside the repository). Ready-to-use units are in the
repository:

- `deploy/factory-backup.service`: runs `scripts/backup_db.sh` from
  `FACTORY_BACKUP_REPO_DIR` (default `/opt/translation-factory`) and writes to
  `FACTORY_BACKUP_DEST` (default `/srv/backups/factory`); `FACTORY_DB_URL` is
  read from `/etc/factory/backup.env` (libpq URL `postgresql://...`, without the
  SQLAlchemy `+psycopg` suffix) and appears neither in the unit nor in the logs (the
  script masks the password);
- `deploy/factory-backup.timer`: every day at 03:17 UTC, with
  `Persistent=true` (catch-up after shutdown) and a random delay;
- `deploy/README.md`: installation, verification and retention reminder.

Installation: copy the two units into `/etc/systemd/system/`, create the
`factory` system account (or adjust `User=` in the service), create the
destination directory in 0700 for this account, create
`/etc/factory/backup.env` in mode 0600 containing `FACTORY_DB_URL`, then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now factory-backup.timer
```

Verification: `systemctl list-timers factory-backup.timer`, then
`sudo systemctl start factory-backup.service` and
`journalctl -u factory-backup.service`.

Cron equivalent (the environment is sourced with `set -a` to export the
variables to the script, never copied into the crontab):

```cron
17 3 * * * set -a; . /etc/translation-factory/env; set +a; cd /opt/translation-factory && bash scripts/backup_db.sh --dest /srv/backups/factory >>/var/log/factory-backup.log 2>&1
```

Retention: keep for example 14 daily and 6 to 12
monthly backups, with an off-site copy. The dumps contain the whole database (including
the encrypted LLM keys): permissions 0600, unserved directory and never
committed (`artifacts/` and `*.dump` are already ignored). Typical purge:

```bash
find /srv/backups/factory -maxdepth 1 -name 'factory-*.dump' -mtime +30 -delete
```

Retention and integrity are verified by a restore drill, not
only by the presence of the files.

### Restore and recovery drill

```bash
bash scripts/restore_db.sh /srv/backups/factory/factory-20261201T031700Z.dump \
  --target-url "$DRILL_DB_URL"
```

The target is mandatory and must already exist. The script refuses to restore
into a database whose core tables (`works`, `arcs`, `chapters`, `segments`,
`entities`) are non-empty or whose core schema is incomplete, except with
`--force` (which adds `--clean --if-exists`). The archive is validated before any
write access; the restore is atomic (`--single-transaction`) and
ignores the dump's owners and privileges.

Recovery drill on a disposable database:

Verification of 02/12/2026: the drill was executed on a disposable PostgreSQL 16 instance
(`postgres:16-alpine` image, deleted afterward). The host must provide `postgresql-client`
(`pg_dump`/`pg_restore`/`psql`) or, failing that, the scripts run via a `docker exec`
wrapper in a PostgreSQL container (same binaries) -- this shim is what was used on
the `ai` host, which has no system PostgreSQL client.

1. Create a dedicated database on a test instance, never on production:
   `createdb --maintenance-db="$ADMIN_URL" factory_drill`.
2. Restore the most recent dump:
   `bash scripts/restore_db.sh <dump> --target-url "$DRILL_DB_URL"`.
3. Validate the volumes and migrations:
   `psql "$DRILL_DB_URL" -c "SELECT count(*) FROM works;"` then
   `psql "$DRILL_DB_URL" -c "SELECT version_num FROM alembic_version;"`.
4. Optionally, start an application instance pointed at this database
   for a health check, then delete the disposable database
   (`dropdb --dbname="$DRILL_DB_URL"`).
5. Record the date, the tested dump and the result; redo the drill at
   a regular interval and after any PostgreSQL version change.

Operator checklist for each drill:

- [ ] recent dump present, readable and non-empty;
- [ ] disposable database created on a test instance, target URL distinct from
      production;
- [ ] restore completed without error with explicit `--target-url`;
- [ ] `works`, `chapters`, `segments` counts consistent with production;
- [ ] `alembic_version` matches the expected version;
- [ ] disposable database deleted;
- [ ] date, tested dump and result recorded.

Secrets: `FACTORY_DB_URL` and the target URLs stay in an environment
file 0600 or a secrets vault, never in the crontab, a ticket
or a log. The scripts systematically mask the password (`***`) before
displaying a URL; the dumps themselves remain sensitive.

## Service health (D-W5)

`GET /api/system/health` (**System** screen) responds with three services and a
global `degraded` status as soon as a service is not `ok`:

- **DB**: real `SELECT 1`; failure is reported with a short message and without
  a secret.
- **Temporal**: health RPC of the `WorkflowService`, ephemeral client and short
  timeout (`TEMPORAL_PROBE_TIMEOUT_S`, 3 s). `factory web` **always** builds the
  real Temporal bridge, so an absent server shows `down`, never a false `ok`.
- **LLM**: **one HTTP probe per configured backend**, not per model, in
  parallel and without sending a secret. Any HTTP response, including 401/403/404,
  proves the API is reachable; only DNS/TCP/TLS/timeout/transport count as
  `down`. No configured backend counts as `not_configured`, distinct from `down`. The UI
  shows the detail per backend (HTTP status, latency, short message).

The endpoint is **bounded** and does not probe in the background: it performs its probes
on demand, without polling or persistent state. **Durable mode** requires
Temporal, a worker and a shared database (see `docker-compose.yml`); a
single-container deployment without Temporal remains usable locally, but the health
page honestly shows Temporal `down` (it is not a database or LLM failure).

## Points of attention

- **Remote LLM**: no LLM component is operated by this project; the connection to the
  model APIs is configured **only** in the web UI ("Models" screen:
  backends with keys encrypted in the database, D-M29 - no model configuration file).
  The web UI (**Audit -> LLM configuration**) shows the resolved config (masked key)
  and allows **testing** each role by a minimal traced call; the
  modification is a database configuration change (logged, versioned).
- **SSE** (`/api/works/{id}/events`): disable proxy buffering (`proxy_buffering off`
  nginx; Caddy handles it natively) and do not set short timeouts on `/api/`.
- **Cookies**: `FACTORY_WEB_COOKIE_SECURE` is true by default - HTTPS mandatory
  on the proxy side; in local dev (`translate-factory web` on 127.0.0.1), browsers
  accept `Secure` on `localhost`.
- **First login**: immediately change `admin`/`admin`, then disable or
  delete any unnecessary seed account (`/api/users` or `web-user`).
- **Database**: in production, `translate-factory migrate` (equivalent to `alembic upgrade head`,
  URL from `FACTORY_DB_URL`) before starting the services; `web` and `worker` also apply
  migrations at startup (idempotent, PostgreSQL advisory lock) - a
  database behind the code is upgraded, never a source of 500s. `ensure_schema`
  (create_all) is intended only for SQLite dev; after a code update,
  restarting the services (`docker compose up -d --build`) is enough.
- **`FACTORY_*` variables**: the application configuration (budget, timeouts,
  concurrency, judge passes, logs...) lives in `app_settings`, edited by the
  web UI ("Models -> Settings" screen, D-M23). A possible environment variable
  only counts as a **database default** as long as no setting is
  filled in: `docker-compose.yml` still explicitly propagates inherited
  variables (`FACTORY_LLM_BASE_URL` / `_API_KEY` / `_TIMEOUT`,
  `FACTORY_BUDGET_USD`, `FACTORY_LLM_MAX_CONCURRENCY`, `FACTORY_ARC_CONCURRENCY`,
  `FACTORY_LOG_LEVEL`...), but the database always prevails. In particular, the
  LLM connection is no longer configured by these variables: backends, models and
  roles are set in the web UI ("Models" screen, D-M29); the residual
  connection variables only serve as the default call without an attached backend.
  The host's `.env` file is **not** injected as is: any new
  variable intended to serve as a database default must be added to the services'
  `environment` block.
- **Logs**: `web`, `worker` and `migrate` wire the `logging` root to the
  standard console (`factory/logging.py`, level `FACTORY_LOG_LEVEL`, `INFO` by
  default) and uvicorn runs without its own configuration (`log_config=None`) - with
  `PYTHONUNBUFFERED=1`, `docker compose logs -f web worker` (or
  `scripts/deploy.sh --logs`) shows the application, Temporal, alembic and
  HTTP access logs as they happen.

## Default credentials (development only)

Two default credential pairs exist and are reserved for
local development; they must be changed in any real deployment:

- `admin` / `admin`: web UI seed account. Change it immediately at
  first login, then disable or delete any unnecessary seed account
  (`/api/users` or `web-user`).
- `factory` / `factory`: default credentials of the development database.
  In production, use dedicated, non-trivial role and password, and
  restrict privileges to the strict minimum.

Never expose a deployment reachable with these default values.
