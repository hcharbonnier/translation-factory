# Scheduled PostgreSQL backup (systemd)

These units run `scripts/backup_db.sh` once a day at 03:17 UTC. The database
URL is read from an environment file, never from the unit or the command line.

## Install

All commands below run from the repository root.

1. Create the service account, or edit `User=` in the service to an existing
   account that can read the repository and write the backup directory:

   ```sh
   sudo useradd --system --user-group \
     --home-dir /opt/translation-factory --shell /usr/sbin/nologin factory
   ```

   `Group=` is deliberately left unset so the account's primary group applies.
   Create the backup directory with that ownership (adjust the path if
   `FACTORY_BACKUP_DEST` is overridden):

   ```sh
   sudo install -d -o factory -g factory -m 0700 /srv/backups/factory
   ```

   The account also needs read and execute access to the repository checkout
   (for example through membership in the checkout's group).

2. Copy the units:

   ```sh
   sudo install -m 0644 deploy/factory-backup.service /etc/systemd/system/
   sudo install -m 0644 deploy/factory-backup.timer /etc/systemd/system/
   ```

3. Create the environment file (owner `root`, mode `0600`):

   ```sh
   sudo install -d -m 0755 /etc/factory
   sudo touch /etc/factory/backup.env
   sudo chmod 0600 /etc/factory/backup.env
   sudoedit /etc/factory/backup.env
   ```

   Content:

   ```sh
   FACTORY_DB_URL=postgresql://factory:CHANGE_ME@localhost:5432/factory
   ```

   Use a libpq URL here, without the SQLAlchemy `+psycopg` driver suffix: the
   script passes this value to `pg_dump` unchanged.

   Optional overrides, also in this file:

   ```sh
   FACTORY_BACKUP_REPO_DIR=/opt/translation-factory
   FACTORY_BACKUP_DEST=/srv/backups/factory
   ```

   Ensure `factory` can read `FACTORY_BACKUP_REPO_DIR` and write
   `FACTORY_BACKUP_DEST`. `pg_dump` must be installed on the host
   (`postgresql-client`).

4. Enable the timer:

   ```sh
   sudo systemctl daemon-reload
   sudo systemctl enable --now factory-backup.timer
   ```

## Verify

```sh
systemctl list-timers factory-backup.timer
sudo systemctl start factory-backup.service
journalctl -u factory-backup.service -n 50 --no-pager
```

A successful run ends with the absolute path of the new dump. The service logs
the URL with its password masked as `***`; the environment file itself must stay
outside the repository and out of `journalctl`.

## Retention and off-host copies

The timer creates one dump per day; it does not delete old ones. Add a retention
job (for example `find /srv/backups/factory -maxdepth 1 -name 'factory-*.dump'
-mtime +30 -delete`) and copy dumps off the host. Dumps contain the whole
database, including encrypted LLM keys, so keep the directory `0700`, the dump
files `0600`, unserved, and out of git.

Test a restore with `scripts/restore_db.sh` on a disposable database before
trusting the backups; see `docs/deployment.md`.
